# Remote access and remote voice control

- **Updated:** 2026-12-30
- **Scope:** using the screen agent from a **MacBook Air or phone** when the PC is a remote Windows machine you reach with RustDesk. Covers the native macOS voice console (`GPT-Live.app`), the compact always-on-top galaxy orb overlay (`GPT-Live Overlay.app` + `/overlay`), the mobile web voice console (`/remote`), token security, HTTPS tunnels, and the full dashboard over the same URL.

## 1. The problem and the solution

RustDesk carries the screen, keyboard and mouse, but it does not reliably forward the **MacBook's microphone** into the remote PC's audio devices — so the PC-side `live` session cannot hear you.

The fix is to capture the microphone **on the device you are talking into** and use the PC only for the heavy local work:

```
MacBook Air / phone (HTTPS via Tailscale Serve or Cloudflare Tunnel)
  ├─ GPT-Live.app / /remote → voice console: push-to-talk, transcript, audio replies
  ├─ GPT-Live Overlay.app / /overlay → 100×100 galaxy orb: auto-listen, optional wake word,
  │     streaming text bubble, timestamps, voice-reactive orange/cyan equalizer
  └─ / → full dashboard: models, voice engine/voice/speed, all panels, session control
        │  browser records mic locally (MediaRecorder, webm/ogg/mp4)
        │  POST /api/remote/voice (ask)  or  /api/remote/transcribe (wake-word check)
        ▼
Dashboard server on the PC (127.0.0.1:8765)
  ├─ ffmpeg converts the recording to 16 kHz mono WAV
  ├─ local Whisper transcribes it (in the screen-agent venv)
  ├─ appends {"type":"ask","text":…,"from":"remote"} to <run>/control.jsonl
  └─ GET /api/remote/replies + GET /api/audio serve the reply text + speech-N.wav
        ▼
LocalLive on the PC asks OmniRoute, runs tools/agents, speaks via local TTS
(Chatterbox Turbo → Kokoro → Piper → SAPI) and writes speech-N.wav
        ▼
Remote device downloads the WAV and plays it on its own speakers
```

- **Microphone audio never goes through RustDesk.** The remote browser sends the clip over HTTPS to the PC; the PC transcribes it locally.
- **Replies are heard where you are.** The session still plays TTS on the PC speakers and saves `<run>/speech-N.wav`; the remote console fetches that same WAV and plays it on the MacBook/phone through the Web Audio API.
- **Control from anywhere.** The full dashboard (`/`) works remotely too: models, TTS engine/voice/speed/preview/upload, session start/stop, ask box, all panels. Voice settings changed there apply on the next turn.
- **Push-to-talk or hands-free, not full duplex.** Tap the orb, speak, tap again, or let **Auto listen** detect speech (silence ends the utterance) or require a **Wake word** phrase such as “hey live”. This is simpler and more reliable across mobile networks and tunnels than WebRTC/full-duplex, and matches the agent's `stats`-driven question loop. Listening pauses while the agent thinks/speaks so the Mac speakers do not echo back into the mic.

Expected latency for one turn: upload + ffmpeg (~0.1–0.5 s) + Whisper (~4–5 s with the `base` model on this PC, including model load per CLI call) + the free model's reply time (3–30 s) + TTS (Chatterbox Turbo warm ~2.5–3 s, Kokoro ~1.1 s, SAPI ~0.4 s) + audio download. For snappier remote conversations pick **Kokoro** as the TTS engine and a fast `auto/best-free` / `auto/vision` model; keep a session warm so the first TTS load is already done.

## 2. Security model

Remote exposure is protected by a **dashboard access token** in addition to the tunnel:

| Piece | Behaviour |
|---|---|
| Token source | `DASHBOARD_TOKEN` environment variable, else `apps/screen-agent/.data/dashboard-token.txt` (created by `just remote token`; gitignored). `DASHBOARD_TOKEN` wins. Read on every request, so creating/rotating applies immediately with no restart. |
| Accepted forms | `Authorization: Bearer <token>`, `X-Dashboard-Token: <token>`, `?token=<token>` in a URL, or the HttpOnly cookie `gpt_live_token`. |
| Browser flow | Visiting `/`, `/remote` or `/overlay` without a valid cookie shows the **Unlock** page (or `?token=<token>` sets the cookie and redirects to a clean URL). The cookie lasts 30 days; `just remote rotate` invalidates old cookies. |
| Protected | All pages (`/`, `/remote`, `/overlay`), `/stream`, every `/api/*` route including `/api/state`, `/api/settings`, `/api/tts/*`, `/api/voices`, `/api/audio`, `/api/remote/*` (including `/api/remote/transcribe`). |
| Public | Only `GET /api/health` → `{"ok":true,"app":"gpt-live-dashboard"}` so the desktop launcher can check the server without holding the token. It exposes no settings, runs or keys. |
| No token set | Auth is disabled, matching the previous localhost-only behaviour. **Always create a token before exposing the dashboard through a tunnel.** |
| Bind address | The server still listens on `127.0.0.1:8765` only. Reach it through Tailscale Serve or a Cloudflare Tunnel (both terminate HTTPS). Do not port-forward the raw HTTP port; browsers also require HTTPS for microphone access (`getUserMedia`). |
| Audio handling | Remote uploads are capped at 12 MB and 60 seconds (minimum 0.25 s); temporary files in `.data/remote/` are deleted after transcription; only `speech-N.wav` from a known run folder can be fetched via `/api/audio` (no path traversal). |
| Token in URLs | `?token=` is convenient for the first visit and is immediately stripped by a redirect; prefer opening the bare HTTPS URL and typing the token into the Unlock page if you do not want the token in browser history. |

