"""The always-on PrinterLink service.

* One persistent, read-only MQTT connection per printer; printers push every change.
* Rewrites printers-status.md/.json in each configured folder as soon as anything changes
  (at most every MIN_WRITE_S seconds, and at least once a minute as a heartbeat).
* Serves the live state to the Claude connector and the CLI over a private Unix socket
  (owner-only permissions). Commands arrive the same way and are sent only after the person
  clicks the confirmation dialog this service shows.
"""
import datetime as dt, glob, json, os, socket, socketserver, threading, time

from . import commands, config, protocol, report

MIN_WRITE_S, HEARTBEAT_S, PUSHALL_S, PING_S, STALE_S = 3, 60, 300, 30, 120


def sock_path():
    return config.path("service.sock")


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


class Fleet:
    def __init__(self):
        self.cfg = config.load_config()
        self.hms = report.load_hms(self.cfg["hms_catalog"])
        self.printers = config.load_printers()
        self.lock = threading.Lock()
        self.cmd_lock = threading.Lock()  # one confirmation dialog at a time
        self.raw, self.meta, self.conns = {}, {}, {}
        self.dirty = threading.Event()

    # ----- connections -----
    def worker(self, p):
        s, backoff = p["serial"], 5
        while True:
            c = None
            try:
                c = protocol.Connection(p)
                c.request_full_report()
                log(p.get("name") or s, "connected")
                backoff, last_push, last_ping = 5, time.time(), time.time()
                with self.lock:
                    self.meta[s] = {"online": True, "error": None, "last_msg": None}
                    self.conns[s] = c
                self.dirty.set()
                while True:
                    for msg in c.messages(time.time() + 2):
                        with self.lock:
                            protocol.merge(self.raw.setdefault(s, {}), msg)
                            self.meta[s].update(online=True, error=None, last_msg=time.time())
                        self.dirty.set()
                    now = time.time()
                    if now - last_ping >= PING_S:
                        c.ping(); last_ping = now
                    if now - last_push >= PUSHALL_S:
                        c.request_full_report(); last_push = now
                    lm = self.meta[s].get("last_msg")
                    if lm and now - lm > STALE_S:
                        raise ConnectionError("no data for 2 minutes")
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
                if self.meta.get(s, {}).get("error") != err:
                    log(p.get("name") or s, "disconnected:", err)
                with self.lock:
                    self.meta[s] = {**self.meta.get(s, {}), "online": False, "error": err}
                    self.conns.pop(s, None)
                self.dirty.set()
            finally:
                if c:
                    c.close()
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)

    # ----- state -----
    def summaries(self):
        out = []
        with self.lock:
            for p in self.printers:
                s, m = p["serial"], self.meta.get(p["serial"], {})
                name = p.get("name") or s
                if not m.get("online") or s not in self.raw:
                    out.append({"name": name, "online": False, "error": m.get("error") or "connecting"})
                    continue
                d = report.summarize(p, json.loads(json.dumps(self.raw[s])), self.hms)
                d["online"] = True
                d["last_report_s_ago"] = round(time.time() - m["last_msg"]) if m.get("last_msg") else None
                out.append(d)
        return out

    def snapshot(self):
        now = dt.datetime.now().astimezone()
        return {"updated_utc": now.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                "updated_local": now.strftime("%Y-%m-%d %H:%M:%S %Z"),
                "note": ("Written live by PrinterLink the moment anything changes, and at least once a minute. "
                         "If this time is more than a few minutes old, the computer is asleep, off or away from "
                         "the printers' network: treat the data as stale."),
                "printers": self.summaries()}

    def writer(self):
        last_body, last_write, announced = None, 0.0, set()
        base = self.cfg["status_basename"]
        while True:
            self.dirty.wait(timeout=5)
            wait = MIN_WRITE_S - (time.time() - last_write)
            if wait > 0:
                time.sleep(wait)
            self.dirty.clear()
            snap = self.snapshot()
            body = json.dumps([{k: v for k, v in x.items() if k != "last_report_s_ago"} for x in snap["printers"]],
                              sort_keys=True)
            if body == last_body and time.time() - last_write < HEARTBEAT_S:
                continue
            md = report.markdown(snap)
            for pattern in self.cfg["status_dirs"]:
                dirs = glob.glob(pattern) if any(ch in pattern for ch in "*?[") else [pattern]
                if any(ch in pattern for ch in "*?["):
                    # e.g. ".../GoogleDrive-*/My Drive/PrinterLink": create the last folder once its parent exists
                    parent, leaf = os.path.split(pattern.rstrip("/"))
                    dirs = [os.path.join(d, leaf) for d in glob.glob(parent)]
                for d in dirs:
                    try:
                        config.atomic_write(os.path.join(d, base + ".json"), json.dumps(snap, indent=1, ensure_ascii=False), 0o644)
                        config.atomic_write(os.path.join(d, base + ".md"), md, 0o644)
                        if d not in announced:
                            log("writing status to", d); announced.add(d)
                    except OSError as e:
                        log("cannot write", d, e)
            last_body, last_write = body, time.time()

    # ----- commands -----
    def command(self, name, action):
        if action not in commands.COMMANDS:
            return {"sent": False, "error": f"unknown action; choose one of {', '.join(commands.COMMANDS)}"}
        try:
            p = config.find_printer(name)
        except KeyError as e:
            return {"sent": False, "error": str(e)}
        summary = next((x for x in self.summaries() if x["name"] == (p.get("name") or p["serial"])), {})
        if not summary.get("online"):
            return {"sent": False, "error": f"{summary.get('name')} is not connected: {summary.get('error')}"}
        why = commands.check_allowed(action, summary)
        if why:
            return {"sent": False, "error": why}
        ctx = f"Now: {summary.get('state')}" + (f", job {summary['job']!r} at {summary.get('progress_pct')}%" if summary.get("job") else "")
        with self.cmd_lock:
            if not commands.confirm(summary["name"], action, ctx, self.cfg["confirm_timeout_s"]):
                log("declined:", action, "on", summary["name"])
                return {"sent": False, "confirmed": False, "error": "Not confirmed on the computer; nothing was sent."}
            with self.lock:
                conn = self.conns.get(p["serial"])
            if not conn:
                return {"sent": False, "error": "printer disconnected before the command could be sent"}
            body = commands.payload(action)
            log("sending:", action, "to", summary["name"])
            # Use a separate connection for the reply so the listener thread keeps its stream intact.
            c = protocol.Connection(p)
            try:
                c.publish(body)
                return {**commands.await_ack(c, body), "confirmed": True}
            finally:
                c.close()


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        fleet = self.server.fleet
        for line in self.rfile:
            try:
                req = json.loads(line)
                op = req.get("op")
                if op == "status":
                    snap = fleet.snapshot()
                    if req.get("printer"):
                        q = req["printer"].lower()
                        snap["printers"] = [x for x in snap["printers"] if x["name"].lower() == q] or snap["printers"]
                    res = snap
                elif op == "command":
                    res = fleet.command(req.get("printer", ""), req.get("action", ""))
                elif op == "pair":
                    from . import remote
                    res = remote.new_pairing_code() if fleet.cfg.get("remote_url") else {
                        "error": "Claude on phone & web isn't set up: set a public address first (printerlink remote setup)."}
                elif op == "remote_revoke":
                    from . import remote
                    res = remote.revoke_all()
                elif op == "explain":
                    code = req.get("code", "")
                    res = {"code": code, "text": report.explain(code, req.get("serial_prefix", ""), fleet.hms)
                           or report.explain(code, "", fleet.hms, "error")}
                else:
                    res = {"error": "unknown op"}
            except Exception as e:
                res = {"error": f"{type(e).__name__}: {e}"}
            self.wfile.write((json.dumps(res) + "\n").encode())
            self.wfile.flush()


def _remote(cfg):
    from . import remote
    while True:
        try:
            remote.serve(cfg["remote_url"], int(cfg["remote_port"]), log=log)
        except Exception as e:
            log("Claude connector stopped:", f"{type(e).__name__}: {e}")
        time.sleep(30)


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def run():
    fleet = Fleet()
    if not fleet.printers:
        log("no printers configured yet: run `printerlink setup`")
    for p in fleet.printers:
        threading.Thread(target=fleet.worker, args=(p,), daemon=True).start()
    threading.Thread(target=fleet.writer, daemon=True).start()
    if fleet.cfg.get("remote_url"):
        threading.Thread(target=_remote, args=(fleet.cfg,), daemon=True).start()
    sp = sock_path()
    if os.path.exists(sp):
        os.unlink(sp)
    old = os.umask(0o177)  # socket readable/writable by this user only
    srv = Server(sp, Handler)
    os.umask(old)
    srv.fleet = fleet
    log("service ready")
    srv.serve_forever()


def request(obj, timeout=150):
    """Talk to a running service; raises ConnectionError if it isn't running."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path())
    except OSError as e:
        raise ConnectionError("PrinterLink service is not running") from e
    with s:
        s.sendall((json.dumps(obj) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)
