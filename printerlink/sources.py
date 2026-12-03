"""Ways to find printers and their access codes.

  discover()        - printers announcing themselves on the local network (SSDP on UDP 2021/1990):
                      serial, address, name, model. No access codes.
  bambu_studio()    - Bambu Studio's settings file, where it keeps LAN access codes by serial.
  bambu_bar()       - Bambu Bar's printer list (names, addresses) on macOS, if installed.
  cloud.py          - sign in to a Bambu Lab account (unofficial) for serials, names and codes.
"""
import json, os, plistlib, socket, struct, subprocess, sys, time

MAC = sys.platform == "darwin"
SEARCH = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1990\r\nMAN: \"ssdp:discover\"\r\nMX: 3\r\n"
          "ST: urn:bambulab-com:device:3dprinter:1\r\n\r\n").encode()


def _parse(text, sender):
    if not (text.startswith("NOTIFY") or text.startswith("HTTP/1.1 200")):
        return None
    h = {}
    for line in text.split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            h[k.strip().lower()] = v.strip()
    if "bambulab" not in (h.get("nt", "") + h.get("st", "")) or not h.get("usn"):
        return None
    return {"serial": h["usn"].upper(), "host": h.get("location") or sender,
            "name": h.get("devname.bambu.com"), "model_code": h.get("devmodel.bambu.com"),
            "mode": {"lan": "LAN Only", "cloud": "cloud"}.get((h.get("devconnect.bambu.com") or "").lower())}


def discover(seconds=8):
    socks = []
    for port in (2021, 1990):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.bind(("", port))
            mreq = struct.pack("4s4s", socket.inet_aton("239.255.255.250"), socket.inet_aton("0.0.0.0"))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        except OSError:
            pass
        s.setblocking(False)
        socks.append(s)
    for addr in (("239.255.255.250", 2021), ("239.255.255.250", 1990), ("255.255.255.255", 2021)):
        try:
            socks[0].sendto(SEARCH, addr)
        except OSError:
            pass
    found, end = {}, time.time() + seconds
    import select
    while time.time() < end:
        r, _, _ = select.select(socks, [], [], 0.5)
        for s in r:
            try:
                data, (ip, _) = s.recvfrom(4096)
            except OSError:
                continue
            p = _parse(data.decode("utf-8", "replace"), ip)
            if p:
                found[p["serial"]] = p
    for s in socks:
        s.close()
    return list(found.values())


def bambu_studio(conf=None):
    """Serial -> access code from Bambu Studio's settings (codes it saved for LAN printers)."""
    paths = [conf] if conf else [
        os.path.expanduser("~/Library/Application Support/BambuStudio/BambuStudio.conf"),
        os.path.join(os.environ.get("APPDATA", ""), "BambuStudio", "BambuStudio.conf"),
        os.path.expanduser("~/.config/BambuStudio/BambuStudio.conf"),
    ]
    for p in paths:
        try:
            t = open(p).read()
        except OSError:
            continue
        d = json.loads(t[:t.rfind("}") + 1])
        codes = {}
        for key in ("user_access_code", "access_code"):  # LAN codes win over cloud-provided ones
            for serial, code in (d.get(key) or {}).items():
                if code:
                    codes[serial.upper()] = code
        return codes
    return {}


def bambu_bar():
    """Printer names and addresses from Bambu Bar's settings (macOS). No codes."""
    if not MAC:
        return []
    try:
        raw = subprocess.run(["defaults", "export", "dev.rolottr.BambuBar", "-"], capture_output=True, check=True).stdout
        items = json.loads(plistlib.loads(raw)["printers"])
    except Exception:
        return []
    return [{"serial": p["serial"].upper(), "name": p.get("name"), "host": p.get("host")} for p in items]
