"""Turn a printer's merged MQTT report into a plain summary (mirrors Bambu Bar's ReportParser)."""
import json, zlib

STAGES = {-1: "idle", 255: "idle", 0: "printing", 1: "auto bed leveling", 2: "heatbed preheating",
          3: "sweeping XY mech mode", 4: "changing filament", 5: "M400 pause", 6: "paused: filament runout",
          7: "heating hotend", 8: "calibrating extrusion", 9: "scanning bed surface", 10: "inspecting first layer",
          11: "identifying build plate", 12: "calibrating micro lidar", 13: "homing toolhead", 14: "cleaning nozzle tip",
          15: "checking extruder temp", 16: "paused by user", 17: "paused: front cover falling",
          18: "calibrating micro lidar", 19: "calibrating extrusion flow", 20: "paused: nozzle temp malfunction",
          21: "paused: heat bed temp malfunction", 22: "filament unloading", 23: "paused: skipped step",
          24: "filament loading", 25: "calibrating motor noise", 26: "paused: AMS lost",
          27: "paused: low heatbreak fan speed", 28: "paused: chamber temp control error", 29: "cooling chamber",
          30: "paused by gcode", 31: "motor noise showoff", 32: "paused: nozzle filament covered",
          33: "paused: cutter error", 34: "paused: first layer error", 35: "paused: nozzle clog"}
SPEEDS = {1: "silent", 2: "standard", 3: "sport", 4: "ludicrous"}
NO_CHAMBER_SENSOR = ("030", "039")  # A1 / A1 mini serial prefixes report a placeholder chamber temperature
LOCKED_MSG = ("Pause, resume, stop and speed are refused by this printer: Bambu Lab only accepts them from "
              "third-party apps in LAN Only mode with Developer Mode on (printer screen > Settings > Network). "
              "That mode disconnects the printer from Bambu's cloud. The chamber light works either way.")


def _unpack(v):
    return (v & 0xFFFF, (v >> 16) & 0xFFFF)


def load_hms(path):
    try:
        with open(path, "rb") as f:
            return json.loads(zlib.decompress(f.read(), -15))
    except Exception:
        return {}


def explain(code, serial, cat, table="hms"):
    key = code.upper().replace("HMS_", "").replace("_", "")
    keys = [key]
    if len(key) == 16 and key[:2] in ("07", "12", "18"):  # AMS codes: unit and slot zeroed
        keys.append(key[:2] + "00" + key[4] + "0" + key[6:])
    model = (cat.get("models") or {}).get((serial or "")[:3]) or {}
    for k in keys:
        for src in (model, cat):
            t = (src.get(table) or {}).get(k)
            if t:
                return t
    return None


