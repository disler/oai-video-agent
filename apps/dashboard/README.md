# GPT-Live dashboard

A compact viewer and control surface for a GPT-Live session while it runs or from a recording. It shows events, tools, response times, modes, cost and the backend reasoning model, and it can switch models, start or stop a session and send typed questions to a live run. It runs on Linux, Mac and Windows with Python 3.9 or newer and the standard library only.

The page reads the `events.jsonl` file each run already writes, so it works the same on a live session and on a recorded run. The control features talk to the local server only: settings live in `../screen-agent/.data/settings.json`, and questions and stop requests are appended to the run's `control.jsonl`. The server binds `127.0.0.1` and the page makes no external requests.

## Run

| Command | What it does |
|---|---|
| `just dash` | Serve the page, open the browser, follow the newest run |
| `just dash replay` | Play the newest recorded run again at its recorded pace. No paid call |
| `just dash replay 20261220-195120 4` | Play one run at 4x |
| `just dash replay 20261220-195120 4 gpt-6.3-astra` | The same, and state the backend model for a run recorded without one |
| `just dash sample` | Play the bundled herdr mode run: a pi agent created, steered, viewed and deleted by voice |
| `just dash check` | Offline tests |

Without `just` or `uv`, from this folder: `python server.py`. Tests: `uv run --no-project python -m unittest discover -s tests -v` from `apps/dashboard`.

Options for `server.py`: `--runs <folder>` (default `../screen-agent/.data/runs`), `--port` (default 8765, the next free port is used if taken), `--no-open`, `--replay <run id, latest, or path>`, `--speed`, `--backend-model`.

Start it before or after the session. It switches to a new run when one starts, and the Control panel stays usable even when there are no runs yet. When `server.py` or `fold.py` is edited it restarts itself in place on the same port (on Windows by reloading in the same process), and the open page reconnects.

## Control panel

The panel sits above the columns and stays visible with or without a run. It is editable text and standard HTML controls only, with every font at 16 px or larger.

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

Numbers reject booleans, strings, NaN and infinities. A bad `POST /api/settings` body returns HTTP 400 with `{"ok":false,"error":"..."}` and leaves the file untouched.

## HTTP API

All JSON responses set `Cache-Control: no-store`. Unknown `/api/*` routes return JSON 404.

| Method and path | What it does |
|---|---|
| `GET /` | The dashboard page |
| `GET /stream?run=<id|latest>` | Server-sent events with one full snapshot per update. Unknown ids fall back to the newest run |
| `GET /api/state` | `{ok, settings, omni, session, runs, active_run, freefall}`. `omni` is `{ok, base_url, model_count, error, checked_at}` from the 60 second catalog cache; `session` is `{running, pid, run_id, started_at, exit_code, message}`; `runs` is newest first; `freefall` is `{present}` |
| `GET /api/models?refresh=1` | `{ok, base_url, models, error}`. Fetches `{base_url}/models` with the Bearer key (15 second timeout), caches the result (including errors) for 60 seconds per `base_url`. On error still HTTP 200 with `ok:false`, the error and the cached models or `[]` |
| `GET /api/session` | `{ok, running, pid, run_id, started_at, exit_code, message}` |
| `GET /api/session/log` | Extension: `{ok, path, text}` with the last 8 KB of `dashboard-session.log`, or `{ok:false, error}` when there is no log yet |
| `POST /api/settings` | JSON object of keys to change. Returns `{ok:true, settings}` or 400 `{ok:false, error}` |
| `POST /api/session/start` | Optional JSON `{target, minutes, voice, agent_mode, fps, standby, live_model, backend_model, agent_model}`. Validates and saves, spawns the agent, returns `{ok:true, pid, run_id}` (run id is `null` until the new run folder appears) or 400/409/500 errors |
| `POST /api/session/stop` | Returns `{ok:true, stopped, run_id, message}` after writing the stop request and stopping a dashboard-started process if needed |
| `POST /api/ask` | JSON `{text, run?}`. Returns `{ok:true, run}` or 400 `{ok:false, error}` |

`GET /api/models` returns models as `{id, name, provider, free, auto, vision, tools, context, price}`:

- `auto` is true for ids starting with `auto/`.
- `free` is true when the id contains `:free` (case-insensitive), both `pricing.prompt` and `pricing.completion` are present and equal `0` or `"0"`, or the id is `auto/best-free` or `auto/coding:free`. For `auto/...` ids it is also true when the id contains `free`.
- `vision` is true when `input_modalities` includes `image` (including under `architecture`) or `capabilities.vision` is truthy.
- `tools` comes from `capabilities.tool_calling`; `context` from `context_length`; `price` is the raw `pricing` object or `null`; `provider` falls back to the id prefix, or `omniroute` for routers; `name` falls back to the id.
- Results are sorted: free auto routers, free models, local Ollama (`provider` or id mentions ollama), then the rest, alphabetically within each group. Duplicate ids are dropped.

`freefall.present` is true when `%LOCALAPPDATA%\Programs\Freefall\freefall-app.exe` exists on Windows or `freefall` is on `PATH`. The check is best effort.

## `control.jsonl`

