# GPT-Live dashboard

A redesigned, responsive command center and control surface for a GPT-Live session while it runs or from a recording. A dark sidebar navigates every panel; the top bar shows an animated state orb, session clock and actor lamps; the Command deck switches models, tunes speech, starts or stops a session and sends typed questions; and the lower board shows events, tools, response times, modes, cost, agents and the backend reasoning model. It runs on Linux, Mac and Windows with Python 3.9 or newer and the standard library only.

The page reads the `events.jsonl` file each run already writes, so it works the same on a live session and on a recorded run. The control features talk to the local server only: settings live in `../screen-agent/.data/settings.json`, and questions and stop requests are appended to the run's `control.jsonl`. Speech previews and voice uploads go through the local screen-agent venv; no API key is needed. The server binds `127.0.0.1` and the page makes no external requests.

## Run

| Command | What it does |
|---|---|
| `just dash` | Serve the page, open a chromeless app window (Edge/Chrome), follow the newest run |
| `just dash open` | Desktop launcher: start the server hidden if needed, then open the app window |
| `just dash open --no-open` | Start/verify the background server without opening a window |
| `just dash status` | JSON status of the background dashboard server |
| `just dash stop` | Stop the background dashboard server started by the launcher |
| `just dash shortcut` | Create the Windows Desktop shortcut **GPT-Live Screen Agent** (launcher + `icon.ico`) |
| `just dash autostart` / `no-autostart` | Create/remove the Windows Startup shortcut that starts the dashboard hidden at logon (`pythonw launcher.py --no-open`) |
| `just remote token` / `rotate` | Create/print or rotate the dashboard access token in `../screen-agent/.data/dashboard-token.txt` |
| `just remote status` / `url` | Token state, local/Tailscale URLs and Tailscale Serve / Cloudflare Tunnel hints (`--json` supported) |
| `just dash replay` | Play the newest recorded run again at its recorded pace. No paid call |
| `just dash replay 20261220-195120 4` | Play one run at 4x |
| `just dash replay 20261220-195120 4 gpt-6.3-astra` | The same, and state the backend model for a run recorded without one |
| `just dash sample` | Play the bundled herdr mode run: a pi agent created, steered, viewed and deleted by voice |
| `just dash check` | Offline tests |

Without `just` or `uv`, from this folder: `python server.py`. Tests: `uv run --no-project python -m unittest discover -s tests -v` from `apps/dashboard`.

Options for `server.py`: `--runs <folder>` (default `../screen-agent/.data/runs`), `--port` (default 8765, the next free port is used if taken), `--no-open`, `--replay <run id, latest, or path>`, `--speed`, `--backend-model`.

Start it before or after the session. It switches to a new run when one starts, and the Command deck stays usable even when there are no runs yet. When `server.py` or `fold.py` is edited it restarts itself in place on the same port (on Windows by reloading in the same process), and the open page reconnects. On start it writes `../screen-agent/.data/dashboard.json` (`url`, `port`, `pid`, `started_at`) so the launcher can find it, and removes the file on a clean exit.

### Desktop launcher and icon

`launcher.py` is a standard-library helper that runs the dashboard like a desktop app:

- `pythonw launcher.py` (what the shortcut runs) checks for a healthy server (`/api/state`), starts `server.py --port 8765 --no-open` hidden with `CREATE_NO_WINDOW` and logs to `../screen-agent/.data/dashboard-server.log` if needed, waits up to 20 s, then opens `http://127.0.0.1:<port>/` in a frameless Microsoft Edge or Google Chrome app window (`--app=... --window-size=1440,980`). If no Chromium browser is found it falls back to the default browser. `GPT_LIVE_BROWSER_TAB=1` forces a normal browser tab.
- `--status` prints `{ok, running, url, port, pid}` and exits 0/1. `--stop` terminates the background server recorded in `dashboard.json` (verifying the URL first). `--no-open` starts without a window. `--port N` picks the starting port.
- The Windows shortcut targets `pythonw.exe "...\apps\dashboard\launcher.py"` with icon `apps/dashboard/icon.ico`; `scripts/create-shortcut.ps1` creates it on the Desktop (add `-StartMenu` to also add it to Start Menu Programs). Failures show a Windows message box with the server log tail when there is no console.
- Artwork: `icon.svg` (source), `icon.png` (256 px) and `icon.ico` (16–256 px multi-size). The page embeds `icon.svg` as base64 for the tab icon and sidebar brand mark.

## Remote voice console and access token

