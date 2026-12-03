"""PrinterLink for Claude (and ChatGPT) on the web and phone: the MCP server over HTTPS, protected by OAuth.

The server listens on 127.0.0.1 only. A tunnel you control (Tailscale Funnel is the default) gives it a
public HTTPS address, which you add in Claude as a custom connector. Claude then signs in with OAuth:

* Claude or ChatGPT registers itself as a client (only their own redirect addresses, or loopback ones, are accepted).
* The sign-in page asks for a one-time pairing code. Codes are made only on this Mac (PrinterLink app,
  or `printerlink remote pair`), last 10 minutes, work once, and are cancelled after repeated wrong tries.
* Tokens are random, stored only as SHA-256 hashes, and expire (access 1 hour, refresh 60 days, rotated).
  `printerlink remote revoke` signs every client out.

Printer commands still need the confirmation dialog on the Mac, whoever asks.
"""
import hashlib, hmac, html, json, secrets, threading, time
from urllib.parse import parse_qs, urlencode, urlparse

from . import config

ACCESS_TTL, REFRESH_TTL, CODE_TTL, PAIR_TTL, PENDING_TTL = 3600, 60 * 86400, 300, 600, 600
MAX_TRIES_PER_REQUEST, MAX_FAILS_PER_CODE, MAX_PENDING = 5, 10, 20
SCOPE = "printers"
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
# OAuth redirects are accepted only to the AI apps' own sign-in callbacks (or loopback, for desktop clients).
CLAUDE_REDIRECT_HOSTS = ("claude.ai", "claude.com", "chatgpt.com", "chat.openai.com")

_lock = threading.Lock()
_pair = {"code": None, "expires": 0.0, "fails": 0}


def _h(token):
    return hashlib.sha256(token.encode()).hexdigest()


def store_path():
    return config.path("remote.json")


def _load():
    try:
        with open(store_path()) as f:
            d = json.load(f)
    except (FileNotFoundError, ValueError):
        d = {}
    d.setdefault("clients", {}); d.setdefault("tokens", {})
    now = time.time()
    d["tokens"] = {k: v for k, v in d["tokens"].items() if v.get("expires_at", now + 1) > now}
    return d


def _save(d):
    config.atomic_write(store_path(), json.dumps(d, indent=1), 0o600)


# ---------- pairing codes (in memory, in the service process) ----------

def new_pairing_code():
    code = "".join(secrets.choice(ALPHABET) for _ in range(8))
    with _lock:
        _pair.update(code=code, expires=time.time() + PAIR_TTL, fails=0)
    return {"code": code[:4] + "-" + code[4:], "expires_in_s": PAIR_TTL}


def _check_pairing_code(entered):
    entered = "".join(ch for ch in (entered or "").upper() if ch.isalnum())
    with _lock:
        code = _pair["code"]
        if not code or time.time() > _pair["expires"]:
            return "No pairing code is active. Make one in PrinterLink on your Mac, then try again."
        if hmac.compare_digest(entered, code):
            _pair.update(code=None, expires=0.0, fails=0)  # single use
            return None
        _pair["fails"] += 1
        if _pair["fails"] >= MAX_FAILS_PER_CODE:
            _pair.update(code=None, expires=0.0)
            return "Too many wrong codes; that code is cancelled. Make a new one on your Mac."
        return "That code isn't right."


def revoke_all():
    d = _load()
    n = len(d["clients"])
    _save({"clients": {}, "tokens": {}})
    with _lock:
        _pair.update(code=None, expires=0.0, fails=0)
    return {"revoked_clients": n}


def status():
    d = _load()
    return {"clients": [{"name": c.get("client_name") or "unnamed", "registered": c.get("_registered")}
                        for c in d["clients"].values() if c.get("_signed_in")],
            "active_tokens": len(d["tokens"])}


def redirect_allowed(uri):
    u = urlparse(str(uri))
    host = (u.hostname or "").lower()
    if u.scheme == "https" and (host in CLAUDE_REDIRECT_HOSTS or any(host.endswith("." + h) for h in CLAUDE_REDIRECT_HOSTS)):
        return True
    return u.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")  # desktop clients (e.g. Claude Code)


# ---------- OAuth provider ----------

