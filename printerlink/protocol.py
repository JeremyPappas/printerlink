"""Minimal MQTT 3.1.1 over TLS to a Bambu Lab printer's local broker (port 8883, user "bblp").

The printer is trusted only if its certificate chains to Bambu Lab's CAs (bundled in certs/) and is
issued to the printer's own serial number, so another device can't collect the access code.
"""
import json, os, socket, ssl, struct, time

from . import config

CERTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "certs")


def _tls_context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False  # the certificate name is compared with the serial below
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT  # printer certificates predate strict-mode rules
    for f in sorted(os.listdir(CERTS)):
        if f.endswith(".pem"):
            ctx.load_verify_locations(os.path.join(CERTS, f))
    return ctx


def _rl(n):
    out = b""
    while True:
        d, n = n % 128, n // 128
        out += bytes([d | (0x80 if n else 0)])
        if not n:
            return out


def _s(b):
    return struct.pack("!H", len(b)) + b


class Connection:
    def __init__(self, printer, timeout=10):
        self.serial = printer["serial"].upper()
        host = printer.get("host")
        if not host:
            raise RuntimeError("printer address unknown (run `printerlink discover`)")
        code = config.access_code(self.serial)  # before connecting: a slow keychain can't idle out TLS
        raw = socket.create_connection((host, 8883), timeout=timeout)
        self.sock = _tls_context().wrap_socket(raw)
        cn = dict(x[0] for x in self.sock.getpeercert()["subject"]).get("commonName", "")
        if cn.upper() != self.serial:
            self.sock.close()
            raise RuntimeError(f"certificate belongs to {cn!r}, not this printer; access code not sent")
        cid = f"printerlink-{os.getpid()}-{int(time.time() * 1000) % 100000}".encode()
        body = _s(b"MQTT") + bytes([4, 0xC2]) + struct.pack("!H", 60) + _s(cid) + _s(b"bblp") + _s(code.encode())
        self.sock.sendall(bytes([0x10]) + _rl(len(body)) + body)
        t, pkt = self._read()
        if t != 2 or len(pkt) < 2 or pkt[1] != 0:
            raise RuntimeError("printer refused the login (wrong access code?)")
        topic = f"device/{self.serial}/report".encode()
        body = struct.pack("!H", 1) + _s(topic) + b"\x00"
        self.sock.sendall(bytes([0x82]) + _rl(len(body)) + body)

    def _exact(self, n):
        out = b""
        while len(out) < n:
            c = self.sock.recv(n - len(out))
            if not c:
                raise ConnectionError("printer closed the connection")
            out += c
        return out

    def _read(self):
        h = self._exact(1)[0]
        self.sock.settimeout(15)  # once a packet has started, finish it
        mult, n = 1, 0
        while True:
            b = self._exact(1)[0]
            n += (b & 127) * mult
            mult *= 128
            if not b & 128:
                break
        return h >> 4, self._exact(n)

    def publish(self, obj):
        topic = f"device/{self.serial}/request".encode()
        body = _s(topic) + json.dumps(obj).encode()
        self.sock.sendall(bytes([0x30]) + _rl(len(body)) + body)

    def ping(self):
        self.sock.sendall(b"\xc0\x00")

    def request_full_report(self):
        self.publish({"pushing": {"sequence_id": "0", "command": "pushall"}})
        self.publish({"info": {"sequence_id": "0", "command": "get_version"}})

    def messages(self, until):
        """Yield decoded reports until the deadline."""
        while time.time() < until:
            self.sock.settimeout(max(0.1, until - time.time()))
            try:
                t, pkt = self._read()
            except (socket.timeout, TimeoutError):
                return
            if t == 3:
                tl = struct.unpack("!H", pkt[:2])[0]
                try:
                    yield json.loads(pkt[2 + tl:])
                except ValueError:
                    pass

    def close(self):
        try:
            self.sock.sendall(b"\xe0\x00")
            self.sock.close()
        except OSError:
            pass


def merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            merge(a[k], v)
        else:
            a[k] = v
    return a


def fetch(printer, wait=6):
    """One-shot: connect, ask for a full report, merge what arrives."""
    c = Connection(printer)
    try:
        c.request_full_report()
        state, end = {}, time.time() + wait
        for msg in c.messages(end):
            merge(state, msg)
            pr = msg.get("print", {})
            if pr.get("command") == "push_status" and "gcode_state" in pr and "info" in state:
                end = min(end, time.time() + 1.0)
        return state
    finally:
        c.close()