For a MacBook or phone (including when the PC is reached through RustDesk, which does not forward the local microphone), open the dashboard through an HTTPS tunnel — Tailscale Serve (recommended; active on this PC at `https://tba-server.tail8ac87b.ts.net` → `127.0.0.1:8765`) or a Cloudflare Tunnel — and use the mobile-first voice console at `/remote` (`remote.html`) or the compact overlay widget at `/overlay` (`overlay.html`). On the MacBook two native `WKWebView` apps share `macos/config.json` (source in `macos/`): `GPT-Live.app` opens `/remote` in a 520×900 window, and `GPT-Live Overlay.app` sits at login as a 100×100 always-on-top galaxy orb with auto-listen VAD, optional wake word, streaming auto-hiding text, orange/cyan voice equalizer ring, drag/resize bridge, microphone recovery buttons and timestamped chat. `just dash autostart` starts the PC server hidden at Windows logon. Full setup, security and troubleshooting: [docs/remote-access.md](../../docs/remote-access.md).

Overlay-specific details:

- `GET /overlay` serves `overlay.html` (auth-gated like `/` and `/remote`; login keeps `/overlay` as the post-unlock destination). It is self-contained (no external URLs) and speaks to the native host through `window.webkit.messageHandlers.overlay` messages: `{type:"resize", width, height}`, `{type:"drag", dx, dy}`, `{type:"dragEnd"}`, `{type:"hide"}`, `{type:"openMicSettings"}`.
- **Left/right orb controls:** hovering reveals the dropdown chevron on the right and a mute/listen mic toggle on the left (mirrors the chevron; toggles Auto listen, persists in localStorage, releases/restarts the mic and stays visible while muted).
- **Auto listen** uses a Web Audio analyser ticking every 50 ms (adaptive noise floor, starts on the first loud tick so the first word is not clipped, 750 ms silence end, 20 s max, ignores <0.28 s, records at 128 kbps) and reuses one persistent mic stream. **Wake word** (optional) filters locally: every utterance is first sent to `POST /api/remote/transcribe` (local Whisper, no live-run requirement, no ask); utterances without the trigger phrase (default “hey live”, case/punctuation tolerant) are ignored, the phrase is stripped and a bare wake phrase arms an 8 s follow-up window. The resulting command — and any utterance in auto-listen mode without a wake word — is checked by the overlay's **zero-turn local command router** before any network ask: `mute`/`stop listening`, `unmute`/`start listening`, `clear chat`, `close popup`, `hide overlay`, `stop talking`/`shush`, `stop session`. Other commands call `POST /api/ask` with `"from":"remote"` (auto mode starts a live session if needed, now using the same transcribe → local-command → ask path instead of `/api/remote/voice`). VAD pauses while busy/awaiting/speaking and for 0.9 s after playback; hiding the overlay, muting, or toggling Auto listen off releases the mic.
- **Live partial text + streaming bubble:** while the live loop streams a model round, `GET /api/remote/replies` includes `partial` (from `<run>/partial.txt`, fresh within 15 s); the overlay shows it live in the popup with status **Streaming** and resets to “You: …” if that round becomes a tool call. When the final `reply` arrives it streams into the compact bubble (36 ticks × 10 ms ≈ 0.36 s max) that stays while audio plays and auto-hides 2.8 s after text+audio finish; the popup header has a small **×** to dismiss it immediately (stops streaming, clears text/error, returns to 100×100, resets on the next message). All notices auto-hide: errors, offline and locked notices after 5 s (`NOTICE_LINGER_MS`), and the wake-word hint after 5 s; the panel `#msg` clears with them. Mic error popups show Allow microphone/Mic settings for 5 s while background 3.5 s retries stay silent (no re-showing on every failure; explicit retry/toggle re-shows). The dropdown view renders timestamps (`time` for live items, `at` from `/api/remote/replies` for history). Reply polling is 100 ms while awaiting, 2 s otherwise; session-start polling is 150 ms; state poll is 2 s. **Clear** in the footer empties the conversation and remembers the run's reply `total` so old messages are not re-added; new replies appear normally.
- **Single audio output:** remote questions (`from:"remote"` from `/api/remote/voice` or overlay `/api/ask`) are synthesized to `speech-N.wav` and logged as a `reply` immediately, but `local_live._say` skips `play_fn` on the PC, so only the overlay/remote client plays the audio (no PC+Mac double reply, and no wait for PC speaker playback before the overlay receives the WAV). Local dashboard questions still play on the PC.
- The panel, text bubble and controls use the orb's theme: warm black glass, ember glow, faint stardust specks, orange accents and a single-row footer. The orb is a 64 px black/orange galaxy built from layered CSS (nebula, two swirls, accretion ring, twinkling star and dust layers, core, spark, parallax); the surrounding 100×100 Canvas draws an animated dashed border plus 40 radial equalizer bars from the input analyser (orange) and playback `AnalyserNode` (cyan) while the session is live/listening/recording/speaking.
- Microphone failures show **Allow microphone** (re-runs `getUserMedia` from the click), **Mic settings** (opens System Settings → Privacy & Security → Microphone), and clickable error text; the popup auto-hides after 5 s while auto listen retries every 3.5 s silently. After rebuilding an ad-hoc signed app, macOS may keep a stale TCC grant (`...not allowed by the user agent or the platform...`); run `bash macos/reset-mic-permission.sh` (or `tccutil reset Microphone com.pmb2.gpt-live-overlay`), relaunch and Allow.
- **Windows silence / no duplicates:** `server.py` and the screen-agent use `CREATE_NO_WINDOW` for every console child (live session, ffmpeg, SAPI PowerShell, tts_cli serve, Chatterbox worker, screen helper, pi `cmd.exe` agents, Whisper fallback, taskkill, Tailscale status). `SessionManager` persists the session pid/run in `.data/session.json` and adopts it after an in-place reload/restart, so `/api/session/start` returns 409 and the overlay attaches instead of spawning a second agent/terminal. `faster-whisper` (optional, installed in the agent venv with `nvidia-cublas-cu12` + `nvidia-cudnn-cu12` for CUDA) keeps Whisper warm in the preview/STT worker: auto mode loads `large-v3-turbo` float16 on CUDA (`int8_float16` fallback, then CPU `small` int8), with `beam_size=5`, `best_of=5`, VAD on and `condition_on_previous_text=False`; measured 0.19 s STT / 0.30 s total including ffmpeg for a 7.88 s clip vs ~0.62-0.78 s warm with `base` CPU and ~4.3 s CLI. The dashboard server prewarms the worker (`tts_cli.py serve` `warm` command, preloading TTS and `faster-whisper`) in a background thread on startup unless `GPT_LIVE_NO_PREWARM=1`; first inference after worker start measured 0.90 s. On the agent side, `OmniRouteClient` pools one `httpx.AsyncClient` keep-alive connection, streams SSE content/tool-call deltas (`OMNIROUTE_REASONING_EFFORT=low|minimal` optionally trims thinking), and `SpeechPipeline` synthesizes completed sentences while the model is still generating, joining them into the normal `speech-N.wav` (fallback: synthesize the full text once).

