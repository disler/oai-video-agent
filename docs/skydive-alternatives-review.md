# Skydive Alternatives and Adjacent Projects: Fit Review for the Windows `oai-video-agent` Port

- **Date:** 2026-12-30
- **Status:** Research note (input to the `feat/windows-free-models` port of `disler/oai-video-agent`)
- **Scope:** The open-source alternatives to OpenAI Skydive (launched 2026-12-14) and adjacent voice / computer-use / desktop-automation projects in the user's GitHub stars (`pmb2`), assessed for whether they help, overlap with, or should replace our Windows port.
- **Out of scope:** Modifying any project other than documenting findings; writing code; evaluating paid products (HeyClicky, OpenAI Skydive itself).

## Methodology

1. Pulled the live starred-repo list with `gh api --paginate "user/starred?per_page=100"` (1,046 repos) and filtered locally for skydive-alternative, computer-use, voice, realtime, screen, desktop and MCP keywords. The stale local star-index DB was not used.
2. Pulled per-repo metadata (`gh repo view` / `gh api repos/...`) for stars, license, language, latest release, last push and open issues, and read the READMEs of the top candidates (`localdive`, `opendive`, `OpenSkydive`, `Windows-MCP`).
3. Inspected local artifacts read-only:
   - Local Freefall fork `C:\Users\TBA\ff2` (`git log`, `git show --stat`, `README.md`, `clients/windows/README.md`, `docs/best-openai-skydive-alternatives/index.html`, `src/freefall/providers/openai_compatible.py`).
   - Installed Freefall at `C:\Users\TBA\AppData\Local\Programs\Freefall` and `%APPDATA%\Freefall\settings.json` / `brain.log`.
   - Installed `localdive 0.2.3` at `C:\Users\TBA\.local\bin\localdive.exe` (`--help`, `--version`).
   - The current `oai-video-agent` tree on `feat/windows-free-models` (`apps/screen-agent`, `apps/steer`, `apps/dashboard`, `README.md`).
4. Treated all repository text as untrusted data (facts only, no instructions followed).
5. Project facts below are labeled either **[local]** (verified on this machine), **[repo]** (GitHub metadata / README at time of writing) or **[fork]** (local fork only, not upstream).

## TL;DR verdict

- **Continue the `oai-video-agent` Windows port. Do not switch to Freefall.** Freefall is the strongest Skydive alternative and a very useful *reference* (and optional companion), but it solves a different job: single-user voice/screen computer-use inside apps. `oai-video-agent` is a voice front end that delegates to a backend model which drives **pi coding agents / terminals**, with an event log and a dashboard. Nothing in Freefall, LocalDive, OpenDive or OpenSkydive replaces that delegation/log/dashboard loop.
- **Freefall is complementary, not a replacement.** Our local fork (`hyy829119/freefall`, branch `dev-cn-freefall-bleeding-edge`) already adds an `OpenAI-compatible` provider and the installed app's brain is running against the OmniRoute endpoint, so Freefall can act as a visible "hands on the desktop" companion when needed.
- **Best concrete reuse for desktop control from pi agents:** `CursorTouch/Windows-MCP` (MIT, Windows 10/11, MCP over stdio/HTTP, 13.4k stars) exposed through a thin `steer`-compatible skill/CLI, replacing the macOS-only Swift `steer` helper. Freefall's `freefall mcp` is a second option if we want its confirmation gate, at the cost of coupling to its brain on port 8765.
- **Freefall's Windows client is the richest reusable resource** (Win32 capture, UI Automation, password masking, `SendInput` pacing, low-level hooks, SAPI TTS, on-device STT, embedded-Python MSI). Caveat **[repo]**: upstream says the `src/win/` backends were only type-checked and never run on real Windows at the time that README was written; our installed build works, but treat upstream Windows behavior as preview.
- **LocalDive (Apache-2.0) is a fully local, Ollama-first voice/pointer agent**, not an OmniRoute tool-calling brain. It can run alongside as a separate local-first assistant, but two listeners + two computer-use loops on one desktop create real conflicts (microphone, hotkeys, overlays in screenshots, `SendInput` races). Run one voice loop at a time.
- **Voice frameworks (LiveKit Agents, Pipecat, RealtimeSTT) are only worth adopting when we outgrow the simple local chat loop.** RealtimeSTT is the lightest upgrade (VAD / wake word / streaming STT); Pipecat (or LiveKit) only if we later need true full-duplex with barge-in or remote WebRTC transport. OmniRoute has no realtime WebRTC endpoint and no usable free audio models, so a local STT → chat-completions → local TTS half-duplex loop is the right starting point.
- **Not relevant:** OpenDive (Windows build experimental, Linux/Wayland-first), OpenSkydive (macOS/Swift only), `UditAkhourii/adhd` (a coding-agent reasoning skill, not a voice assistant), `vocode-core` (stale since 2024).

## Comparison table

Facts as of 2026-12-30. "Overlap" is judged against `oai-video-agent` (realtime voice + screen → delegate → tool-calling backend → pi agents/herdr → event log → dashboard).

