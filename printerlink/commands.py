"""Printer commands. Every path that sends one goes through `confirm()`; there is no bypass flag.

On macOS the confirmation is a system dialog shown by PrinterLink itself, so neither Claude nor a script
can answer it: only the person at the Mac can click the button. Elsewhere it asks on the terminal (/dev/tty)
and refuses when there isn't one.
"""
import json, os, subprocess, sys, time

from .report import LOCKED_MSG

LIGHT = lambda mode: {"system": {"command": "ledctrl", "led_node": "chamber_light", "led_mode": mode,
                                 "led_on_time": 500, "led_off_time": 500, "loop_times": 0, "interval_time": 0}}
COMMANDS = {
    "pause": ({"print": {"command": "pause"}}, "Pause the print"),
    "resume": ({"print": {"command": "resume"}}, "Resume the print"),
    "stop": ({"print": {"command": "stop"}}, "STOP the print (this cancels the job and can't be undone)"),
    "light_on": (LIGHT("on"), "Turn the chamber light on"),
    "light_off": (LIGHT("off"), "Turn the chamber light off"),
    "speed_silent": ({"print": {"command": "print_speed", "param": "1"}}, "Set print speed to Silent"),
    "speed_standard": ({"print": {"command": "print_speed", "param": "2"}}, "Set print speed to Standard"),
    "speed_sport": ({"print": {"command": "print_speed", "param": "3"}}, "Set print speed to Sport"),
    "speed_ludicrous": ({"print": {"command": "print_speed", "param": "4"}}, "Set print speed to Ludicrous"),
}
NEEDS_DEV_MODE = {k for k in COMMANDS if not k.startswith("light")}


def payload(action):
    body = json.loads(json.dumps(COMMANDS[action][0]))
    next(iter(body.values()))["sequence_id"] = str(int(time.time()))
    return body


def _applescript_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def confirm(printer_name, action, context="", timeout=120):
    """True only if the person clicked the confirm button."""
    what = COMMANDS[action][1]
    text = f"{what} on {printer_name}?"
    if context:
        text += f"\n\n{context}"
    text += "\n\nRequested through PrinterLink (for example by Claude). Nothing is sent unless you click the button."
    button = "Stop print" if action == "stop" else "Send"
    if sys.platform == "darwin":
        script = (f"display dialog {_applescript_str(text)} with title \"PrinterLink\" "
                  f"buttons {{\"Cancel\", {_applescript_str(button)}}} default button \"Cancel\" cancel button \"Cancel\" "
                  f"with icon caution giving up after {int(timeout)}")
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout + 15)
        return r.returncode == 0 and f"button returned:{button}" in r.stdout and "gave up:true" not in r.stdout
    try:
        with open("/dev/tty", "r+") as tty:
            tty.write(text + f"\nType '{button.lower()}' to confirm: ")
            tty.flush()
            return tty.readline().strip().lower() == button.lower()
    except OSError:
        return False


def check_allowed(action, summary):
    """Refuse up front when the printer says it won't accept print commands from third-party apps."""
    if action in NEEDS_DEV_MODE and (summary or {}).get("print_controls", "").startswith("locked"):
        return LOCKED_MSG
    return None


def await_ack(conn, body, seconds=6):
    key = next(iter(body))
    cmd = body[key]["command"]
    for msg in conn.messages(time.time() + seconds):
        r = msg.get(key, {})
        if r.get("command") == cmd and "result" in r:
            ok = str(r.get("result")).lower() == "success"
            reason = r.get("reason") or ""
            if not ok and cmd in ("pause", "resume", "stop", "print_speed"):
                reason = (reason + " " + LOCKED_MSG).strip()
            return {"sent": True, "accepted": ok, "printer_reply": r.get("result"), "reason": reason}
    return {"sent": True, "accepted": None, "reason": "no acknowledgement within a few seconds; check status"}