The **full dashboard and `/remote` share the same token and cookie**, so one unlock covers both.

## 3. Ways to reach the PC from your phone or MacBook

The dashboard binds localhost only. Use a private HTTPS tunnel in front of it. Two options work well:

### Option A — Tailscale + Tailscale Serve (recommended, active on this PC)

This PC has Tailscale installed and connected: hostname `tba-server.tail8ac87b.ts.net` (Tailscale IP `100.127.137.65`, tagged `tag:lab-router`). **Tailscale Serve is enabled and running** (`tailscale serve --bg 8765` → `https://tba-server.tail8ac87b.ts.net -> http://127.0.0.1:8765`) and persists in tailscaled across reboots. A dashboard token is configured in `apps/screen-agent/.data/dashboard-token.txt` (created with `just remote token`).

1. Install Tailscale on the MacBook Air and phone and sign in to the same tailnet as the PC (the MacBook already has Tailscale 1.104.6 installed and connected as `pauls-laptop`, `100.118.243.33`).
2. On the PC, `just remote status` prints the local URL, the Tailscale HTTPS URL and a ready link (with token). To rotate the token later use `just remote rotate`.
3. On the MacBook or phone open:
   - Voice console: `https://tba-server.tail8ac87b.ts.net/remote?token=<TOKEN>`
   - Full dashboard: `https://tba-server.tail8ac87b.ts.net/?token=<TOKEN>`
   The first visit sets the cookie and redirects to `/remote` (or `/`). Allow microphone access when the browser asks. Add the voice console to the home screen for an app-like icon. On the MacBook, use the native **GPT-Live.app** on the Desktop (section 4) instead of a browser tab.

If Serve is ever disabled (`tailscale serve reset`) or the tailnet setting is turned off, `tailscale serve --bg 8765` prints an enable link like `https://login.tailscale.com/f/serve?node=…`; open it once as tailnet admin and rerun the command. `tailscale serve status` should show the proxy line above.

Why this is best: valid HTTPS (so `getUserMedia` works), no port forwarding, only devices in your tailnet can reach it, and TLS terminates at Tailscale. The token is a second layer in front of Tailscale ACLs. Note the PC is a tagged device (`tag:lab-router`) while the MacBook is user-owned (`pmb2@github`), so Taildrop is unavailable between them, but Serve/HTTPS works normally.

### Option B — Cloudflare Tunnel (no VPN app on the phone)

`cloudflared` is already installed on this PC (`C:\Program Files (x86)\cloudflared\cloudflared.exe`). Quick tunnel:

1. `just remote token` (required — the URL is public!).
2. On the PC run:
   ```powershell
   cloudflared tunnel --url http://127.0.0.1:8765
   ```
   Wait for the connection to register and copy the printed `https://<random>.trycloudflare.com` URL (allow ~10–20 s for DNS/TLS on first start).
3. On the MacBook or phone open `https://<random>.trycloudflare.com/remote?token=<TOKEN>`.
4. Stop the tunnel with Ctrl+C when finished; the URL changes next time. For a stable hostname use a named Cloudflare Tunnel; for stronger auth put Cloudflare Access (email OTP) in front.

Security: anyone with both the URL and the token can control the PC. Keep the token secret, rotate with `just remote rotate`, and do not leave quick tunnels running unattended. Quick-tunnel connectivity depends on outbound QUIC/HTTP2 to Cloudflare; if your network blocks it, use Tailscale.

### Not recommended

- Forwarding TCP 8765 on your router: no TLS → browser microphone is blocked and the dashboard is exposed unauthenticated unless a token is set.
- Direct LAN HTTP: same problem; browsers only allow `getUserMedia` on `https://` or `http://localhost`. Use a WireGuard/Tailscale/tunnel in front.

## 4. Using the remote voice console (`/remote`) — and the macOS app

![Remote voice console on a phone: session card, large push-to-talk orb and conversation area](images/remote.png)

### Native MacBook app — `GPT-Live.app` on the Desktop

A native macOS app (Swift + `WKWebView`) is installed at `~/Desktop/GPT-Live.app` on `pauls-laptop` (`pb@Pauls-Laptop`, macOS 14.6.1, arm64). Double-click **GPT-Live** on the Desktop to open the remote voice console in a dark 520×900 window:

