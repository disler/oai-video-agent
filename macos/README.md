# GPT-Live macOS apps

Two small native macOS apps share one `macos/config.json` (Tailscale HTTPS URL +
dashboard token) and the dashboard server on the PC:

1. **`GPT-Live.app`** — full remote voice console (`/remote`) in a 520×900
   window. **Installed on this MacBook at `~/Desktop/GPT-Live.app`**
   (`pauls-laptop`, user `pb`, macOS 14.6.1 arm64), ad-hoc signed and verified to
   load `https://tba-server.tail8ac87b.ts.net/remote`.
2. **`GPT-Live Overlay.app`** — the compact, always-on-top galaxy orb overlay
   (`/overlay`). **Installed at `~/Desktop/GPT-Live Overlay.app`** and started at
   login by the LaunchAgent `com.pmb2.gpt-live-overlay`.

What it does:

- Opens a dark 520×900 window with `WKWebView` pointing at your Tailscale HTTPS
  URL (`https://tba-server.tail8ac87b.ts.net/remote` by default, or the `url` in
  `Contents/Resources/config.json`).
- Appends the dashboard `token` from `config.json` on first load; the PC sets an
  HttpOnly cookie and redirects to the clean `/remote` URL.
- Asks macOS for microphone access once (`NSMicrophoneUsageDescription` +
  `AVCaptureDevice` prompt) and grants the WKWebView microphone capture request,
  so tap-to-talk works exactly like Safari/Chrome over HTTPS.
- If the PC cannot be reached, shows a clear dark error page with **Retry now**
  and **Open Tailscale**, and retries every 5 seconds automatically.
- `View → Open Full Dashboard in Browser` (⌘D) opens the full dashboard (`/`) in
  your default browser; clicking the page's `Full dashboard ↗` link also opens
  it externally. `View → Reload` (⌘R) reloads.
- Dark appearance, standard Edit menu (copy/paste), native window controls.

## Build on macOS

Requires Xcode Command Line Tools (`swiftc`, `sips`, `iconutil`, `codesign`; this
MacBook has them at `/Library/Developer/CommandLineTools`).

```bash
# from the repository root or a copied macos/ folder
cp macos/config.example.json macos/config.json   # fill in the real token: just remote token (on the PC)
bash macos/build-app.sh ~/Desktop/GPT-Live.app macos/config.json macos/icon.png
bash macos/build-overlay.sh "$HOME/Desktop/GPT-Live Overlay.app" macos/config.json macos/icon.png
```

Or from the Windows PC over SSH (what was used to set up this MacBook):

```bash
scp -i ~/.ssh/id_rsa macos/GPTLive.swift macos/Info.plist macos/build-app.sh macos/icon.png pb@100.118.243.33:/tmp/gptlive-build/
# config.json with the real token is generated on the PC from `just remote token` and copied too
ssh -i ~/.ssh/id_rsa pb@100.118.243.33 "bash /tmp/gptlive-build/build-app.sh ~/Desktop/GPT-Live.app /tmp/gptlive-build/config.json /tmp/gptlive-build/icon.png"
```

## GPT-Live Overlay.app (compact galaxy orb)

A Skydive-style desktop widget: `LSUIElement` menu-bar accessory (no Dock icon)
with a borderless transparent `NSPanel` that loads `/overlay` from the PC in a
`WKWebView`.

- **Orb only at rest:** the panel starts as a 100×100 window showing a 64 px
  animated black-and-orange galaxy orb (deep nebula, twin rotating swirls,
  accretion ring, twinkling stars/dust, glowing core and spark, mouse parallax).
- **Hover → chevron (right) + mute/listen toggle (left):** hovering the orb
  reveals the dropdown chevron on the right and a matching mic toggle on the
  left (mutes/resumes Auto listen, persists, releases/restarts the mic and stays
  visible while muted). Clicking the chevron opens the orb-themed panel — warm
  black glass, ember glow, faint stardust, orange accents — with timestamped
  chat, ask input, Auto listen/Wake word, trigger phrase, Start/Stop, **Clear**,
  Dashboard link, reload and hide. Tap the orb to push-to-talk or drag the orb,
  bubble, or panel background anywhere; the saved anchor keeps the orb centered
  while the window resizes (100×100 ↔ 380×N) as text streams in. The view is
  bridged to Swift via `webkit.messageHandlers.overlay` (`resize`, `drag`,
  `dragEnd`, `hide`, `openMicSettings`).
- **Auto listen + optional wake word:** the page uses Web Audio VAD (50 ms
  ticks, starts on the first loud tick so the first word is not clipped, 750 ms
  silence end, 128 kbps recording) to detect speech automatically, or requires a
  trigger phrase (default "hey live") by transcribing locally via
  `/api/remote/transcribe` before asking `/api/ask` with `"from":"remote"`.
  Listening pauses while thinking/speaking; toggling Auto listen off or using
  the left mute toggle releases the mic. Remote questions skip PC playback
  (`local_live._say` still synthesizes the WAV and logs `reply` immediately),
  so the Mac is the only device that speaks the answer.