- **Microphone on the local device:** `/remote` records with `MediaRecorder` (webm/ogg/mp4), uploads raw audio to `POST /api/remote/voice`, where ffmpeg converts it to 16 kHz mono WAV and the screen-agent venv's local Whisper transcribes it. The transcript is queued as a `control.jsonl` ask with `"from":"remote"`.
- **Replies on the local device:** the page polls `/api/remote/replies` for `reply` events with `audio_url`, fetches `/api/audio?run=…&file=speech-N.wav`, decodes it with Web Audio (unlocked on the first tap) and plays it; every bubble also has a **Replay** button. If the browser blocks autoplay, Replay works on the next tap.
- **Session control:** the page shows the state pill, live model, masked run id and voice engine, with **Start session** (`POST /api/session/start` using saved settings) and **Stop**. The talk orb is enabled only while a dashboard-started session is live. A **Full dashboard ↗** link opens `/`.
- **Token auth (optional, off when no token exists):** `just remote token` writes `../screen-agent/.data/dashboard-token.txt` (or set `DASHBOARD_TOKEN`, which wins). The server reads it on every request. When set, all pages and `/api/*` routes require the token via `Authorization: Bearer`, `X-Dashboard-Token`, `?token=` or the HttpOnly `gpt_live_token` cookie (30 days); `/` and `/remote` show an inline **Unlock** page, and a valid `?token=` sets the cookie and redirects to a clean URL. `POST /api/auth {"token":…}` sets the same cookie. `GET /api/health` stays open (`{ok:true, app:"gpt-live-dashboard"}`) so the desktop launcher keeps working with auth enabled. Rotate with `just remote rotate`.
- **Limits:** remote recordings are capped at 12 MB and 60 seconds (0.25 s minimum), transcripts at 1000 characters; temp files in `.data/remote/` are removed after transcription. `/api/audio` only serves `speech-N.wav` from a known run folder. ffmpeg must be on `PATH` (this PC has 8.1).
- The same persistent `tts_cli.py serve` worker that synthesizes previews also handles `transcribe` requests for remote voice (serialized with previews).

## Command deck

