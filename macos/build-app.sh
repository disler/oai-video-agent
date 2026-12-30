#!/bin/bash
# Build GPT-Live.app (native WKWebView wrapper for the remote voice console) on macOS.
#
# Usage:
#   macos/build-app.sh [OUTPUT_APP] [CONFIG_JSON] [ICON_PNG]
#
# CONFIG_JSON defaults to macos/config.json next to this script:
#   {"url": "https://tba-server.tail8ac87b.ts.net/remote", "token": "..."}
# It is copied into GPT-Live.app/Contents/Resources/config.json (not tracked in git).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="${1:-$HERE/GPT-Live.app}"
CONFIG="${2:-$HERE/config.json}"
ICON_SRC="${3:-$HERE/icon.png}"

rm -rf "$OUT"
mkdir -p "$OUT/Contents/MacOS" "$OUT/Contents/Resources"

echo "Compiling GPTLive.swift ..."
swiftc -O -framework Cocoa -framework WebKit -framework AVFoundation \
    -o "$OUT/Contents/MacOS/GPTLive" "$HERE/GPTLive.swift"

cp "$HERE/Info.plist" "$OUT/Contents/Info.plist"

if [ -f "$CONFIG" ]; then
    cp "$CONFIG" "$OUT/Contents/Resources/config.json"
else
    echo "warning: $CONFIG not found; the app will use its fallback URL" >&2
fi

if [ -f "$ICON_SRC" ]; then
    TMP_ICON="$(mktemp -d)"
    ICONSET="$TMP_ICON/AppIcon.iconset"
    mkdir -p "$ICONSET"
    for spec in "16 16x16" "32 16x16@2x" "32 32x32" "64 32x32@2x" "128 128x128" "256 128x128@2x" "256 256x256" "512 256x256@2x" "512 512x512" "1024 512x512@2x"; do
        size="${spec%% *}"
        name="${spec##* }"
        sips -z "$size" "$size" "$ICON_SRC" --out "$ICONSET/icon_${name}.png" >/dev/null
    done
    iconutil -c icns "$ICONSET" -o "$OUT/Contents/Resources/AppIcon.icns"
    rm -rf "$TMP_ICON"
fi

ENT="$(mktemp)"
cat > "$ENT" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>com.apple.security.device.audio-input</key>
    <true/>
</dict>
</plist>
PLIST
codesign --force --sign - --entitlements "$ENT" "$OUT" >/dev/null 2>&1 || codesign --force --sign - "$OUT" >/dev/null 2>&1
rm -f "$ENT"

echo "Built $OUT"