def summarize(printer, st, hms_cat=None):
    serial = printer["serial"].upper()
    pr = st.get("print", {})
    dev = pr.get("device") or {}
    s = {"name": printer.get("name") or serial}
    for mod in (st.get("info") or {}).get("module") or []:
        if mod.get("name") == "ota":
            s["firmware"] = mod.get("sw_ver")
            s["model"] = mod.get("product_name")
    s.setdefault("model", printer.get("model"))
    s["state"] = pr.get("gcode_state")
    stg = pr.get("stg_cur")
    if stg is not None:
        s["stage"] = STAGES.get(stg, f"stage {stg}")
    s["job"] = pr.get("subtask_name") or pr.get("gcode_file")
    s["progress_pct"] = pr.get("mc_percent")
    s["remaining_min"] = pr.get("mc_remaining_time")
    s["layer"] = f"{pr.get('layer_num')}/{pr.get('total_layer_num')}" if pr.get("total_layer_num") else None
    s["speed"] = SPEEDS.get(pr.get("spd_lvl"), pr.get("spd_lvl"))

    ex = {}
    ext = dev.get("extruder") or {}
    for i, e in enumerate(ext.get("info") or []):
        ex[e.get("id", i)] = e
    cur = ((ext.get("state") or 0) >> 4) & 0xF
    temps = {}
    if 0 in ex and "temp" in ex[0]:
        names = {0: "right_nozzle", 1: "left_nozzle"} if 1 in ex else {0: "nozzle"}
        for i, nm in names.items():
            c, t = _unpack(int(ex[i]["temp"]))
            temps[nm] = {"now": c, "target": t}
        if 1 in ex:
            s["active_nozzle"] = "left" if cur == 1 else "right"
    else:
        temps["nozzle"] = {"now": pr.get("nozzle_temper"), "target": pr.get("nozzle_target_temper")}
    bed = ((dev.get("bed") or {}).get("info") or {}).get("temp", dev.get("bed_temp"))
    if bed is not None:
        c, t = _unpack(int(bed))
        temps["bed"] = {"now": c, "target": t}
    else:
        temps["bed"] = {"now": pr.get("bed_temper"), "target": pr.get("bed_target_temper")}
    ctc = ((dev.get("ctc") or {}).get("info") or {}).get("temp")
    if ctc is not None:
        c, t = _unpack(int(ctc))
        temps["chamber"] = {"now": c, "target": t}
    elif pr.get("chamber_temper") not in (None, 0) and not serial.startswith(NO_CHAMBER_SENSOR):
        temps["chamber"] = {"now": pr.get("chamber_temper"), "target": pr.get("ctt")}
    s["temps_c"] = temps

    noz = (dev.get("nozzle") or {}).get("info") or []
    if noz:
        s["nozzles"] = [{"diameter": n.get("diameter"), "type": n.get("type")} for n in noz]
    elif pr.get("nozzle_diameter"):
        s["nozzles"] = [{"diameter": pr.get("nozzle_diameter"), "type": pr.get("nozzle_type")}]

    fans = {}
    for part in ((dev.get("airduct") or {}).get("parts") or []):
        kind = {1: "part", 2: "aux", 3: "exhaust", 10: "left_aux", 15: "chamber"}.get((part.get("id", 0) >> 4) & 0xFF)
        if kind:
            fans[kind] = part.get("state", 0) & 0xFF
    if not fans:
        for k, nm in (("cooling_fan_speed", "part"), ("big_fan1_speed", "aux"), ("big_fan2_speed", "chamber"),
                      ("heatbreak_fan_speed", "heatbreak")):
            if pr.get(k) not in (None, ""):
                v = int(pr[k])
                fans[nm] = round(v / 15 * 100) if v <= 15 else min(100, round(v / 255 * 100))
    s["fans_pct"] = fans

    ams = pr.get("ams") or {}
    units = []
    for u in ams.get("ams") or []:
        uid = int(u.get("id", 0))
        unit = {"label": f"AMS HT {uid - 127}" if uid >= 128 else f"AMS {uid + 1}",
                "humidity_pct": u.get("humidity_raw"), "humidity_level": u.get("humidity"),
                "temp_c": u.get("temp"), "trays": []}
        if u.get("dry_time"):
            unit["drying_min_left"] = u.get("dry_time")
        for t in u.get("tray") or []:
            slot = int(t.get("id", 0)) + 1
            if not t.get("tray_type"):
                unit["trays"].append({"slot": slot, "empty": True})
                continue
            unit["trays"].append({"slot": slot, "material": t.get("tray_type"),
                                  "name": t.get("tray_sub_brands") or None, "color": "#" + t.get("tray_color", "")[:6],
                                  "remain_pct": t.get("remain") if (t.get("remain") or -1) >= 0 else None,
                                  "nozzle_c": f"{t.get('nozzle_temp_min')}-{t.get('nozzle_temp_max')}"})
        units.append(unit)
    s["ams"] = units
    ext_spools = pr.get("vir_slot") or ([pr["vt_tray"]] if pr.get("vt_tray") else [])
    s["external_spool"] = [{"material": v.get("tray_type"), "color": "#" + v.get("tray_color", "")[:6]}
                           for v in ext_spools if v.get("tray_type")]

    issues = []
    for h in pr.get("hms") or []:
        a, c = int(h.get("attr", 0)), int(h.get("code", 0))
        code = f"HMS_{a >> 16:04X}_{a & 0xFFFF:04X}_{c >> 16:04X}_{c & 0xFFFF:04X}"
        issues.append({"code": code, "severity": {1: "fatal", 2: "serious", 3: "common", 4: "info"}.get(c >> 16),
                       "text": explain(code, serial, hms_cat or {}, "hms")})
    if pr.get("print_error"):
        e = int(pr["print_error"])
        code = f"{e >> 16:04X}_{e & 0xFFFF:04X}"
        issues.append({"code": code, "text": explain(code, serial, hms_cat or {}, "error")})
    s["issues"] = issues
    s["lights"] = {l.get("node"): l.get("mode") for l in pr.get("lights_report") or []}

    fun = pr.get("fun")
    if fun:
        locked = bool(int(str(fun), 16) & 0x2000_0000)
        s["print_controls"] = "locked: needs LAN Only + Developer Mode" if locked else "available"
    else:
        s["print_controls"] = "unknown"
    return s