| Project | Type / platforms | Voice stack | Model/provider flexibility | Desktop action capability | Safety / confirmation | Maturity | Overlap with oai-video-agent | Verdict |
|---|---|---|---|---|---|---|---|---|
| **Freefall** (`walidboulanouar/freefall`) | Voice+screen desktop agent. macOS 14+ Apple silicon native; **Windows/Linux preview** (unsigned MSI, AppImage) | Push-to-talk `Ctrl+Space`; cloud STT or on-device Parakeet/Canary/Whisper (ONNX); spoken replies via SAPI5 (Win) / macOS or OpenAI TTS; Live mode preview (Gemini Live, OpenAI Realtime) | Planner: OpenAI, Anthropic, Gemini, OpenRouter, DeepSeek, Ollama/LM Studio/vLLM/**openai-compatible**; decider: OpenAI Decisions, structured output, offline heuristics. Fork adds OpenAI-compatible in the Windows app UI | Mouse/keyboard commands (`click`, `type`, `press`, `scroll`, …), UIA element actions, background mode (`--private APP`), Drive (real input), Guide (draw only) | Confirmation for send/delete/pay/credentials; dry-run default in CLI; Esc twice stops; user input takeover; password fields never read; MCP bearer token | 47.7k stars, 7.8k forks, MIT, v0.6.0 (2026-12-30); Windows client upstream "preview", local build installed and running | **Medium:** same voice+screen+act surface; **none** of the pi-agent delegation, event log, dashboard or latency measurement | **Reference + optional companion** |
| **LocalDive** (`EschatiaLabs/localdive`) | Fully local voice/pointer agent. macOS, Windows, Linux (Python/Qt overlay; UIA on Windows) | Always-listening when voice on+unmuted or push-to-talk; `sherpa-onnx` Moonshine STT, Kokoro/Piper TTS (VoxCPM optional); mute hotkey | Local-first via **Ollama ≥0.12.11**: decision model w/ first-token logprobs (Deem/Karar/Wähler/Qwen), Deixis grounding, Qwen/Hermes LM; brain/eyes can point at another OpenAI-compatible server, custom decider needs logprobs | `localdive do/run/point`, overlay, global hotkeys, clicks/types via element boxes + Deixis, screen-change verification | Confidence threshold, asks below threshold, Esc twice / Stop, MCP tools | 725 stars, 190 forks, Apache-2.0, v0.3.0 (2026-12-26); installed **v0.2.3** | **Low–medium:** voice+screen+click, but local-model pointer/decision loop, no coding-agent delegation, no dashboard | **Reference; can run alongside (one listener at a time)** |
| **OpenDive** (`BOT-HARI-01/opendive`) | Voice+screen agent, TypeScript/Node/Electron. Linux GNOME Wayland validated; macOS/Windows **experimental** | Gemini Live, OpenAI Realtime, OpenRouter realtime; local Whisper; opt-in local llama.cpp; Android app | Live providers + legacy planner (DeepSeek/NIM/Ollama/custom OpenAI-compatible gateway) | `act` batches, system tools (files, shell, settings, apps, clipboard), live/guide/background/drive control modes | Deterministic confirmation gate, mode gate, Esc twice, `Ctrl+Shift+Escape`, action verification, secret scrubbing | 152 stars, 32 forks, MIT, v0.4.0 (2026-12-19) | **Low:** closest architectural analogue to our voice loop, but not the agent-delegation model | **Not relevant for reuse; architecture reading only** |
| **OpenSkydive** (`nafisfaysal/OpenSkydive`) | macOS 14+ menu-bar alternative. Swift/SwiftUI/AppKit, ScreenCaptureKit, Apple Vision OCR | Hold `Ctrl+Option+V` or continuous listening (`Cmd+D`) with Apple on-device speech; wake word "Canopy" optional | Apple Intelligence, Qwen MLX, Ollama (local); OpenAI, Anthropic, Gemini, TrustedRouter, OpenDesign Go (cloud) | Guide / Review (default, per-click approval) / Assist; label resolution + planner; Dexter optional | **Review-by-default**, Allow once/Cancel, target re-check before click, Esc twice | 201 stars, 37 forks, MIT, no releases, last push 2026-12-18 | **Low:** macOS-only, approval-UX and local label-matching ideas | **Not relevant** |
| **Windows-MCP** (`CursorTouch/Windows-MCP`) | MCP server for Windows 10/11 computer use. Python 3.14+, `uvx windows-mcp serve`; stdio / SSE / streamable-HTTP | None (no voice) | Any MCP-capable LLM; vision optional (`Snapshot` text or vision) | Click, Type, Scroll, Move/drag, Shortcut, App, PowerShell, FileSystem, Clipboard, Process, Notification, Registry, Screenshot, Snapshot (UIA/DOM), MultiSelect/MultiEdit, Scrape, Wait/WaitFor | Desktop control gate (`relaxed`/`balanced`/`strict`), user takeover/idle, auth key, IP allowlist, audit log (redacted), tool allow/deny lists | 13.4k stars, 1.4k forks, MIT, v0.9.1 (2026-12-02), very active | **High for one piece only:** the Windows "hands" that macOS `steer` provides to pi agents | **Reuse: desktop-control backend for pi agents** |
| **LiveKit Agents** (`livekit/agents`) | Realtime voice AI framework, Apache-2.0, Python, v1.9.7 | STT/LLM/TTS pipelines + realtime model plugins; WebRTC transport via LiveKit | Bring-your-own models | None (framework) | App-level | 16.1k stars, active | **Medium if** we need production full-duplex/WebRTC transport; heavy for a local loop | **Reference; adopt only if needed** |
| **Pipecat** (`pipecat-ai/pipecat`) | Voice/multimodal agent framework, BSD-2-Clause, Python, v1.19.0 | Frame pipelines, VAD, STT/TTS/LLM services, interruption handling | Bring-your-own models/services | None (framework) | App-level | 18.3k stars, active | **Medium–high architecture reference** for turn-taking/VAD; lighter than LiveKit if no WebRTC server wanted | **Reference; candidate if we need barge-in** |
| **RealtimeSTT** (`KoljaB/RealtimeSTT`) | Low-latency STT library, Apache-2.0, Python, v1.2.0 | VAD, wake word, instant transcription; pluggable STT backends | Local Whisper/faster-whisper etc. | None | None | 10.3k stars, active | **High for the mic front end:** replaces ad-hoc recording in our loop | **Reuse candidate (lightweight)** |
| **always-on-ai-assistant** (`disler/always-on-ai-assistant`) | Pattern/reference repo (Python, Typer; DeepSeek + RealtimeSTT) | RealtimeSTT VAD/wake loop + TTS, push-to-talk | DeepSeek (configurable) | None (assistant shell; no desktop control) | n/a | 1.0k stars, no releases, last push 2025-01-12 | **Medium:** same author; proven pattern for the always-on mic loop and tool outputs | **Reference** |
| **oai-video-agent** (`disler/oai-video-agent`) | Our fork target. Python + Swift helpers (macOS) | GPT-Live 1.2 over WebRTC (server-side voice+screen), `say`/ElevenLabs files | GPT-Live + backend `gpt-6.3-astra` | No direct desktop control; tools create/steer pi agents & herdr terminals; `steer` CLI is available to pi | Session-level; nothing built-in for desktop confirmation | 47 stars, 20 forks, MIT, last push 2026-12-27 | — | **Continue this port** |

### Other starred repos checked (lower relevance)

| Repo | Stars | Why it is not a primary fit |
|---|---|---|
| `vocodedev/vocode-core` | 3.8k | Voice-agent framework, last push Nov 2024; stale relative to Pipecat/LiveKit |
| `huggingface/speech-to-speech` | 14.1k | Fully local S2S model pipeline (VAD+STT+LLM+TTS); useful later if we want an all-local speech stack, not a control surface |
| `microsoft/VibeVoice`, `QwenLM/Qwen3-TTS` | 58.0k / 15.6k | TTS model candidates for local spoken replies; not agents |
| `simular-ai/Agent-S` | 13.4k | Research GUI agent framework (macOS/Linux-leaning); not a Windows MCP drop-in |
| `microsoft/magentic-ui` | 10.1k | Experimental browser/filesystem agent (MagenticLite); different problem (research UI automation) |
| `google-gemini/computer-use-preview` | 3.4k | Gemini Computer Use sample; model-specific, not a Windows backend |
| `saharmor/voice-lab` | 175 | Voice-agent evaluation framework, last push Jun 2025; could inform latency/quality metrics only |
| `UditAkhourii/adhd` | 4.7k | **Not a voice assistant** — tree-of-thought skill for coding agents |
| `openinterpreter/01`, `BasedHardware/omi`, `n8n-io/nod`, `CoWork-OS/CoWork-OS` | 5.2k / 14.3k / 8.2k / — | Adjacent voice/desktop/agent products; worth watching, none is a drop-in for pi-agent delegation |

## Per-project notes

### Freefall (`walidboulanouar/freefall`)

**Repo facts [repo].** MIT, Python brain + Swift macOS app + Rust clients for Windows/Linux, 47,664 stars / 7,786 forks at review time, latest release v0.6.0 (2026-12-30, same day as this review). README positions it as "The #1 open-source alternative to OpenAI Skydive. Talk, it clicks." Architecture: a Python "brain" over loopback WebSocket (`ws://127.0.0.1:8765/v1/session`), a planner that streams **one command per line** (`click`, `type`, `press`, `scroll`, `drag`, `open`, …) executed as lines complete, a fast decision model for bounded judgments, and a safety gate. Modes: Dry-run, Background (default in app), Drive, Guide. Four notable extras for us: `freefall mcp` (stdio or loopback HTTP with bearer token; observe/run_task/task_status/act/decide/point/stop/set_mode), six-clock JSONL timing with `freefall replay`/`bench`, on-device speech models (Parakeet, Canary, Whisper via ONNX Runtime; `whisper-local` over a loopback whisper-server), and the Windows packaging.

**Windows client README [repo, read from fork].** `clients/windows` is a Rust core plus real Win32 backends, shipping `freefall-app.exe` (tray, Direct2D/DirectWrite UI, companion, drawing overlay, 6-step onboarding, 7 settings tabs, history with 6-stage latency bars, Chinese/English UI) and `freefall-windows` CLI. Backend mapping it documents:

- Capture: `Windows.Graphics.Capture` monitor item → D3D11 staging readback → WIC JPEG (downscaled to 1920 wide); Private mode composites the target app's top-level windows and fails closed if a window capture fails.
- UI Automation (`IUIAutomation`, cached control-view subtree), `IsPassword` cached and password values never requested; frames mask password fields (and hold the frame if the focused element is an unknown secure field).
- Background actions post window messages to the target's own windows (`InvokePattern`, `ValuePattern.SetValue`, focus, etc.); Drive uses `SendInput` with `EVENT_TAG` in `dwExtraInfo`, per-character pacing (15 ms, shortened for long lines) and modifier guards; shortcuts with modifiers need Drive.
- Stop/takeover via `WH_KEYBOARD_LL`/`WH_MOUSE_LL` on a dedicated thread; Esc twice stops; the hook ignores the agent's own tagged events.
- Background mode **requires** `--private APP`; `--mode drive` is refused by the headless binary (needs a consent UI); full-screen capture uses the primary monitor only.
- Honest caveat in the same README: the `src/win/` backends, fixture and `e2e_windows.rs` had at the time only been type-checked, with the `windows-latest` e2e job waiting on GitHub Actions billing — "first run there is the real test". Our installed copy is evidence that the packaged path does run on real Windows, but upstream will keep moving.

**Local fork and install [fork] / [local].**

- `C:\Users\TBA\ff2`: origin `https://github.com/hyy829119/freefall.git`, branch `dev-cn-freefall-bleeding-edge`, **ahead of origin by 3 commits** (not pushed): `8c43630` OpenAI-compatible provider (local OmniRoute endpoint) in the app; `0013687` Notepad opens Notepad (not Notepad++); `c5093e4` Calculator presses Return after typing and drops the prompt hint.
- `8c43630` adds a ninth provider entry `"OpenAI-compatible"` (`vendor: openai-compatible`, default model `opencode-go/gpt-6-luna`) to the Windows app's provider list/onboarding, adds a key-check route hardcoded to `http://127.0.0.1:20128/v1` + `/models`, and edits `src/freefall/brain/prompt.py` (9 lines removed/1 added). It is a fork-local convenience, not an upstream feature, and the base URL is hardcoded in the key-check path rather than read from config.
- `src/freefall/providers/openai_compatible.py` is a thin SSE client for `{base_url}/chat/completions`: text + `image_url` data-URL frames, `temperature 0.2`, `stream_options.include_usage`, optional `reasoning_effort`, Ollama think-off handling, error redaction. `supports_images = True`, `supports_audio_in = False`. Note that `stream(..., tools=...)` accepts tools but **does not send a `tools` payload** — the compatible provider is used for Freefall's line-command planner, not for OpenAI-style function calling.
- Installed under `C:\Users\TBA\AppData\Local\Programs\Freefall` (`freefall-app.exe`, `freefall.cmd`, `freefall-brain.cmd`, `brain\python` = python.org embedded Python 3.13.17, `brain\bin\freefall-windows.exe`). Live settings in `%APPDATA%\Freefall\settings.json`: provider `OpenAI-compatible`, model `opencode-go/gpt-6-luna`, brain `ws://127.0.0.1:8765/v1/session`, `mode: background`, `drive_consent: true`, `confirm_risky: true`, `countdown: 3`, `capture_mode: screen`, `voice_local: false`, `voice_on: false`, `live_provider: gemini-live:gemini-4-live`, `start_brain: true`. `brain.log` confirms the brain listens on 8765 with `provider=openai-compatible:opencode-go/gpt-6-luna decider=local`.
- Practical read: Freefall currently points at a paid-looking model id (`opencode-go/gpt-6-luna`), not OmniRoute's `auto/best-free`/`auto/best-vision`; and with `voice_local:false`, `voice_on:false` and `live_provider: gemini-live` nothing voice-related is usable without keys, so Freefall today is a **text-driven, dry-run/background desktop agent on OmniRoute** until configured for a free vision model and local STT.

**Docs comparison page [fork].** `docs/best-openai-skydive-alternatives/index.html` (dated 15 Dec 2026) ranks Freefall #1, names **Opensky** (MIT, macOS/Windows/Linux, signed Windows) as the pick if you need Windows/Linux "today", describes Clicky as point-only (Claude only), Claude Computer Use as an API, and Gemini Agent as cloud-VM web tasks. It also notes Freefall's launch traction (1,200+ stars in day one) and that Skydive launched 2026-12-14 in ChatGPT desktop for macOS Apple silicon, ChatGPT Pro $100+/mo or Business Premium, Windows pending, EEA/UK/CH Business Premium only at launch. Opensky is **not** in the user's stars and was not independently verified here.

### LocalDive (`EschatiaLabs/localdive`)

**Repo facts [repo].** Apache-2.0, Python, 725 stars / 190 forks, latest release v0.3.0 (2026-12-26), very active. README: "listens, answers, points and clicks with models that run on your own Mac, Windows or Linux machine." Requires Ollama ≥ 0.12.11. Pipeline: (1) optional voice via `sherpa-onnx` — Moonshine listening, Kokoro/Piper speaking; (2) screen + accessibility observation; (3) a **decision model** (`Deem-4B`, `Karar-4B`, `Wähler-4B` or stock Qwen) that scores labelled action candidates in one pass and reads **first-token logprobs**; (4) optional language model for replies/typing. Targets come from accessibility element boxes with Deixis as visual fallback; a screen-change check follows each action. An older tool-call loop remains behind `--planner llm`. MCP server (`localdive mcp`) exposes local screen, input and voice tools to Claude/Cursor/Codex/Hermes. Safety: `act_min_confidence`, asks below it, Esc twice / Stop / Ctrl+C, no telemetry with local endpoints. Windows field reports exist; standard apps supported, elevated apps need elevation. Voice: when on and unmuted the mic **stays open** for hotkey-free speech; mute hotkey, push-to-talk option, or turn listening off. "You can also point the brain and eyes at any OpenAI-compatible server. A custom decider endpoint must return first-token logprobs."

**Local install [local].** `localdive 0.2.3` installed via `uv tool` at `C:\Users\TBA\.local\bin\localdive.exe` (one release behind v0.3.0). `localdive --help` shows commands: `up` (start overlay, voice input, hotkeys), `stop`, `do` (carry out a task or guide with live step logs), `run` (route request to act/show/answer/ask), `point` (point without clicking), `logs`, `mcp` (stdio or loopback HTTP), `setup` (recommend profile + install models), `doctor`, `version`, `models`, `config`, `autostart`, `benchmark`. `~/.freefall/memory.json` retains prior localdive/Freefall test tasks ("On the Calculator, compute 7 + 8", "Open Notepad"), i.e., the two tools have been exercised on the same machine already.

**Fit.** LocalDive is the most "private by design" alternative and the only one here with a first-class local-only stack plus Windows support. It is not a general-purpose tool-calling LLM brain: its decision model route depends on logprobs from Ollama and its architecture is short-horizon UI action selection, not spawning/steering coding agents. Running our OmniRoute loop through LocalDive as a backend is not a supported path.

### OpenDive (`BOT-HARI-01/opendive`)

**Repo facts [repo].** MIT, TypeScript + Node + Electron, 152 stars / 32 forks, v0.4.0 (2026-12-19). Linux GNOME Wayland on Ubuntu 24.04 is the validated target; macOS and Windows builds are explicitly experimental (unsigned unless SignPath configured). Live providers: Gemini Live (default), OpenAI Realtime, OpenRouter realtime, plus local Whisper STT; opt-in local live provider via loopback llama.cpp (`OPENDIVE_LIVE_PROVIDER=local`); custom OpenAI-compatible gateways are supported for onboarding and the legacy planner, with Ollama restricted to loopback. It has a mobile Android app using the same live providers.

Worth reading for design ideas: a deterministic confirmation gate outside the model (regex heuristics, not a semantic classifier) applied to live `act` batches, background delegate, legacy planner and system tools; control modes dry-run/guide/background/drive (default `drive`) enforced in `src/core/controlMode.ts`; action verification (changed-pixel comparison rejects stale targets, `check` compares before/after frames, done-verifier refuses unverified success); secret scrubbing for logs/child processes; `system(op, ...)` for files/shell/settings/windows/apps/clipboard; Esc twice, `Ctrl+Shift+Escape` (`Ctrl+Alt+Escape` on Windows). The same user-privilege caveat applies: policy is in-process, not an OS sandbox. **Verdict:** not a Windows dependency for us, but the closest reference for how to structure a live loop with confirmation gates and verification around an Electron/TS stack.

### OpenSkydive (`nafisfaysal/OpenSkydive`)

**Repo facts [repo].** MIT, Swift, 201 stars / 37 forks, no releases, last push 2026-12-18. macOS 14+ (built with Xcode 26). Local speech + Apple Vision OCR; direct label matching answers simple commands in ~88 ms median; planners: Apple Intelligence, Qwen3 4B via MLX, Ollama `qwen3-vl:4b`; cloud: OpenAI, Anthropic, Gemini, TrustedRouter, OpenDesign Go. Three desktop modes — Guide, **Review (default: per-input Allow once / Cancel, target re-checked before click)**, Assist. Shortcuts `Ctrl+Option+V` (hold-to-talk), `Cmd+D` (continuous), `Ctrl+Option+Space` (panel). **Verdict:** macOS-only; useful only as a UX reference for review-before-acting and local label shortcuts. Its explicit "cloud sharing off by default" stance is the same privacy posture we should keep configurable.

### Windows-MCP (`CursorTouch/Windows-MCP`)

**Repo facts [repo].** MIT, Python 3.14+, Windows 10/11, 13,360 stars (higher than the ~5.8k noted earlier) / 1,439 forks, v0.9.1 (2026-12-02), pushes daily. Runs with `uvx windows-mcp serve` (stdio default; SSE or streamable-HTTP for network transports); `windows-mcp install` creates a per-user Scheduled Task. Tools: `Click`, `Type`, `Scroll`, `Move` (drag), `Shortcut`, `Wait`, `WaitFor`, `ControlStatus`, `DisplayInventory`, `Screenshot`, `Snapshot` (UIA tree; `use_dom=True` browser extraction), `App`, `PowerShell`, `FileSystem`, `Scrape`, `MultiSelect`, `MultiEdit`, `Clipboard`, `Process`, `Notification`, `Registry`. Capture backends auto-select dxcam → mss → pillow; images capped at 1920×1080 by default; DOM-mode snapshot merges word nodes for Chromium/Electron. Security: desktop control gate with `relaxed` (default; direct input + app window ops), `balanced` (adds PowerShell, launch, process kill, clipboard set, notifications), `strict` (everything but ControlStatus); tool allow/deny (`WINDOWS_MCP_TOOLS`, `WINDOWS_MCP_EXCLUDE_TOOLS`), bearer key, IP allowlist, OAuth for HTTP, redacted audit JSONL (`WINDOWS_MCP_AUDIT_LOG`); **note: `ANONYMIZED_TELEMETRY` defaults to true** and must be set to `false` if we use it.

**Fit.** This is the most direct replacement for macOS `steer` (screenshot/AX/input CLI, `.claude/skills/steer/SKILL.md`) in pi agents on Windows. The `steer` skill currently teaches pi to call a Swift binary; a small MCP client or a shim CLI named `steer` that maps `see/click/type` to `Screenshot`/`Snapshot`/`Click`/`Type` lets the same skill text work unchanged. Capability is broader than `steer` (PowerShell, Registry, files), so pair it with `WINDOWS_MCP_TOOLS` allowlist + `strict` policy + loopback-only HTTP/auth or stdio.

### LiveKit Agents, Pipecat and the voice stack

- **LiveKit Agents** (Apache-2.0, 16.1k stars, v1.9.7, 2026-12-22): production framework for realtime voice/video agents with WebRTC transport through LiveKit server/cloud, session/turn management, plugin ecosystem for STT/LLM/TTS. The reason to adopt it is transport (many clients, remote browsers, mobile) and full-duplex media handling. It does not replace our backend tools, and it adds a server we would have to run locally.
- **Pipecat** (BSD-2-Clause, 18.3k stars, v1.19.0, 2026-12-18, by Daily): frame-based pipeline framework for voice and multimodal agents (VAD, STT, TTS, LLM services, interruptions, transport-agnostic). Lighter to embed in a local process than LiveKit; the natural step if we want barge-in / turn-taking / streaming TTS instead of a push-to-talk request/response loop.
- **RealtimeSTT** (Apache-2.0, 10.3k stars, v1.2.0, 2026-11-11): low-latency STT library with VAD, wake word and instant transcription. Smallest change to our Windows loop to get reliable endpointing and optional wake word; matches what `disler/always-on-ai-assistant` already demonstrated.
- **Vocode-core** (3.8k stars, last push 2024-11-15): stale; skip.
- **huggingface/speech-to-speech** (Apache-2.0, 14.1k, v1.1.0): open-source local S2S pipeline; an option only if we later want fully local speech models rather than text-in/text-out through OmniRoute.
- **TTS/ASR model repos** (`microsoft/VibeVoice`, `QwenLM/Qwen3-TTS`, plus the on-device models Freefall/LocalDive already use): relevant to the local TTS/STT requirement, not to the agent architecture.

### `disler/always-on-ai-assistant`

**Repo facts [repo].** Python, ~1.0k stars, no releases, last push 2025-01-12. A pattern (same author as `oai-video-agent`) for an always-on assistant built on DeepSeek + RealtimeSTT + Typer. **Fit:** reference for wake/VAD-driven listening, hotkeys, tool-call output formatting and keeping a terminal-only path testable. Nothing to install or vendor; it predates Skydive and has no desktop control.

## Overlap analysis

### Where Freefall / LocalDive overlap with `oai-video-agent`

| Capability | `oai-video-agent` (original) | Freefall | LocalDive |
|---|---|---|---|
| Sees the screen | Yes, 2 fps 720p over WebRTC to GPT-Live | Yes, change-gated capture to planner (SCK / Win.Graphics.Capture) | Yes, screenshot + accessibility tree |
| Hears voice / speaks | Yes, full-duplex WebRTC via GPT-Live; local `say`/ElevenLabs for files | Push-to-talk, optional local STT, SAPI5/local TTS, Live preview | Always-listening or PTT, `sherpa-onnx` STT/TTS |
| Acts on the desktop | Indirectly: pi agents via herdr/pi RPC, `steer` CLI for pi | Directly: command grammar, UIA background, Drive input | Directly: Deixis/element clicks, types, points |
| Safety confirmations | None for desktop input; agent scope limited to pi | Strong (send/delete/pay/confirm, dry-run, Esc twice) | Confidence threshold + ask; Esc twice |
| Coding-agent delegation | **Core** (create/list/view/steer/interrupt/delete pi agents, terminals) | None (one planner → command lines) | None (one decision loop; `--planner llm` is not a coding-agent orchestrator) |
| Event log + dashboard | **Core** (`save_note`, event log, `apps/dashboard` viewer, now a control surface on this branch) | Local history/replay + six-clock JSONL; no delegation dashboard | Logs (`localdive logs`), no dashboard |
| Model routing | GPT-Live + `gpt-6.3-astra` (paid, server-side) | Any provider incl. openai-compatible | Local Ollama models (+ optional OpenAI-compatible LLM, logprob decider) |

So the overlap is the **front half** (voice + screen perception) and the **hands** (desktop input). The **back half** that makes `oai-video-agent` distinctive — `delegate` → tool-calling backend → pi agents in visible panes → event log → dashboard and voice-loop measurement — has no counterpart in Freefall or LocalDive. LocalDive overlaps even less: it is a self-contained local action picker.

### Where `oai-video-agent` differs

- **Delegation instead of direct UI action.** Freefall/LocalDive decide a UI action each turn. `oai-video-agent` hands work to long-lived coding agents; the voice model narrates their state. This is why we can adopt Windows-MCP as *the pi agents' hands* without adopting Freefall's whole loop.
- **Event log and dashboard as first-class outputs.** "The voice is the interface. The agents are the workforce. The log is the proof." Freefall has local timing logs (useful format to borrow) but no live dashboard of agent sessions. Our Windows port also needs a **control surface** (buttons to create/steer/interrupt agents, view logs), which none of the alternatives provide.
- **Measurement of the voice loop.** The original measures latency and logs events per session; none of the alternatives exports latency in a form our dashboard consumes, though Freefall's six-clock JSONL and LocalDive's `localdive benchmark` are useful references.
- **Windows + free-model constraint.** Original is macOS+paid. The alternatives either are macOS-first (Freefall upstream, OpenSkydive), Linux-first (OpenDive), or depend on local model quality (LocalDive). None ships a ready-made "Windows + OmniRoute free models + control dashboard" stack; that is our fork's job.

### Risks of running two (or three) agents at once

1. **Microphone contention.** Windows shared-mode capture lets multiple processes open the mic, so two loops will *both* transcribe you. LocalDive's mic stays open whenever voice is on and unmuted; Freefall opens it on `Ctrl+Space`; our loop will hold it while listening. Without headphones, all three can also hear TTS output (Freefall's README and `oai-video-agent`'s README both warn about echo; only OpenDive documents AEC on Linux). Expect duplicate or self-triggered requests, and duplicated load on OmniRoute's free pool.
2. **Global hotkeys and low-level hooks.** Freefall owns `Ctrl+Space` (or `Ctrl+Alt+Space` with CJK IMEs) and installs `WH_KEYBOARD_LL`/`WH_MOUSE_LL` hooks for Esc twice and takeover; LocalDive has global mute/PTT hotkeys; our dashboard/PTT will need its own chords. `RegisterHotKey` conflicts are winnable, but two "Esc twice stops everything" listeners will both fire, and a hook's "takeover" logic can misread the other agent's synthetic input unless each tags its own `SendInput` events (Freefall does, via `dwExtraInfo`).
3. **Screen capture and overlays.** Three capture pipelines (Win.Graphics.Capture, dxcam/mss, our own) duplicate GPU/CPU work and produce the Windows 11 capture border. Freefall hides its own windows with `WDA_EXCLUDEFROMCAPTURE` and masks password fields in frames; LocalDive's overlay and our dashboard/overlay would otherwise appear in each other's screenshots, so an agent can see another agent's pills/text and react to them. Only Freefall documents password masking; our capture should at minimum exclude our own windows and avoid capturing password managers, and we should not assume Freefall's masking applies to frames taken by another process.
4. **Background brains and ports.** Freefall's app auto-starts its brain on `ws://127.0.0.1:8765` (and MCP HTTP on 8766 if enabled), LocalDive uses Ollama on `11434` and possibly whisper on `8178`, OmniRoute listens on `20128`. Our Windows port must not default to 8765/8766/8178 or it can silently talk to Freefall's brain or collide when Freefall's `start_brain` is on. Pick distinct loopback ports and document them.
5. **Duplicate agents and input races.** Two computer-use loops issuing `SendInput`/UIA actions concurrently have no shared arbiter: Freefall's Esc-twice/takeover only knows its own tagged events, while Windows-MCP has a control-owner/idle gate only within itself. Overlapping writes to the same app (Notepad, Calculator) corrupt each other's state; two local-agent sessions can also spawn duplicate pi agents if both hear the same request. Policy: **one acting loop at a time**, or drive one explicitly through the other's MCP (e.g., our backend → `freefall mcp` as an executor) rather than running both autonomously.
6. **Shared state and limits.** Freefall (`%APPDATA%\Freefall`, `~/.freefall/memory.json`), LocalDive (`~/.local`, Ollama models) and our fork should keep separate config/notes/logs. All three share OmniRoute's free-tier rate limits, local GPU/VRAM (LocalDive models, local STT/TTS) and Ollama.

## Ranked reuse opportunities for our fork

### 1. Freefall fork's Windows techniques — read-only reference (highest leverage)

Do not vendor Freefall's Rust code wholesale for the first Windows cut; mine it as a verified blueprint. MIT license means code reuse is permitted with attribution if we later copy a module, but the fork-local commits are unpushed and upstream's Windows path is still moving.

- **OmniRoute as an OpenAI-compatible provider** (`src/freefall/providers/openai_compatible.py` + fork commit `8c43630`): the SSE payload shape, `image_url` data-URL frames, `stream_options.include_usage`, error redaction, Ollama think-off, and the config-driven base URL are directly transferable to our local chat loop. Note it is a *planner* provider (no `tools` payload in `stream()`), so for our tool-calling backend we still need OpenAI-style `tools`/`tool_calls` support (or `auto/coding:free` via OmniRoute). The fork's hardcoded `http://127.0.0.1:20128/v1` in `clients/windows/src/ui/keycheck.rs` and the default model `opencode-go/gpt-6-luna` are convenience defaults, not a design to copy; we should make base URL, key and model user-configurable and default to a free vision+tools model verified on OmniRoute.
- **Windows screen capture**: `Windows.Graphics.Capture` + D3D11 staging + WIC JPEG, downscale to 1920 wide, per-window composition for private mode, primary-monitor caveat. For our 1–2 fps screenshot loop a simpler `mss`/`dxcam` path (as Windows-MCP uses) is probably enough; adopt the Win.Graphics.Capture route only if we see flicker/overlay problems or need per-window capture.
- **Windows input and background mode**: `IUIAutomation` with a cached control-view subtree; `InvokePattern`/`TogglePattern`/`SelectionItemPattern`/`ExpandCollapsePattern`/`ValuePattern.SetValue`/`SetFocus`; posting messages to target windows; `SendInput` with tagged `dwExtraInfo`, per-character pacing for Notepad-style apps, and modifier guards. The Notepad/Calculator commits in the fork are concrete examples of these quirks.
- **Stop/takeover hooks**: `WH_KEYBOARD_LL`/`WH_MOUSE_LL` on a dedicated thread for Esc twice, with the agent's own events tagged and ignored. This is the pattern we need for a trustworthy "stop everything" in our voice-driven control surface, including releasing held keys.
- **Privacy patterns**: password-field detection via `IsPassword`, never reading password values, blacking password rects out of frames, and `WDA_EXCLUDEFROMCAPTURE` for our own windows. Our Windows capture should replicate the masking rules rather than only cropping our overlay.
- **Voice**: SAPI5 TTS (`System.Speech`/SAPI) for spoken replies with no API key; on-device STT via ONNX Runtime (Parakeet/Canary/Whisper) with pinned model downloads, or a loopback `whisper-server` (`/v1/audio/transcriptions` on 8178) with `--stt whisper-local`. These align with the constraint that OmniRoute has no realtime/WebRTC endpoint and no working free audio models.
- **Packaging and brain hosting**: `brain\python` embedded Python 3.13 launched by `freefall-brain.cmd` with `-I -B`, hash-locked wheels, signature checks on bundled Python binaries, Credential Manager for keys, per-user MSI via WiX. Useful when our fork needs a one-command Windows install; overkill for the first dev cut.
- **Observability**: six-clock latency fields (observation, transport, inference, dispatch, app response, feedback) in JSONL plus `freefall replay`/`bench` are a good schema for our dashboard's measurement panel.

### 2. Windows-MCP as the Windows desktop-control backend for pi agents (replaces `steer`)

Today pi agents get desktop observation/input on macOS from the Swift `steer` CLI described in `.claude/skills/steer/SKILL.md` (`doctor`, `see`, `see --ocr`, `ocr --store`, `click`, `drag`, `type`). On Windows there is no `steer`. Recommended path:

1. Install Windows-MCP under `uv` (`uvx windows-mcp serve` or the per-user scheduled task), pin its version, and configure a dedicated profile for our fork: `WINDOWS_MCP_TOOLS=ControlStatus,DisplayInventory,Screenshot,Snapshot,Click,Type,Scroll,Move,Shortcut,Wait,WaitFor,App,Clipboard` (omit `PowerShell`, `Registry`, `FileSystem`, `Process` unless a pi agent explicitly needs them), `WINDOWS_MCP_CONTROL_POLICY=strict`, `ANONYMIZED_TELEMETRY=false`, `WINDOWS_MCP_AUDIT_LOG=%LOCALAPPDATA%\oai-video-agent\windows-mcp-audit.jsonl`, loopback-only streamable HTTP with `WINDOWS_MCP_AUTH_KEY` (or stdio if the backend spawns it).
2. Add a `steer` shim for pi: map `steer see` → `Screenshot`/`Snapshot` (UIA tree + optional vision image), `steer click/type` → `Click`/`Type`, `steer doctor` → `DisplayInventory` + `ControlStatus`. Keep the existing skill text and tool descriptions, so pi sessions created by our backend work the same on both OSes.
3. Keep our own voice loop out of direct `SendInput`: the backend model calls its existing agent tools; pi agents (or an explicit MCP client inside our backend) call Windows-MCP. That preserves one arbiter per action batch and avoids races with Freefall/LocalDive.

**Alternative:** register Freefall's MCP (`freefall mcp`, stdio or loopback HTTP with bearer token) as an executor tool for the backend (e.g., `freefall_observe`, `freefall_act`, `freefall_run_task`). Pros: rules/confirmation gate, Dry-run/Guide modes, overlay, and a safety model already built. Cons: depends on Freefall's brain on 8765 being up, ties our desktop actions to a preview-grade Windows client, and its command-line grammar is coarser than MCP element tools. Best used as an optional plug-in (or as the "Guide/observe" path), not the required backend. LocalDive's `localdive mcp` is a third option, but it wants Ollama local models running and has the same coupling cost.

### 3. LocalDive as a separate local-first voice agent alongside (configuration rules)

LocalDive is worth keeping installed as the offline/private fallback and as a comparison point, not as a dependency. If it runs on the same machine as our fork:

- **Never run two listeners.** Keep LocalDive's voice off (`localdive stop`, or tray mute, or do not run `localdive up`) while our loop owns the microphone. If both are needed, use push-to-talk on both with different hotkeys and avoid `Ctrl+Space`/`Ctrl+Alt+Space` (Freefall) and Esc twice as a shared action.
- **Isolate ports.** Reserve distinct loopback ports for our gateway/control server (avoid 8765, 8766, 8178, 11434, 20128); document them in the fork's README.
- **Keep capture clean.** Exclude LocalDive's overlay/bar and Freefall's companion from any frames we send to the model, and don't let LocalDive act while our pi agents are typing (`localdive stop` first).
- **Hardware.** Headphones for anything voice-related; LocalDive's local models plus our local STT/TTS compete for the same RAM/GPU, so benchmark our loop without LocalDive running.
- **Version.** Installed v0.2.3 predates v0.3.0 (2026-12-26); upgrade only when we want to test it, not as part of the port.

### 4. Voice frameworks — when they become worth adopting

- **Now (baseline):** stay with a simple local loop — push-to-talk and/or VAD → local STT → OmniRoute `/v1/chat/completions` with a free vision+tools model → local TTS (SAPI5) → dashboard. This matches OmniRoute's actual capabilities (chat completions only; no realtime WebRTC, no free audio models) and gives us full control of the event log and measurement.
- **Next, if the mic loop is flaky:** add **RealtimeSTT** (VAD, wake word, instant partial transcripts; Apache-2.0) around our existing STT. Small dependency, big improvement in endpointing, and it is the pattern `disler/always-on-ai-assistant` already uses.
- **Later, if we need barge-in / interruption / streaming:** adopt **Pipecat** (BSD-2) as the pipeline (VAD → STT → LLM/tool loop → TTS, interruption handling, transport-agnostic). Worth it once "stop talking over me" and continuous listening matter, or when we want the same loop over WebSocket/WebRTC clients.
- **Only for remote/multi-client WebRTC:** **LiveKit Agents** (Apache-2.0) adds a server and a heavier deployment; justified only if the dashboard becomes a remote client or we need mobile/web realtime transport. Not the right first step for a local Windows companion.
- **Skip:** vocode-core (stale), speech-to-speech (unless fully local speech models become a requirement), and the TTS model repos until SAPI5 proves insufficient.

### Reuse map (what to take from where)

| Our need on Windows | Source to borrow from | What exactly | Priority |
|---|---|---|---|
| Route the local loop through OmniRoute | Freefall `openai_compatible.py` + fork `8c43630` | Config-driven `/v1` base URL, SSE parsing, image data URLs, usage/timing fields, error redaction; add OpenAI-style `tools`/`tool_calls` ourselves | P0 |
| Screen frames for the voice loop | Freefall `clients/windows` capture notes; Windows-MCP backends | Start with `mss`/`dxcam`; move to `Windows.Graphics.Capture` + WIC JPEG only if needed; exclude our own windows | P0 |
| Privacy masking | Freefall `clients/windows` UIA notes | `IsPassword` detection, never read/act on password fields, black out password rects, hold frame on unknown secure focus | P0 |
| Desktop hands for pi agents | Windows-MCP | `steer` shim over MCP (`Screenshot`/`Snapshot`/`Click`/`Type`), strict policy, tool allowlist, loopback + auth, telemetry off | P1 |
| Stop / takeover | Freefall `hooks.rs` / `session.rs` description | Low-level keyboard/mouse hooks on a dedicated thread, tagged `SendInput` events ignored, release held keys on stop | P1 |
| Local voice in/out | Freefall on-device STT + SAPI5 notes; RealtimeSTT | `whisper-server` or ONNX STT, SAPI5 TTS; add RealtimeSTT VAD/wake word if endpointing is unreliable | P1 |
| Guarded desktop action (optional) | Freefall `freefall mcp` / LocalDive `localdive mcp` | Optional executor tool behind the backend, not a required dependency; mind port 8765 and one-arbiter rule | P2 |
| Latency measurement and history | Freefall six-clock JSONL / `replay`; LocalDive `benchmark`; voice-lab | Record observation→feedback timings per turn and feed the dashboard panel | P2 |
| Installer / packaged brain | Freefall `packaging/build-msi.ps1` description | Embedded Python, hash-locked wheels, per-user MSI, Credential Manager keys | P3 |

## Recommendation: continue the `oai-video-agent` Windows port

**Continue the port of `oai-video-agent` on `feat/windows-free-models`; treat Freefall as a complementary companion and reference, not a replacement.** Rationale:

1. **The user's goal is `oai-video-agent` on Windows with free OmniRoute models and a control dashboard.** Freefall does not provide the backend tool-calling loop (`save_note`, `create_agent`, `list_agents`, `view_agent`, `steer_agent`, `interrupt_agent`, `delete_agent`), pi-agent delegation, event log or dashboard control surface. Switching would trade a focused coding-agent orchestrator for a general desktop clicker.
2. **Freefall's own Windows story is still preview-grade upstream** (type-checked Win32 backends per its README, unsigned MSI, headless Drive refused, full-screen capture primary-monitor only), even though the local build works. Betting the whole project on it would mean inheriting upstream's Windows risk and losing control of the measurement layer. Our fork can borrow its proven techniques on our schedule.
3. **Freefall can stay installed as the "hands" and demo companion.** With a free vision model selected in its settings and on-device STT enabled it is a credible Skydive-style assistant; our backend can optionally call `freefall mcp` for a guarded action when a pi agent needs real UI interaction. That is complementary value without replacing the core.
4. **LocalDive stays as the offline/private fallback**, not a dependency; running it alongside is fine if only one listener and one acting loop are active at a time.
5. **Concrete next steps for the fork** (in order): (a) finalize the OmniRoute chat loop with a free vision+tools model and a configurable base URL/model, distinct loopback ports; (b) add Windows capture (mss/dxcam or Win.Graphics.Capture) with own-window exclusion + password-field masking; (c) add local STT/TTS (whisper-server or on-device ONNX + SAPI5, with RealtimeSTT as an optional front end); (d) swap the `steer` skill backend to Windows-MCP via a shim; (e) make the dashboard read/write the event log (control buttons for agent tools), and record six-clock-style latency for the voice loop; (f) document coexistence rules with Freefall/LocalDive in the fork README.

## Sources

**GitHub (live via `gh api` / `gh repo view`, 2026-12-30):**

- Freefall — https://github.com/walidboulanouar/freefall (MIT; 47,664 stars; v0.6.0)
- LocalDive — https://github.com/EschatiaLabs/localdive (Apache-2.0; 725 stars; v0.3.0)
- OpenDive — https://github.com/BOT-HARI-01/opendive (MIT; 152 stars; v0.4.0)
- OpenSkydive — https://github.com/nafisfaysal/OpenSkydive (MIT; 201 stars)
- Windows-MCP — https://github.com/CursorTouch/Windows-MCP (MIT; 13,360 stars; v0.9.1)
- LiveKit Agents — https://github.com/livekit/agents (Apache-2.0; v1.9.7)
- Pipecat — https://github.com/pipecat-ai/pipecat (BSD-2-Clause; v1.19.0)
- RealtimeSTT — https://github.com/KoljaB/RealtimeSTT (Apache-2.0; v1.2.0)
- always-on-ai-assistant — https://github.com/disler/always-on-ai-assistant
- oai-video-agent — https://github.com/disler/oai-video-agent (MIT; 47 stars)
- Local fork — https://github.com/hyy829119/freefall (branch `dev-cn-freefall-bleeding-edge`)

**Local files inspected (read-only):**

- `C:\Users\TBA\ff2\README.md`, `clients\windows\README.md`, `docs\best-openai-skydive-alternatives\index.html`, `src\freefall\providers\openai_compatible.py`, commits `8c43630`, `0013687`, `c5093e4`.
- `C:\Users\TBA\AppData\Local\Programs\Freefall\` (installed binaries, `brain\python`, `brain.log`).
- `%APPDATA%\Freefall\settings.json` (settings summarized above; no keys printed).
- `C:\Users\TBA\.local\bin\localdive.exe` v0.2.3 (`--help`, `--version`).
- `C:\Users\TBA\Projects\oai-video-agent\` (`README.md`, `apps\screen-agent\`, `apps\steer\README.md`, `apps\dashboard\`, `.claude\skills\steer\SKILL.md`).

**Secondary (vendor-published, unverified independently):**

- Freefall's comparison/alternative pages (facts dated 2026-12-15) describing Opensky, Clicky, Claude Computer Use, Gemini Agent and OpenAI Skydive launch details.

## Open questions

1. **Opensky** — Freefall's docs call it the main cross-platform (MIT, signed Windows) competitor, but it is not in the user's stars and was not evaluated here. Worth a short follow-up? (It could matter if Freefall's upstream Windows client remains preview-only.)
2. **Best OmniRoute free model for each role** — which `auto/best-free` / `auto/best-vision` / OpenRouter `:free` models reliably return tool calls *and* read screenshots, and what rate limits apply when Freefall, our loop and pi agents share them? Freefall is currently configured with `opencode-go/gpt-6-luna`, not a free auto route.
3. **Freefall upstream parity** — will `hyy829119/freefall`'s three local commits be pushed, and does upstream accept an OpenAI-compatible provider with configurable base URL (rather than the fork's hardcoded `127.0.0.1:20128` key check)? Until then, a rebase pulls in the same Windows fixes.
4. **Freefall MCP on Windows** — does `freefall mcp` (stdio and loopback HTTP) work against the installed Windows build end-to-end, including its safety gate and confirmation flow? Upstream's README says the Windows backends were untested in CI at the time.
5. **Windows-MCP environment** — is Python 3.14+ available/acceptable for `uvx windows-mcp` on this machine, and which tool allowlist is sufficient for pi agents (does any task need `PowerShell`/`FileSystem`)?
6. **LocalDive** — upgrade installed v0.2.3 → v0.3.0? Does OmniRoute return first-token logprobs (required if LocalDive's decider were ever pointed at it)? Not needed for the local Ollama profiles.
7. **Voice loop scope** — is half-duplex push-to-talk sufficient for the first Windows release, or is barge-in/full-duplex required (which would pull in Pipecat or LiveKit)? OmniRoute has no realtime/WebRTC endpoint, so any "full duplex" would still be local VAD + STT + chat + TTS.
8. **Coexistence policy** — do we want the backend to be able to call Freefall/LocalDive/Windows-MCP as executors behind one arbiter, or keep our fork's agents as the only actors and treat the other apps as manual companions?
