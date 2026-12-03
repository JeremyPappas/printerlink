"""Sign in to a Bambu Lab account to list its printers and their LAN access codes.

UNOFFICIAL: Bambu Lab has no public sign-in API for third-party apps. This uses the same private endpoints
Bambu Studio and the open-source Home Assistant integration (ha-bambulab, MIT) use. It can stop working
whenever Bambu changes them. Your password is sent only to Bambu Lab and is not stored; the token Bambu
returns is kept in your keychain so the printer list can be refreshed without signing in again.
"""
import base64, json, urllib.error, urllib.request

from . import config

URLS = {
    "login": "https://api.bambulab.com/v1/user-service/user/login",
    "email_code": "https://api.bambulab.com/v1/user-service/user/sendemail/code",
    "tfa": "https://bambulab.com/api/sign-in/tfa",
    "csrf": "https://bambulab.com/api/csrf",
    "bind": "https://api.bambulab.com/v1/iot-service/api/user/bind",
}
HEADERS = {"User-Agent": "printerlink/0.1", "X-BBL-Client-Name": "printerlink", "X-BBL-Client-Type": "homeautomation",
           "X-BBL-Client-Version": "01.00.00.00", "X-BBL-Language": "en-US", "accept": "application/json",
           "Content-Type": "application/json"}


class NeedCode(Exception):
    """Bambu emailed a verification code; call again with it."""


class NeedTfa(Exception):
    def __init__(self, key):
        super().__init__("two-factor code required")
        self.key = key


def _url(name, region):
    u = URLS[name]
    return u.replace(".com", ".cn") if region == "china" else u


def _http(method, url, body=None, headers=None):
    """Returns (status, json-or-text, cookies). Uses curl_cffi (browser TLS) when installed: Bambu's
    login sits behind Cloudflare, which often rejects plain Python clients."""
    h = dict(HEADERS, **(headers or {}))
    try:
        from curl_cffi import requests as cr
        r = cr.request(method, url, headers=h, json=body, timeout=15, impersonate="chrome")
        try:
            data = r.json()
        except ValueError:
            data = r.text
        return r.status_code, data, dict(r.cookies)
    except ImportError:
        pass
    req = urllib.request.Request(url, method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            status, text, hdrs = r.status, r.read().decode(), r.headers
    except urllib.error.HTTPError as e:
        status, text, hdrs = e.code, e.read().decode(errors="replace"), e.headers
    cookies = {}
    for c in hdrs.get_all("Set-Cookie") or []:
        k, _, v = c.split(";", 1)[0].partition("=")
        cookies[k.strip()] = v
    try:
        return status, json.loads(text), cookies
    except ValueError:
        return status, text, cookies


def _check(status, data):
    if status == 403 and "cloudflare" in str(data).lower():
        raise RuntimeError("Bambu's sign-in blocked this request (Cloudflare). Install curl_cffi "
                           "(the installer does) or use Bambu Studio import / network discovery instead.")
    if status >= 400:
        msg = data.get("message") if isinstance(data, dict) else str(data)[:200]
        raise RuntimeError(f"Bambu sign-in failed ({status}): {msg}")


def login(email, password=None, code=None, region="global"):
    """Returns a token. Raises NeedCode (check email) or NeedTfa (authenticator app)."""
    if code is None and not password:
        request_code(email, region)  # accounts made with Google/Apple sign-in have no password
        raise NeedCode()
    body = {"account": email, "code": code} if code else {"account": email, "password": password, "apiError": ""}
    status, data, _ = _http("POST", _url("login", region), body)
    if status == 400 and isinstance(data, dict) and code:
        raise RuntimeError({1: "code expired: run sign-in again", 2: "wrong code"}.get(data.get("code"), f"sign-in failed: {data}"))
    _check(status, data)
    if data.get("accessToken"):
        return data["accessToken"]
    if data.get("loginType") == "verifyCode":
        request_code(email, region)
        raise NeedCode()
    if data.get("loginType") == "tfa":
        raise NeedTfa(data.get("tfaKey"))
    raise RuntimeError("unexpected answer from Bambu's sign-in")


def request_code(email, region="global"):
    status, data, _ = _http("POST", _url("email_code", region), {"email": email, "type": "codeLogin"})
    _check(status, data)


def login_tfa(tfa_key, tfa_code, region="global"):
    status, data, cookies = _http("GET", _url("csrf", region))
    csrf = cookies.get("bbl_csrf_token")
    if not csrf:
        raise RuntimeError("two-factor sign-in unavailable right now; try the emailed-code sign-in")
    status, data, cookies = _http("POST", _url("tfa", region), {"tfaKey": tfa_key, "tfaCode": tfa_code},
                                  {"x-bbl-csrf-token": csrf, "Cookie": f"bbl_csrf_token={csrf}"})
    _check(status, data)
    if not cookies.get("token"):
        raise RuntimeError("wrong two-factor code")
    return cookies["token"]


def devices(token, region="global"):
    status, data, _ = _http("GET", _url("bind", region), headers={"Authorization": f"Bearer {token}"})
    _check(status, data)
    out = []
    for d in data.get("devices") or []:
        out.append({"serial": d["dev_id"].upper(), "name": d.get("name"),
                    "model": d.get("dev_product_name") or d.get("dev_model_name"),
                    "_code": d.get("dev_access_code")})
    return out


def save_token(email, token):
    config.set_secret(config.TOKEN_SERVICE, email, token)
    cfg_path = config.path("config.json")
    try:
        cfg = json.load(open(cfg_path))
    except (OSError, ValueError):
        cfg = {}
    cfg["cloud_account"] = email
    config.atomic_write(cfg_path, json.dumps(cfg, indent=1))


def token_expiry(token):
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("exp")
    except Exception:
        return None


def import_devices(token, region="global"):
    """Store each printer and its access code; returns the printers (without codes)."""
    found = devices(token, region)
    for d in found:
        code = d.pop("_code")
        if code:
            config.set_access_code(d["serial"], code)
    config.upsert_printers(found)
    return found
