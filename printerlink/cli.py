"""printerlink command line.

  printerlink setup                 guided: sign in, import from Bambu Studio, discover on the network
  printerlink login [--region china] sign in to Bambu (unofficial) and import printers + access codes
  printerlink import-studio         import access codes saved by Bambu Studio
  printerlink discover              find printers on the network (adds addresses)
  printerlink add NAME SERIAL HOST  add a printer by hand (asks for the access code)
  printerlink list
  printerlink status [PRINTER]      live status (from the service, or read directly)
  printerlink send PRINTER ACTION   asks for confirmation on the computer, then sends
  printerlink service run           run the always-on service in the foreground
  printerlink mcp                   run the Claude connector (stdio)
  printerlink remote setup|pair|status|revoke|off
                                    Claude on the web and phone (HTTPS connector with OAuth; see remote.py)
  printerlink api                   JSON on stdin/stdout, used by the PrinterLink Mac app
"""
import argparse, getpass, json, sys

from . import cloud, commands, config, daemon, protocol, report, sources


def _print_status(snap, as_json):
    if as_json:
        print(json.dumps(snap, indent=1, ensure_ascii=False))
        return
    if snap.get("note") and "updated_local" not in snap:
        print(snap["note"])
    print(report.markdown({"updated_local": snap.get("updated_local", "now"), "updated_utc": snap.get("updated_utc", ""),
                           "note": "", "printers": snap["printers"]}))


def cmd_status(a):
    try:
        snap = daemon.request({"op": "status", "printer": a.printer or ""}, timeout=20)
    except ConnectionError:
        snap = _direct(a.printer)
    _print_status(snap, a.json)


def _direct(printer):
    import concurrent.futures as cf
    cfg = config.load_config()
    hms = report.load_hms(cfg["hms_catalog"])
    ps = [config.find_printer(printer)] if printer else config.load_printers()

    def one(p):
        try:
            d = report.summarize(p, protocol.fetch(p), hms); d["online"] = True
        except Exception as e:
            d = {"name": p.get("name") or p["serial"], "online": False, "error": str(e)}
        return d
    with cf.ThreadPoolExecutor(max(1, len(ps))) as ex:
        return {"note": "read directly (service not running)", "printers": list(ex.map(one, ps))}


def cmd_send(a):
    try:
        res = daemon.request({"op": "command", "printer": a.printer, "action": a.action}, timeout=200)
    except ConnectionError:
        p = config.find_printer(a.printer)
        snap = _direct(a.printer)["printers"][0]
        why = commands.check_allowed(a.action, snap)
        if why:
            res = {"sent": False, "error": why}
        elif not commands.confirm(snap["name"], a.action, f"Now: {snap.get('state')}"):
            res = {"sent": False, "confirmed": False, "error": "Not confirmed; nothing was sent."}
        else:
            c = protocol.Connection(p)
            try:
                body = commands.payload(a.action)
                c.publish(body)
                res = {**commands.await_ack(c, body), "confirmed": True}
            finally:
                c.close()
    print(json.dumps(res, indent=1))


def cmd_login(a):
    print("Bambu Lab sign-in (UNOFFICIAL: uses Bambu's private sign-in, not a public API; it may stop working).")
    print("Your password goes only to Bambu Lab and is not saved. Accounts made with Google/Apple: leave it empty.")
    email = a.email or input("Bambu account email: ").strip()
    password = getpass.getpass("Password (empty to use an emailed code): ")
    try:
        token = cloud.login(email, password, region=a.region)
    except cloud.NeedCode:
        code = input("Bambu emailed you a code. Enter it: ").strip()
        token = cloud.login(email, code=code, region=a.region)
    except cloud.NeedTfa as t:
        code = input("Enter the code from your authenticator app: ").strip()
        token = cloud.login_tfa(t.key, code, region=a.region)
    cloud.save_token(email, token)
    found = cloud.import_devices(token, a.region)
    print(f"Found {len(found)} printer(s): " + ", ".join(f"{d['name']} ({d['model']})" for d in found))
    print("Access codes saved to your keychain. Looking for them on the network...")
    _discover(quiet=True)


def cmd_import_studio(a):
    codes = sources.bambu_studio(a.conf)
    for serial, code in codes.items():
        config.set_access_code(serial, code)
    config.upsert_printers([{"serial": s} for s in codes])
    print(f"Imported {len(codes)} access code(s) from Bambu Studio.")


def _discover(quiet=False):
    found = sources.discover()
    known = {p["serial"] for p in config.load_printers()}
    found += [p for p in sources.bambu_bar() if p["serial"] in known or not found]
    config.upsert_printers([{k: v for k, v in p.items() if k in ("serial", "host", "name")} for p in found])
    for p in found:
        print(f"  found {p.get('name') or p['serial']} at {p['host']}" + (f" ({p['mode']})" if p.get("mode") else ""))
    if not found:
        print("  nothing answered: check the computer is on the printers' network and that Local Network "
              "access is allowed for PrinterLink (System Settings > Privacy & Security > Local Network).")