- **Streaming text + timestamps + Clear + × close:** while the PC model is
  generating, SSE partial text from `/api/remote/replies` (`partial`) appears
  live in the popup with status **Streaming**; replies then stream into a
  compact bubble (36 ticks × 10 ms ≈ 0.36 s max) that stays while audio plays
  and auto-hides 2.8 s after text+audio finish; the popup header has a small
  **×** to dismiss it immediately. Auto-listen and wake-word utterances are
  transcribed locally first and zero-turn local commands (`mute`, `start
  listening`, `clear chat`, `close popup`, `hide overlay`, `stop talking`,
  `stop session`) are handled by the overlay itself without a PC ask. Errors, offline/locked notices and the
  wake-word hint auto-hide after 5 s (mic error popups keep Allow
  microphone/Mic settings visible for 5 s while background retries stay
  silent). The dropdown view shows chat bubbles with local timestamps.
  **Clear** empties the conversation and skips existing replies so polling
  does not restore them; new messages appear normally.
- **Voice equalizer ring:** a Canvas ring around the orb animates while the
  session is live/listening/recording/speaking — orange bars for microphone
  input, cyan bars for TTS output, with an animated dashed border.
- **Microphone recovery:** errors show **Allow microphone** (re-requests capture
  from a click) and **Mic settings** (opens System Settings → Privacy &
  Security → Microphone) buttons; auto listen retries every 3.5 s. The menu-bar
  menu also has **Microphone Settings…**.
- **No title bar / text chrome at rest:** no “drag to move” hint and no “Session
  stopped” label; state is shown by the orb and, when active, the equalizer ring
  and status only when there is something to say.

Build, install and (optionally) start at login:

```bash
# macos/config.json must exist (copy config.example.json and paste the token)
bash macos/build-overlay.sh "$HOME/Desktop/GPT-Live Overlay.app" macos/config.json macos/icon.png
bash macos/install-overlay-login.sh "$HOME/Desktop/GPT-Live Overlay.app"   # writes ~/Library/LaunchAgents/com.pmb2.gpt-live-overlay.plist and bootstraps it
bash macos/install-overlay-login.sh --remove
```

The LaunchAgent runs `GPT-Live Overlay.app/Contents/MacOS/GPTLiveOverlay` at
login in the Aqua session; logs go to `/tmp/gptlive-overlay.log` and
`/tmp/gptlive-overlay.err`. Set `GPTLIVE_DIAGNOSTIC=/tmp/diag.json` (or add it
to the LaunchAgent's `EnvironmentVariables`) to have the app write a JSON
diagnostic from inside `WKWebView` ~3 s after load, including the
`window.__overlayDiag()` snapshot (mic state, VAD ticks, equalizer, size).

## Files

| File | Purpose |
|---|---|
| `GPTLive.swift` | Full console app: AppKit + WKWebView, config loading, window, navigation policy, microphone permission, error page/retry, menus |
| `Info.plist` | Bundle metadata for `GPT-Live.app`, microphone usage description, minimum macOS 13 |
| `GPTLiveOverlay.swift` | Overlay app: accessory `NSPanel`, dynamic width/height resize around the orb anchor, JS drag bridge, hide/show, mic settings link, mic retry hook, menus, diagnostics |
| `Overlay-Info.plist` | Bundle metadata for `GPT-Live Overlay.app` (`LSUIElement`, `com.pmb2.gpt-live-overlay`, microphone usage description) |
| `build-app.sh` / `build-overlay.sh` | Compile with `swiftc`, build `AppIcon.icns` with `sips`/`iconutil`, copy config, ad-hoc codesign with audio-input entitlement |
| `install-overlay-login.sh` | Creates/loads/removes the per-user LaunchAgent that starts the overlay at login |
| `reset-mic-permission.sh` | `tccutil reset Microphone com.pmb2.gpt-live-overlay` helper for stale grants after a rebuild |
| `icon.png` | 1024 px app icon rendered from `apps/dashboard/icon.svg` |
| `config.example.json` | Template for the remote URL + dashboard token (real `config.json` is gitignored) |

## Notes

- The apps are ad-hoc signed (`codesign --sign -`), not notarized. That is fine
  for locally built apps; macOS shows the microphone permission prompt the first
  time. If microphone access was denied, re-enable it in **System Settings →
  Privacy & Security → Microphone** (the overlay's **Mic settings** button opens
  this pane directly).
- **Stale microphone grants after a rebuild:** ad-hoc signatures are tied to the
  binary cdhash, so rebuilding changes the app's identity and macOS may keep
  denying capture with *“The request is not allowed by the user agent or the
  platform in the current context, possibly because the user denied
  permission.”* Fix it with `bash macos/reset-mic-permission.sh` (or
  `tccutil reset Microphone com.pmb2.gpt-live-overlay`), relaunch, and click
  **Allow** on the macOS prompt — or click **Allow microphone** in the overlay's
  error bubble. Verified on the MacBook after resetting the stale entry:
  `micActive: true`, `analyser: true`, `vadTimer: true` via the LaunchAgent.
- `config.json` contains the dashboard token; it lives only inside the app
  bundle on the Mac (and the gitignored `macos/config.json` on the PC). After
  `just remote rotate` on the PC, rebuild/replace the app's `config.json` or
  enter the new token in the Unlock page.
- The PC side needs the dashboard server running on `127.0.0.1:8765` and
  Tailscale Serve forwarding `https://tba-server.tail8ac87b.ts.net` to it
  (`tailscale serve --bg 8765`). The Windows startup shortcut
  `GPT-Live Dashboard` starts the server hidden at login.