- Loads `https://tba-server.tail8ac87b.ts.net/remote` with the dashboard token from `GPT-Live.app/Contents/Resources/config.json`; the PC sets the cookie and redirects to the clean URL. It works over Tailscale even when Safari is closed.
- Requests microphone access once on first launch (macOS prompt **“GPT-Live Would Like to Access the Microphone”** → click **Allow**; if missed, enable it in System Settings → Privacy & Security → Microphone → GPT-Live). The app grants the `WKWebView` capture request and includes `NSMicrophoneUsageDescription` plus the audio-input entitlement.
- Shows a clear dark error page (**Can't reach your PC**, **Retry now**, **Open Tailscale**) and retries every 5 seconds if the PC is asleep/offline or Tailscale is disconnected.
- `View → Open Full Dashboard in Browser` (⌘D) / the page's `Full dashboard ↗` link opens `/` in the default browser; `View → Reload` is ⌘R; `View → Open Tailscale` launches Tailscale.app. Standard Edit menu (copy/paste) and dark title bar.
- Source, build script and rebuild steps: [`macos/README.md`](../macos/README.md) (`macos/GPTLive.swift`, `macos/Info.plist`, `macos/build-app.sh`, `macos/icon.png`, `macos/config.example.json`; the real `config.json` with the token is inside the app bundle and gitignored in the repo). Rebuild with `bash macos/build-app.sh ~/Desktop/GPT-Live.app macos/config.json macos/icon.png` on the Mac.
- If you rotate the token on the PC (`just remote rotate`), either enter the new token in the app's Unlock page or update `Contents/Resources/config.json` in the app bundle / rebuild the app.

The PC side starts the dashboard hidden at every logon through the Startup shortcut `GPT-Live Dashboard` (created with `just dash autostart`, removed with `just dash no-autostart`; runs `pythonw launcher.py --no-open`). Combined with Tailscale Serve and the Mac app, after a reboot both ends come back with one click on the Mac Desktop.

### Native overlay widget — `GPT-Live Overlay.app` (always-on-top galaxy orb)

![GPT-Live Overlay: dark orange galaxy orb with voice equalizer ring, streaming text bubble, and expanded panel with timestamps](images/overlay.png)

A second native macOS app is installed at `~/Desktop/GPT-Live Overlay.app` and starts automatically at login through the LaunchAgent `com.pmb2.gpt-live-overlay` (menu-bar waveform icon; `macos/install-overlay-login.sh`). It is a compact Skydive-style overlay that loads `/overlay` from the PC with the same embedded token and `macos/config.json`.

- **Orb only by default.** The always-on-top panel is a 100×100 transparent window showing just a 64 px animated black-and-orange galaxy orb (layered nebula, twin rotating dust swirls, tilted accretion ring, 40+ twinkling stars/stardust, glowing core and spark, mouse parallax, plus state-dependent swirl speed). No title bar, no Dock icon, no resting text.
- **Hover → chevron (right) + mute/listen toggle (left).** Hovering the orb reveals two matching circular controls: the chevron on the right opens the panel; the mic toggle on the left mutes/resumes listening (same state as **Auto listen**, persisted in localStorage, releases the mic when muted and keeps the muted icon visible without hovering). Clicking the chevron opens the compact orb-themed panel — warm black glass with ember glow, faint stardust, orange accents — with chat bubbles (local **timestamps** on every message, TTS engine/voice, Replay), the ask input, **Auto listen** and **Wake word** switches, trigger phrase field, **Start session / Stop**, **Clear**, Dashboard link, reload and hide. `Esc` collapses it; clicking the orb talks; the menu-bar menu shows/hides, reloads, opens GPT-Live, the dashboard, Tailscale, or Microphone Settings.
- **Clear chat.** The panel footer has a **Clear** button. It empties the visible conversation, stops any streaming text, and remembers the run's reply total so the next reply poll does not repopulate old messages; new replies after the clear appear normally. Clearing before the initial history fetch also just marks that history as skipped.
- **Click and drag anywhere.** Drag the orb, the text bubble, or any non-control part of the panel to move the window; the position and top-center anchor are remembered. A click without movement on the orb still starts/stops push-to-talk.
- **Auto audio detection (hands-free).** With **Auto listen** on (default), a Web Audio VAD ticks every 50 ms and watches the mic level (adaptive noise floor, first loud tick onset, **750 ms** silence end, 20 s max, ignores clips under 0.28 s, records at 128 kbps). Speech starts a recording automatically; after silence the clip uploads to `/api/remote/voice` (starting a session if needed) and the reply is spoken/streamed. Listening is suspended while busy, waiting for the model, speaking, or during the 0.9 s post-playback cooldown; turning Auto listen off (or clicking the left mute toggle) releases the microphone.
- **Optional wake word.** Enable **Wake word** and set a trigger phrase (default “hey live”). Each detected utterance is sent to `POST /api/remote/transcribe` for local Whisper; only a transcript containing the trigger phrase is forwarded (trigger stripped) to `/api/ask`; other speech is ignored silently. Saying only the trigger phrase shows “Wake word heard — go ahead.” and accepts the next utterance without repeating it (8 s window). The wake check shows no bubble while ambient speech is being filtered.
- **Live model streaming + auto-hide.** While the local loop is still generating, SSE content deltas are exposed as `partial` in `GET /api/remote/replies` (written to `<run>/partial.txt`) and the overlay streams them into the popup with the status **Streaming** (polling every 100 ms while awaiting); a tool-call round resets back to “You: …”. When the reply arrives, its text streams into the same bubble (up to ~36 ticks at 10 ms ≈ 0.36 s for any length), expanding downward while the top/center stays fixed. The bubble stays while the reply audio is still **Speaking**, then auto-hides **2.8 s** after both text and audio finish, returning to the orb-only 100×100 window.
- **Pipelined TTS.** Completed sentences are synthesized in the background while the model is still streaming and joined into the normal `speech-N.wav` (segment WAVs via `local_speech.concat_wavs`); speculative segments from a tool-call round are discarded, and any failure falls back to synthesizing the full reply once.
- **Zero-turn local commands.** Auto-listen / wake-word utterances are transcribed locally first; the overlay handles `mute` / `stop listening`, `unmute` / `start listening`, `clear chat`, `close popup`, `hide overlay`, `stop talking` / `shush`, and `stop session` itself without calling `/api/ask`. Typed commands use the same local router. Other commands go to `/api/ask` with `"from":"remote"`.
- **Popup close + every notice auto-hides (errors included).** The compact popup has a small **×** in its header that dismisses it immediately (stops streaming, clears the text/error, shrinks to 100×100 without hiding the orb); it resets on the next message/error. **Errors** (`Microphone unavailable`, playback/upload/ask errors), **offline** and **locked** notices now auto-hide after **5 s**, as does the “Wake word heard” hint. Microphone error popups show the **Allow microphone** / **Mic settings** buttons for those 5 s while background 3.5 s retries continue **silently** (they no longer re-show the popup on every failed retry); clicking the error text, **Allow microphone**, or toggling the left mute button / Auto listen re-triggers the error UI on demand. Error text in the expanded panel's `#msg` also clears when the notice expires.
- **Single audio response (no PC + Mac double playback).** Overlay voice uploads (`/api/remote/voice`) and asks from the overlay or remote console (`POST /api/ask` with `"from":"remote"`) are marked remote. `local_live._say` still synthesizes the reply WAV and logs the `reply` event as soon as the WAV exists, but **skips `play_fn` on the PC** for remote-source questions, so only the Mac/phone plays the audio and the reply is available to stream immediately instead of waiting for PC speaker playback. Local dashboard/typed questions keep PC playback as before; `/api/ask` normalizes unknown `from` values to `dashboard`.
- **Voice equalizer ring.** A 100×100 Canvas indicator surrounds the orb whenever a session is active and listening, recording, or speaking. It draws an animated dashed border ring plus 40 radial equalizer bars driven by real spectrum data: **orange = microphone input** (idle ambient while auto listening, strong while recording) and **cyan = TTS output** (from a playback `AnalyserNode` on the spoken WAV). Different colors make input vs. output obvious at a glance.
- **Microphone permission recovery.** If capture fails (TCC denied, stale grant after rebuild, blocked permission), the error bubble shows an **Allow microphone** button (re-runs `getUserMedia` from the click gesture), a **Mic settings** button (native message opens System Settings → Privacy & Security → Microphone), and clicking the error text retries too. The error popup auto-hides after 5 s; auto listen retries every 3.5 s silently in the background and recovers as soon as permission is granted. `macos/reset-mic-permission.sh` clears a stale ad-hoc TCC grant after rebuilding.

- **Latency work (2026-12-30).**
  - **Speech-to-text:** installed optional `faster-whisper` in `apps/screen-agent/.venv` plus `nvidia-cublas-cu12` / `nvidia-cudnn-cu12` for CUDA; `local_speech.transcribe_file` feeds it 16 kHz PCM samples directly from the WAV (bypassing the PyAV version conflict), keeps the model loaded in the persistent `tts_cli.py serve` worker, and falls back to the `whisper` CLI if the optional install fails. Auto mode picks **`large-v3-turbo` float16 on CUDA** (fallback `int8_float16`, then `small` CPU) and **`small` int8 on CPU-only machines**, with `beam_size=5`, `best_of=5`, `vad_filter=True`, `condition_on_previous_text=False`, `without_timestamps=True`; ffmpeg conversion adds `-vn -af highpass=f=80`. Measured on this PC (run `20261230-224237` era worker): 7.88 s clip **0.19 s warm STT / 0.30 s total** including ffmpeg, first inference 0.90 s, model load ~2.7-3.3 s once; previously `base` CPU was ~0.62-0.78 s warm and CLI ~4.3 s. Clean TTS clip evaluation: 4.0% WER (12/297) vs 5.7% for `base`. The wake-word path and remote voice transcription both use this worker.
  - **Overlay timings:** VAD tick 50 ms / starts on the first loud tick so the first word is not clipped / silence end 750 ms (was 550 ms, originally 60 ms / 850 ms); 128 kbps MediaRecorder; reply polling while awaiting 100 ms (was 650 ms, then 180 ms); initial reply timer 100 ms; session-start poll 150 ms (was 500 ms); state poll 2 s (was 3 s); max streaming time ~0.36 s (36 ticks × 10 ms; was 22 ms × every char).
  - **Remote audio path latency:** `local_live._say` now logs `reply` before any local playback, and remote-source questions skip PC playback entirely, removing the PC speaker duration from the overlay's time-to-first-audio and eliminating the second playback.
  - **BUA Dive-inspired pipeline (2026-12-30/31):** pooled keep-alive `httpx.AsyncClient` in `OmniRouteClient`; SSE streaming (`chat_stream`) with content + tool-call delta accumulation and JSON/4xx fallback; optional `OMNIROUTE_REASONING_EFFORT=low|minimal`; sentence-level `SpeechPipeline` overlapping TTS with model generation; overlay live partial text with `Streaming` status; dashboard startup prewarm of `tts_cli.py serve` + `faster-whisper` (first `/api/remote/transcribe` after restart **0.90 s** / STT 0.78 s vs 2.15 s cold; warm **0.62–0.72 s**); zero-turn overlay local commands. Live streaming test (run `20261230-214323`) showed partial text at ~3.1 s during generation; second multi-sentence reply logged 5.4 s after a 4.1 s model turn while producing 10.5 s of Chatterbox audio.
  - **No duplicate sessions:** the dashboard persists the live session pid/run in `apps/screen-agent/.data/session.json`. After an in-place code reload or server restart the new `SessionManager` adopts the still-running pid, reports `running: true`, refuses a second `/api/session/start` (409) and lets the overlay's ensure-live flow attach instead of spawning another agent. Verified by touching `server.py` during a live run: server pid stayed `139652`, session pid/run stayed `144608` / `20261230-185818`, message `Session adopted after dashboard restart.`, and only one `agent.py live` process remained.
- **Silent Windows execution.** The dashboard (under `pythonw.exe` + Startup shortcut) and every console child it launches now use `CREATE_NO_WINDOW`: the live session (`agent.py`), ffmpeg conversion, PowerShell SAPI calls, `tts_cli.py serve` / Chatterbox worker, screen helper (`screen_windows.py`), pi agents via `cmd.exe` (`pi_mode`), Whisper CLI fallback, taskkill helpers and Tailscale status checks. No console window or Windows Terminal tab pops up when the overlay hears a voice command, starts a session, transcribes, or speaks; starting a fresh session via the Startup shortcut and transcribing through `/api/remote/transcribe` left the Windows Terminal process list unchanged (only the two pre-existing terminals).

Verified on `pauls-laptop` (`2026-12-30`): built with `swiftc`, ad-hoc signed, launched via the LaunchAgent; window reported 100×100 on-screen; diagnostic `evaluateJavaScript` from inside the running app showed `micActive: true`, `analyser: true`, `vadTimer: true`, `audioState: "running"`, empty `micError` and `width: 100, height: 100`, confirming WKWebView capture, VAD and compact sizing. Playwright mock-interaction tests covered orb-only layout, hover chevron, mute/listen toggle (left icon, persistent muted state, mic release/resume), expand/collapse, resize bridging, streaming + auto-hide, drag deltas, push-to-talk, auto VAD, wake word (mismatch, command, follow-up), timestamps, Clear chat (bubbles gone, old replies not restored by polling, new ask appears with timestamps), hide/show, and microphone error → Allow microphone / Mic settings recovery.

### In any browser

1. Open the HTTPS URL. If this is the first visit, enter the token from `just remote token` / `just remote status`.
2. **Session card** shows the state pill, live model, masked run id, current voice engine, **Start session** and **Stop**. Start uses the settings saved in `apps/screen-agent/.data/settings.json` (target display, minutes, voice on, live model, TTS engine/voice). Start it from here or from the full dashboard. The talk orb is disabled until a session is live.
3. **Tap the orb** and allow microphone access. The orb pulses red and shows the elapsed time; speak your question. **Tap again** to stop (it stops automatically at 30 seconds).
4. The browser uploads the clip. The UI shows **Sending to PC…**, then **Thinking…** while the PC transcribes (locally) and the model works on the answer. Your transcribed words appear as a right-hand bubble.
5. When the reply is ready, it appears as a left-hand bubble, the orb turns green (**Speaking…**) and the WAV audio plays on this device through Web Audio. **Replay** re-plays any reply. If autoplay is blocked by the browser (mobile Safari sometimes), tap **Replay**.
6. Use **Full dashboard ↗** for everything else: live/backend/agent model pickers, TTS engine/voice/speed, upload a voice, preview it, timeline, events, costs, agents, tools. Changes apply on the next turn.
7. Headphones are recommended if the PC speakers are audible near the PC; the PC also plays replies on its own output while the remote browser plays the same clip.

Voice commands work too: `/explain`, `/changes`, `/next` typed in the dashboard expand to the same ready-made prompts the remote console uses. Ask `/explain` by voice and it is sent as normal text (the aliases are matched as whole questions from the control file).

## 5. Remote API reference

All endpoints require the token when one is configured (cookie, header or `?token=`). JSON errors are `{"ok":false,"error":"…"}`.

| Method and path | Purpose |
|---|---|
| `GET /api/health` | Unauthenticated health check `{ok:true, app:"gpt-live-dashboard"}` |
| `POST /api/auth` `{token}` | Exchange the token for the 30-day HttpOnly cookie; 401 if wrong; `{ok:true, auth_required:false}` when no token is configured |
| `GET /remote` | The mobile voice console page (login page when locked) |
| `GET /overlay` | Compact overlay widget page loaded by `GPT-Live Overlay.app` (login page when locked) |
| `POST /api/remote/voice?run=<id\|latest>` | Raw audio body (`audio/webm`, `audio/ogg`, `audio/mp4`, `audio/mpeg`, `audio/wav`, or octet-stream), max 12 MB. Returns `{ok, run, text, duration, stt_seconds, stt_model}`. Errors: 400 no run / too short / bad audio, 409 no live session, 413 too big / over 60 s / transcript over 1000 chars, 422 no speech detected, 502 STT failure, 503 ffmpeg missing. |
| `POST /api/remote/transcribe` | Same raw-audio upload, ffmpeg conversion, duration/transcript validation and local Whisper transcription as `/api/remote/voice`, but **does not require a live run and does not queue an ask**. Returns `{ok, text, duration, stt_seconds, stt_model}`; used by the overlay's wake-word mode. |
| `GET /api/remote/replies?run=<id\|latest>` | `{ok, run, total, partial, replies:[{t, at, text, audio_file, audio_url, audio_samples, tts_engine, tts_voice}]}` — `total` counts reply events in the log tail (used by the overlay to detect new replies even after 30+ replies or after clearing chat); `partial` is the in-flight streamed model text from `partial.txt` when fresh (≤15 s); `replies` is the last 30. `at` is the local epoch timestamp derived from the timestamp-named run folder + event `t`; `audio_url` is `/api/audio?run=…&file=speech-N.wav&v=<mtime>` when the file exists |
| `GET /api/audio?run=<id>&file=speech-N.wav` | Serves the reply WAV (`audio/wav`, no-store); only `speech-N.wav` inside a known run folder is allowed (400 otherwise, 404 if missing) |
| Everything else | Same endpoints as [apps/dashboard/README.md](../apps/dashboard/README.md#http-api), now token-protected when a token is set |

`POST /api/remote/voice` appends `{"type":"ask","text":"…","from":"remote","at":epoch}` to `<run>/control.jsonl`. `POST /api/ask` accepts an optional `"from"` (`remote`/`overlay`/`dashboard`; unknown values become `dashboard`) and the overlay sends `"from":"remote"`, so wake-word and typed overlay questions are treated as remote too. `LocalLive` polls that file every 0.25 s, answers, synthesizes `speech-N.wav` and logs the `reply` event; for `from:"remote"` it does **not** play the WAV on the PC (the remote client plays it), while `dashboard` questions still play locally. The `reply` event records `tts_engine`/`tts_voice`. The remote voice worker is the same persistent `tts_cli.py serve` process used for voice previews; `transcribe` runs `local_speech.transcribe_file` (Whisper) in the screen-agent venv.

## 6. Commands

```powershell
just remote token          # create/print the token file (apps/screen-agent/.data/dashboard-token.txt)
just remote rotate         # replace it (old cookies stop working immediately; update the Mac app token too)
just remote status         # token state, local URLs, Tailscale URL, Serve/Cloudflare hints (add --json)
just remote url            # print the best remote voice console URL (Tailscale HTTPS when available)
just dash autostart        # start the dashboard hidden at Windows logon (Startup shortcut "GPT-Live Dashboard")
just dash no-autostart     # remove the logon autostart shortcut
```

macOS app builds (run on the Mac; see [`macos/README.md`](../macos/README.md)):

```bash
bash macos/build-app.sh ~/Desktop/GPT-Live.app macos/config.json macos/icon.png
bash macos/build-overlay.sh "$HOME/Desktop/GPT-Live Overlay.app" macos/config.json macos/icon.png
bash macos/install-overlay-login.sh "$HOME/Desktop/GPT-Live Overlay.app"   # login LaunchAgent (auto-start)
bash macos/install-overlay-login.sh --remove
bash macos/reset-mic-permission.sh   # after a rebuild if macOS keeps the stale mic denial
```

`DASHBOARD_TOKEN` in the environment overrides the token file (see `.env.example`). To disable auth locally, delete `.data/dashboard-token.txt` and unset `DASHBOARD_TOKEN`. The desktop launcher keeps working with auth enabled because its health check uses `/api/health`; `just dash status`, `just dash stop` and `python launcher.py --status` are unaffected.

## 7. Troubleshooting

| Symptom | Fix |
|---|---|
| Browser says the page cannot record / `getUserMedia` undefined or mic blocked | Microphone capture requires **HTTPS** (or `localhost`). Use the Tailscale Serve or Cloudflare HTTPS URL, not `http://<ip>:8765`. Accept the browser permission prompt. |
| Unlock page loops or API returns 401 | Enter the current token from `just remote token` / `just remote status`; after `just remote rotate` old cookies are invalid. If you set `DASHBOARD_TOKEN`, it overrides the token file. |
| “No live session is running. Start a session first.” (409) | Press **Start session** in `/remote` or the full dashboard; it also appears if the session stopped or the run has been quiet and not running. |
| “I couldn't hear any speech in that recording.” (422) | The clip was silent/too faint or the browser sent a format with no speech. Check the OS microphone input level, speak closer, try Chrome/Safari over HTTPS. |
| `ffmpeg is not on PATH` (503) | Install ffmpeg on the PC (this PC already has 8.1; e.g. `winget install Gyan.FFmpeg`) and restart the server. |
| `Speech recognition failed: …` (502) | The screen-agent venv's `whisper` CLI is missing or failed. Check `just speech doctor` and that `whisper --help` works from the user Python (`%LOCALAPPDATA%\Programs\Python\Python311\Scripts\whisper.exe`). Logs are in the server console/dashboard session log; test with `uv run --locked python tts_cli.py transcribe clip.wav` in `apps/screen-agent`. |
| Audio does not play automatically after a reply | Mobile browsers may block autoplay after an async round trip. Tap **Replay** under the reply bubble; the first tap also unlocks audio for later replies. |
| First reply is slow | The live session warms TTS at start; Chatterbox Turbo takes ~20–33 s to load its model once and warm up. Wait a few seconds after **Start session** before talking, or choose Kokoro (CPU, ~1.1 s/reply) in the dashboard. Free-model latency also varies from a few seconds to ~30 s. |
| Tailscale URL does not load / certificate error | `just remote status` shows `tailscale: installed` plus a DNS name; if `tailscale serve --bg 8765` printed *“Serve is not enabled on your tailnet”*, open the printed enable link once as tailnet admin and rerun. `tailscale serve status` should show the mapping. Check the phone/Mac is on the same tailnet. |
| Cloudflare tunnel URL does not answer immediately | Quick tunnels can take 10–20 s to publish DNS/TLS; keep the command running, copy the final `trycloudflare.com` URL, and check outbound connectivity to Cloudflare (QUIC/UDP 7844 may be blocked on some networks — use Tailscale in that case). |
| Launcher says running false while authenticated | Launcher checks `/api/health` (open). Ensure `launcher.py` is the current version and the server has reloaded; `python apps\\dashboard\\launcher.py --status`. |
| Token file location / turning auth off | `apps/screen-agent/.data/dashboard-token.txt`; delete it (and unset `DASHBOARD_TOKEN`) to disable login for local-only use. |
| Remote page shows old conversation after a restart | It shows the newest run's `reply` events (last 30). Start a new session to clear to a fresh run; old runs stay on disk and in the dashboard run selector. |
| Overlay says **“Microphone unavailable: The request is not allowed by the user agent or the platform in the current context, possibly because the user denied permission.”** | macOS ties an ad-hoc app's microphone grant (TCC) to its binary cdhash, so rebuilding `GPT-Live Overlay.app` changes the identity and the old grant no longer applies. Fix: click **Allow microphone** in the error bubble and accept the macOS prompt, or click **Mic settings** (also in the menu-bar menu) to enable **GPT-Live Overlay** in System Settings → Privacy & Security → Microphone. If the app is not listed or still denied, run `tccutil reset Microphone com.pmb2.gpt-live-overlay` (or `bash macos/reset-mic-permission.sh`), relaunch the app and click **Allow**. Auto listen also retries every 3.5 s, so it recovers as soon as permission is granted. Verified on 2026-12-30: after resetting the stale entry the LaunchAgent-launched app reported `micActive: true`, `analyser: true`, `vadTimer: true`. |
| Auto listen hears nothing / wake word ignored | Check **Auto listen** is on and the equalizer ring around the orb is moving (orange = listening). With **Wake word** on, say the exact trigger phrase (default “hey live”); ambient speech is transcribed locally and ignored without showing a bubble. The mic is intentionally paused while the agent is thinking/speaking and for 0.9 s after playback. |
| Overlay does not appear after login | Check the menu-bar waveform icon (Show / Hide Overlay) and `launchctl print gui/$(id -u)/com.pmb2.gpt-live-overlay`. Reinstall the LaunchAgent with `macos/install-overlay-login.sh`. The PC dashboard must be running (`just dash status`) and Tailscale connected. |

## 8. Files and tests

| File | Purpose |
|---|---|
| `apps/dashboard/server.py` | Auth gate/cookies/login page, `/api/health`, `/api/auth`, `/api/remote/voice`, `/api/remote/transcribe`, `/api/remote/replies` (with `at` timestamps), `/api/audio`, `/overlay`, ffmpeg conversion, live-run check, `TtsPreviewService.transcribe` |
| `apps/dashboard/remote.html` | Mobile-first remote voice console (push-to-talk, MediaRecorder upload, polling transcript/replies, Web Audio playback, start/stop, auth overlay) |
| `apps/dashboard/overlay.html` | Compact overlay widget: animated black/orange galaxy orb, mouse parallax, Canvas voice equalizer (orange input / cyan output), streaming auto-hiding text bubble, auto-listen VAD, optional wake word, drag/resize/hide bridge, microphone recovery actions, timestamped chat panel |
| `apps/dashboard/remote.py` | `token` / `rotate` / `status` / `url` helper; Tailscale detection; token file management |
| `apps/dashboard/launcher.py` | Health check now `/api/health` so it works with auth enabled |
| `apps/screen-agent/tts_cli.py` | `serve` now handles `transcribe`; new CLI `transcribe PATH [--model M] [--json]` |
| `just/remote/mod.just` | `just remote token|rotate|status|url` |
| `apps/dashboard/tests/test_server.py` | 126 dashboard tests: auth (401/health/login/cookie/header/query/redirect including `/overlay`, token file/env precedence), remote voice/transcribe/replies/audio serving (incl. `partial` + stale expiry), preview worker transcribe/warm, self-contained remote page/icon, overlay page controls/equalizer/partial/local commands/no legacy text, session state adoption after reload, `/api/ask` remote origin |
| `macos/GPTLive.swift`, `GPTLiveOverlay.swift`, `Info.plist`, `Overlay-Info.plist`, `build-app.sh`, `build-overlay.sh`, `install-overlay-login.sh`, `reset-mic-permission.sh`, `icon.png`, `config.example.json`, `README.md` | Native macOS `WKWebView` apps for the desktop: full remote console and compact `/overlay` orb widget with dynamic resize, drag bridge, hide/show, microphone retry + settings, error/retry page, menus, icon build, ad-hoc signing, login LaunchAgent |
| `scripts/install-autostart.ps1`, `scripts/create-shortcut.ps1` | Windows Startup shortcut (`just dash autostart`) and Desktop shortcut (`just dash shortcut`) creators |
| `docs/images/remote.png` | Phone-width screenshot of the remote voice console in a live session |
| `docs/images/overlay.png` | Overlay widget: orb-only with equalizer ring, streaming text bubble, and expanded chat with timestamps |

Live verification performed on 2026-12-30 (this PC): Kokoro-generated WAV "What is on the screen right now?" uploaded to `/api/remote/voice` → transcribed in 4.3 s (text matched) → `control.jsonl` ask `from:"remote"` → reply event with `tts_engine:"chatterbox"`, `speech-1.wav` → `/api/remote/replies` returned audio URL → `/api/audio` served a 1.07 MB 24 kHz WAV → no errors (run `20261230-171520`). Playwright on a 390×844 viewport verified the Unlock page, token cookie redirect, remote page, live state, Start/Stop session, fake-microphone MediaRecorder upload path (422 empty speech handled cleanly), and no JS exceptions. With `DASHBOARD_TOKEN` set, `/api/state` is 401 without the token and 200 with cookie/Bearer/`?token=`, while `/api/health` stays 200 and the launcher reports running.

Overlay verification (2026-12-30): `GPT-Live Overlay.app` built with `swiftc`, installed at `~/Desktop/GPT-Live Overlay.app`, launched at login via LaunchAgent `com.pmb2.gpt-live-overlay`; window list showed a 100×100 on-screen panel (level 25, top-center) and the in-app diagnostic reported `micActive: true`, `analyser: true`, `vadTimer: true`, `audioState: "running"`, `micError: ""`, `width: 100`, `height: 100`, `bubbleHidden: true`. A stale TCC entry from the previous ad-hoc build produced the `Microphone unavailable: … not allowed …` error; `tccutil reset Microphone com.pmb2.gpt-live-overlay` + relaunch/Allow fixed it (TCC csreq matched the current cdhash), and the overlay now exposes **Allow microphone** / **Mic settings** buttons, clickable error retry, and a 3.5 s auto-retry loop. Playwright mock tests covered compact orb-only layout, hover chevron, panel expand/collapse, streaming + 2.8 s auto-hide, live model `partial` text with **Streaming** status, drag deltas, push-to-talk, auto VAD → transcribe → ask, wake word mismatch/command/follow-up, timestamps, auto-listen off mic release, hide/show, left mute/listen toggle, Clear chat with polling, typed and wake-word zero-turn local commands (mute/unmute/clear chat with no `/api/ask`), overlay asks include `"from":"remote"`, microphone error recovery, the popup × close icon, and error popup auto-hide after 5 s with silent retries. Double-audio fix verified by unit tests: a control-file ask with `from:"remote"` synthesizes `speech-1.wav` and logs `reply` while `self.played == []` (PC silent); local typed/voice questions still call `play_fn`. `just check` passes: screen-agent 186 tests (47 skipped), dashboard 126 tests.

BUA Dive-inspired speedups verified on 2026-12-30/31: `OmniRouteClient` keeps a pooled `httpx.AsyncClient` alive and `chat_stream` parses SSE content/tool-call deltas with JSON and 4xx non-streaming fallback; `SpeechPipeline` synthesizes new sentences while the model streams and joins segment WAVs into `speech-N.wav`; `GET /api/remote/replies` returns fresh `partial` text (written to `<run>/partial.txt`) for the overlay's **Streaming** status; the dashboard server prewarms `tts_cli.py serve` (Chatterbox/Kokoro worker + `faster-whisper`) at startup unless `GPT_LIVE_NO_PREWARM=1`; auto-listen and wake-word utterances are transcribed locally first and handled by the overlay's zero-turn local command router before `/api/ask`. Live run `20261230-214323`: first SSE partial appeared at ~3.1–3.8 s while the model was still generating; the first reply waited for one-time session TTS warmup (~17 s for Chatterbox), while a later 3-sentence reply logged its 10.5 s TTS WAV only 5.4 s after a 4.1 s model turn (TTS overlapped generation); first `/api/remote/transcribe` after server restart with prewarm took 0.90 s (STT 0.78 s) versus 2.15 s cold, warm calls 0.62–0.72 s. Unit tests: screen-agent 186 tests (47 skipped), dashboard 126 tests; Playwright overlay mock test passed.

STT accuracy upgrade verified on 2026-12-30/31: `local_speech` auto-selects `large-v3-turbo` float16 on CUDA (pip `nvidia-cublas-cu12` + `nvidia-cudnn-cu12` DLLs registered automatically) with fallbacks to `int8_float16` and CPU `small` int8; decoding uses `language="en"`, `beam_size=5`, `best_of=5`, `vad_filter=True`, `condition_on_previous_text=False`, `without_timestamps=True`; `WHISPER_MODEL` / `WHISPER_DEVICE` / `WHISPER_COMPUTE_TYPE` / `WHISPER_LANGUAGE` override the defaults. ffmpeg adds `-vn -af highpass=f=80`; overlay auto-listen starts on the first loud tick (no clipped first word), ends on 750 ms silence and requests 128 kbps recording. Live worker check (`tts_cli.py serve` pid 163856): `POST /api/remote/transcribe` with a 7.88 s WAV returned `stt_model=large-v3-turbo`; first call 1.08 s total (STT 0.905 s), warm call 0.30 s total (STT 0.187 s) including ffmpeg — versus ~0.62-0.78 s warm with `base` CPU. Live PC session was restarted on the new code (run `20261230-224237`, pid 166884) and the Mac overlay reloaded without rebuilding (diagnostic shows the new `partialActive`/`lastUserText` fields, status Live, 100×100); the app's saved localStorage auto-listen/wake choices were left untouched.
