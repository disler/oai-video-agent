#!/bin/bash
# Reset the stale macOS microphone permission after rebuilding GPT-Live Overlay.app.
#
# Ad-hoc signing ties the TCC microphone grant to the binary's cdhash. Rebuilding
# the app changes its cdhash, so macOS may silently deny capture until the old
# decision is cleared. After running this, relaunch the app and click Allow on
# the system prompt (or use the overlay's "Allow microphone" button).
set -euo pipefail
LABEL="com.pmb2.gpt-live-overlay"
tccutil reset Microphone "$LABEL"
echo "Reset Microphone permission for $LABEL."
echo "Relaunch GPT-Live Overlay.app and click Allow when macOS asks (or press Allow microphone in the overlay)."
