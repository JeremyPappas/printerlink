"""PrinterLink as an MCP server: stdio for Claude Desktop and Claude Code, and (remote.py) HTTPS with OAuth
for Claude on the web and phone.

Reads live state from the PrinterLink service; falls back to a one-shot read if the service isn't running.
Control goes through the service, which shows a confirmation dialog on the computer: Claude can ask, but
only the person at the computer can approve.
"""
from typing import Literal

import anyio

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # 1.x
    from mcp.server.fastmcp import FastMCP as _Server
from mcp.types import ToolAnnotations

from . import config, daemon, protocol, report

INSTRUCTIONS = (
    "Live status and control for the user's Bambu Lab 3D printers on their local network. "
    "Use get_printer_status for anything about progress, temperatures, filament/AMS, or errors. "
    "control_printer asks the user to confirm on their computer; tell them to look for the dialog. "
    "If a printer's print_controls is locked, explain it needs LAN Only mode with Developer Mode instead of retrying.")

Action = Literal["pause", "resume", "stop", "light_on", "light_off",
                 "speed_silent", "speed_standard", "speed_sport", "speed_ludicrous"]


def _status(printer=""):
    try:
        return daemon.request({"op": "status", "printer": printer}, timeout=20)
    except ConnectionError:
        cfg = config.load_config()
        hms = report.load_hms(cfg["hms_catalog"])
        ps = [config.find_printer(printer)] if printer else config.load_printers()
        out = []
        for p in ps:
            try:
                d = report.summarize(p, protocol.fetch(p), hms)
                d["online"] = True
            except Exception as e:
                d = {"name": p.get("name") or p["serial"], "online": False, "error": str(e)}
            out.append(d)
        return {"note": "PrinterLink service not running; read directly just now.", "printers": out}


async def list_printers() -> list[dict]:
    """List the configured printers: name, model, whether they're connected and what they're doing."""
    return [{"name": x["name"], "model": x.get("model"), "online": x.get("online"), "state": x.get("state"),
             "print_controls": x.get("print_controls")} for x in (await anyio.to_thread.run_sync(_status))["printers"]]


async def get_printer_status(printer: str = "") -> dict:
    """Live status of one printer (by name) or all printers: state, job, progress, layers, time left,
    nozzle/bed/chamber temperatures, fans, AMS slots and filament, HMS errors with descriptions,
    and whether print controls are available."""
    return await anyio.to_thread.run_sync(_status, printer)


async def explain_error(code: str) -> dict:
    """Look up a Bambu HMS or print error code (e.g. HMS_0300_0100_0001_0003)."""
    return await anyio.to_thread.run_sync(_explain, code)


def _explain(code):
    try:
        return daemon.request({"op": "explain", "code": code}, timeout=10)
    except ConnectionError:
        cat = report.load_hms(config.load_config()["hms_catalog"])
        return {"code": code, "text": report.explain(code, "", cat) or report.explain(code, "", cat, "error")}


async def control_printer(printer: str, action: Action) -> dict:
    """Pause, resume or stop a print, change print speed, or switch the chamber light.
    Nothing is sent until the user clicks Confirm in a dialog on their computer (up to 2 minutes).
    Pause/resume/stop/speed need the printer in LAN Only mode with Developer Mode on."""
    return await anyio.to_thread.run_sync(_control, printer, action)


def _control(printer, action):
    try:
        return daemon.request({"op": "command", "printer": printer, "action": action}, timeout=200)
    except ConnectionError:
        return {"sent": False, "error": "The PrinterLink service isn't running, so commands are unavailable. "
                                        "Start it with `printerlink service start`."}


TOOLS = [
    (list_printers, ToolAnnotations(title="List printers", readOnlyHint=True)),
    (get_printer_status, ToolAnnotations(title="Printer status", readOnlyHint=True)),
    (explain_error, ToolAnnotations(title="Explain HMS error", readOnlyHint=True)),
    (control_printer, ToolAnnotations(title="Control printer", readOnlyHint=False, destructiveHint=True,
                                      idempotentHint=False, openWorldHint=False)),
]


def make_server(**kw):
    server = _Server("printerlink", instructions=INSTRUCTIONS, **kw)
    for fn, ann in TOOLS:
        server.tool(annotations=ann)(fn)
    return server


def main():
    make_server().run()


if __name__ == "__main__":
    main()
