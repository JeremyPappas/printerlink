#!/bin/bash
# PrinterLink installer for macOS. Run from a checkout, or:
#   curl -fsSL https://raw.githubusercontent.com/JeremyPappas/printerlink/main/install.sh | bash
# Installs into your user account only (no sudo): a Python environment, the PrinterLink app (so macOS can
# grant it Local Network access), a login item that keeps the service running, and the Claude connector.
#   --no-setup        skip the guided printer setup
#   --no-claude       don't register the MCP server with Claude Desktop / Claude Code
set -euo pipefail

REPO_URL="https://github.com/JeremyPappas/printerlink.git"
LABEL="io.github.jeremypappas.printerlink"
HOME_DIR="${PRINTERLINK_HOME:-$HOME/Library/Application Support/PrinterLink}"
VENV="$HOME_DIR/venv"
APP="$HOME/Applications/PrinterLink.app"
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGS="$HOME/Library/Logs/PrinterLink"
SETUP=1; CLAUDE=1
for a in "$@"; do case "$a" in --no-setup) SETUP=0;; --no-claude) CLAUDE=0;; esac; done

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
[ "$(uname)" = Darwin ] || { echo "This installer is for macOS. On Linux: pip install . && printerlink setup"; exit 1; }

# 1. Source: this checkout, or a fresh clone.
SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ ! -f "$SRC/pyproject.toml" ]; then
  SRC="$HOME_DIR/src"; say "Downloading PrinterLink"
  if [ -d "$SRC/.git" ]; then git -C "$SRC" pull -q; else git clone -q --depth 1 "$REPO_URL" "$SRC"; fi
fi

# 2. Python 3.10+ (Homebrew's, else Apple's Command Line Tools).
PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [ -x "$c" ] && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "Python 3.10 or newer is needed. Install Apple's Command Line Tools (xcode-select --install) or Homebrew Python, then rerun."; exit 1; }
command -v clang >/dev/null || { echo "Apple's Command Line Tools are needed (xcode-select --install), then rerun."; exit 1; }

say "Installing PrinterLink into $HOME_DIR"
mkdir -p "$HOME_DIR" "$LOGS" "$HOME/Applications" "$HOME/Library/LaunchAgents"
[ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q --upgrade "$SRC[cloud]" || "$VENV/bin/pip" install -q --upgrade "$SRC"
mkdir -p "$HOME/.local/bin"; ln -sf "$VENV/bin/printerlink" "$HOME/.local/bin/printerlink"
PL="$VENV/bin/printerlink"
VPY="$VENV/bin/python"

# 3. Printers and access codes (sign-in, Bambu Studio import, network discovery).
if [ "$SETUP" = 1 ] && [ -e /dev/tty ]; then say "Printer setup"; "$PL" setup </dev/tty || true; fi

# 4. The app that holds Local Network permission, started once the normal way so macOS asks.
say "Building PrinterLink.app"
rm -rf "$APP"; mkdir -p "$APP/Contents/MacOS"
cp "$SRC/macos/Info.plist" "$APP/Contents/Info.plist"
clang -O2 -DPL_PYTHON="\"$VPY\"" -o "$APP/Contents/MacOS/PrinterLink" "$SRC/macos/launcher.c"
if [ -n "${PRINTERLINK_SIGN_ID:-}" ]; then
  codesign --force --options runtime --timestamp --sign "$PRINTERLINK_SIGN_ID" "$APP"
else
  codesign --force --sign - "$APP"
fi
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
pkill -f "$APP/Contents/MacOS/PrinterLink" 2>/dev/null || true
say "If macOS asks whether PrinterLink may find devices on your local network, click Allow."
open "$APP"; sleep 12; pkill -f "$APP/Contents/MacOS/PrinterLink" 2>/dev/null || true; sleep 1

# 5. Keep the service running (starts at login, restarts if it stops).
cat > "$AGENT" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$APP/Contents/MacOS/PrinterLink</string></array>
  <key>AssociatedBundleIdentifiers</key><array><string>$LABEL</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>20</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$LOGS/service.log</string>
  <key>StandardErrorPath</key><string>$LOGS/service.log</string>
</dict></plist>
EOF
launchctl bootstrap "gui/$(id -u)" "$AGENT"

# 6. Claude connector.
if [ "$CLAUDE" = 1 ]; then
  say "Connecting to Claude"
  if command -v claude >/dev/null; then
    claude mcp remove --scope user printerlink >/dev/null 2>&1 || true
    claude mcp add --scope user printerlink -- "$PL" mcp && echo "Claude Code: added (user scope)."
  fi
  "$VPY" -I - "$PL" <<'PYEOF'
import json, os, shutil, sys, time
p = os.path.expanduser("~/Library/Application Support/Claude/claude_desktop_config.json")
if not os.path.isdir(os.path.dirname(p)):
    print("Claude Desktop not found; skipped."); sys.exit()
cfg = {}
if os.path.exists(p):
    shutil.copy2(p, p + f".backup-{time.strftime('%Y%m%d-%H%M%S')}")
    cfg = json.load(open(p))
cfg.setdefault("mcpServers", {})["printerlink"] = {"command": sys.argv[1], "args": ["mcp"]}
tmp = p + ".tmp"; json.dump(cfg, open(tmp, "w"), indent=2); os.replace(tmp, p)
print("Claude Desktop: added. Quit and reopen Claude Desktop to load it.")
PYEOF
fi

say "Done."
echo "  Status:   $PL status         (also: ~/.local/bin/printerlink)"
echo "  Logs:     $LOGS/service.log"
echo "  Remove:   $SRC/uninstall.sh"