The deck sits above the board and stays visible with or without a run. It has three parts: **run and ask** on the left (prompt bar with Send, quick commands, Start/Stop, session info, log-tail link, target/minutes/voice/agent-mode settings), **models** on the right (OmniRoute status and refresh, live/backend/agent model pickers), and a full-width **Voice & speech** strip below (engine, voice, speed, Preview voice, Upload WAV, audio player and availability summary). In the layout every panel keeps its collapse chevron; the sidebar highlights the section in view.

**Voice & speech.** Engine options are **Auto · best available**, **Chatterbox Turbo**, **Kokoro 82M**, **Piper** and **System · Windows SAPI**. Choosing an engine reloads the Voice dropdown from `/api/tts/voices?engine=...` and saves the engine plus a valid default voice (`af_heart` for Kokoro, the built-in Turbo voice for Chatterbox, the system default for SAPI). Voices are grouped by engine and source:

- **Chatterbox Turbo** — `Built-in Turbo voice`, the four included reference clips (`Atlas`, `Echo`, `Emma`, `Nova`) and any clips in `../screen-agent/.data/voices/` (`Your voices`). Upload a 5–120 s 16-bit PCM WAV with **Upload WAV** to add a voice: the server checks RIFF/WAVE, channels, bit depth, sample rate and duration, stores it atomically under `.data/voices/<name>.wav`, lists it and selects it. If the current engine was Kokoro/SAPI/Piper, uploading switches the engine to Chatterbox so the cloned voice is used immediately.
- **Kokoro 82M** — 54 voices (`af_heart`, `am_michael`, `bf_emma`, …), labelled with accent and gender.
- **System · Windows SAPI** — `System default voice` plus installed voices (queried once from `System.Speech` and cached five minutes).
- **Piper** — `.onnx` voices in `.data/models/piper/` when the optional `piper` CLI is installed.
- **Auto** — built-in Turbo voice, Chatterbox reference clips and all 54 Kokoro voices. A selected Kokoro voice routes `auto` to Kokoro first; a Chatterbox reference routes it to Chatterbox first; otherwise Auto tries Chatterbox → Kokoro → Piper → SAPI and falls back if an engine fails.

**Speed** is a 0.5×–2.0× slider shown live (`1.00×`); it applies to Kokoro/Piper/SAPI (Chatterbox Turbo speaks at its natural pace). **Preview voice** sends the current engine, voice and speed plus a short sentence to `POST /api/tts/preview`; the first Chatterbox preview loads the model (the message says so), later previews are warm. The resulting WAV plays in the inline audio control and the line below reports engine, voice, audio duration, synthesis time and any fallback. **Changes apply on the next turn** while a session is live — the screen agent reloads `settings.json` before each reply and emits a fresh `config` event when a TTS setting changes.

**OmniRoute status.** A green or red dot and `OmniRoute: N models` (or the error) show the last catalog check, refreshed on load, every 60 seconds through `/api/state`, and whenever **Refresh models** is pressed. The bearer key is read from `OMNIROUTE_API_KEY`, else `OPENAI_COMPATIBLE_API_KEY`, else the literal `local`. It is sent only in the `Authorization` header to the configured base URL and is never stored, returned by any endpoint, or printed.

