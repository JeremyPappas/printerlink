"""JSON interface for the PrinterLink Mac app: `printerlink api` reads one JSON request on stdin and writes one
JSON answer on stdout, so the app never puts a password or code on a command line.

  {"op": "overview"}                                   printers, live status, Claude and remote state
  {"op": "import_studio"} / {"op": "discover"}
  {"op": "login", "email": ..., "password": ...}       -> {"next": "done" | "code" | "tfa", "tfa_key"?}
  {"op": "login_code", "email": ..., "code": ...}
  {"op": "login_tfa", "email": ..., "tfa_key": ..., "code": ...}
  {"op": "connect_claude_desktop"} / {"op": "connect_claude_code"}
  {"op": "remote_tailscale", "start_funnel": bool}     use this Mac's Tailscale name as the public address
  {"op": "remote_set_url", "url": ...} / {"op": "remote_off"}
  {"op": "pair"} / {"op": "remote_revoke"}
"""
import json, os, shutil, subprocess, sys, time

from . import cloud, config, daemon, sources

TAILSCALE = ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale"]
CLAUDE_DESKTOP = os.path.expanduser("~/Library/Application Support/Claude/claude_desktop_config.json")


def engine_command():
    """How Claude should start PrinterLink's MCP server: the app's bundled engine, or this install's script."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "mcp"]
    exe = os.path.join(os.path.dirname(sys.executable), "printerlink")
    return [exe if os.path.exists(exe) else shutil.which("printerlink") or "printerlink", "mcp"]


def _service(obj, timeout=20):
    try:
        return daemon.request(obj, timeout=timeout)
    except ConnectionError:
        return None


def overview(_):
    printers = config.load_printers()
    live = _service({"op": "status"}) or {}
    by_name = {x.get("name"): x for x in live.get("printers", [])}
    out = []
    for p in printers:
        name = p.get("name") or p["serial"]
        x = by_name.get(name, {})
        out.append({"name": name, "model": p.get("model"), "host": p.get("host"),
                    "has_code": bool(config.get_secret(config.SERVICE, p["serial"])),
                    "online": x.get("online", False), "state": x.get("state"), "job": x.get("job"),
                    "progress_pct": x.get("progress_pct"), "remaining_min": x.get("remaining_min"),
                    "error": x.get("error"), "issues": [i.get("text") or i.get("code") for i in x.get("issues", [])]})
    cfg = config.load_config()
    desktop, desktop_cmd = False, ""
    try:
        entry = json.load(open(CLAUDE_DESKTOP)).get("mcpServers", {}).get("printerlink")
        desktop, desktop_cmd = bool(entry), (entry or {}).get("command", "")
    except (OSError, ValueError):
        pass
    from . import remote
    return {"printers": out, "service_running": bool(live), "updated": live.get("updated_local"),
            "claude_desktop": desktop, "claude_desktop_current": desktop_cmd == engine_command()[0],
            "claude_desktop_installed": os.path.isdir(os.path.dirname(CLAUDE_DESKTOP)),
            "claude_code_installed": bool(_claude_cli()),
            "cloud_account": cfg.get("cloud_account"), "studio_available": bool(sources.bambu_studio()),
            "remote_url": cfg.get("remote_url") or "", "remote_port": cfg["remote_port"],
            "remote": remote.status(), "tailscale": bool(_tailscale())}


def _discover():
    found = sources.discover()
    config.upsert_printers([{k: v for k, v in p.items() if k in ("serial", "host", "name")} for p in found])
    return [{"name": p.get("name") or p["serial"], "host": p["host"]} for p in found]


def discover(_):
    return {"found": _discover()}


def import_studio(_):
    codes = sources.bambu_studio()
    for serial, code in codes.items():
        config.set_access_code(serial, code)
    config.upsert_printers([{"serial": s} for s in codes])
    return {"imported": len(codes)}


def _signed_in(email, token, region):
    cloud.save_token(email, token)
    found = cloud.import_devices(token, region)
    return {"next": "done", "printers": [d["name"] or d["serial"] for d in found], "found_on_network": _discover()}


def login(r):
    region = r.get("region") or config.load_config()["cloud_region"]
    try:
        return _signed_in(r["email"], cloud.login(r["email"], r.get("password") or None, region=region), region)
    except cloud.NeedCode:
        return {"next": "code"}
    except cloud.NeedTfa as t:
        return {"next": "tfa", "tfa_key": t.key}


def login_code(r):
    region = r.get("region") or config.load_config()["cloud_region"]
    return _signed_in(r["email"], cloud.login(r["email"], code=r["code"].strip(), region=region), region)


def login_tfa(r):
    region = r.get("region") or config.load_config()["cloud_region"]
    return _signed_in(r["email"], cloud.login_tfa(r["tfa_key"], r["code"].strip(), region=region), region)


def connect_claude_desktop(_):
    if not os.path.isdir(os.path.dirname(CLAUDE_DESKTOP)):
        raise RuntimeError("Claude Desktop isn't installed on this Mac.")
    cfg = {}
    if os.path.exists(CLAUDE_DESKTOP):
        shutil.copy2(CLAUDE_DESKTOP, CLAUDE_DESKTOP + f".backup-{time.strftime('%Y%m%d-%H%M%S')}")
        cfg = json.load(open(CLAUDE_DESKTOP))
    cmd = engine_command()
    cfg.setdefault("mcpServers", {})["printerlink"] = {"command": cmd[0], "args": cmd[1:]}
    config.atomic_write(CLAUDE_DESKTOP, json.dumps(cfg, indent=2), 0o644)
    return {"connected": True, "note": "Quit and reopen Claude Desktop to load PrinterLink."}


def _claude_cli():
    for c in [shutil.which("claude"), os.path.expanduser("~/.local/bin/claude"), os.path.expanduser("~/.claude/local/claude"),
              "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]:
        if c and os.path.exists(c):
            return c
    return None


def connect_claude_code(_):
    c = _claude_cli()
    if not c:
        raise RuntimeError("Claude Code isn't installed on this Mac.")
    subprocess.run([c, "mcp", "remove", "--scope", "user", "printerlink"], capture_output=True, timeout=30)
    r = subprocess.run([c, "mcp", "add", "--scope", "user", "printerlink", "--", *engine_command()],
                       capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "claude mcp add failed")
    return {"connected": True}


def _tailscale():
    return next((t for t in TAILSCALE if os.path.exists(t)), None)


def tailscale_name():
    ts = _tailscale()
    if not ts:
        raise RuntimeError("Tailscale isn't installed. Install it from tailscale.com and sign in, then try again.")
    r = subprocess.run([ts, "status", "--json"], capture_output=True, text=True, timeout=20)
    try:
        name = json.loads(r.stdout)["Self"]["DNSName"].rstrip(".")
    except (ValueError, KeyError):
        raise RuntimeError("Tailscale isn't signed in on this Mac. Open Tailscale, sign in, then try again.")
    if not name:
        raise RuntimeError("Turn on MagicDNS in Tailscale's admin console, then try again.")
    return ts, name


def remote_tailscale(r):
    ts, name = tailscale_name()
    url = f"https://{name}"
    port = config.load_config()["remote_port"]
    config.save_config_values(remote_url=url)
    out = {"remote_url": url, "connector_url": url + "/mcp", "funnel_command": f"tailscale funnel --bg {port}"}
    if r.get("start_funnel"):
        # When Funnel isn't enabled for the tailnet yet, Tailscale prints an approval link and waits for it.
        p = subprocess.Popen([ts, "funnel", "--bg", str(port)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            text, _ = p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            text, _ = p.communicate()
        text = (text or "").strip()
        link = next((w for w in text.split() if w.startswith("https://login.tailscale.com")), "")
        out.update(funnel_started=p.returncode == 0 and not link, funnel_output=text[-600:])
        if link:
            out["funnel_needs_approval"] = link
    _restart_service()
    return out


def remote_set_url(r):
    url = (r.get("url") or "").strip().rstrip("/")
    if url.endswith("/mcp"):
        url = url[:-4]
    if not url.startswith("https://"):
        raise RuntimeError("The public address must start with https://")
    config.save_config_values(remote_url=url)
    _restart_service()
    return {"remote_url": url, "connector_url": url + "/mcp"}


def remote_off(_):
    config.save_config_values(remote_url="")
    _restart_service()
    ts = _tailscale()
    return {"remote_url": "", "note": f"Also turn the tunnel off if you started one: tailscale funnel --bg {config.load_config()['remote_port']} off" if ts else ""}


def pair(_):
    res = _service({"op": "pair"})
    if res is None:
        raise RuntimeError("The PrinterLink service isn't running.")
    if res.get("error"):
        raise RuntimeError(res["error"])
    return res


def remote_revoke(_):
    from . import remote
    return _service({"op": "remote_revoke"}) or remote.revoke_all()


def _restart_service():
    """Restart the background service so it picks up new settings (macOS launchd; no-op elsewhere)."""
    if sys.platform != "darwin":
        return
    label = "io.github.jeremypappas.printerlink"
    subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{label}"], capture_output=True, timeout=20)


def restart_service(_):
    _restart_service()
    return {"restarted": True}


OPS = {f.__name__: f for f in [overview, discover, import_studio, login, login_code, login_tfa, connect_claude_desktop,
                                connect_claude_code, remote_tailscale, remote_set_url, remote_off, pair, remote_revoke,
                                restart_service]}


def main():
    try:
        req = json.loads(sys.stdin.read() or "{}")
        fn = OPS.get(req.get("op"))
        if not fn:
            raise RuntimeError(f"unknown op; one of {', '.join(OPS)}")
        res = {"ok": True, **fn(req)}
    except Exception as e:
        res = {"ok": False, "error": str(e) or type(e).__name__}
    sys.stdout.write(json.dumps(res) + "\n")