Each run folder can hold a `control.jsonl`; the dashboard appends one JSON object per line, UTF-8, flushed to disk:

- `{"type":"ask","text":"...","from":"dashboard","at":1712345678.123}` for every accepted ask.
- `{"type":"stop"}` for a stop request.

The dashboard only writes to the shared `settings.json`, a scanned run's `control.jsonl`, and `dashboard-session.log` under `apps/screen-agent/.data/`. Run ids from requests are checked against the scanned run folders before use, so ids such as `../../etc` are ignored and fall back to a known run.

## What it shows

| Panel | Content |
|---|---|
| Control | OmniRoute status and refresh, model pickers, session start/stop and ask controls (see above) |
| Header | Run state (connecting, live, closed, failed, stalled), clock, and one lamp each for the person, GPT-Live, the backend model and tools |
| Last 90 seconds | Who was active and when, one lane per actor. Hover a block for its text |
| Session | Live model, start time, time limit, screen frames sent, audio received, share of GPT-Live's context window in use; on a local free loop run, also the billing note |
| Modes | Agent mode (herdr or pi), delegation type, voice or typed input, share target, provider and whether the loop is local, backend tools |
| Response times | Voice reply (a lower bound), backend delegation and tool run: last, average, longest and recent values |
| Event stream | Newest events. Transcript deltas are joined into lines of speech. A backend response shows what the backend wrote, or the tool it asked for with its arguments, followed by its tokens and cost. A Server row shows the model that started a response and the text it wrote |
| Cost | Total, split into GPT-Live and backend, and the rate per minute |
| Reasoning model | Backend model, effort, responses and token counts |
| Agents | Every agent the tools reported: name, kind (pi, terminal, claude, codex), a `voice` tag on the ones started by voice, and the last status. Agents started by voice also show their last message and cost when a tool reported one |
| Events by type | A count of every event name, including raw server events |
| Tools | Every tool under its own title, as a TypeScript function definition in a code block with its parameters and return type: GPT-Live's built-in `delegate` first, then the backend model's tools, then the named return types. Hover a name or a parameter for its description. OpenAI does not document `delegate`'s arguments, and the section says so |
| Tool calls | Each call the backend made: time, tool, arguments, result and how long it took |

The event stream shows whole messages and wraps them onto as many lines as they need. An agent that was deleted leaves the Agents panel. Its call stays in Tool calls. With no run yet, the message covers only the main columns, so the header and Control panel stay usable.

`standby` means GPT-Live is paused and waiting for speech. `stalled` means the run has no close event and has gone quiet: 15 seconds for runs that log `stats`, 5 minutes for older runs.

Click a section's title to collapse or expand it. The other sections in the column take the space, and the choice is kept for the next visit. `icon.svg` is the tab icon and the mark left of the title.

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
| `config` | Modes, provider, `local_loop`, backend model and effort, time limit, start time, and `tool_specs` with `types` for the Tools section. Older runs lack it, and those panels say so |
| `session.started`, `session.closed`, `stopped`, `error` | Run state, billed time |
| `session.input_transcript.delta`, `session.output_transcript.delta` | Speech lines, lamps, voice reply time |
| `session.delegation.created` {id}, `response.completed` or `response.done` {usage, delegation, text, calls[{name, arguments}]} | Delegation time, tokens, backend cost, and what the backend wrote or asked for. Runs recorded before 21 Dec 2026 lack `text` and `calls` and show `backend response` |
| `session.usage.updated` | Billed seconds while live, context window use |
| `session.paused`, `session.resumed` | Standby: the state pill, which rate is billed, stream lines |
| `tool_call`, `tool` | Tools table, tool time, agents |
| `agent_update` | Agents. Its status is the outcome of the work: finished, failed or needs input |
| `stats` | Frames sent, audio received, stall detection |
| `raw` {type, detail} | Event counts and the stream. A burst is joined into one stream row, `response.event:<type>` is shown as `<type>`, and an event with a `detail` gets its own line in that row. The other steps of a backend response are counted but not shown. Runs recorded before 21 Dec 2026 have no `detail` |

Any other event is counted and shown in the stream as it is.

## Layout

| File | Purpose |
|---|---|
| `fold.py` | Turns events into the state the page shows, including free and local-loop pricing. No file access and no clock, so it is unit tested |
| `server.py` | Finds runs, tails the newest log, sends one full snapshot per update over server-sent events, serves the `/api/*` control endpoints (settings, OmniRoute catalog with a 60 second cache, session start/stop, ask, log tail), and replays recorded runs. Standard library only, including `urllib.request` for OmniRoute |
| `index.html` | The page, including the Control panel. No build step, no external requests |
| `fixtures/` | Three real runs with home folder paths removed. `standby-run.jsonl` is a short run with standby on. `herdr-voice-agent.jsonl` is a herdr mode run with every current event and feeds `just dash sample`. `recorded-voice-agents.jsonl` is an older pi mode run without a config event |
| `tests/` | Offline tests. Control API tests use a fake OmniRoute HTTP server and a fake process, so they need no network, no agent and no API key |

A replay writes a temporary copy under `.data/replays/` and removes it on exit.
