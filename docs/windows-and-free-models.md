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

- [`apps/dashboard/README.md`](../apps/dashboard/README.md) — dashboard panels, Command deck, desktop launcher and HTTP API
- [`docs/remote-access.md`](remote-access.md) - use the agent from a MacBook or phone (remote voice console, compact galaxy-orb overlay, auto-listen/wake word, equalizer, token auth, Tailscale Serve / Cloudflare Tunnel, microphone troubleshooting)
- [`docs/tts-engines.md`](tts-engines.md) — local TTS research, benchmarks, Chatterbox Turbo / Kokoro / Piper / SAPI setup and voices
- [`apps/steer/README-windows.md`](../apps/steer/README-windows.md) — Windows desktop helper
- [`docs/upstream-workflow.md`](upstream-workflow.md) — keeping this branch rebased on upstream
- [`docs/skydive-alternatives-review.md`](skydive-alternatives-review.md) — how Freefall, LocalDive, Windows-MCP and others compare

![GPT-Live Screen Agent dashboard: sidebar, top bar with state orb, Command deck with models and voice controls, timeline and panels](images/dashboard.png)

---

## 1. What changed from upstream

| Area | Upstream | This branch |
|---|---|---|
| Live session | GPT-Live 1.2 over WebRTC (paid) | `local_live.py`: one OpenAI-compatible model over `/v1/chat/completions` (free OmniRoute by default) |
| Backend model | Separate Responses-API model (`gpt-6.3-astra`) | Same local-loop model handles vision, chat and tool calls |
| Agent mode | `herdr` panes (macOS) | `pi` processes are the default (`--agents pi` on `agent.py`, and `pi` is the default agent slot in the Windows `just` recipes); herdr code is kept for macOS |
| Screen capture | Swift `screen.swift` (ScreenCaptureKit) | `screen_windows.py`: Pillow `ImageGrab` JPEG stream with 4-byte length prefix |
| Voice | GPT-Live audio / ElevenLabs files | Local neural TTS: Chatterbox Turbo (GPU, default) → Kokoro-82M (CPU, 54 voices) → Piper (optional) → Windows SAPI, with voice picker/upload/preview in the dashboard; local Whisper STT |
| Agent on-screen control | Swift `steer` CLI | `apps/steer/steer_windows.py` (`STEER_CLI` is set automatically for pi child processes) |
| Dashboard | Display-only viewer | Redesigned responsive app console: sidebar navigation, animated state orb, Command deck (models, voice engine/voice/speed/preview/upload, session start/stop, ask), all original panels, desktop launcher + shortcut |
| Remote access | Localhost only | Optional token auth + `/remote` voice console, compact `/overlay` galaxy-orb widget (auto-listen VAD, optional wake word, streaming text, voice equalizer, timestamps) and full dashboard over Tailscale Serve or Cloudflare Tunnel; mic captured on the local device, Whisper transcription + TTS replies on the PC; native `GPT-Live.app` and `GPT-Live Overlay.app` on the MacBook |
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
          local TTS → speech-N.wav → winsound           ▼
          (Chatterbox Turbo → Kokoro → Piper → SAPI)  pi --mode rpc processes
                    │                           (agents/<name>/ work + events)
                    ▼
             events.jsonl  ──► terminal console + dashboard fold/index
