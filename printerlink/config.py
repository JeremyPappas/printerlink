"""Where PrinterLink keeps its settings, printer list and secrets.

Everything is per user and nothing personal ships with the code:
  * config.json   - optional settings (status file folders, HMS catalog path, cloud region)
  * printers.json - printers found by sign-in, import or discovery: name, serial, model, host
  * access codes  - macOS Keychain (service "printerlink.access-code", account = serial);
                    elsewhere a 0600 file. Never printed, never written to the status files.
Override the folder with PRINTERLINK_HOME.
"""
import json, os, subprocess, sys, tempfile

APP = "PrinterLink"
MAC = sys.platform == "darwin"


def home():
    if os.environ.get("PRINTERLINK_HOME"):
        return os.path.expanduser(os.environ["PRINTERLINK_HOME"])
    if MAC:
        return os.path.expanduser(f"~/Library/Application Support/{APP}")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), APP.lower())


def path(*parts):
    p = os.path.join(home(), *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


DEFAULTS = {
    # Folders the background service writes printers-status.md/.json into. Globs allowed, e.g.
    # "~/Library/CloudStorage/GoogleDrive-*/My Drive/PrinterLink" to share it through Google Drive.
    "status_dirs": ["{home}/status"],
    "status_basename": "printers-status",
    # Optional: Bambu Bar ships Bambu's HMS error texts; used for error descriptions when present.
    "hms_catalog": "/Applications/Bambu Bar.app/Contents/Resources/hms_en.json.deflate",
    "cloud_region": "global",   # or "china"
    "confirm_timeout_s": 120,
    # Claude on the web and phone (remote.py): the public HTTPS address of your tunnel, e.g.
    # "https://my-mac.tail1234.ts.net". Empty = off. The connector itself listens on 127.0.0.1:remote_port.
    "remote_url": "",
    "remote_port": 8765,
}


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(path("config.json")) as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        pass
    cfg["status_dirs"] = [os.path.expanduser(d.replace("{home}", home())) for d in cfg["status_dirs"]]
    cfg["hms_catalog"] = os.path.expanduser(cfg["hms_catalog"])
    return cfg


def save_config_values(**values):
    """Update keys in config.json, keeping anything else the user put there."""
    try:
        with open(path("config.json")) as f:
            cfg = json.load(f)
    except (FileNotFoundError, ValueError):
        cfg = {}
    cfg.update(values)
    atomic_write(path("config.json"), json.dumps(cfg, indent=1))


def atomic_write(p, text, mode=0o600):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".tmp-")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, p)


# ---------- printers ----------

def load_printers():
    try:
        with open(path("printers.json")) as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def save_printers(printers):
    atomic_write(path("printers.json"), json.dumps(printers, indent=1))


def upsert_printers(found):
    """Merge printers by serial; later sources fill in missing fields (e.g. discovery adds the host)."""
    cur = {p["serial"].upper(): p for p in load_printers()}
    for f in found:
        s = f["serial"].upper()
        p = cur.setdefault(s, {"serial": s})
        for k, v in f.items():
            if v not in (None, "") and k != "serial":
                if k == "name" and p.get("name"):
                    continue  # keep a name the user already has
                p[k] = v
    save_printers(sorted(cur.values(), key=lambda p: p.get("name") or p["serial"]))
    return list(cur.values())


def find_printer(name_or_serial):
    ps = load_printers()
    q = (name_or_serial or "").strip().lower()
    m = [p for p in ps if q in ((p.get("name") or "").lower(), p["serial"].lower())]
    if not m:
        raise KeyError(f"unknown printer {name_or_serial!r}; known: {', '.join(p.get('name') or p['serial'] for p in ps) or 'none (run setup)'}")
    return m[0]


# ---------- secrets ----------

SERVICE = "printerlink.access-code"
TOKEN_SERVICE = "printerlink.bambu-cloud-token"


def _keychain_set(service, account, secret):
    # `security -i` reads the command from stdin, so the secret never appears in the process list.
    q = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    cmd = f"add-generic-password -U -s {q(service)} -a {q(account)} -l {q('PrinterLink')} -w {q(secret)}\n"
    r = subprocess.run(["security", "-i"], input=cmd, capture_output=True, text=True, timeout=15)
    if r.returncode or "error" in (r.stdout + r.stderr).lower():
        raise RuntimeError("could not save to the keychain")


def _keychain_get(service, account):
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                           capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return None
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


def _file_secrets():
    try:
        with open(path("secrets.json")) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def set_secret(service, account, secret):
    if MAC:
        _keychain_set(service, account, secret)
    else:
        d = _file_secrets()
        d.setdefault(service, {})[account] = secret
        atomic_write(path("secrets.json"), json.dumps(d))


def get_secret(service, account):
    if MAC:
        return _keychain_get(service, account)
    return _file_secrets().get(service, {}).get(account)


def set_access_code(serial, code):
    set_secret(SERVICE, serial.upper(), code)


def access_code(serial):
    env = os.environ.get("PRINTERLINK_CODE_" + serial.upper())
    code = env or get_secret(SERVICE, serial.upper())
    if not code:
        raise RuntimeError("no access code stored for this printer (run `printerlink setup`)")
    return code