class Provider:
    """OAuthAuthorizationServerProvider for the MCP SDK."""

    def __init__(self, base_url):
        self.base = base_url.rstrip("/")
        self.pending = {}   # request id -> {client_id, params, created, tries}
        self.codes = {}     # authorization code -> AuthorizationCode (memory only, 5 minutes)

    async def get_client(self, client_id):
        from mcp.shared.auth import OAuthClientInformationFull
        c = _load()["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate({k: v for k, v in c.items() if not k.startswith("_")}) if c else None

    async def register_client(self, client_info):
        from mcp.server.auth.provider import RegistrationError
        uris = client_info.redirect_uris or []
        if not uris or not all(redirect_allowed(u) for u in uris):
            raise RegistrationError(error="invalid_redirect_uri",
                                    error_description="PrinterLink only accepts Claude's or ChatGPT's redirect addresses, or loopback ones.")
        d = _load()
        if len(d["clients"]) >= 50:
            d["clients"] = dict(sorted(d["clients"].items(), key=lambda kv: kv[1].get("_registered", 0))[-25:])
        d["clients"][client_info.client_id] = {**client_info.model_dump(mode="json", exclude_none=True), "_registered": time.time()}
        _save(d)

    async def authorize(self, client, params):
        now = time.time()
        self.pending = {k: v for k, v in self.pending.items() if now - v["created"] < PENDING_TTL}
        if len(self.pending) >= MAX_PENDING:
            self.pending.pop(min(self.pending, key=lambda k: self.pending[k]["created"]))
        rid = secrets.token_urlsafe(32)
        self.pending[rid] = {"client_id": client.client_id, "client_name": client.client_name, "params": params,
                             "created": now, "tries": 0}
        return f"{self.base}/pair?{urlencode({'request': rid})}"

    def finish_pairing(self, rid, entered):
        """Returns (redirect_url, None) on success or (None, error message)."""
        from mcp.server.auth.provider import AuthorizationCode, construct_redirect_uri
        p = self.pending.get(rid)
        if not p or time.time() - p["created"] > PENDING_TTL:
            self.pending.pop(rid, None)
            return None, "This sign-in link has expired. Start again from your AI app."
        p["tries"] += 1
        if p["tries"] > MAX_TRIES_PER_REQUEST:
            self.pending.pop(rid, None)
            return None, "Too many tries. Start again from your AI app."
        err = _check_pairing_code(entered)
        if err:
            return None, err
        self.pending.pop(rid)
        prm = p["params"]
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code, scopes=prm.scopes or [SCOPE], expires_at=time.time() + CODE_TTL, client_id=p["client_id"],
            code_challenge=prm.code_challenge, redirect_uri=prm.redirect_uri,
            redirect_uri_provided_explicitly=prm.redirect_uri_provided_explicitly, resource=prm.resource, subject="owner")
        d = _load()
        if p["client_id"] in d["clients"]:
            d["clients"][p["client_id"]]["_signed_in"] = time.time(); _save(d)
        return construct_redirect_uri(str(prm.redirect_uri), code=code, state=prm.state), None

    async def load_authorization_code(self, client, authorization_code):
        c = self.codes.get(authorization_code)
        if c and c.client_id == client.client_id and c.expires_at > time.time():
            return c
        return None

    def _issue(self, client_id, scopes, resource):
        from mcp.shared.auth import OAuthToken
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = time.time()
        d = _load()
        d["tokens"][_h(access)] = {"kind": "access", "client_id": client_id, "scopes": scopes, "resource": resource,
                                   "expires_at": int(now + ACCESS_TTL), "pair": _h(refresh)}
        d["tokens"][_h(refresh)] = {"kind": "refresh", "client_id": client_id, "scopes": scopes, "resource": resource,
                                    "expires_at": int(now + REFRESH_TTL)}
        _save(d)
        return OAuthToken(access_token=access, expires_in=ACCESS_TTL, scope=" ".join(scopes), refresh_token=refresh)

    async def exchange_authorization_code(self, client, authorization_code):
        self.codes.pop(authorization_code.code, None)  # single use
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token):
        from mcp.server.auth.provider import RefreshToken
        t = _load()["tokens"].get(_h(refresh_token))
        if t and t["kind"] == "refresh" and t["client_id"] == client.client_id:
            return RefreshToken(token=refresh_token, client_id=t["client_id"], scopes=t["scopes"],
                                expires_at=t["expires_at"], resource=t.get("resource"), subject="owner")
        return None

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        d = _load()
        old = _h(refresh_token.token)
        d["tokens"] = {k: v for k, v in d["tokens"].items() if k != old and v.get("pair") != old}  # rotate
        _save(d)
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token):
        from mcp.server.auth.provider import AccessToken
        t = _load()["tokens"].get(_h(token))
        if t and t["kind"] == "access":
            return AccessToken(token=token, client_id=t["client_id"], scopes=t["scopes"], expires_at=t["expires_at"],
                               resource=t.get("resource"), subject="owner")
        return None

    async def revoke_token(self, token):
        d = _load()
        k = _h(token.token)
        d["tokens"] = {h: v for h, v in d["tokens"].items() if h != k and v.get("pair") != k}
        _save(d)