**Models.** Live model and Backend model each have a grouped dropdown and an editable custom input. The groups are **Free routers** (free `auto/...` routers), **Free models**, **Local Ollama**, and **All models** (capped to the first 400 so the page stays fast; the currently selected id is always offered even when it is outside the cap). The optional **Agent model** input sets the model new pi agents start with. Empty means the same free OmniRoute model as this session in the local loop (in herdr on macOS, pi's own default). Changing a model, or blurring a typed model, saves through `POST /api/settings`; the row reports `Saved` (plus `— applies next turn` while a run is live) or the validation error. Open dropdowns and fields you are editing are not overwritten by the 3 second state poll.

**Session.** Target (default `display`), minutes (1 to 120), voice checkbox, agent mode (`pi` or `herdr`), and **Start session** / **Stop**. Starting writes the merged settings, picks Python from `apps/screen-agent/.venv/Scripts/python.exe` (Windows) or `.venv/bin/python`, falling back to `uv run --locked python`; if neither exists it returns a clear error. It runs from `apps/screen-agent`:

```
python agent.py live <target> <minutes> --agents <agent_mode> --fps <fps> --standby <standby>
```

No other flags are added; the agent reads the shared settings file for models, voice and provider. Output and errors are truncated into `apps/screen-agent/.data/dashboard-session.log` on each start. While a dashboard-started process is running, a second start returns HTTP 409. The row shows the pid, discovered run id or last message; on an error or exit a **View log tail** link shows the last 8 KB of the session log.

**Stop.** Appends `{"type":"stop"}` to the newest run whose event log changed within the last 20 seconds and whose last event is not already `stopped`. If the dashboard started the process, it waits up to 5 seconds for it to exit, then terminates and, if needed, kills it. With no live run the response reports `stopped: false`.

**Ask.** Type a message and press Enter or **Send**, or use the quick buttons `/explain`, `/changes`, `/next`. Text is trimmed and must be 1 to 1000 characters. It is appended to the chosen run's `control.jsonl` as `{"type":"ask","text":...,"from":"dashboard","at":epoch}`. The run is the one named in the request if it exists, else the pinned run (unless pinned to `latest`), else the newest run. With no run the server replies `No run yet. Start a session first.`

## Settings

`apps/screen-agent/.data/settings.json` is shared with the screen-agent. Missing keys use the defaults below; the environment fallbacks apply when a key is absent or empty in the file. `POST /api/settings` and `POST /api/session/start` validate the changed keys, merge them into the effective settings and atomically write the full object (temp file in the same folder, then replace). Unknown keys are ignored.

| Key | Default | Env fallback | Accepted values |
|---|---|---|---|
| `provider` | `omniroute` | — | 1 to 100 characters, no spaces |
| `base_url` | `http://127.0.0.1:20128/v1` | `OMNIROUTE_BASE_URL` | 1 to 500 characters, no spaces, starts with `http://` or `https://` |
| `live_model` | `auto/best-free` | `LIVE_MODEL` | 1 to 200 characters, no whitespace or control characters |
| `backend_model` | `auto/best-free` | `BACKEND_MODEL` | 1 to 200 characters, no whitespace or control characters |
| `agent_model` | `""` | `AGENT_MODEL` | string, trimmed, up to 200 characters, no control characters; empty is allowed |
| `agent_mode` | `pi` | — | `pi` or `herdr` |
| `target` | `display` | — | trimmed, 1 to 200 characters, no control characters |
| `minutes` | `120` | — | whole number 1 to 120 |
| `voice` | `true` | — | JSON boolean only |
| `fps` | `2` | — | number 0.1 to 4 |
| `standby` | `0` | — | whole number `0`, or 5 to 60 seconds |
| `tts_engine` | `auto` | `TTS_ENGINE` | `auto`, `chatterbox`, `kokoro`, `piper` or `sapi` |
| `tts_voice` | `""` | `TTS_VOICE` | trimmed string, up to 200 characters, no control characters; empty means engine default (built-in Turbo voice for Chatterbox, `af_heart` for Kokoro, system default for SAPI) |
| `tts_speed` | `1.0` | `TTS_SPEED` | number 0.5 to 2.0 |

Numbers reject booleans, strings, NaN and infinities. A bad `POST /api/settings` body returns HTTP 400 with `{"ok":false,"error":"..."}` and leaves the file untouched.

## HTTP API

All JSON responses set `Cache-Control: no-store`. Unknown `/api/*` routes return JSON 404.

| Method and path | What it does |
|---|---|
| `GET /` | The dashboard page (or the Unlock page when a token is configured and not presented) |
| `GET /remote` | Mobile-first remote voice console (`remote.html`; Unlock page when locked) |
| `GET /overlay` | Compact overlay widget page (`overlay.html`; Unlock page when locked) |
| `GET /api/health` | Unauthenticated `{ok:true, app:"gpt-live-dashboard"}` for the launcher |
| `POST /api/auth` | `{token}` → 200 + HttpOnly `gpt_live_token` cookie; 401 if wrong; `{ok:true, auth_required:false}` when auth is disabled |
| `GET /stream?run=<id\|latest>` | Server-sent events with one full snapshot per update. Unknown ids fall back to the newest run |
| `GET /api/state` | `{ok, settings, omni, session, runs, active_run, freefall, tts}`. `omni` is `{ok, base_url, model_count, error, checked_at}` from the 60 second catalog cache; `session` is `{running, pid, run_id, started_at, exit_code, message}`; `runs` is newest first; `freefall` is `{present}`; `tts` is `{available:{chatterbox,kokoro,piper,sapi}, engines:[...]}` from cheap file/CLI checks |
| `GET /api/models?refresh=1` | `{ok, base_url, models, error}`. Fetches `{base_url}/models` with the Bearer key (15 second timeout), caches the result (including errors) for 60 seconds per `base_url`. On error still HTTP 200 with `ok:false`, the error and the cached models or `[]` |
| `GET /api/session` | `{ok, running, pid, run_id, started_at, exit_code, message}` |
| `GET /api/session/log` | Extension: `{ok, path, text}` with the last 8 KB of `dashboard-session.log`, or `{ok:false, error}` when there is no log yet |
| `GET /api/tts/voices?engine=<auto\|chatterbox\|kokoro\|piper\|sapi>` | `{ok, engine, voices:[{id,label,group}], available}`. Unknown engines fall back to `auto`. SAPI voices are queried once and cached five minutes |
| `POST /api/settings` | JSON object of keys to change. Returns `{ok:true, settings}` or 400 `{ok:false, error}` |
| `POST /api/session/start` | Optional JSON `{target, minutes, voice, agent_mode, fps, standby, live_model, backend_model, agent_model, tts_engine, tts_voice, tts_speed}`. Validates and saves, spawns the agent, returns `{ok:true, pid, run_id}` (run id is `null` until the new run folder appears) or 400/409/500 errors |
| `POST /api/session/stop` | Returns `{ok:true, stopped, run_id, message}` after writing the stop request and stopping a dashboard-started process if needed |
| `POST /api/ask` | JSON `{text, run?}`. Returns `{ok:true, run}` or 400 `{ok:false, error}` |
| `POST /api/tts/preview` | Optional JSON `{engine?, voice?, speed?, text?}` (defaults from settings; text 1–300 chars). Uses a persistent `tts_cli.py serve` worker in the screen-agent venv (models stay loaded), writes `.data/preview/voice-preview.wav`, and returns `{ok, url, engine, voice, requested_engine, fallback_from, duration, gen_seconds, load_seconds, device, text}` or 400/502 errors |
| `GET /api/tts/preview.wav` | The last voice preview WAV (`audio/wav`, no-store); 404 JSON before the first preview |
| `POST /api/voices?name=<stem>` | Raw WAV body (Content-Type `audio/wav`, max 25 MB). Validates name (`[A-Za-z0-9][A-Za-z0-9 _.-]{0,48}`, not `default`), RIFF/WAVE, mono/stereo, 16-bit PCM, ≥8 kHz, 5–120 s; stores atomically at `.data/voices/<stem>.wav`; returns `{ok, voice:{id,label,group,duration,sample_rate,channels}}` or 400/413 |
| `POST /api/remote/voice?run=<id\|latest>` | Raw microphone audio (webm/ogg/mp4/mpeg/wav or octet-stream, ≤12 MB). ffmpeg → 16 kHz mono WAV, duration 0.25–60 s, local Whisper transcription, append remote ask. Returns `{ok, run, text, duration, stt_seconds, stt_model}`; errors 400/409/413/422/502/503 |
| `POST /api/remote/transcribe` | Same upload/decode/duration/local Whisper path as `/api/remote/voice`, but no live-run requirement and nothing is queued. Returns `{ok, text, duration, stt_seconds, stt_model}`; used by the overlay's wake-word check. Errors 400/413/422/502/503 |
| `GET /api/remote/replies?run=<id\|latest>` | `{ok, run, total, partial, replies:[{t,at,text,audio_file,audio_url,audio_samples,tts_engine,tts_voice}]}` from the run's `reply` events (`total` counts reply events in the log tail; `partial` is in-flight streamed model text from `partial.txt` when mtime is ≤15 s old; `replies` is the last 30); `at` is the wall-clock epoch derived from the timestamp-named run folder + event `t`; `audio_url` is `/api/audio?run=…&file=speech-N.wav&v=<mtime>` when that WAV exists |
| `GET /api/audio?run=<id>&file=speech-N.wav` | Reply WAV (`audio/wav`, no-store); only `speech-N.wav` from a known run folder (400 invalid, 404 missing) |

`GET /api/models` returns models as `{id, name, provider, free, auto, vision, tools, context, price}`:

- `auto` is true for ids starting with `auto/`.
- `free` is true when the id contains `:free` (case-insensitive), both `pricing.prompt` and `pricing.completion` are present and equal `0` or `"0"`, or the id is `auto/best-free` or `auto/coding:free`. For `auto/...` ids it is also true when the id contains `free`.
- `vision` is true when `input_modalities` includes `image` (including under `architecture`) or `capabilities.vision` is truthy.
- `tools` comes from `capabilities.tool_calling`; `context` from `context_length`; `price` is the raw `pricing` object or `null`; `provider` falls back to the id prefix, or `omniroute` for routers; `name` falls back to the id.
- Results are sorted: free auto routers, free models, local Ollama (`provider` or id mentions ollama), then the rest, alphabetically within each group. Duplicate ids are dropped.

`freefall.present` is true when `%LOCALAPPDATA%\Programs\Freefall\freefall-app.exe` exists on Windows or `freefall` is on `PATH`. The check is best effort.

## `control.jsonl`

Each run folder can hold a `control.jsonl`; the dashboard appends one JSON object per line, UTF-8, flushed to disk:

- `{"type":"ask","text":"...","from":"dashboard","at":1712345678.123}` for every accepted dashboard ask.
- `{"type":"ask","text":"...","from":"remote","at":1712345678.456}` for every accepted remote voice question (transcribed on the PC).
- `{"type":"stop"}` for a stop request.

The dashboard only writes to the shared `settings.json`, a scanned run's `control.jsonl`, `dashboard-session.log`, `dashboard.json` (server state), `preview/voice-preview.wav`, `tts-preview.log`, uploaded `voices/*.wav`, temporary `remote/input-*` files (deleted after transcription), the token file `dashboard-token.txt` (via `just remote token`, not the server) and the screen-agent's `tts-worker.log` under `apps/screen-agent/.data/`. Run ids from requests are checked against the scanned run folders before use, so ids such as `../../etc` are ignored and fall back to a known run.

## What it shows

| Panel | Content |
|---|---|
| Command deck | OmniRoute status and refresh, model pickers, voice engine/voice/speed/preview/upload, session start/stop, ask controls and settings (see above) |
| Top bar | Animated state orb (live pulses green, standby blue, stalled/failed red, closed/ready grey), state pill, clock, activity label, one lamp each for the person, live model, backend model and tools, replay badge and run selector |
| Last 90 seconds | Who was active and when, one lane per actor. Hover a block for its text |
| Session | Live model, start time, time limit, screen frames sent, audio received, share of GPT-Live's context window in use; on a local free loop run, also the billing note |
| Modes | Agent mode (herdr or pi), delegation type, voice or typed input, share target, provider, whether the loop is local and the configured voice engine/voice/speed (local loop runs), backend tools |
| Response times | Voice reply (a lower bound), backend delegation and tool run: last, average, longest and recent values |
| Event stream | Newest events. Transcript deltas are joined into lines of speech. A backend response shows what the backend wrote, or the tool it asked for with its arguments, followed by its tokens and cost. A Server row shows the model that started a response and the text it wrote |
| Cost | Total, split into GPT-Live and backend, and the rate per minute |
| Reasoning model | Backend model, effort, responses and token counts |
| Agents | Every agent the tools reported: name, kind (pi, terminal, claude, codex), a `voice` tag on the ones started by voice, and the last status. Agents started by voice also show their last message and cost when a tool reported one |
| Events by type | A count of every event name, including raw server events |
| Tools | Every tool under its own title, as a TypeScript function definition in a code block with its parameters and return type: GPT-Live's built-in `delegate` first, then the backend model's tools, then the named return types. Hover a name or a parameter for its description. OpenAI does not document `delegate`'s arguments, and the section says so |
| Tool calls | Each call the backend made: time, tool, arguments, result and how long it took |

The event stream shows whole messages and wraps them onto as many lines as they need. An agent that was deleted leaves the Agents panel. Its call stays in Tool calls. With no run yet, the message covers only the main board, so the top bar and Command deck stay usable.

`standby` means GPT-Live is paused and waiting for speech. `stalled` means the run has no close event and has gone quiet: 15 seconds for runs that log `stats`, 5 minutes for older runs.

Click a section's title to collapse or expand it. The choice is kept for the next visit. The layout is responsive: three board columns on wide screens, two below 1320 px, one below 900 px; the sidebar becomes a compact scrollable top bar below 1080 px; no horizontal page overflow at phone widths. `icon.svg` is the tab icon and sidebar brand mark (`icon.ico` is the Windows shortcut icon).

## How the numbers are worked out

**Cost.** Prices live in one table at the top of `fold.py`.

- GPT-Live per minute: $0.05 active audio, $0.07 active audio and video, $0.02 standby. The Cost panel says which one is being billed right now, and lists active and standby time with their own cost. A session only goes to standby when it was started with `--standby`.
- With a `config` event whose `local_loop` is true (the Windows fork's free GPT-Live loop), GPT-Live bills nothing: live, audio, video and standby are 0, `billing` is `null`, the active and standby rates show 0, and the total is the backend only. Billed seconds stay as reported.
- Backend, per response: (input - cached - cache write) at the input price, cached at the cached price, cache write at the cache write price, output at the output price.
- Backend models whose name contains `:free` (case-insensitive) or starts with `auto/` are priced at zero, so they count as priced and add $0. Other models use the price table; a model that is not in the table shows "price unknown" and is left out of the total. Nothing is guessed.
- Billed time comes from the server: `session.usage.updated` about every 15 seconds, counted on from there at the current rate while the run is live, then the final figure in `session.closed`. The server counts active time in real seconds and standby at 0.4 of real time, which is the standby price over the audio price. Measured in run `20261221-114117`: 28.5 seconds of standby came back as `paused_seconds` 11. The fold turns it back into real seconds and prices those at $0.02 a minute.

**Response times.**

- Voice reply: last transcribed word from the person to the model's first word. The API sends no end of speech event and the person's transcript can trail the audio, so this is a lower bound. Short turns can read near zero.
- Backend delegation: `session.delegation.created` to the final backend response. A response that asked for a tool is not final. Responses are paired with their delegation by id. Runs without ids pair each response with the oldest delegation still waiting.
- Tool run: `tool_call` to `tool`. Runs recorded before `tool_call` existed have no tool durations.

## Events it reads

One JSON object per line: `{"t": seconds, "event": name, ...}`.

| Event | Used for |
|---|---|
| `config` | Modes, provider, `local_loop`, `tts_engine`/`tts_voice`/`tts_speed`, backend model and effort, time limit, start time, and `tool_specs` with `types` for the Tools section. Older runs lack it, and those panels say so |
| `session.started`, `session.closed`, `stopped`, `error` | Run state, billed time |
| `session.input_transcript.delta`, `session.output_transcript.delta` | Speech lines, lamps, voice reply time |
| `session.delegation.created` {id}, `response.completed` or `response.done` {usage, delegation, text, calls[{name, arguments}]} | Delegation time, tokens, backend cost, and what the backend wrote or asked for. Runs recorded before 21 Dec 2026 lack `text` and `calls` and show `backend response` |
| `session.usage.updated` | Billed seconds while live, context window use |
| `session.paused`, `session.resumed` | Standby: the state pill, which rate is billed, stream lines |
| `tool_call`, `tool` | Tools table, tool time, agents |
| `agent_update` | Agents. Its status is the outcome of the work: finished, failed or needs input |
| `stats` | Frames sent, audio received, stall detection |
| `raw` {type, detail} | Event counts and the stream. A burst is joined into one stream row, `response.event:<type>` is shown as `<type>`, and an event with a `detail` gets its own line in that row. The other steps of a backend response are counted but not shown. Runs recorded before 21 Dec 2026 have no `detail` |

Any other event is counted and shown in the stream as it is. Local-loop runs also emit `reply` (with `tts_engine`/`tts_voice` when audio was written), `control_ask`, `control_error`, `model_error`, `audio_error` and `stt_error`; these are counted and shown like any other event.

## Layout

| File | Purpose |
|---|---|
| `fold.py` | Turns events into the state the page shows, including free and local-loop pricing and voice-engine config. No file access and no clock, so it is unit tested |
| `server.py` | Finds runs, tails the newest log, sends one full snapshot per update over server-sent events, serves the `/api/*` control endpoints (settings, models, session, ask, log tail, voices, voice upload, TTS preview, remote voice/transcribe/replies/audio, auth), token gate/cookies/login page (including `/overlay`), ffmpeg conversion, persistent preview/STT worker, writes `dashboard.json`, opens app windows, and replays recorded runs. Standard library only, including `urllib.request` for OmniRoute |
| `index.html` | The redesigned responsive page: sidebar, top bar with state orb, Command deck (models, session, voice), board of all panels; sidebar link to `/remote`. No build step, no external requests; icon and small UI glyphs are inline |
| `remote.html` | Mobile-first remote voice console: push-to-talk MediaRecorder upload, live transcript/reply bubbles, Web Audio reply playback with Replay, Start/Stop session, auth overlay |
| `overlay.html` | Compact overlay widget: animated black/orange galaxy orb, auto-listen VAD, optional wake word, streaming auto-hiding text bubble, orange/cyan Canvas equalizer ring, timestamps in expanded chat, drag/resize/hide/mic-settings host bridge, microphone recovery buttons |
| `launcher.py` | Desktop launcher: starts/checks the background server (`/api/health`), opens the chromeless Edge/Chrome app window, `--status`, `--stop` |
| `remote.py` | Remote access helper: token create/rotate, Tailscale detection, shareable remote URLs and tunnel hints |
| `icon.svg` / `icon.png` / `icon.ico` | App artwork for the page, docs and Windows shortcut |
| `fixtures/` | Three real runs with home folder paths removed. `standby-run.jsonl` is a short run with standby on. `herdr-voice-agent.jsonl` is a herdr mode run with every current event and feeds `just dash sample`. `recorded-voice-agents.jsonl` is an older pi mode run without a config event |
| `tests/` | 120 offline tests. Control API tests use a fake OmniRoute HTTP server, a fake process, a stub TTS/STT worker and patched audio conversion, so they need no network, no agent, no GPU and no API key |

A replay writes a temporary copy under `.data/replays/` and removes it on exit.