def markdown(snap):
    out = ["# Printer status", f"Updated {snap['updated_local']} ({snap['updated_utc']} UTC). {snap.get('note', '')}", ""]
    for s in snap["printers"]:
        if not s.get("online"):
            out += [f"## {s['name']}: offline / unreachable", f"- {s.get('error')}", ""]
            continue
        out.append(f"## {s['name']} ({s.get('model') or '?'}, firmware {s.get('firmware') or '?'})")
        age = s.get("last_report_s_ago")
        out.append(f"- State: {s['state']} ({s.get('stage')}), speed {s['speed']}"
                   + (f"; last report {age} s before this update" if age is not None else ""))
        if s.get("job"):
            out.append(f"- Job: {s['job']}: {s['progress_pct']}%, layer {s['layer']}, {s['remaining_min']} min left")
        out.append("- Temperatures (°C now/target): " + ", ".join(
            f"{k.replace('_', ' ')} {v['now']}/{v['target']}" for k, v in s["temps_c"].items()))
        if s.get("active_nozzle"):
            out.append(f"- Active nozzle: {s['active_nozzle']}")
        if s.get("nozzles"):
            out.append("- Nozzles: " + ", ".join(f"{n.get('diameter')} mm {n.get('type') or ''}".strip() for n in s["nozzles"]))
        if s["fans_pct"]:
            out.append("- Fans: " + ", ".join(f"{k} {v}%" for k, v in s["fans_pct"].items()))
        for l, m in (s.get("lights") or {}).items():
            out.append(f"- Light {l.replace('_', ' ')}: {m}")
        out.append(f"- Print controls: {s.get('print_controls')}")
        if s["issues"]:
            out.append("- **Issues / HMS:**")
            out += [f"  - {i['code']}{' (' + i['severity'] + ')' if i.get('severity') else ''}: "
                    f"{i['text'] or 'no description published'}" for i in s["issues"]]
        else:
            out.append("- Issues / HMS: none")
        for u in s["ams"]:
            hum = f"{u['humidity_pct']}%" if u["humidity_pct"] not in (None, "") else f"level {u['humidity_level']}"
            out.append(f"- {u['label']}: humidity {hum}, temp {u['temp_c']} °C"
                       + (f", drying {u['drying_min_left']} min left" if u.get("drying_min_left") else ""))
            for t in u["trays"]:
                if t.get("empty"):
                    out.append(f"  - slot {t['slot']}: empty")
                else:
                    rem = "" if t["remain_pct"] is None else f", {t['remain_pct']}% left"
                    out.append(f"  - slot {t['slot']}: {t['name'] or t['material']} ({t['material']}) color {t['color']}"
                               f"{rem}, nozzle {t['nozzle_c']} °C")
        for e in s["external_spool"]:
            out.append(f"- External spool: {e['material']} color {e['color']}")
        out.append("")
    return "\n".join(out)