```

One turn (`LocalLive._answer`, `apps/screen-agent/local_live.py`):

1. Reload `settings.json`; if the model, base URL, agent model or a voice
   setting changed, apply it and log a **full** `config` event so the dashboard
   fold replaces its state.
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
| `apps/screen-agent/local_speech.py` | Pluggable local TTS (`synthesize_with_info`: Chatterbox worker, Kokoro ONNX, optional Piper, Windows SAPI/POSIX fallback, voice lists, text cleanup), `warmup`, `play_audio`, `transcribe_file` (Whisper / faster-whisper), `Microphone` VAD |
| `apps/screen-agent/tts_worker.py` | Persistent Chatterbox Turbo worker: loads the model once, caches per-voice conditionals, writes 24 kHz WAVs |
| `apps/screen-agent/tts_cli.py` | Local speech `doctor`, `voices`, `say`, `bench` and the JSON-line `serve` preview worker |
| `apps/screen-agent/voices/*.wav` | Four included Chatterbox reference clips (`nova`, `atlas`, `emma`, `echo`) |
| `scripts/setup_speech.py` | Installs Kokoro model files and the isolated `.tts-venv` with PyTorch 2.6 + Chatterbox Turbo |
| `apps/screen-agent/screen_windows.py` | Length-prefixed JPEG screen stream for `media.Feed` on Windows |
| `apps/screen-agent/agent.py` | Local-loop `watch`/`talk`, typed+dashboard questions, Windows window list, slash commands |
| `apps/screen-agent/media.py` | Windows capture via Pillow; `Feed` uses `screen_windows.py` on Windows |
| `apps/screen-agent/pi_mode.py` | `cmd.exe` wrapper for `pi.CMD`, process groups, `taskkill` tree stop, `STEER_CLI` |
| `apps/screen-agent/console.py` | Forces UTF-8 on redirected streams and falls back to ASCII instead of raising |
| `apps/screen-agent/speak.py`, `transcribe.py` | Fall back to local speech when `ELEVENLABS_API_KEY` is not set |
| `prompt_engineering/live-agent/local-system-prompt.md` | System prompt for the local loop |
| `apps/steer/steer_windows.py` | Windows desktop automation CLI for pi agents |
| `apps/dashboard/{server.py,fold.py,index.html}` | Redesigned UI, control API, settings persistence, OmniRoute catalog, live controls, TTS voice catalog/upload/preview, free-model pricing, state file |
| `apps/dashboard/{launcher.py,icon.svg,icon.png,icon.ico}` | Desktop launcher (`--status`, `--stop`, chromeless Edge/Chrome app window; checks `/api/health`) and app artwork |
| `apps/dashboard/{remote.html,remote.py}` | Mobile-first remote voice console (push-to-talk, reply audio playback) and remote access helper (`just remote token/rotate/status/url`) |
| `apps/dashboard/overlay.html` | Compact overlay widget page: dark galaxy orb, auto-listen VAD, optional wake word, streaming auto-hiding text, Canvas voice equalizer (orange input / cyan output), drag/resize/hide bridge, mic recovery actions, timestamped chat panel |
| `macos/{GPTLive.swift,GPTLiveOverlay.swift,Info.plist,Overlay-Info.plist,build-app.sh,build-overlay.sh,install-overlay-login.sh,reset-mic-permission.sh,icon.png,config.example.json,README.md}` | Native macOS apps: `GPT-Live.app` remote voice console and `GPT-Live Overlay.app` compact overlay (WKWebView, microphone permission/recovery, token config, dynamic resize + drag bridge, LaunchAgent login item, error/retry page, menus, icns build, ad-hoc signing) |
| `just/remote/mod.just` | Remote token/URL/Tailscale command group |
| `scripts/create-shortcut.ps1` | Creates the Windows Desktop shortcut **GPT-Live Screen Agent** |
| `scripts/install-autostart.ps1` | Creates/removes the Windows Startup shortcut `GPT-Live Dashboard` (`just dash autostart`) |
| `apps/screen-agent/tests/test_local_live.py` | Offline tests for settings, protocol, client, session, TTS engines/voices/worker, speech, platform |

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
  for much lower latency and better accuracy install `faster-whisper` in the
  agent venv, plus the NVIDIA CUDA 12 libraries when a GPU is available:
  `uv pip install --python apps\screen-agent\.venv\Scripts\python.exe faster-whisper nvidia-cublas-cu12 nvidia-cudnn-cu12`
  (on this PC it is installed; auto mode uses `large-v3-turbo` float16 on the
  RTX 3090 and `small` int8 on CPU-only machines; warm STT is ~0.19 s for a 7.9 s
  clip vs ~4.3 s with the CLI loading `base` per call). Windows SAPI text-to-speech is part of Windows,
  and neural voices (Chatterbox Turbo, Kokoro) are installed by `just speech setup`
- Optional for Chatterbox Turbo: an NVIDIA GPU with a recent driver (tested on
  an RTX 3090; CPU works but is slower). Kokoro runs on CPU.

### Install

```powershell
cd C:\Users\TBA\Projects\oai-video-agent
copy .env.example .env
just install                 # uv sync --locked into apps/screen-agent/.venv
just speech setup            # Kokoro files + Chatterbox Turbo .tts-venv (~3 GB; use --cpu without NVIDIA)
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
  "standby": 0,
  "tts_engine": "auto",
  "tts_voice": "",
  "tts_speed": 1.0
}
```

It lives at `apps/screen-agent/.data/settings.json` (gitignored).

### Run

```powershell
# Create the Desktop shortcut once, then click "GPT-Live Screen Agent" any time:
just dash shortcut

# Dashboard first (opens a chromeless Edge/Chrome app window), then press Start session:
just dash                         # or: just dash open (background server + app window)
just dash status                  # JSON status of the background server
just dash stop                    # stop the background server

# Or from a terminal:
just agent live display 20 pi --fps 1  # voice loop: mic + local TTS, pi agents (options after the three names)
just agent watch display               # typed questions only, no microphone
just agent windows                     # list visible top-level windows (id + title)
just agent reset                       # clear agent work folders (add --force while live)

# Speech tools without ElevenLabs:
just speech doctor                     # engines, models, settings, SAPI voices
just speech voices chatterbox          # built-in + included + uploaded voices
just speech say "Hello" .\hello.wav --engine kokoro --voice am_michael
just speech bench                      # latency / RTF table
just speech tts "Hello from the screen agent" .\hello.wav   # ElevenLabs if key set, else local auto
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
| `tts_engine` | `auto` | `TTS_ENGINE` | `auto`, `chatterbox`, `kokoro`, `piper` or `sapi`; `auto` tries chatterbox → kokoro → piper → sapi |
| `tts_voice` | `""` | `TTS_VOICE` | Engine voice id or Chatterbox reference clip name/path; empty = engine default |
| `tts_speed` | `1.0` | `TTS_SPEED` | 0.5–2.0; Kokoro/Piper/SAPI only (Chatterbox Turbo ignores speed) |

Validation in the dashboard: `provider` 1–100 chars without spaces; `base_url`
starts with `http://` or `https://`; model ids up to 200 chars without
whitespace/control characters; `minutes` 1–120; `fps` 0.1–4; `standby` 0 or
5–60; `voice` must be a JSON boolean; `tts_engine` one of the five choices;
`tts_voice` up to 200 chars without control characters; `tts_speed` 0.5–2.

**Precedence:** agent: defaults → `settings.json` → environment variables
(`OMNIROUTE_BASE_URL`, `LIVE_MODEL`, `BACKEND_MODEL`, `AGENT_MODEL`,
`TTS_ENGINE`, `TTS_VOICE`, `TTS_SPEED`). Dashboard: defaults → file →
environment fallback for keys absent or empty in the file. If you want the
dashboard to own model and voice choice, leave those variables unset (the
shipped `.env` comments them out on purpose).

**Hot reload:** changing `live_model`, `agent_model`, `base_url`, `tts_engine`,
`tts_voice` or `tts_speed` while a session runs applies before the next reply
and emits a new full `config` event (which now includes the TTS fields).
`target`, `voice` (on/off), `minutes`, `fps` and `standby` are fixed at session
start; restart the session to change them. `agent_model` only affects pi agents
started afterwards — existing agents keep the model they were started with.

### Environment variables

| Variable | Default | Used by |
|---|---|---|
| `OMNIROUTE_API_KEY` / `OPENAI_COMPATIBLE_API_KEY` | `local` | Bearer token sent to OmniRoute (`api_key()`) |
| `DASHBOARD_TOKEN` | unset | Remote access token for the dashboard/remote console; wins over `apps/screen-agent/.data/dashboard-token.txt` (`just remote token`) |
| `OMNIROUTE_BASE_URL` | `http://127.0.0.1:20128/v1` | Settings override / dashboard env fallback |
| `LIVE_MODEL`, `BACKEND_MODEL`, `AGENT_MODEL` | see table above | Settings overrides |
| `TTS_ENGINE`, `TTS_VOICE`, `TTS_SPEED` | see table above | Settings overrides for local speech |
| `CHATTERBOX_DEVICE`, `CHATTERBOX_PYTHON`, `CHATTERBOX_TIMEOUT` | auto/cuda/cpu, `.tts-venv`, `240` | Chatterbox worker device override, interpreter override, per-synthesis timeout |
| `KOKORO_MODEL`, `KOKORO_VOICES`, `PIPER_CLI`, `PIPER_MODEL` | `.data/models/...`, `piper` on PATH | Override local model/CLI paths |
| `LOCAL_LOOP` | auto (`1` on Windows or `provider=omniroute`) | `0`/`false`/`no`/`off` forces the WebRTC path; any other non-empty value forces the local loop |
| `OMNIROUTE_TIMEOUT` | `120` | Per-request timeout (seconds) for `/chat/completions` |
| `OMNIROUTE_REASONING_EFFORT` | unset (`provider default`) | Optional `reasoning_effort` sent with chat requests (`low` / `minimal`) to cut thinking latency on providers that honor it |
| `GPT_LIVE_NO_PREWARM` | unset | Set to `1` to skip starting/preloading the persistent speech worker when the dashboard server boots |
| `LOCAL_MAX_TOOL_ROUNDS` | `6` | Tool-call rounds per question |
| `LOCAL_MAX_TOKENS` | `1600` | `max_tokens` sent to the model |
| `WHISPER_MODEL` | auto: `large-v3-turbo` on CUDA, `small` on CPU | Explicit faster-whisper model (`tiny` / `base` / `small` / `medium` / `large-v3-turbo`, downloaded on first use); CLI fallback defaults to `base` |
| `WHISPER_DEVICE` | `auto` | `auto` (CUDA when available, else CPU), `cuda`, or `cpu` |
| `WHISPER_COMPUTE_TYPE` | `float16` then `int8_float16` on CUDA; `int8` on CPU | Override CTranslate2 compute type |
| `WHISPER_LANGUAGE` | `en` | Whisper language code for faster-whisper |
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

## 6. Local speech: Chatterbox Turbo, Kokoro, SAPI and Whisper STT

No ElevenLabs key is needed. Full research, benchmarks and troubleshooting live
in [`docs/tts-engines.md`](tts-engines.md); this is the short version.

**Text to speech** (`local_speech.synthesize` / `synthesize_with_info`):

- **Engines, in `auto` order:** **Chatterbox Turbo** (Resemble AI, MIT, 350M,
  GPU via PyTorch 2.6/cu124 in `apps/screen-agent/.tts-venv`, ~3 GB VRAM, warm
  replies ~2.5 s for ~5 s of audio on an RTX 3090, natural/expressive with
  `[laugh]`/`[chuckle]` tags and voice cloning from a 5 s reference clip) →
  **Kokoro-82M** (Apache-2.0, CPU ONNX, 54 voices, ~1.1 s for ~5 s of audio,
  first load ~1.5 s) → **Piper** (optional `piper` CLI + `.onnx` voice) →
  **Windows SAPI** (`System.Speech`, ~0.4 s, always available; macOS `say` /
  `espeak` elsewhere). Every engine writes a PCM WAV to `<run>/speech-N.wav`;
  `winsound.PlaySound` plays it on the default output device.
- **Voices:** Chatterbox has a built-in Turbo voice plus four included
  reference clips (`nova`, `atlas`, `emma`, `echo` in
  `apps/screen-agent/voices/`) and any `*.wav` uploaded to
  `.data/voices/`; Kokoro exposes 54 built-in ids (`af_heart` default);
  SAPI exposes installed voices; Piper lists `.data/models/piper/*.onnx`.
  `tts_voice` selects one; empty means the engine default. Under `auto`, a
  Kokoro voice id routes to Kokoro first and a Chatterbox reference routes to
  Chatterbox first.
- **Cold start:** loading Chatterbox once takes ~20–33 s (Python/PyTorch
  import, ~9–12 s model load including the PerTh watermarker, and the first
  CUDA warm-up generation). A live session runs `local_speech.warmup()` in a
  background thread at start so the first reply is warm; `tts_cli.py serve`
  keeps a warm preview worker for the dashboard. Kokoro's first call costs
  ~1.5 s; SAPI is instant. `tts_speed` (0.5–2.0) applies to Kokoro, Piper and
  SAPI; Chatterbox Turbo always speaks at natural pace.
- **Fallback:** in `auto`, a failing engine falls through to the next one and
  the reply/preview reports `fallback_from`; an explicit `tts_engine` has no
  silent fallback. If every engine fails or playback fails, `audio_error` is
  logged once, the console says speech output is unavailable, and the text
  reply is still shown and logged. `reply` events record `tts_engine` and
  `tts_voice` when audio was written.
- **Setup:** `just speech setup` downloads Kokoro files (~354 MB) and builds
  `.tts-venv` (~3 GB; `--cpu` for CPU PyTorch, `--force` to rebuild,
  `--warmup` to pre-download/warm Chatterbox, which fetches ~2 GB of model
  weights on first run). `just speech doctor`, `voices`, `say`, `bench` and
  `tts` wrap `tts_cli.py`/`speak.py`. `just speech tts` (`speak.py`) uses
  ElevenLabs when `ELEVENLABS_API_KEY` is set, otherwise local TTS; a local
  request for a non-`.wav` output gets a sibling `.wav` path printed.
- **Dashboard control:** the Command deck's **Voice & speech** strip switches
  engine, picks a voice from a grouped dropdown, uploads a 5–120 s 16-bit WAV
  reference clip, adjusts speed and plays a **Preview voice** sample through a
  persistent worker; changes apply on the next turn (and emit a fresh
  `config`).
- `LocalLive` is half-duplex: the reply is played to completion; the microphone
  is muted while it plays. **Use headphones** — there is no echo cancellation.

**Speech to text** (`local_speech.transcribe_file`):

- Uses `faster_whisper` when importable in the agent venv, otherwise the local
  `whisper` CLI (`pip install openai-whisper`; CLI fallback model defaults to
  `base`, models are cached). The faster path reads 16 kHz PCM samples directly
  from the WAV with `wave`/`numpy` to avoid a PyAV API mismatch with the
  version pinned for WebRTC, keeps the model loaded in `tts_cli.py serve`
  (used by `/api/remote/voice` and `/api/remote/transcribe`), and falls back
  to the CLI if the optional package or model is unavailable. `just speech stt`
  (`transcribe.py`) falls back to the same local path without an ElevenLabs key.
- **Accuracy defaults:** with CUDA available (and `nvidia-cublas-cu12` /
  `nvidia-cudnn-cu12` installed in the venv; the pip `nvidia/*/bin` DLL folders
  are added to the process DLL search path automatically) auto mode loads
  **`large-v3-turbo` float16** (`int8_float16` fallback); CPU-only machines use
  **`small` int8**. `WHISPER_MODEL` overrides this and `WHISPER_DEVICE=cpu`
  forces CPU. Decoding uses `language="en"`, `beam_size=5`, `best_of=5`,
  `vad_filter=True`, `condition_on_previous_text=False` and
  `without_timestamps=True` (Silero VAD is kept so silence does not turn into
  "Thank you." hallucinations). Server-side ffmpeg conversion adds `-vn` and a
  `highpass=f=80` mic-rumble filter before resampling to 16 kHz mono. On this
  PC (`large-v3-turbo`/CUDA): model load ~2.7-3.3 s once in the prewarmed
  worker, warm STT **0.19 s** (0.30 s total with ffmpeg) for a 7.88 s clip,
  first inference ~0.90 s. On clean Chatterbox TTS clips a 8-reply evaluation
  had 4.0% WER (12/297 words) vs 5.7% for `base` CPU, at ~0.4 s vs ~0.7 s per
  reply. `transcriber_status()` / `tts_cli.py serve` `warm` report the loaded
  model, device and compute type.
- `Microphone` captures 16 kHz mono int16 in 100 ms blocks with `sounddevice`,
  computes RMS, keeps a short pre-roll, starts an utterance after two loud
  blocks above `MIC_THRESHOLD` and ends it after ~0.8 s of silence. Completed
  utterances are written to `<run>/voice-*.wav`, transcribed and submitted as a
  question. `stt_error` is logged once if transcription is unavailable;
  microphone problems are reported at startup and typing/dashboard still works.
- `numpy` is a declared dependency because `sounddevice` imports it.

### Faster turns — BUA Dive-inspired streaming and prewarm pipeline

After reviewing [AliSharjeell/BUADive](https://github.com/AliSharjeell/BUADive) (warm provider sessions, streaming partials, prewarming, local zero-turn commands), the local loop adopts the pieces that fit this app:

- **Warm provider connection & SSE streaming:** `OmniRouteClient` keeps one pooled `httpx.AsyncClient` alive for the session (keep-alive instead of a fresh connection per turn) and sends `stream: true` to `/chat/completions`. `chat_stream` parses SSE content and tool-call deltas into the same response shape (`on_text(accumulated)`, `on_tool_calls()`), falls back to plain JSON when an endpoint ignores streaming, and `LocalLive` falls back to non-streaming `chat` on streaming-unsupported 4xx errors. Optional `OMNIROUTE_REASONING_EFFORT=low|minimal` trims thinking time where the provider supports it.
- **Live partial text in the overlay:** while the final model round streams, `LocalLive` writes `.data/runs/<run>/partial.txt` (throttled atomic writes) and `GET /api/remote/replies` returns `partial`. The overlay polls every 100 ms while awaiting, streams that text into the bubble with status **Streaming**, and resets to “You: …” if a round turns out to be a tool call. The file is cleared as soon as the reply is logged or the question ends.
- **Sentence-pipelined TTS:** `SpeechPipeline` splits streamed content at sentence boundaries (or 180-char chunks) and synthesizes completed sentences in a background queue **while the model is still generating**. Segment WAVs are joined into the normal `speech-N.wav` with `local_speech.concat_wavs`; speculative segments from a tool-call round are discarded. This overlaps TTS with model generation and keeps the single-reply protocol unchanged. If streaming is unavailable or WAV formats differ, `_say` falls back to synthesizing the full text as before.
- **Prewarmed speech worker:** on dashboard startup (non-replay) `run_once` launches `TtsPreviewService.warm()` in the background; `tts_cli.py serve` gains a `warm` command and also preloads `faster-whisper` in a background thread with a thread-safe model load. `LocalLive._warmup_tts` now also calls `warm_transcriber()`. Measured on this PC: the **first** `/api/remote/transcribe` after a server restart dropped from **2.15 s cold to 0.90 s** (STT 0.78 s), and warm calls are ~0.62–0.72 s.
- **Zero-turn local commands in the overlay:** inspired by BUA Dive's local command router, utterances that pass local transcription (auto-listen / wake-word path) are checked in the overlay before `/api/ask`: `mute` / `stop listening`, `unmute` / `start listening`, `clear chat`, `close popup`, `hide overlay`, `stop talking` / `shush`, `stop session` — all handled locally with no model round trip (typed commands use the same router). Auto-listen mode now transcribes first and then calls `/api/ask` with the text (still `from:"remote"`), unifying command routing, partial display and error handling with wake-word mode.
- **Tests:** `test_local_live.py` covers SSE content/tool-call delta accumulation, JSON fallback, stream HTTP errors, and sentence-pipeline synthesis/concatenation with partial-file visibility; dashboard tests cover `partial` in replies (including stale-file expiry) and `TtsPreviewService.warm`.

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
library; the app venv is not required for the server itself (voice previews and
uploads use the screen-agent venv). The page is a redesigned, responsive
production console inspired by Skydive/Freefall: a sticky sidebar navigates all
panels; a top bar shows an animated state orb (grey when idle/closed, pulsing
green when live, blue in standby, red when stalled/failed), a state pill, clock,
activity line, and actor lamps; the main area is a scrollable board of cards.
All original panels remain: last-90-seconds timeline, session, modes, response
times, event stream, cost, reasoning model, agents, events by type, tools, tool
calls — plus the **Command deck** above them. It stays usable with no runs yet
(empty state covers only the board). Layout: three board columns ≥1320 px, two
columns below that, one below 900 px; the sidebar becomes a compact scrollable
top bar below 1080 px; no horizontal page overflow at phone widths.

### Command deck

- **Ask & session (left):** the prompt bar (Send), quick buttons `/explain`,
  `/changes`, `/next`, **Start session** / **Stop**, status chip, **View log
  tail**, and target/minutes/Voice checkbox/Agents settings. Starting saves the
  merged settings and launches from `apps/screen-agent`:
  `python agent.py live <target> <minutes> --agents <agent_mode> --fps <fps> --standby <standby>`
  using `.venv\Scripts\python.exe` (or `uv run --locked python`). Output/errors
  go to `apps/screen-agent/.data/dashboard-session.log`; a second start while
  running returns HTTP 409; **View log tail** shows the last 8 KB. Quick-button
  aliases are expanded by `LocalLive` (`LOCAL_PROMPTS`) so `/explain` works
  from `control.jsonl` too.
- **Models (right):** OmniRoute status dot/count/error, **Refresh models**,
  **Live model**, **Backend model** (grouped dropdowns: Free routers, Free
  models, Local Ollama, All models capped at 400, plus editable custom input)
  and **Agent model** (`empty = session model`). Saving reports `Saved` and,
  while live, `— applies next turn`; open dropdowns and edited fields are not
  overwritten by the 3 s state poll.
- **Voice & speech (full width below):** **Engine** (`auto`, Chatterbox Turbo,
  Kokoro 82M, Piper, System · Windows SAPI), **Voice** grouped dropdown (see
  section 6), **Speed** slider with live `1.00×` output, **Preview voice**
  (plays the sample in an inline audio player and reports engine, voice, audio
  length and synthesis time), **Upload WAV** (5–120 s 16-bit PCM; switches to
  Chatterbox and selects the new voice) and a **Ready:** availability hint from
  `/api/state`.

### Desktop launcher, icon and shortcut

- `just dash shortcut` runs `scripts/create-shortcut.ps1`, which puts **GPT-Live
  Screen Agent** on the Desktop (optionally `-StartMenu`) with the custom app
  icon (`apps/dashboard/icon.ico`) targeting `pythonw.exe "...\apps\dashboard\launcher.py"`.
- `launcher.py` (stdlib only, no console under pythonw) checks for a healthy
  server via `/api/state`, starts `server.py --port 8765 --no-open` hidden with
  `CREATE_NO_WINDOW` and logs to `.data/dashboard-server.log` if needed, waits
  up to 20 s, then opens a chromeless Edge/Chrome app window (`--app=URL
  --window-size=1440,980`, falling back to the default browser). `--status`,
  `--stop`, `--no-open` and `--port N` are available; `just dash open`,
  `just dash status`, `just dash stop` wrap them. On failure with no console it
  shows a Windows message box with the log tail.
- The server writes `.data/dashboard.json` (`url`, `port`, `pid`, `started_at`)
  at start and removes it on clean exit so the launcher and `--stop` can find
  it. Browser app-mode opening is also used by plain `just dash`
  (`GPT_LIVE_BROWSER_TAB=1` forces a normal tab).
- **Logon autostart:** `just dash autostart` creates a Startup-folder shortcut
  `GPT-Live Dashboard` running `pythonw.exe launcher.py --no-open` hidden at
  login; `just dash no-autostart` removes it. Verified by stopping the server,
  launching the shortcut, and confirming `/api/health` over Tailscale HTTPS.
- Artwork: `apps/dashboard/icon.svg` (source; embedded as base64 twice in the
  page for tab icon and sidebar brand), `icon.png` (256 px) and `icon.ico`
  (16–256 px multi-size).

### Remote voice console and token auth

When the PC is reached through RustDesk (which does not carry the MacBook's microphone), use the browser on the MacBook/phone through an HTTPS tunnel — Tailscale Serve (recommended) or Cloudflare Tunnel. The server still binds `127.0.0.1:8765`; it exposes:

- `/remote` (`remote.html`): mobile-first voice console — Start/Stop session, big push-to-talk orb (MediaRecorder captures the local mic), live transcript + reply bubbles, automatic Web Audio playback of `speech-N.wav` plus Replay. `POST /api/remote/voice` converts with ffmpeg, transcribes with local Whisper via `tts_cli.py serve`, and appends a `control.jsonl` ask with `"from":"remote"`. `GET /api/remote/replies` + `GET /api/audio` deliver reply text (with wall-clock `at` timestamps) and WAVs. The full dashboard (`/`) also works remotely for models, voice, previews and all panels.
- `/overlay` (`overlay.html`): compact Skydive-style widget loaded by `GPT-Live Overlay.app`. Starts as a 100×100 transparent window showing only a 64 px black-and-orange animated galaxy orb; hover reveals the dropdown chevron on the right and a mute/listen mic toggle on the left (toggles/persists Auto listen, releases/restarts the mic, stays visible while muted). The chevron opens a **380 px orb-themed panel** (warm black glass, ember glow, faint stardust, orange accents, single-row footer) with timestamped chat, ask input, **Auto listen** and **Wake word** settings, trigger phrase, Start/Stop, **Clear**, Dashboard link, reload/hide. **Clear** empties the conversation and skips old replies using `/api/remote/replies`'s `total` count so polling does not restore them. A Canvas equalizer ring shows orange input bars and cyan TTS-output bars plus an animated dashed border. Auto listen uses Web Audio VAD ticking every 50 ms and starts recording on the first loud tick so the first word is not clipped, ending after 750 ms of silence (was 550 ms); recordings request 128 kbps audio. Auto-listen utterances are transcribed locally via `POST /api/remote/transcribe` (no ask), optionally wake-word filtered, then checked against zero-turn local commands (mute/unmute, clear chat, close popup, hide overlay, stop talking, stop session) before sending to `/api/ask` with `"from":"remote"`. While the model streams, its partial text appears live in the popup with status **Streaming** (from `/api/remote/replies` `partial`). Replies stream into a bubble (36 ticks × 10 ms ≈ 0.36 s max) and auto-hide 2.8 s after text+audio finish; the popup has a small × close icon, and errors/offline/locked notices and the wake-word hint auto-hide after 5 s (mic error popups show Allow microphone/Mic settings for 5 s while background 3.5 s retries stay silent); reply polling while awaiting is 100 ms. Remote questions (`from:"remote"` from `/api/remote/voice` or overlay `/api/ask`) are synthesized and logged as `reply` immediately but `local_live._say` skips `play_fn` on the PC, so only the Mac/remote client speaks (no PC+Mac double audio); local dashboard questions still play on the PC. Drag from the orb/bubble/panel background; position is saved. Microphone errors show **Allow microphone** and **Mic settings** buttons and retry every 3.5 s.
- **Silent Windows + no duplicates:** all dashboard and screen-agent console children use `CREATE_NO_WINDOW` (session, ffmpeg, SAPI PowerShell, tts worker, screen helper, pi agents, Whisper fallback, taskkill, Tailscale checks), so voice reactions never pop up terminal windows. `SessionManager` persists the live session pid/run in `.data/session.json` and adopts it after an in-place reload/restart, returning 409 on a duplicate start instead of spawning another `agent.py live`. `faster-whisper` installed in the agent venv keeps Whisper warm in the preview/STT worker and auto-selects `large-v3-turbo` float16 on CUDA (`small` int8 on CPU): measured 0.19 s warm STT / 0.30 s total including ffmpeg for a 7.88 s clip vs ~4.3 s with the CLI loading `base` each call.
- **Token auth** (`DASHBOARD_TOKEN` or `.data/dashboard-token.txt` from `just remote token`): when set, all pages (`/`, `/remote`, `/overlay`) and `/api/*` routes require the token (Unlock page, HttpOnly `gpt_live_token` cookie, Bearer/header/`?token=` accepted); `GET /api/health` stays open for the launcher. `just remote rotate` invalidates old cookies; delete the token file to disable login for local-only use.
- **Commands:** `just remote token|rotate|status|url` (status detects Tailscale and prints Serve/Cloudflare commands and shareable URLs).
- **Network:** Tailscale Serve is enabled and active on this PC (`tailscale serve --bg 8765` → `https://tba-server.tail8ac87b.ts.net` → `127.0.0.1:8765`), and a dashboard token is configured in `.data/dashboard-token.txt`. Alternative: `cloudflared tunnel --url http://127.0.0.1:8765`. Full guide: [`docs/remote-access.md`](remote-access.md).
- **MacBook apps:** the native `GPT-Live.app` (Swift + `WKWebView`, source in `macos/`) is installed at `~/Desktop/GPT-Live.app` on `pauls-laptop` (`pb@Pauls-Laptop`); it loads the Tailscale HTTPS `/remote` URL with the embedded token, asks for microphone permission once, shows an error page with Retry/Open Tailscale when the PC is unreachable, and opens the full dashboard in the default browser from its View menu. The compact **`GPT-Live Overlay.app`** is installed at `~/Desktop/GPT-Live Overlay.app` and starts at login via the LaunchAgent `com.pmb2.gpt-live-overlay` (`macos/install-overlay-login.sh`): orb-only 100×100 panel, hover chevron on the right + mute/listen toggle on the left, orb-themed dropdown with timestamped chat and **Clear**, auto-listen + wake word, streaming text, orange/cyan voice equalizer, drag anywhere, mic recovery buttons. Rebuild with `macos/build-app.sh` / `macos/build-overlay.sh`; after a rebuild, reset stale microphone TCC with `bash macos/reset-mic-permission.sh` (`macos/README.md`).

### HTTP API

| Method and path | Purpose |
|---|---|
| `GET /` | Dashboard page (or Unlock page when a token is configured) |
| `GET /remote` | Remote voice console page |
| `GET /overlay` | Compact overlay widget page (orb, auto-listen/wake, equalizer, timestamped chat) |
| `GET /api/health` | Unauthenticated `{ok:true, app:"gpt-live-dashboard"}` for the launcher |
| `POST /api/auth` | `{token}` → sets HttpOnly cookie; 401 if wrong |
| `GET /stream?run=<id\|latest>` | Server-sent events, one full snapshot per update |
| `GET /api/state` | `{ok, settings, omni, session, runs, active_run, freefall, tts}` (`tts` = availability + engines) |
| `GET /api/models?refresh=1` | OmniRoute catalog (15 s timeout, 60 s cache per base URL) |
| `GET /api/session` | `{ok, running, pid, run_id, started_at, exit_code, message}` |
| `GET /api/session/log` | Extension: last 8 KB of `dashboard-session.log` |
| `POST /api/settings` | Validate + merge patch, atomically write `settings.json` (includes TTS fields) |
| `POST /api/session/start` | Validate/save optional settings, spawn the session, return `{ok, pid, run_id}` |
| `POST /api/session/stop` | Append `{"type":"stop"}` to the live run, wait up to 5 s, then terminate/kill the dashboard-started process |
| `POST /api/ask` | `{text, run?}` → append ask line to the chosen run's `control.jsonl` |
| `GET /api/tts/voices?engine=…` | Voices for an engine (`auto` combines Chatterbox + Kokoro) with labels, groups and availability |
| `POST /api/tts/preview` | `{engine?, voice?, speed?, text?}` → synthesize through the persistent preview worker, return metadata and URL |
| `GET /api/tts/preview.wav` | Last preview WAV (`audio/wav`, no-store) |
| `POST /api/voices?name=<stem>` | Upload a validated 5–120 s 16-bit PCM WAV reference clip to `.data/voices/<stem>.wav` |
| `POST /api/remote/voice?run=<id\|latest>` | Raw audio (webm/ogg/mp4/mpeg/wav, ≤12 MB, ≤60 s) → ffmpeg → Whisper transcript → `control.jsonl` ask `from:"remote"` |
| `POST /api/remote/transcribe` | Same raw-audio validation + ffmpeg + local Whisper, but no live-run requirement and no ask queued; returns `{ok, text, duration, stt_seconds, stt_model}` for the overlay's wake-word check |
| `GET /api/remote/replies?run=<id\|latest>` | `{ok, run, total, partial, replies:[…]}`: `total` counts reply events in the log tail; `partial` is the in-flight streamed model text (`partial.txt`, fresh within 15 s); recent `reply` events include `audio_url` and wall-clock `at` (derived from the timestamp-named run folder + event `t`) for existing `speech-N.wav` files |
| `GET /api/audio?run=<id>&file=speech-N.wav` | Reply WAV bytes (only `speech-N.wav` inside a known run folder) |

### `control.jsonl` protocol

Lines appended by the dashboard to `<run>/control.jsonl`:

```json
{"type": "ask", "text": "What is on screen?", "from": "dashboard", "at": 1798663766.418}
{"type": "stop"}
```

`LocalLive._control_loop` polls the file every 0.25 s, tracks its byte offset
(resetting if the file shrinks), and handles:
- `ask` → queues the question (up to 1000 chars) and logs `control_ask`;
  `/explain`, `/changes` and `/next` expand to their ready-made prompts;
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
just speech setup                         # Kokoro files + Chatterbox Turbo .tts-venv
just speech doctor                        # engines, models, voices
just speech voices chatterbox             # or kokoro / sapi / auto / piper
just speech say "text" out.wav --engine kokoro --voice am_michael
just speech bench                         # latency / RTF table
just speech tts "text" out.wav            # ElevenLabs if key set, else local auto TTS
just speech stt in.wav out.txt            # ElevenLabs if key set, else local Whisper
just dash                                 # dashboard + Command deck (opens app window)
just dash open                            # desktop launcher: background server + app window
just dash status                          # JSON status of the launcher-managed server
just dash stop                            # stop the launcher-managed server
just dash shortcut                        # create the Desktop shortcut (Windows)
just dash autostart                       # start the hidden dashboard server at Windows logon
just dash no-autostart                    # remove the logon autostart shortcut
just dash check                           # dashboard offline tests
just remote token                         # create/print the remote access token
just remote rotate                        # replace the token (old cookies invalid)
just remote status                        # local + Tailscale URLs and tunnel hints
just remote url                           # best remote voice console URL
```

Remote use from a MacBook Air or phone (when RustDesk does not carry the mic):
open the HTTPS Tailscale Serve / Cloudflare Tunnel URL on the device, unlock with
the token, press **Start session** on `/remote`, tap the orb to speak, and hear
the reply on that device. On the MacBook, `GPT-Live Overlay.app` puts a compact
galaxy orb on screen at login (hover → chevron for chat/settings, auto-listen +
optional wake word “hey live”, streaming text bubble, orange/cyan equalizer
ring); `GPT-Live.app` opens the full remote console. See
[`docs/remote-access.md`](remote-access.md).

Slash commands (typed or dashboard quick buttons): `/explain`, `/changes`,
`/next`, `/status`, `/agents`, `/help`, `/quit`. `/explain`, `/changes` and
`/next` map to ready-made questions; `/status` and `/agents` are local and make
no model call. `local_questions` reads stdin on a daemon thread (Windows
`ProactorEventLoop` cannot connect console pipes with `connect_read_pipe`).
The dashboard quick buttons work through `control.jsonl` because `LocalLive`
maps the same three aliases before queueing a question.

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
- **Local TTS trade-offs.** Chatterbox Turbo is archived research (MIT) as of
  August 2026, is English-only, embeds a PerTh watermark in every clip, needs
  ~3 GB VRAM per worker and has a ~20–33 s cold load (hidden at session start
  by background warm-up, but a cold dashboard preview shows it). Its reference
  clips must be 5–120 s 16-bit PCM WAV and only voices you have consent to use
  should be cloned. Kokoro runs on CPU with 54 fixed voices; its espeak-ng /
  phonemizer dependencies are GPL-3.0. Windows SAPI is instant but robotic. See
  [`docs/tts-engines.md`](tts-engines.md).
- **Terminal encoding.** `console.py` reconfigures redirected stdout/stderr to
  UTF-8 and falls back to ASCII if a stream cannot be reconfigured, so symbols
  such as `→` and `…` cannot crash a session when output is piped or logged
  (the dashboard sets `PYTHONUTF8=1` for its child process as well).
- **Remote access needs a tunnel and HTTPS.** Microphone capture in a browser
  requires a secure context; use Tailscale Serve or a Cloudflare Tunnel in front
  of `127.0.0.1:8765` and set a token. Remote voice is push-to-talk (record →
  upload → local Whisper → model → TTS → download/play), not full duplex:
  expect ~4–5 s Whisper with `base` plus the model turn and TTS. Audio keys off
  a single shared token (no per-user accounts). Tailscale Serve is not enabled
  on this tailnet yet; enable it once via the link shown by `tailscale serve`.
- **Not verified / not ported:** pi agent operating a real third-party app
  through `steer_windows.py` end-to-end (the helper itself is tested against a
  tkinter window), Windows UI Automation/OCR, and barge-in/full-duplex audio.
  These are tracked in the alternatives review.

---

## 11. Tests

```powershell
# screen-agent: 186 tests, 47 skipped on Windows (herdr sockets, POSIX pty)
cd apps\screen-agent
uv run --locked python -m unittest discover -s tests -v

# dashboard: 126 tests on Windows, 3.9+ stdlib only
cd ..\dashboard
python -m unittest discover -s tests -v

# everything
just check
```

- `apps/screen-agent/tests/test_local_live.py` adds offline tests (41 in the original local-loop suite plus 4 for SSE streaming and the sentence/TTS pipeline): settings
  defaults/sanitization/env precedence (including TTS settings), tool-spec
  conversion, response normalization, frame encoding, mock OmniRoute HTTP
  client, missing choices, event ordering for the fold (`tool_call` before
  `response.completed`), tool round trip (`save_note`, failing `view_agent`,
  unknown tool, bad arguments), `model_error` fallback, settings hot reload
  (new model on next call + fresh `config`), `control.jsonl` ask/stop/malformed
  handling and quick-alias expansion, microphone utterance path, text cleanup,
  voice lookup/lists, auto ordering and voice-aware routing, auto fallback and
  explicit-engine failure, Chatterbox worker protocol/restart with a fake
  worker, TTS/audio fallback, SAPI synthesis, Whisper fallback wiring, and
  Windows launcher behavior.
- `apps/dashboard/tests/` adds TTS coverage: state availability, voice
  catalogs, WAV upload validation/storage/rejections, preview endpoint and WAV
  serving, persistent preview worker (round trip, warm reuse, error handling,
  close) with a stub `tts_cli.py`, settings validation for TTS, and page
  assertions for the new Command deck, voice controls and API paths.
- Remote access tests: `/api/health` open vs token gating, login page, cookie/
  Bearer/header/`?token=` auth, redirect stripping token, token file vs env
  precedence; remote voice upload success (transcript normalized, control ask
  `from:"remote"`, temp cleanup), no-live-run/stopped/old-run 400/409, upload
  validation and conversion/STT/empty/long errors 400/413/422/502/503,
  replies listing with audio URLs, `/api/audio` serving/traversal/missing
  errors, `TtsPreviewService.transcribe` with a stub worker, and `remote.html`
  self-contained/icon checks.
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
  - Chatterbox Turbo on RTX 3090 (CUDA 12.4, torch 2.6.0): warm replies
    2.3–3.3 s for 4–6 s of audio; GPU voice cloning from `nova`/`atlas`/
    `emma`/`echo` references; ~3.0 GB VRAM; cold load + warm-up ~20–33 s.
  - Dashboard voice UI driven by Playwright: switch engine to Kokoro (54
    voices, `af_heart`), select `am_michael`, set speed 1.2×, preview (1.2 s
    synth) and play the WAV, upload a reference WAV (auto-switches to
    Chatterbox, selects the new voice), revert to defaults; no console errors.
  - Live TTS end-to-end (run `20261230-165928`): dashboard start with voice on
    and `tts_engine=auto` → first reply after 30.2 s (free-model turn + TTS
    warm-up) with `tts_engine=chatterbox`, `voice=default`, `speech-1.wav`;
    live switch to `kokoro`/`am_michael`/1.1× → second reply in 14.1 s (free
    model latency varies; Kokoro synth itself ~1.2 s) with
    `tts_engine=kokoro`, `tts_voice=am_michael`, `speech-2.wav`; 2 `config`
    events with the latest recording `tts_engine=kokoro`,
    `tts_voice=am_michael`, `tts_speed=1.1`; no
    `audio_error`/`model_error`/`stt_error`.
  - Desktop shortcut created on the Desktop (`GPT-Live Screen Agent.lnk`);
    clicking it launched the chromeless Chrome app window at
    `http://127.0.0.1:8765/`; `just dash stop`/`--status` verified the
    launcher-managed server lifecycle.
  - macOS app + remote access: authorized this PC's SSH key on `pauls-laptop`
    (`pb`), built and installed `~/Desktop/GPT-Live.app` with `swiftc`
    (macOS 14.6.1 arm64, ad-hoc signed, `icon.icns`), enabled Tailscale Serve
    (`tailscale serve --bg 8765`) and verified HTTPS health + token/cookie
    redirect from the Mac. A diagnostic launch of the app showed
    `title=Remote voice · GPT-Live`, URL `https://tba-server.tail8ac87b.ts.net/remote`,
    state `Session stopped`, model `auto/best-free` — confirming WKWebView
    loaded the page, authenticated with the token cookie and fetched
    `/api/state`. Installed the Windows Startup shortcut `GPT-Live Dashboard`
    and verified it restarted the hidden dashboard after stopping it.
  - Overlay widget (`GPT-Live Overlay.app`): built with `swiftc` and installed
    at `~/Desktop/GPT-Live Overlay.app`; uses `macos/config.json` (Tailscale
    HTTPS URL + token) and a login LaunchAgent `com.pmb2.gpt-live-overlay`.
    A LaunchAgent diagnostic (via `EnvironmentVariables` in the plist) reported
    `title=GPT-Live Overlay`, URL `https://tba-server.tail8ac87b.ts.net/overlay`,
    `micActive=true`, `analyser=true`, `vadTimer=true`, `audioState="running"`,
    `micError=""`, `width=100`, `height=100`, `bubbleHidden=true` — confirming
    WKWebView authenticated, opened the microphone, started auto-listen VAD and
    kept the orb-only compact window. Playwright mock interactions verified:
    orb-only 100×100 state, hover-revealed chevron, expand to 380 px panel,
    resize width/height messages, streaming reply text then auto-hide after
    2.8 s, drag deltas + dragEnd, push-to-talk upload, auto VAD upload, wake
    word mismatch ignored / command stripped and asked / follow-up accepted,
    timestamps on every chat bubble, Auto listen off frees the mic, hide/show
    bridge, microphone error → **Allow microphone** / **Mic settings**
    → retry recovery, the left mute/listen toggle (persistent muted state,
    mic release/resume), and **Clear** chat (bubbles gone, old replies stay
    gone across polling, new ask reappears with timestamps), all with no page
    errors. The “Microphone unavailable: The request is not allowed…” error
    was traced to a stale TCC grant (ad-hoc rebuild changes cdhash);
    `tccutil reset Microphone com.pmb2.gpt-live-overlay` plus relaunch/Allow
    restored capture (TCC row then matched cdhash `fe622e09…`;
    `macos/reset-mic-permission.sh` automates the reset).
  - Windows silence, duplicates and latency (2026-12-30): found two
    `agent.py live` processes after an in-place dashboard reload orphaned the
    previous session and the overlay started a second one; both were removed.
    Added `session.json` adoption, verified by touching `server.py` during a
    live run — server pid stayed `139652`, session pid/run stayed
    `144608` / `20261230-185818`, message `Session adopted after dashboard
    restart.`, one agent process. Restarted the dashboard via the Startup
    shortcut (`pythonw` launcher), started a session via API (ready in 0.94 s)
    and transcribed through `/api/remote/transcribe` twice: 2.15 s first call
    (model load), **0.71 s warm** (STT 0.62 s) with `faster-whisper`, and no
    new Windows Terminal processes or visible terminal windows. Overlay
    timings were reduced (VAD 50 ms tick / 550 ms silence, await reply poll
    100 ms, initial reply timer 100 ms, session poll 150 ms, streaming
    36 ticks × 10 ms ≈ 0.36 s). Double audio fix: `POST /api/ask` accepts an
    optional `from` (overlay sends `"remote"`), `local_live._handle_control`
    tags remote sources, and `_say(source=...)` still synthesizes `speech-N.wav`
    and logs `reply` immediately (before local playback) but skips `play_fn`
    on the PC for remote questions; local dashboard/typed questions still
    play on the PC. Unit tests cover remote playback suppressed
    (`self.played == []`, WAV logged) and local playback unchanged. A fresh
    session (`20261230-193130`, pid `128740`) was started after the change
    and is running alone with auto listen + wake word re-enabled on the Mac.
    Playwright also verified the compact popup × close button immediately
    returns to 100×100, and microphone errors auto-hide after 5 s while
    background 3.5 s retries fail silently (error text cleared, popup stays
    hidden; explicit retry/unmute shows it again).
  - BUA Dive-inspired speedups (2026-12-30/31): `OmniRouteClient` now keeps a
    pooled keep-alive client and streams SSE content/tool-call deltas;
    `SpeechPipeline` synthesizes completed sentences while the model streams
    and joins them into `speech-N.wav`; overlay shows live partial text with
    status Streaming; auto mode transcribes then routes zero-turn local
    commands before `/api/ask`; dashboard prewarms `tts_cli.py serve` /
    `faster-whisper` at startup. Verified by `just check`: screen-agent 183
    tests (47 skipped), dashboard 126 tests, Playwright mock tests (partial
    streaming, local mute/unmute/clear commands, auto flow). Live run
    `20261230-214323`: `/api/remote/replies` exposed partial text at ~3.1 s
    while the model was still generating (status Streaming); first reply
    waited for session TTS warmup as expected, second multi-sentence reply
    was pipelined (prompt→model 4.1 s, reply with 10.5 s of Chatterbox audio
    logged 5.4 s after model completion). First `/api/remote/transcribe` after
    server start with prewarm was 0.90 s (STT 0.78 s) versus 2.15 s cold;
    warm ~0.62-0.72 s.
  - STT accuracy upgrade (2026-12-30/31): `local_speech` now auto-selects
    `large-v3-turbo` float16 on CUDA (with pip `nvidia-cublas-cu12` /
    `nvidia-cudnn-cu12` DLLs auto-registered) and `small` int8 on CPU, with
    `beam_size=5`, `best_of=5`, `condition_on_previous_text=False`,
    `without_timestamps=True` and VAD kept on; ffmpeg adds `highpass=f=80` and
    `-vn`; the overlay starts recording on the first loud tick, ends after
    750 ms of silence and records at 128 kbps. Verified by `just check`:
    screen-agent 186 tests (47 skipped), dashboard 126 tests; Playwright overlay
    mock test passed (auto VAD, wake word, local commands, partial streaming).
    Live dashboard worker after in-place reload (`tts_cli.py serve` pid 163856):
    `POST /api/remote/transcribe` with a 7.88 s WAV returned
    `stt_model=large-v3-turbo`; call 1 total **1.08 s** (STT 0.905 s), warm call
    2 total **0.30 s** (STT **0.187 s**) including ffmpeg conversion, vs `base`
    CPU warm ~0.62-0.78 s. `local_speech` direct warm: model load 2.67 s, first
    call 0.57 s, second 0.19 s. Live PC session restarted on the new code (run
    `20261230-224237`, pid 166884); Mac overlay relaunched without rebuild
    (new `partialActive`/`lastUserText` diagnostic fields, Status Live, 100x100).
  - Remote voice end-to-end (run `20261230-171520`, token auth enabled): a
    Kokoro-generated WAV "What is on the screen right now?" posted to
    `/api/remote/voice` → Whisper transcript matched in 4.3 s → `control.jsonl`
    ask `from:"remote"` → reply event `tts_engine:chatterbox`, `speech-1.wav` →
    `/api/remote/replies` returned `audio_url` → `/api/audio` served a 1.07 MB
    24 kHz WAV; no audio/model/stt errors. Without the token `/api/state`
    returned 401 while `/api/health` stayed 200 and the launcher reported
    running. Playwright on a 390×844 viewport verified the Unlock page, cookie
    login, remote page, Start/Stop session, fake-microphone MediaRecorder
    upload (422 empty speech handled cleanly), and no JS exceptions.

`python` on `PATH` is fine for the dashboard (stdlib only); the app itself uses
the uv-managed Python 3.12 venv.

---

## 12. Troubleshooting

| Symptom | Check / fix |
|---|---|
| Dashboard says `OmniRoute: offline` | OmniRoute at `base_url` is not answering or returned 401/5xx. Start it, verify `Invoke-WebRequest http://127.0.0.1:20128/v1/models -Headers @{Authorization="Bearer $env:OPENAI_COMPATIBLE_API_KEY"}`, or set `OMNIROUTE_API_KEY` / `OPENAI_COMPATIBLE_API_KEY`. Press **Refresh models**. |
| `model_error` / `Sorry, the model request failed` | 402/404/429/404/timeout from the selected free model. Pick `auto/best-free` or another free router in the dashboard; check OmniRoute logs/cooldowns; raise `OMNIROUTE_TIMEOUT` for slow models. |
| Model change in the dashboard does not apply | An environment variable (`LIVE_MODEL`, `BACKEND_MODEL`, `AGENT_MODEL`) overrides `settings.json`; remove it or edit the variable. Target/voice/minutes/fps need a new session. |
| `Speech output unavailable` / `audio_error` | Read the message: with `auto`, Chatterbox/Kokoro failures fall back to SAPI; an explicit engine does not. Run `just speech doctor`; for Chatterbox see `.data/tts-worker.log` (or `just speech setup --cpu --force` for CPU PyTorch); for SAPI test `Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak("test")`; check the output device. |
| Voice picker empty or preview fails | `just speech doctor`; run `just speech setup` for Kokoro files and the Chatterbox venv. Preview failures are shown under the controls (first Chatterbox load can take ~25 s). The oldest preview stays playable after a failed new preview. |
| Uploaded WAV rejected | Needs RIFF/WAVE, mono or stereo, 16-bit PCM, ≥8 kHz and 5–120 s, ≤25 MB; name must be letters/digits/space/`._-` and not `default`. Re-encode with `ffmpeg -i in.mp3 -ac 1 -ar 24000 -sample_fmt s16 out.wav`. |
| `Chatterbox Turbo is not installed` | Run `just speech setup`; verify `.tts-venv\Scripts\python.exe` and `tts_worker.py` exist. |
| Desktop shortcut does not open | Check the shortcut points at `pythonw.exe "...\apps\dashboard\launcher.py"` with icon `icon.ico`; recreate with `just dash shortcut`; read `.data/dashboard-server.log` on failure. |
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
- `docs/remote-access.md` — remote voice console, token auth, Tailscale Serve / Cloudflare Tunnel setup, native macOS app and troubleshooting
- `macos/README.md` — build/install the native `GPT-Live.app` on macOS
- `docs/tts-engines.md` — local TTS options, benchmarks, voices and troubleshooting
- `apps/dashboard/README.md` — panel reference, Command deck, launcher, settings schema, API, control protocol
- `apps/dashboard/launcher.py`, `icon.*`, `scripts/create-shortcut.ps1` — desktop app entry point and artwork
- `apps/steer/README-windows.md` — Windows desktop automation contract and limitations
- `prompt_engineering/live-agent/local-system-prompt.md` — local loop system prompt
- `tests` live in `apps/screen-agent/tests/` and `apps/dashboard/tests/`
