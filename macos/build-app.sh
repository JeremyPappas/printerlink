#!/bin/bash
# Builds build/PrinterLink.app and build/PrinterLink-<version>.dmg from this checkout (Apple Silicon, macOS 13+).
#
#   macos/build-app.sh             local build. Signs with your "Developer ID Application" identity if the keychain
#                                  has one, else "Apple Development", else ad-hoc.
#   macos/build-app.sh --release   also notarizes and staples (needs a Developer ID identity and a notarytool
#                                  keychain profile; see docs/SIGNING.md). Set SIGN_ID / NOTARY_PROFILE to choose.
#
# The app is a small SwiftUI program plus the Python engine (this package, bundled with PyInstaller) in
# Contents/Resources/engine. Every binary is signed with the hardened runtime, inside out.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${OUT:-$ROOT/build}"  # build outside iCloud-synced folders: File Provider re-adds Finder metadata codesign rejects
APP="$OUT/PrinterLink.app"
RELEASE=0; [ "${1:-}" = "--release" ] && RELEASE=1
NOTARY_PROFILE="${NOTARY_PROFILE:-printerlink-notary}"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml")"
BUILD="$(git -C "$ROOT" rev-list --count HEAD 2>/dev/null || echo 1)"
step() { printf '\n\033[1m%s\033[0m\n' "$*"; }

[ "$(uname -m)" = arm64 ] || { echo "Build on an Apple Silicon Mac."; exit 1; }
PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [ -x "$c" ] && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "Python 3.10+ is needed to build."; exit 1; }

step "1/6 Python engine ($("$PY" -V))"
mkdir -p "$OUT"
[ -x "$OUT/venv/bin/python" ] || "$PY" -m venv "$OUT/venv"
"$OUT/venv/bin/pip" install -q --upgrade pip
"$OUT/venv/bin/pip" install -q --upgrade pyinstaller "$ROOT[cloud]"
"$OUT/venv/bin/pyinstaller" --noconfirm --clean --log-level WARN --onedir --name printerlink \
  --distpath "$OUT/dist" --workpath "$OUT/pyinstaller" --specpath "$OUT/pyinstaller" \
  --collect-submodules mcp.server --collect-submodules mcp.shared --collect-submodules mcp.types --exclude-module mcp.cli --collect-submodules uvicorn --collect-all curl_cffi --collect-data printerlink \
  --target-arch arm64 "$ROOT/macos/app/engine_main.py"

step "2/6 App"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "$APP/Contents/Library/LaunchAgents"
sed -e "s/__VERSION__/$VERSION/" -e "s/__BUILD__/$BUILD/" "$ROOT/macos/app/Info.plist" > "$APP/Contents/Info.plist"
cp "$ROOT/macos/app/agent.plist" "$APP/Contents/Library/LaunchAgents/io.github.jeremypappas.printerlink.plist"
cp -R "$OUT/dist/printerlink" "$APP/Contents/Resources/engine"
(cd "$ROOT/macos/app" && swiftc -O -target arm64-apple-macos13.0 -o "$APP/Contents/MacOS/PrinterLink" \
  main.swift Service.swift Engine.swift Model.swift Views.swift)

step "3/6 Icon"
ICONSET="$OUT/AppIcon.iconset"; rm -rf "$ICONSET"; mkdir -p "$ICONSET"
swift "$ROOT/macos/app/make_icon.swift" "$OUT/icon-1024.png"
for s in 16 32 128 256 512; do
  sips -z $s $s "$OUT/icon-1024.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$OUT/icon-1024.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"

step "4/6 Signing"
ids="$(security find-identity -v -p codesigning)"
if [ -z "${SIGN_ID:-}" ]; then
  SIGN_ID="$(printf '%s\n' "$ids" | sed -n 's/.*"\(Developer ID Application: [^"]*\)".*/\1/p' | head -1)"
  [ -n "$SIGN_ID" ] || SIGN_ID="$(printf '%s\n' "$ids" | sed -n 's/.*"\(Apple Development: [^"]*\)".*/\1/p' | head -1)"
  [ -n "$SIGN_ID" ] || SIGN_ID="-"
fi
case "$SIGN_ID" in "Developer ID Application:"*) TS=(--timestamp);; *) TS=(--timestamp=none);; esac
if [ "$RELEASE" = 1 ] && [[ "$SIGN_ID" != "Developer ID Application:"* ]]; then
  echo "--release needs a Developer ID Application identity (found: $SIGN_ID). See docs/SIGNING.md."; exit 1
fi
echo "Identity: $SIGN_ID"
# Hardened runtime (needed for notarization) enforces same-team library loading, which an ad-hoc signature has no team for.
RT=(--options runtime); [ "$SIGN_ID" = "-" ] && RT=()
sign() { codesign --force ${RT[@]+"${RT[@]}"} "${TS[@]}" --sign "$SIGN_ID" "$@"; }
xattr -cr "$APP"
# Inside out: every library, then the engine executable, then the app.
find "$APP/Contents/Resources/engine" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 |
  while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q Mach-O && [ "$f" != "$APP/Contents/Resources/engine/printerlink" ]; then sign "$f"; fi
  done
find "$APP/Contents/Resources/engine" -name '*.framework' -type d -prune -print0 | while IFS= read -r -d '' f; do sign "$f"; done
sign --entitlements "$ROOT/macos/app/engine.entitlements" "$APP/Contents/Resources/engine/printerlink"
sign --entitlements "$ROOT/macos/app/app.entitlements" "$APP"
codesign --verify --strict --deep "$APP" && echo "Signature OK"

step "5/6 Disk image"
DMG="$OUT/PrinterLink-$VERSION.dmg"
STAGE="$OUT/dmg"; rm -rf "$STAGE" "$DMG"; mkdir -p "$STAGE"
if [ "$RELEASE" = 1 ]; then
  ditto -c -k --keepParent "$APP" "$OUT/PrinterLink.zip"
  xcrun notarytool submit "$OUT/PrinterLink.zip" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$APP"
fi
cp -R "$APP" "$STAGE/"; ln -s /Applications "$STAGE/Applications"
hdiutil create -quiet -volname PrinterLink -srcfolder "$STAGE" -ov -format UDZO "$DMG"
[ "$SIGN_ID" = "-" ] || codesign --force "${TS[@]}" --sign "$SIGN_ID" "$DMG"

step "6/6 Notarization"
if [ "$RELEASE" = 1 ]; then
  xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG"
  spctl --assess --type execute -vv "$APP"
  spctl --assess --type open --context context:primary-signature -vv "$DMG"
else
  echo "Skipped (local build). For a public download: macos/build-app.sh --release"
fi
echo; echo "Built: $APP"; echo "       $DMG"
