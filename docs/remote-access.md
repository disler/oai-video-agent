# Remote access and remote voice control

- **Updated:** 2026-12-30
- **Scope:** using the screen agent from a **MacBook Air or phone** when the PC is a remote Windows machine you reach with RustDesk. Covers the mobile web voice console (`/remote`), token security, HTTPS tunnels, and the full dashboard over the same URL.

## 1. The problem and the solution

RustDesk carries the screen, keyboard and mouse, but it does not reliably forward the **MacBook's microphone** into the remote PC's audio devices — so the PC-side `live` session cannot hear you.

The fix is to capture the microphone **on the device you are talking into** and use the PC only for the heavy local work:

```
MacBook Air / phone browser (HTTPS via Tailscale Serve or Cloudflare Tunnel)
  ├─ /remote  → mobile voice console: push-to-talk, transcript, audio replies
  └─ /          → full dashboard: models, voice engine/voice/speed, all panels, session control
        │  browser records mic locally (MediaRecorder, webm/ogg/mp4)
        │  POST /api/remote/voice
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
Remote browser downloads the WAV and plays it on the local device's speakers
```

- **Microphone audio never goes through RustDesk.** The remote browser sends the clip over HTTPS to the PC; the PC transcribes it locally.
- **Replies are heard where you are.** The session still plays TTS on the PC speakers and saves `<run>/speech-N.wav`; the remote console fetches that same WAV and plays it on the MacBook/phone through the Web Audio API.
- **Control from anywhere.** The full dashboard (`/`) works remotely too: models, TTS engine/voice/speed/preview/upload, session start/stop, ask box, all panels. Voice settings changed there apply on the next turn.
- **Push-to-talk, not full duplex.** Tap the orb, speak, tap again. This is far simpler and more reliable across mobile networks and tunnels than WebRTC/full-duplex, and matches the agent's `stats`-driven question loop.

Expected latency for one turn: upload + ffmpeg (~0.1–0.5 s) + Whisper (~4–5 s with the `base` model on this PC, including model load per CLI call) + the free model's reply time (3–30 s) + TTS (Chatterbox Turbo warm ~2.5–3 s, Kokoro ~1.1 s, SAPI ~0.4 s) + audio download. For snappier remote conversations pick **Kokoro** as the TTS engine and a fast `auto/best-free` / `auto/vision` model; keep a session warm so the first TTS load is already done.

## 2. Security model

Remote exposure is protected by a **dashboard access token** in addition to the tunnel:

