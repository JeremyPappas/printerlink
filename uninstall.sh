#!/bin/bash
# Removes PrinterLink's app, login item, Python environment and Claude connector entries.
# Keeps your printer list and settings unless you pass --all. Access codes stay in your keychain
# (Keychain Access: search "printerlink") unless you pass --all.
set -uo pipefail
LABEL="io.github.jeremypappas.printerlink"
HOME_DIR="${PRINTERLINK_HOME:-$HOME/Library/Application Support/PrinterLink}"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist" "$HOME/.local/bin/printerlink"
rm -rf "$HOME/Applications/PrinterLink.app" "$HOME_DIR/venv" "$HOME_DIR/src"
command -v claude >/dev/null && claude mcp remove --scope user printerlink >/dev/null 2>&1
/usr/bin/python3 -I - <<'EOF'
import json, os
p = os.path.expanduser("~/Library/Application Support/Claude/claude_desktop_config.json")
if os.path.exists(p):
    cfg = json.load(open(p))
    if cfg.get("mcpServers", {}).pop("printerlink", None) is not None:
        json.dump(cfg, open(p, "w"), indent=2)
EOF
if [ "${1:-}" = "--all" ]; then
  python3 -I -c 'import json,os,sys; [print(p["serial"]) for p in json.load(open(sys.argv[1]))]' "$HOME_DIR/printers.json" 2>/dev/null |
    while read -r s; do security delete-generic-password -s printerlink.access-code -a "$s" >/dev/null 2>&1; done
  rm -rf "$HOME_DIR"
fi
echo "PrinterLink removed."
