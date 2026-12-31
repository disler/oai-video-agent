#!/bin/bash
# Install (or remove) a per-user LaunchAgent that starts GPT-Live Overlay at login.
#
# Usage:
#   macos/install-overlay-login.sh ["/Applications/GPT-Live Overlay.app"]   # default ~/Desktop/GPT-Live Overlay.app
#   macos/install-overlay-login.sh --remove
#
# The overlay is a menu-bar accessory (LSUIElement) with a floating always-on-top
# panel. The LaunchAgent runs its executable directly inside your Aqua GUI session.
set -euo pipefail

LABEL="com.pmb2.gpt-live-overlay"
UID_NUM="$(id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [ "${1:-}" = "--remove" ]; then
    launchctl bootout "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
    rm -f "$PLIST"
    echo "Removed $LABEL"
    exit 0
fi

APP="${1:-$HOME/Desktop/GPT-Live Overlay.app}"
EXE="$APP/Contents/MacOS/GPTLiveOverlay"
if [ ! -x "$EXE" ]; then
    echo "error: $EXE not found or not executable" >&2
    exit 1
fi
mkdir -p "$HOME/Library/LaunchAgents"

cat > "$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$EXE</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <false/>
    <key>ProcessType</key>
    <string>Interactive</string>
    <key>LimitLoadToSessionType</key>
    <string>Aqua</string>
    <key>StandardOutPath</key>
    <string>/tmp/gptlive-overlay.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/gptlive-overlay.err</string>
</dict>
</plist>
PLIST_EOF

launchctl bootout "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$UID_NUM" "$PLIST"
launchctl enable "gui/$UID_NUM/$LABEL"
echo "Installed login item $LABEL -> $EXE"