| Piece | Behaviour |
|---|---|
| Token source | `DASHBOARD_TOKEN` environment variable, else `apps/screen-agent/.data/dashboard-token.txt` (created by `just remote token`; gitignored). `DASHBOARD_TOKEN` wins. Read on every request, so creating/rotating applies immediately with no restart. |
| Accepted forms | `Authorization: Bearer <token>`, `X-Dashboard-Token: <token>`, `?token=<token>` in a URL, or the HttpOnly cookie `gpt_live_token`. |
| Browser flow | Visiting `/` or `/remote` without a valid cookie shows the **Unlock** page (or `?token=<token>` sets the cookie and redirects to a clean URL). The cookie lasts 30 days; `just remote rotate` invalidates old cookies. |
| Protected | All pages (`/`, `/remote`), `/stream`, every `/api/*` route including `/api/state`, `/api/settings`, `/api/tts/*`, `/api/voices`, `/api/audio`, `/api/remote/*`. |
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
| `POST /api/remote/voice?run=<id\|latest>` | Raw audio body (`audio/webm`, `audio/ogg`, `audio/mp4`, `audio/mpeg`, `audio/wav`, or octet-stream), max 12 MB. Returns `{ok, run, text, duration, stt_seconds, stt_model}`. Errors: 400 no run / too short / bad audio, 409 no live session, 413 too big / over 60 s / transcript over 1000 chars, 422 no speech detected, 502 STT failure, 503 ffmpeg missing. |
| `GET /api/remote/replies?run=<id\|latest>` | `{ok, run, replies:[{t, text, audio_file, audio_url, audio_samples, tts_engine, tts_voice}]}` — last 30 `reply` events from the run log, with `audio_url` `/api/audio?run=…&file=speech-N.wav&v=<mtime>` when the file exists |
| `GET /api/audio?run=<id>&file=speech-N.wav` | Serves the reply WAV (`audio/wav`, no-store); only `speech-N.wav` inside a known run folder is allowed (400 otherwise, 404 if missing) |
| Everything else | Same endpoints as [apps/dashboard/README.md](../apps/dashboard/README.md#http-api), now token-protected when a token is set |

`POST /api/remote/voice` appends `{"type":"ask","text":"…","from":"remote","at":epoch}` to `<run>/control.jsonl`. `LocalLive` polls that file every 0.25 s exactly like dashboard questions (`from:"dashboard"`), answers, plays TTS and writes `speech-N.wav`; the `reply` event records `tts_engine`/`tts_voice`. The remote voice worker is the same persistent `tts_cli.py serve` process used for voice previews; `transcribe` runs `local_speech.transcribe_file` (Whisper) in the screen-agent venv.

## 6. Commands

```powershell
just remote token          # create/print the token file (apps/screen-agent/.data/dashboard-token.txt)
just remote rotate         # replace it (old cookies stop working immediately; update the Mac app token too)
just remote status         # token state, local URLs, Tailscale URL, Serve/Cloudflare hints (add --json)
just remote url            # print the best remote voice console URL (Tailscale HTTPS when available)
just dash autostart        # start the dashboard hidden at Windows logon (Startup shortcut "GPT-Live Dashboard")
just dash no-autostart     # remove the logon autostart shortcut
```

macOS app build: `bash macos/build-app.sh ~/Desktop/GPT-Live.app macos/config.json macos/icon.png` (run on the Mac; see [`macos/README.md`](../macos/README.md)).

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

## 8. Files and tests

| File | Purpose |
|---|---|
| `apps/dashboard/server.py` | Auth gate/cookies/login page, `/api/health`, `/api/auth`, `/api/remote/voice`, `/api/remote/replies`, `/api/audio`, ffmpeg conversion, live-run check, `TtsPreviewService.transcribe` |
| `apps/dashboard/remote.html` | Mobile-first remote voice console (push-to-talk, MediaRecorder upload, polling transcript/replies, Web Audio playback, start/stop, auth overlay) |
| `apps/dashboard/remote.py` | `token` / `rotate` / `status` / `url` helper; Tailscale detection; token file management |
| `apps/dashboard/launcher.py` | Health check now `/api/health` so it works with auth enabled |
| `apps/screen-agent/tts_cli.py` | `serve` now handles `transcribe`; new CLI `transcribe PATH [--model M] [--json]` |
| `just/remote/mod.just` | `just remote token|rotate|status|url` |
| `apps/dashboard/tests/test_server.py` | Auth tests (401/health/login/cookie/header/query/redirect, token file/env precedence) and remote voice tests (upload/transcribe/control ask/errors, replies/audio serving, preview worker transcribe, remote page self-contained/icon) |
| `macos/GPTLive.swift`, `Info.plist`, `build-app.sh`, `icon.png`, `config.example.json`, `README.md` | Native macOS `WKWebView` app for the desktop: token config, microphone permission, error/retry page, menus, icon build, ad-hoc signing |
| `scripts/install-autostart.ps1`, `scripts/create-shortcut.ps1` | Windows Startup shortcut (`just dash autostart`) and Desktop shortcut (`just dash shortcut`) creators |
| `docs/images/remote.png` | Phone-width screenshot of the remote voice console in a live session |

Live verification performed on 2026-12-30 (this PC): Kokoro-generated WAV "What is on the screen right now?" uploaded to `/api/remote/voice` → transcribed in 4.3 s (text matched) → `control.jsonl` ask `from:"remote"` → reply event with `tts_engine:"chatterbox"`, `speech-1.wav` → `/api/remote/replies` returned audio URL → `/api/audio` served a 1.07 MB 24 kHz WAV → no errors (run `20261230-171520`). Playwright on a 390×844 viewport verified the Unlock page, token cookie redirect, remote page, live state, Start/Stop session, fake-microphone MediaRecorder upload path (422 empty speech handled cleanly), and no JS exceptions. With `DASHBOARD_TOKEN` set, `/api/state` is 401 without the token and 200 with cookie/Bearer/`?token=`, while `/api/health` stays 200 and the launcher reports running.