# ---------- pages ----------

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PrinterLink</title>
<style>body{{font:16px -apple-system,system-ui,sans-serif;max-width:26rem;margin:3rem auto;padding:0 1.2rem;color:#1d1d1f}}
h1{{font-size:1.4rem}}input{{font:1.5rem ui-monospace,monospace;letter-spacing:.15em;width:100%;box-sizing:border-box;
padding:.6rem;border:1px solid #bbb;border-radius:10px;text-transform:uppercase}}button{{font-size:1.05rem;margin-top:1rem;
width:100%;padding:.75rem;border:0;border-radius:10px;background:#0a7c86;color:#fff}}.err{{color:#b3261e}}
.small{{color:#666;font-size:.9rem}}</style></head><body><h1>Connect {client} to PrinterLink</h1>
<p>On your Mac, open <b>PrinterLink</b> and choose <b>Phone &amp; web → Get pairing code</b>
(or run <code>printerlink remote pair</code>). Enter the code here.</p>{error}
<form method="post" action="pair"><input type="hidden" name="request" value="{rid}">
<input name="code" autocomplete="one-time-code" autocapitalize="characters" placeholder="XXXX-XXXX" required autofocus>
<button type="submit">Connect</button></form>
<p class="small">This lets {client} read your printers' status. Printer commands still need you to click
Confirm on your Mac.</p></body></html>"""

HEADERS = {"X-Frame-Options": "DENY", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https:",
           "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def build_app(base_url, port):
    """The Starlette app: MCP at /mcp, OAuth endpoints, and the pairing page."""
    from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.responses import HTMLResponse, RedirectResponse

    from .mcp_server import make_server

    base = base_url.rstrip("/")
    host = urlparse(base).netloc
    provider = Provider(base)
    server = make_server(auth_server_provider=provider, auth=AuthSettings(
        issuer_url=base, resource_server_url=base + "/mcp", validate_token_resource=False,
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=True)))

    def page(rid, client, error="", status=200):
        body = PAGE.format(client=html.escape(client or "your AI app"), rid=html.escape(rid),
                           error=f'<p class="err">{html.escape(error)}</p>' if error else "")
        return HTMLResponse(body, status_code=status, headers=HEADERS)

    @server.custom_route("/pair", methods=["GET", "POST"])
    async def pair(request):
        if request.method == "GET":
            rid = request.query_params.get("request", "")
            p = provider.pending.get(rid)
            if not p:
                return page("", None, "This sign-in link has expired. Start again from your AI app.", 400)
            return page(rid, p.get("client_name"))
        body = await request.body()
        if len(body) > 4096:
            return page("", None, "Request too large.", 413)
        form = {k: v[0] for k, v in parse_qs(body.decode(errors="replace")).items()}
        rid = form.get("request", "")
        client = (provider.pending.get(rid) or {}).get("client_name")
        url, err = provider.finish_pairing(rid, form.get("code", ""))
        if err:
            return page(rid if rid in provider.pending else "", client, err, 400)
        return RedirectResponse(url, status_code=303, headers=HEADERS)

    @server.custom_route("/", methods=["GET"])
    async def root(request):
        return HTMLResponse("<!doctype html><title>PrinterLink</title><p>PrinterLink connector. Add "
                            f"<code>{html.escape(base)}/mcp</code> to Claude or ChatGPT as a custom connector.</p>", headers=HEADERS)

    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[host, f"127.0.0.1:{port}", f"localhost:{port}"],
        allowed_origins=[f"https://{host}", "https://claude.ai", "https://claude.com", "https://chatgpt.com"])
    return server.streamable_http_app(transport_security=security, host="127.0.0.1"), provider


def serve(base_url, port, log=print):
    """Run the connector on 127.0.0.1:port (blocking). Call from a thread."""
    import uvicorn
    app, _ = build_app(base_url, port)
    log(f"Claude connector listening on 127.0.0.1:{port} for {base_url.rstrip('/')}/mcp")
    uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                  proxy_headers=False, server_header=False)).run()
