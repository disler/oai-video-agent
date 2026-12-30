# Windows and free OmniRoute models

This document covers the `feat/windows-free-models` branch of
[`disler/oai-video-agent`](https://github.com/disler/oai-video-agent): running the
screen agent on Windows 10/11 with **no OpenAI or ElevenLabs key**, all model
calls routed through a local [OmniRoute](https://github.com/omniroute/omniroute)
gateway (`http://127.0.0.1:20128/v1`) on free models, and a dashboard that is
also the control surface for models, sessions and questions.

The upstream GPT-Live WebRTC path is still in the tree and unchanged for
macOS/Linux. On Windows, or whenever `provider` is `omniroute`, the app picks a
separate local loop instead. See also:

- [`apps/dashboard/README.md`](../apps/dashboard/README.md) — dashboard panels, Control panel and HTTP API
- [`apps/steer/README-windows.md`](../apps/steer/README-windows.md) — Windows desktop helper
- [`docs/upstream-workflow.md`](upstream-workflow.md) — keeping this branch rebased on upstream
- [`docs/skydive-alternatives-review.md`](skydive-alternatives-review.md) — how Freefall, LocalDive, Windows-MCP and others compare

---

## 1. What changed from upstream

| Area | Upstream | This branch |
|---|---|---|
| Live session | GPT-Live 1.2 over WebRTC (paid) | `local_live.py`: one OpenAI-compatible model over `/v1/chat/completions` (free OmniRoute by default) |
| Backend model | Separate Responses-API model (`gpt-6.3-astra`) | Same local-loop model handles vision, chat and tool calls |
| Agent mode | `herdr` panes (macOS) | `pi` processes are the default (`--agents pi` on `agent.py`, and `pi` is the default agent slot in the Windows `just` recipes); herdr code is kept for macOS |
| Screen capture | Swift `screen.swift` (ScreenCaptureKit) | `screen_windows.py`: Pillow `ImageGrab` JPEG stream with 4-byte length prefix |
| Voice | GPT-Live audio / ElevenLabs files | Windows SAPI TTS (`System.Speech` → WAV → `winsound`) and local Whisper STT |
| Agent on-screen control | Swift `steer` CLI | `apps/steer/steer_windows.py` (`STEER_CLI` is set automatically for pi child processes) |
| Dashboard | Display-only viewer | Viewer **and** control surface: model pickers, settings, start/stop session, ask, log tail |
| Settings | `.env` / constants | `apps/screen-agent/.data/settings.json` shared by agent and dashboard, hot-reloaded before every turn |
| Events | `events.jsonl` | Same schema and ordering; additive `reply`, `model_error`, `audio_error`, `stt_error`, `control_ask`, `control_error` |

The upstream WebRTC code (`live.py`, `media.py` capture, `herdr_mode.py`, Swift
helpers) is still present. Set `LOCAL_LOOP=0` with `provider: "openai"` and an
`OPENAI_API_KEY` on macOS/Linux to use it.

---

## 2. Architecture

```
                         text / mic + Whisper STT            dashboard (browser)
                                      │                              │
                                      ▼                              ▼
  screen (Pillow ImageGrab) ──► LocalLive (local_live.py) ◄── control.jsonl  (ask / stop)
                                      │                              ▲
                                      │  POST /v1/chat/completions   │
                                      ▼                              │
                             OmniRoute 127.0.0.1:20128 ◄── settings.json (hot reload)
                                      │
                    ┌─────────────────┴─────────────────┐
                    ▼                                   ▼
          vision + text reply                  tool calls (save_note,
                    │                           create_agent, steer_agent, …)
                    ▼                                   │
          SAPI TTS → speech-N.wav → winsound             ▼
                    │                           pi --mode rpc processes
                    ▼                           (agents/<name>/ work + events)
             events.jsonl  ──► terminal console + dashboard fold/index
```

One turn (`LocalLive._answer`, `apps/screen-agent/local_live.py`):

1. Reload `settings.json`; if the model, base URL or agent model changed, apply
   it and log a **full** `config` event so the dashboard fold replaces its state.
2. Log `prompt`, `session.input_transcript.delta`, capture one screen frame,
   resize to fit 1280×720 JPEG and log `session.delegation.created`.
3. Send history + `local-system-prompt.md` + the current screen (and the
   previous screen when it helps answer "what changed") plus the tool specs to
   OmniRoute.
4. If the model asks for tools, log `tool_call` **before** `response.completed`,
   run the tool (errors are returned to the model as `{"error": "..."}`, never
   crash the turn), append the `tool` result, and loop up to
   `LOCAL_MAX_TOOL_ROUNDS` (6) times.
5. Log `response.completed`, stream the reply text through the console, synthesize
   and play it when voice is on, and log `reply`.
6. `agent_update` events from pi agents are spoken/queued between turns.

### Files added or changed for Windows/free models

| File | Purpose |
|---|---|
| `apps/screen-agent/settings.py` | Defaults, `.env` loader, `load_settings`, `api_key`, `use_local_loop` |
| `apps/screen-agent/local_live.py` | `LocalLive`, `OmniRouteClient`, `normalize_response`, `to_chat_tools`, `encode_frame` |
| `apps/screen-agent/local_speech.py` | SAPI `synthesize`, `play_audio`, `transcribe_file` (Whisper / faster-whisper), `Microphone` VAD |
| `apps/screen-agent/screen_windows.py` | Length-prefixed JPEG screen stream for `media.Feed` on Windows |
| `apps/screen-agent/agent.py` | Local-loop `watch`/`talk`, typed+dashboard questions, Windows window list, slash commands |
| `apps/screen-agent/media.py` | Windows capture via Pillow; `Feed` uses `screen_windows.py` on Windows |
| `apps/screen-agent/pi_mode.py` | `cmd.exe` wrapper for `pi.CMD`, process groups, `taskkill` tree stop, `STEER_CLI` |
| `apps/screen-agent/console.py` | Forces UTF-8 on redirected streams and falls back to ASCII instead of raising |
| `apps/screen-agent/speak.py`, `transcribe.py` | Fall back to local speech when `ELEVENLABS_API_KEY` is not set |
| `prompt_engineering/live-agent/local-system-prompt.md` | System prompt for the local loop |
| `apps/steer/steer_windows.py` | Windows desktop automation CLI for pi agents |
| `apps/dashboard/{server.py,fold.py,index.html}` | Control API, settings persistence, OmniRoute catalog, live controls, free-model pricing |
| `apps/screen-agent/tests/test_local_live.py` | Offline tests for settings, protocol, client, session, speech, platform |

---

## 3. Quick start on Windows

### Prerequisites

- Windows 10 or 11, unlocked interactive desktop
- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 for the app)
- [just](https://just.systems) 1.60+ (`winget install Casey.Just`)
- [pi](https://github.com/earendil-works/pi) 1.x on `PATH` (`pi --version`)
- [OmniRoute](https://github.com/omniroute/omniroute) running locally on
  `127.0.0.1:20128` with free models available
- Optional: `openai-whisper` (`pip install openai-whisper`) for speech input;
  SAPI text-to-speech is part of Windows

### Install

```powershell
cd C:\Users\TBA\Projects\oai-video-agent
copy .env.example .env
just install                 # uv sync --locked into apps/screen-agent/.venv
just check                   # agent + dashboard offline tests
```

Set the OmniRoute bearer token in your environment (this machine already
exports `OPENAI_COMPATIBLE_API_KEY`):

```powershell
# either variable works; OMNIROUTE_API_KEY wins if both are set
$env:OMNIROUTE_API_KEY = "local"          # or the token OmniRoute requires
```

`api_key()` falls back to `OPENAI_COMPATIBLE_API_KEY`, then to the literal
`local`. Keys are never written to `settings.json`, logged, or returned by the
dashboard.

Create the shared settings file (or let the dashboard create/update it on first
save):

```json
{
  "provider": "omniroute",
  "base_url": "http://127.0.0.1:20128/v1",
  "live_model": "auto/best-free",
  "backend_model": "auto/best-free",
  "agent_model": "",
  "agent_mode": "pi",
  "target": "display",
  "minutes": 120,
  "voice": true,
  "fps": 2,
  "standby": 0
}
```

It lives at `apps/screen-agent/.data/settings.json` (gitignored).

### Run

```powershell
# Dashboard first (opens http://127.0.0.1:8765), then press Start session in Control
just dash

# Or from a terminal:
just agent live display 20 pi --fps 1  # voice loop: mic + local TTS, pi agents (options after the three names)
just agent watch display               # typed questions only, no microphone
just agent windows                     # list visible top-level windows (id + title)
just agent reset                       # clear agent work folders (add --force while live)

# Speech files without ElevenLabs:
just speech tts "Hello from the screen agent" .\hello.wav
just speech stt .\hello.wav .\hello.txt
```

`just agent live` starts with voice enabled when `voice` is true in settings
(`live` is voice; `watch` is typed-only). On Windows `just` recipes run through
PowerShell; see section 10 for the commands that remain macOS-only.

---

## 4. Settings and environment variables

### `apps/screen-agent/.data/settings.json`

Both the agent and dashboard use the same schema and defaults. The dashboard
validates and writes the full object atomically; the agent reloads the file at
the start of every turn.

| Key | Default | Env override | Notes |
|---|---|---|---|
| `provider` | `omniroute` | — | `omniroute` or `openai`; selects the loop (see `LOCAL_LOOP`) |
| `base_url` | `http://127.0.0.1:20128/v1` | `OMNIROUTE_BASE_URL` | Any OpenAI-compatible base URL; no trailing slash needed |
| `live_model` | `auto/best-free` | `LIVE_MODEL` | Effective model of the local loop (vision + tools + chat) |
| `backend_model` | `auto/best-free` | `BACKEND_MODEL` | Fallback if `live_model` is empty; also shown in the dashboard |
| `agent_model` | `""` (empty) | `AGENT_MODEL` | Model for new pi agents. Empty = same model as the session in the local loop |
| `agent_mode` | `pi` | — | `pi` or `herdr` (herdr is macOS-only) |
| `target` | `display` | — | Local loop captures the main display only |
| `minutes` | `120` | — | Session time limit, 1–120 |
| `voice` | `true` | — | TTS playback + microphone for `live`; dashboard checkbox |
| `fps` | `2` | — | Recorded in `config` (frames are captured per question) |
| `standby` | `0` | — | Recorded in `config`; the local loop does not pause (no continuous stream) |

Validation in the dashboard: `provider` 1–100 chars without spaces; `base_url`
starts with `http://` or `https://`; model ids up to 200 chars without
whitespace/control characters; `minutes` 1–120; `fps` 0.1–4; `standby` 0 or
5–60; `voice` must be a JSON boolean.

**Precedence:** agent: defaults → `settings.json` → environment variables
(`OMNIROUTE_BASE_URL`, `LIVE_MODEL`, `BACKEND_MODEL`, `AGENT_MODEL`). Dashboard:
defaults → file → environment fallback for keys absent or empty in the file. If
you want the dashboard to own model choice, leave those four variables unset
(the shipped `.env` comments them out on purpose).

**Hot reload:** changing `live_model`, `agent_model` or `base_url` while a
session runs applies before the next question and emits a new full `config`
event. `target`, `voice`, `minutes`, `fps` and `standby` are fixed at session
start; restart the session to change them. `agent_model` only affects pi agents
started afterwards — existing agents keep the model they were started with.

### Environment variables

| Variable | Default | Used by |
|---|---|---|
| `OMNIROUTE_API_KEY` / `OPENAI_COMPATIBLE_API_KEY` | `local` | Bearer token sent to OmniRoute (`api_key()`) |
| `OMNIROUTE_BASE_URL` | `http://127.0.0.1:20128/v1` | Settings override / dashboard env fallback |
| `LIVE_MODEL`, `BACKEND_MODEL`, `AGENT_MODEL` | see table above | Settings overrides |
| `LOCAL_LOOP` | auto (`1` on Windows or `provider=omniroute`) | `0`/`false`/`no`/`off` forces the WebRTC path; any other non-empty value forces the local loop |
| `OMNIROUTE_TIMEOUT` | `120` | Per-request timeout (seconds) for `/chat/completions` |
| `LOCAL_MAX_TOOL_ROUNDS` | `6` | Tool-call rounds per question |
| `LOCAL_MAX_TOKENS` | `1600` | `max_tokens` sent to the model |
| `WHISPER_MODEL` | `base` | `tiny` / `base` / `small` (downloaded on first use) |
| `SAPI_VOICE` | system default | SAPI voice name, e.g. `Microsoft Zira Desktop` |
| `SAPI_RATE` | `1` | SAPI rate, −10..10 |
| `MIC_THRESHOLD` | `350` | RMS threshold for microphone speech detection |
| `PI_AGENT_MODEL` / `PI_AGENT_PROVIDER` | set by the local loop | Passed to each new pi process (`--model` / `--provider`); can also be set for herdr on macOS |
| `OPENAI_API_KEY`, `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`, `MINI_HOST` | unset | Upstream GPT-Live/WebRTC and ElevenLabs paths only |

`.env` in the repository root is loaded by `just` (which sets `dotenv-override := true`) and by `settings.load_dotenv`
(which only fills variables not already set in the environment). Keep model
variables commented out in `.env` if you want the dashboard to control them.

---

## 5. Free models through OmniRoute

OmniRoute exposes an OpenAI-compatible API at `{base_url}/models` and
`{base_url}/chat/completions`. The local loop sends the bearer token from
`api_key()` and calls the Chat Completions endpoint with `tools` and a
multimodal user message:

```json
{
  "model": "auto/best-free",
  "messages": [
    {"role": "system", "content": "..."},
    {"role": "user", "content": [
      {"type": "text", "text": "Current screen:\n\nWhat is on screen?"},
      {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,..."}}
    ]}
  ],
  "tools": [{"type": "function", "function": {"name": "save_note", "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}}],
  "tool_choice": "auto",
  "max_tokens": 1600
}
```

A model must accept image content parts and OpenAI function tools for the loop
to work. On 2026-12-30 these were probed through the local gateway:

| Model | Result |
|---|---|
| `auto/best-free` | **Default.** Vision, tools and chat work; ~2–6 s per turn; `$0` usage |
| `auto/vision` | Vision works (~6 s in probe); used for live model switching in the end-to-end test |
| `openrouter/openrouter/free` | Vision worked (~2 s), then returned `HTTP 404 ... reset after 2m` on a later turn; useful fallback, free upstreams can be rate-limited |
| `openrouter/z-ai/glm-5.3-flash` | `HTTP 402` (paid upstream) |
| `opencode-zen/mimo-v2.6-flash-free` | `HTTP 429` |
| `auto/coding:free` | Vision request timed out |

Tips for choosing free models:

- Prefer the `auto/...` routers (`Free routers` group in the dashboard) — they
  route around individual free-provider cooldowns.
- The dashboard's **Models** row lets you switch models per turn without
  restarting; the next turn logs a fresh `config` event with the new
  `live_model`.
- If a model is slow or fails, `OmniRouteClient.chat` raises `ModelCallError`
  (HTTP errors, network errors, non-JSON, timeout). `LocalLive` logs a
  `model_error` event and answers with "Sorry, the model request failed: …" so
  the session stays alive. Switch models in the dashboard and ask again.
- Tool arguments are parsed strictly: `save_note` expects `{"text": "..."}`;
  unknown tools, malformed JSON, non-object arguments or failing agent tools
  are returned to the model as `{"error": "TypeError: ..."}` / `KeyError` etc.
  and logged as `tool` results instead of crashing the turn.
- The `openrouter` provider is still pi's own default outside the local loop;
  inside the local loop `AGENT_MODEL` / `agent_model` (empty = session model)
  is exported to pi as `PI_AGENT_MODEL` with `PI_AGENT_PROVIDER=omniroute`.

---

## 6. Local speech: SAPI TTS and Whisper STT

No ElevenLabs key is needed.

**Text to speech** (`local_speech.synthesize`):

- Runs PowerShell `System.Speech.Synthesis.SpeechSynthesizer` and writes a PCM
  WAV to `<run>/speech-N.wav`; `winsound.PlaySound` plays it on the default
  output device (macOS `say` / `espeak` are fallbacks for other platforms).
- `SAPI_VOICE` picks a voice (empty = system default); `SAPI_RATE` sets speed.
  A 5.5 s WAV synthesizes in about 0.5 s; playback blocks the turn, so replies
  are heard before the next question is processed.
- `just speech tts` (`speak.py`) uses ElevenLabs when `ELEVENLABS_API_KEY` is
  set, otherwise calls the local synthesizer. A local request for a non-`.wav`
  output gets a sibling `.wav` path printed.
- If synthesis/playback fails, `audio_error` is logged once, the console says
  speech output is unavailable, and the text reply is still shown and logged.
- `LocalLive` is half-duplex: the reply is played to completion; the microphone
  is muted while it plays. **Use headphones** — there is no echo cancellation.

**Speech to text** (`local_speech.transcribe_file`):

- Uses `faster_whisper` when importable in the agent venv, otherwise the local
  `whisper` CLI (`pip install openai-whisper`; `WHISPER_MODEL` defaults to
  `base`, models are cached). `just speech stt` (`transcribe.py`) falls back to
  the same local path without an ElevenLabs key.
- `Microphone` captures 16 kHz mono int16 in 100 ms blocks with `sounddevice`,
  computes RMS, keeps a short pre-roll, starts an utterance after two loud
  blocks above `MIC_THRESHOLD` and ends it after ~0.8 s of silence. Completed
  utterances are written to `<run>/voice-*.wav`, transcribed and submitted as a
  question. `stt_error` is logged once if transcription is unavailable;
  microphone problems are reported at startup and typing/dashboard still works.
- `numpy` is a declared dependency because `sounddevice` imports it.

---

## 7. pi agents and `steer_windows.py`

`agent_mode` defaults to `pi` on Windows. Each `create_agent` tool call starts
one `pi --mode rpc` process under `<run>/agents/<name>/`, with the operator
prompt and the steer skill appended. The six pi tools are `create_agent`,
`list_agents`, `view_agent`, `steer_agent`, `interrupt_agent`, `delete_agent`,
plus `save_note`.

Windows specifics in `pi_mode.py`:

- `launch_command` detects `.cmd`/`.bat` shims (npm installs `pi.CMD`) and wraps
  them as `cmd.exe /d /s /c "<quoted command>"` using `list2cmdline`.
- Child processes get `CREATE_NEW_PROCESS_GROUP`; stopping an agent kills the
  whole tree with `taskkill /F /T /PID <pid>` instead of `os.killpg`.
- `Agents.create` sets `STEER_CLI=<repo>/apps/steer/steer_windows.py` if it is
  not already set, so agents can run `python "$STEER_CLI" ...` with no extra
  setup. The local loop sets `PI_AGENT_MODEL` and `PI_AGENT_PROVIDER` before
  starting each agent: `agent_model` if set, otherwise the session's model
  (provider `omniroute`). Existing agents keep their started model.
- Verified with `pi 1.2.0` and `pi --mode rpc --provider omniroute --model
  auto/best-free`: `get_state` returns the model and base URL
  `http://127.0.0.1:20128/v1`.
- Agent results are logged as `agent_update` and queued to be spoken as soon as
  the current turn finishes. Eight agents at once; agents stop when the session
  ends. `reset` clears their work folders (and herdr panes when available).

`steer_windows.py` is a standard-library + Pillow fallback for the macOS Swift
`steer` CLI. Commands: `doctor`, `windows`/`list-windows`, `active-window`,
`activate ID`, `screenshot [--window ID] [--out PATH]`, `cursor`, `move X Y`,
`click`, `drag`, `scroll`, `type TEXT [--clear]`, `key COMBO`, `hotkey ...`,
`clipboard [TEXT]`. Every command prints one JSON object and exits 0/nonzero.
It uses Win32 `SendInput`/`SetCursorPos`/`PrintWindow` through `ctypes`,
physical screen pixels with per-monitor DPI awareness, and `ImageGrab` for
captures. There is **no** Accessibility tree, UI Automation or OCR, so the
macOS-only `see`, `ocr`, `focus`, `find`, `screens`, `apps`, `wait` commands do
not exist. See [`apps/steer/README-windows.md`](../apps/steer/README-windows.md)
for coordinates, window-capture behavior (`PrintWindow` with `screen_crop`
fallback), UIPI/elevation, lock-screen and clipboard caveats. The
[alternatives review](skydive-alternatives-review.md) covers Windows-MCP as a
future upgrade path.

---

## 8. Dashboard control surface

`just dash` (or `python apps/dashboard/server.py`) serves the dashboard on
`127.0.0.1:8765` (next free port if taken) using only the Python standard
library; the app venv is not required. All existing panels remain: header,
last-90-seconds timeline, session, modes, response times, event stream, cost,
reasoning model, agents, events by type, tools, tool calls, plus the new
**Control** panel above the columns. It stays usable with no runs yet.

Control panel, from top to bottom:

- **OmniRoute status** — green/red dot, model count or error, refreshed on load,
  every 60 s via `/api/state`, and with **Refresh models**.
- **Models** — **Live model**, **Backend model** (grouped dropdowns: Free
  routers, Free models, Local Ollama, All models capped at 400, plus editable
  custom input) and **Agent model** (placeholder `empty = session model`).
  Saving reports `Saved` and, while a session is live, `— applies next turn`.
  Fields being edited are not overwritten by the 3 s state poll.
- **Session** — target, minutes, voice checkbox, agent mode, fps/standby fields
  as exposed, **Start session** / **Stop**. Start saves settings and launches
  from `apps/screen-agent`:
  `python agent.py live <target> <minutes> --agents <agent_mode> --fps <fps> --standby <standby>`
  using `.venv\Scripts\python.exe` (or `uv run --locked python`). Output/errors
  go to `apps/screen-agent/.data/dashboard-session.log`; a second start while
  running returns HTTP 409; **View log tail** shows the last 8 KB.
- **Ask** — text box, Send, quick buttons `/explain`, `/changes`, `/next`. The
  question is appended to the live run's `control.jsonl`; the session picks it
  up within ~0.25 s and answers in the terminal/dashboard and by voice.

### HTTP API

| Method and path | Purpose |
|---|---|
| `GET /` | Dashboard page |
| `GET /stream?run=<id\|latest>` | Server-sent events, one full snapshot per update |
| `GET /api/state` | `{ok, settings, omni, session, runs, active_run, freefall}` |
| `GET /api/models?refresh=1` | OmniRoute catalog (15 s timeout, 60 s cache per base URL) |
| `GET /api/session` | `{ok, running, pid, run_id, started_at, exit_code, message}` |
| `GET /api/session/log` | Extension: last 8 KB of `dashboard-session.log` |
| `POST /api/settings` | Validate + merge patch, atomically write `settings.json` |
| `POST /api/session/start` | Validate/save optional settings, spawn the session, return `{ok, pid, run_id}` |
| `POST /api/session/stop` | Append `{"type":"stop"}` to the live run, wait up to 5 s, then terminate/kill the dashboard-started process |
| `POST /api/ask` | `{text, run?}` → append ask line to the chosen run's `control.jsonl` |

### `control.jsonl` protocol

Lines appended by the dashboard to `<run>/control.jsonl`:

```json
{"type": "ask", "text": "What is on screen?", "from": "dashboard", "at": 1798663766.418}
{"type": "stop"}
```

`LocalLive._control_loop` polls the file every 0.25 s, tracks its byte offset
(resetting if the file shrinks), and handles:
- `ask` → queues the question (up to 1000 chars) and logs `control_ask`;
- `stop` → stops the session as if stopped from the CLI (`stopped` event);
- invalid JSON → `control_error` event, loop continues.

The control file is only read while a local-loop session is running. A
dashboard-started process has stdin closed, so `local_questions` keeps the
session alive for voice and `control.jsonl` questions until stopped or the
time limit is reached.

### Cost rules

`fold.py` prices `local_loop` live seconds at **$0** and treats free backend
models (`:free` in the id or ids starting with `auto/`) as `$0` input/cached/
output. Costs stay visible for upstream WebRTC/GPT-Live runs using the existing
rate table; an unknown paid model shows "price unknown". Local-loop runs
therefore show zero cost while still displaying tokens and response times.

### Security and bindings

The dashboard binds `127.0.0.1` only, serves local assets with no external
requests, never stores or returns the API key, and sends the key only as the
`Authorization` header to the configured base URL.

---

## 9. Session commands and slash commands

```powershell
just agent live display 20 pi --fps 1     # voice: microphone + local TTS
just agent live display 120 pi            # same, two-hour limit
just agent watch display                  # typed questions, five minutes
just agent talk 60                        # mic + speaker for 60 seconds
just agent explain                        # /explain on the display, then /quit
just agent review                         # read the newest transcript offline
just agent reset                          # clear agent work folders (--force while live)
just speech tts "text" out.wav            # ElevenLabs if key set, else local SAPI
just speech stt in.wav out.txt            # ElevenLabs if key set, else local Whisper
just dash                                 # dashboard + control panel
just dash check                           # dashboard offline tests
```

Slash commands (typed or dashboard quick buttons): `/explain`, `/changes`,
`/next`, `/status`, `/agents`, `/help`, `/quit`. `/explain`, `/changes` and
`/next` map to ready-made questions; `/status` and `/agents` are local and make
no model call. `local_questions` reads stdin on a daemon thread (Windows
`ProactorEventLoop` cannot connect console pipes with `connect_read_pipe`).

Each run writes to `apps/screen-agent/.data/runs/<YYYYMMDD-HHMMSS>/`:
`events.jsonl`, `control.jsonl` (when used), `notes.md` (when `save_note` is
used), `speech-N.wav`, `voice-*.wav`, and `agents/<name>/` for pi agents.
`review.py --local latest` and the dashboard read these files offline.

---

## 10. Windows limitations and differences

- **No WebRTC GPT-Live on Windows.** The upstream WebRTC path requires macOS
  helpers and a paid OpenAI key. It remains available on macOS/Linux with
  `provider: "openai"` and `LOCAL_LOOP=0`; the local loop is the default on
  Windows and whenever `provider` is `omniroute`.
- **No Swift helpers.** `screen.swift`, `calculator.swift` and the Swift `steer`
  binary do not run here. The scripted `demo` raises a clear error; window-ID
  capture (`select_window`) and `calculator` targets are unsupported; the local
  loop captures the main display with Pillow. `list_windows_windows()` lists
  window handles and titles via `EnumWindows`.
- **No herdr.** herdr's Unix socket API is not available on Windows; `herdr`
  mode and the herdr test classes are skipped (47 skipped tests on win32: herdr
  + one POSIX pty test). Use `pi` mode.
- **Half-duplex voice, on-demand frames.** Each question sends the current
  screen (and optionally the previous frame for "what changed"); there is no
  continuous video stream, context-reset logic or standby pausing. `config`
  still records `fps` and `standby_seconds`, and `stats` reports one frame per
  question plus cumulative 48 kHz TTS sample counts. `watch` is typed-only;
  `live` and `talk` use voice according to `settings.voice`.
- **Free-model variance.** Free routing can return 402/404/429 or time out;
  the session logs `model_error` and continues. `auto/best-free` is the
  recommended default; switch models from the dashboard when one is slow.
- **Terminal encoding.** `console.py` reconfigures redirected stdout/stderr to
  UTF-8 and falls back to ASCII if a stream cannot be reconfigured, so symbols
  such as `→` and `…` cannot crash a session when output is piped or logged
  (the dashboard sets `PYTHONUTF8=1` for its child process as well).
- **Not verified / not ported:** pi agent operating a real third-party app
  through `steer_windows.py` end-to-end (the helper itself is tested against a
  tkinter window), Windows UI Automation/OCR, and barge-in/full-duplex audio.
  These are tracked in the alternatives review.

---

## 11. Tests

```powershell
# screen-agent: 170 tests, 47 skipped on Windows (herdr sockets, POSIX pty)
cd apps\screen-agent
uv run --locked python -m unittest discover -s tests -v

# dashboard: 103 tests on Windows, 3.9+ stdlib only
cd ..\dashboard
python -m unittest discover -s tests -v

# everything
just check
```

- `apps/screen-agent/tests/test_local_live.py` adds 32 offline tests: settings
  defaults/sanitization/env precedence, tool-spec conversion, response
  normalization, frame encoding, mock OmniRoute HTTP client, missing choices,
  event ordering for the fold (`tool_call` before `response.completed`), tool
  round trip (`save_note`, failing `view_agent`, unknown tool, bad arguments),
  `model_error` fallback, settings hot reload (new model on next call + fresh
  `config`), `control.jsonl` ask/stop/malformed handling, microphone utterance
  path, TTS/audio fallback, SAPI synthesis, Whisper fallback wiring, and
  Windows launcher behavior.
- Existing Windows compatibility fixes: UTF-8 file access in dashboard tests,
  CRLF-tolerant icon comparison, Windows timings in `test_console.py`, POSIX
  skips in herdr/pty tests, `TemporaryDirectory` for pi session reader.
- End-to-end checks performed live against OmniRoute on 2026-12-30:
  - `agent.py watch display --agents pi`: screen + typed question → answer in
    ~4 s (`auto/best-free`, 1,986 in / 80 out).
  - Dashboard `/api/session/start` → `/api/ask` → real reply + `speech-1.wav` →
    `/api/settings` switch to `auto/vision` → second question answered with a
    fresh `config` event → switch back to `auto/best-free` →
    `/api/session/stop` → `stopped` event. Run `20261230-155553`.
  - Local speech chain: SAPI synthesized a WAV and Whisper CLI transcribed it
    back exactly.

`python` on `PATH` is fine for the dashboard (stdlib only); the app itself uses
the uv-managed Python 3.12 venv.

---

## 12. Troubleshooting

| Symptom | Check / fix |
|---|---|
| Dashboard says `OmniRoute: offline` | OmniRoute at `base_url` is not answering or returned 401/5xx. Start it, verify `Invoke-WebRequest http://127.0.0.1:20128/v1/models -Headers @{Authorization="Bearer $env:OPENAI_COMPATIBLE_API_KEY"}`, or set `OMNIROUTE_API_KEY` / `OPENAI_COMPATIBLE_API_KEY`. Press **Refresh models**. |
| `model_error` / `Sorry, the model request failed` | 402/404/429/404/timeout from the selected free model. Pick `auto/best-free` or another free router in the dashboard; check OmniRoute logs/cooldowns; raise `OMNIROUTE_TIMEOUT` for slow models. |
| Model change in the dashboard does not apply | An environment variable (`LIVE_MODEL`, `BACKEND_MODEL`, `AGENT_MODEL`) overrides `settings.json`; remove it or edit the variable. Target/voice/minutes/fps need a new session. |
| `Speech output unavailable` / `audio_error` | PowerShell or `System.Speech` missing, or no audio output device. Test in PowerShell: `Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak("test")`. Set `SAPI_VOICE` if a specific voice is needed. |
| `Speech input unavailable` / `stt_error` | No microphone device, `sounddevice`/`numpy` missing (run `uv sync --locked`), or no Whisper: install `openai-whisper` (`whisper --help`) or `faster-whisper` in the agent venv. Check `MIC_THRESHOLD` (lower for quiet mics) and Windows microphone privacy settings. |
| No words are transcribed from speech | Try `just agent watch` typing first, run `whisper voice-*.wav --model base` manually, or lower `MIC_THRESHOLD`. |
| `pi` agent creation fails | `pi --version`; ensure `pi` is on `PATH` (`.CMD` shims are wrapped automatically). Verify `~/.pi/agent/models.json` defines provider `omniroute` with base URL `http://127.0.0.1:20128/v1`; set `agent_model` only if the session model is not the one you want agents to use. |
| `just` says `could not find the shell sh` | Use a recent `just` (1.60+); the repo `justfile` sets `windows-shell` to PowerShell, including modules. |
| Weird characters crash the terminal/log | Fixed in `console.py` (UTF-8 reconfigure + ASCII fallback). The dashboard decodes logs as UTF-8 with replacement. |
| Port 8765 in use | The dashboard picks the next free port; or pass `--port N` to `server.py`. |
| `demo` / window target errors on Windows | Expected: macOS Calculator and Swift helpers are not ported. Use `live`/`watch` with the `display` target. |
| Dashboard **Start session** says no Python | Ensure `apps/screen-agent/.venv` exists (`just install`) or `uv` is on `PATH`. |

---

## 13. Related files

- `.env.example` — all supported variables, with the fork's section
- `apps/screen-agent/.data/settings.json` — local settings (gitignored)
- `apps/dashboard/README.md` — panel reference, settings schema, API, control protocol
- `apps/steer/README-windows.md` — Windows desktop automation contract and limitations
- `prompt_engineering/live-agent/local-system-prompt.md` — local loop system prompt
- `tests` live in `apps/screen-agent/tests/` and `apps/dashboard/tests/`