def cmd_add(a):
    code = getpass.getpass(f"Access code for {a.name} (printer screen > Settings > Network): ").strip()
    config.set_access_code(a.serial, code)
    config.upsert_printers([{"serial": a.serial, "name": a.name, "host": a.host}])
    print("Saved.")


def cmd_list(a):
    for p in config.load_printers():
        has_code = "code saved" if config.get_secret(config.SERVICE, p["serial"]) else "NO CODE"
        print(f"{(p.get('name') or '?'):14} {(p.get('model') or ''):12} {p.get('host') or 'address unknown':16} {has_code}")


def cmd_setup(a):
    print("PrinterLink setup. Three ways to find printers and access codes; use any:")
    if sources.bambu_studio():
        if input("Import access codes saved by Bambu Studio? [Y/n] ").strip().lower() != "n":
            cmd_import_studio(argparse.Namespace(conf=None))
    if input("Sign in to your Bambu account to find printers and codes (unofficial)? [y/N] ").strip().lower() == "y":
        cmd_login(argparse.Namespace(email=None, region=config.load_config()["cloud_region"]))
    print("Searching the local network (8 s)...")
    _discover()
    cmd_list(a)
    missing = [p for p in config.load_printers() if not p.get("host")]
    if missing:
        print("No address yet for: " + ", ".join(p.get("name") or p["serial"] for p in missing)
              + ". Turn them on and run `printerlink discover`, or `printerlink add`.")


def cmd_remote(a):
    from . import api
    if a.what == "setup":
        res = api.remote_set_url({"url": a.url}) if a.url else api.remote_tailscale({"start_funnel": False})
        print(f"Public address: {res['remote_url']}")
        if not a.url:
            print("Publish it with Tailscale Funnel (only this connector's port, HTTPS):")
            print(f"  {res['funnel_command']}")
        print(f"\nThen in Claude (claude.ai > Settings > Connectors > Add custom connector) use:\n  {res['connector_url']}")
        print("When Claude asks you to sign in, run `printerlink remote pair` here and type the code it shows.")
    elif a.what == "pair":
        res = api.pair({})
        print(f"Pairing code: {res['code']}   (works once, for {res['expires_in_s'] // 60} minutes)")
    elif a.what == "status":
        cfg = config.load_config()
        from . import remote
        st = remote.status()
        print(f"Public address: {cfg.get('remote_url') or 'off'}   local port: {cfg['remote_port']}")
        print(f"Signed-in clients: {', '.join(c['name'] for c in st['clients']) or 'none'}; active tokens: {st['active_tokens']}")
    elif a.what == "revoke":
        print(f"Signed out {api.remote_revoke({}).get('revoked_clients', 0)} client(s).")
    elif a.what == "off":
        res = api.remote_off({})
        print("Claude on phone & web turned off. " + res.get("note", ""))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="printerlink", description="Live status and confirmed control for Bambu Lab printers.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup")
    x = sub.add_parser("login"); x.add_argument("--email"); x.add_argument("--region", default="global", choices=["global", "china"])
    x = sub.add_parser("import-studio"); x.add_argument("--conf")
    sub.add_parser("discover")
    x = sub.add_parser("add"); x.add_argument("name"); x.add_argument("serial"); x.add_argument("host")
    sub.add_parser("list")
    x = sub.add_parser("status"); x.add_argument("printer", nargs="?"); x.add_argument("--json", action="store_true")
    x = sub.add_parser("send"); x.add_argument("printer"); x.add_argument("action", choices=sorted(commands.COMMANDS))
    x = sub.add_parser("service"); x.add_argument("what", choices=["run"])
    sub.add_parser("mcp")
    x = sub.add_parser("remote"); x.add_argument("what", choices=["setup", "pair", "status", "revoke", "off"])
    x.add_argument("--url", help="public https address of your own tunnel (default: this Mac's Tailscale name)")
    sub.add_parser("api")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "status": cmd_status(a)
        elif a.cmd == "send": cmd_send(a)
        elif a.cmd == "login": cmd_login(a)
        elif a.cmd == "import-studio": cmd_import_studio(a)
        elif a.cmd == "discover": _discover()
        elif a.cmd == "add": cmd_add(a)
        elif a.cmd == "list": cmd_list(a)
        elif a.cmd == "setup": cmd_setup(a)
        elif a.cmd == "service": daemon.run()
        elif a.cmd == "remote": cmd_remote(a)
        elif a.cmd == "api":
            from .api import main as m
            m()
        elif a.cmd == "mcp":
            from .mcp_server import main as m
            m()
    except (KeyError, RuntimeError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
