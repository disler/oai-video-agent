# Local TTS engines: Chatterbox Turbo, Kokoro, Piper and SAPI

- **Date:** 2026-12-30
- **Scope:** the local speech output path of the Windows + OmniRoute fork. STT (Whisper) is unchanged; see [windows-and-free-models.md](windows-and-free-models.md#6-local-speech-chatterbox-turbo-kokoro-sapi-and-whisper-stt).
- **Machine used for measurements:** Windows 11, NVIDIA GeForce RTX 3090 (24 GB), 32 logical CPUs, 68 GB RAM, Python 3.12.10. All models run locally; no paid API is used.

## 1. Recommendation

**Chatterbox Turbo is the default voice when it is installed, with Kokoro-82M as the fast CPU fallback and Windows SAPI as the always-available last resort.**

| Engine | Role | Why |
|---|---|---|
| **Chatterbox Turbo** (Resemble AI, MIT, 350M) | Premium default (`tts_engine: auto` picks it first) | Most natural and expressive voice, paralinguistic tags (`[laugh]`, `[chuckle]`, `[cough]`), voice cloning from a 5 s reference clip, PerTh watermark. Warm replies take ~2.5 s for ~5 s of audio on the RTX 3090 (RTF 0.48) using ~3.0 GB VRAM. |
| **Kokoro-82M** (Apache-2.0, 82M) | Fast fallback + voice variety | 54 built-in voices, no GPU needed, ~1.1 s for ~5 s of audio on CPU (RTF 0.22), ~1.5 s first load, ~354 MB on disk. A small quality step below Turbo but still natural. |
| **Piper** (GPL-3.0 engine; optional CLI) | Optional ultra-fast CPU voice | Works through an existing `piper` CLI and `.onnx` voice; not installed by default because Kokoro already covers fast CPU speech with better quality on this machine. |
| **Windows SAPI** (`System.Speech`) | Zero-install fallback | ~0.4 s per reply, always present on Windows. Robotic compared to neural engines, but guarantees the session speaks even when neither model is installed or the GPU is busy. |

The dashboard exposes all of these: choose the engine, pick or upload a voice, adjust speed, and press **Preview voice** to hear it before the next turn.

## 2. Options considered

Researched in December 2026. Licences and hardware notes are as published by the projects; quality judgements combine published evaluations with our own listening and latency tests.

| Model | Licence | Size | Hardware | Voices / cloning | Notes |
|---|---|---|---|---|---|
| **Chatterbox Turbo** | MIT | 350M | GPU strongly preferred (CPU is ~5–10× slower) | Built-in voice + zero-shot cloning from a reference clip | English only; distilled 1-step mel decoder, 6× faster than real time on GPU (vendor claim); `[laugh]`/`[chuckle]`/`[cough]` tags; PerTh watermark embedded in `chatterbox-tts`. The Chatterbox repository was retired as research in August 2026 and archived under MIT; `chatterbox-tts==0.1.7` remains installable and works on Windows with PyTorch 2.6 (CUDA 12.4) and Python 3.12. |
| Chatterbox original | MIT | 500M | GPU | Zero-shot cloning, exaggeration/CFG knobs | Slower (10-step decoder), heavier; no reason to prefer it over Turbo for an English voice agent. |
| Chatterbox Multilingual | MIT | 500M | GPU | 23+ languages | Useful later for non-English replies, but much slower and larger than needed here. |
| **Kokoro-82M** | Apache-2.0 (model); engine MIT; espeak-ng/phonemizer GPL-3.0 in the dependency chain | 82M | CPU or GPU; ONNX Runtime | 54 fixed voices across US/UK English and several other accents/languages | Very small and fast, ONNX `int8`/`fp16` variants exist; no voice cloning. `kokoro-onnx` 0.7.0 supports Python 3.10–3.14. |
| **Piper** | GPL-3.0 (engine `piper1-gpl`); each voice has its own licence | ~16–25M | CPU, embedded-friendly | Many single-speaker voices | Extremely fast (RTF ~0.05–0.1 on CPU), lower expressiveness than Kokoro/Turbo. Integration is optional: `piper` on `PATH` plus an `.onnx` voice. |
| F5-TTS | Non-commercial weights | ~330M | GPU | Zero-shot cloning | Strong quality but the weights' non-commercial licence rules it out for general use. |
| XTTS-v2 (Coqui) | CPML non-commercial | 460M | GPU | Cloning, multilingual | Non-commercial licence and slow on CPU. |
| Qwen3-TTS 0.6B/1.7B | Apache-2.0 | 0.6–1.7B | GPU | Cloning/voice design | Newer and high quality, but much larger/slower than Turbo for a desktop agent and heavier to install. |
| Supertonic 3 / KittenTTS 2 | OpenRAIL-M / Apache-2.0 | ~100M | CPU | Limited fixed voices | Fast CPU options, but fewer voices/tooling than Kokoro; not integrated. |
| **Windows SAPI** | Built into Windows | tiny | CPU | Installed system voices (e.g. Microsoft Zira/David) | Always available, offline, instant; clearly synthetic. |

Chatterbox Turbo ONNX exports (`ResembleAI/chatterbox-turbo-ONNX`) exist and could remove the PyTorch dependency in future, but they still require a reference voice WAV and a hand-written token loop; the official `chatterbox-tts` package is simpler, includes `conds.pt` for the built-in voice and applies the watermark automatically.

## 3. Measured on this PC (2026-12-30)

Run with `just speech bench` (three fixed English sentences, same text for every engine, default voice; mean of three generations). The table is the CLI's own output:

| Engine | Warmup / load | Mean wall | Mean audio | RTF | Voice | Device |
|---|---|---|---|---|---|---|
| chatterbox | load 8.64s, warmup 19.09s, wall 19.11s | 2.457 s | 5.067 s | 0.484 | default | cuda |
| kokoro | load 1.49s, wall 1.50s | 1.089 s | 4.987 s | 0.219 | af_heart | cpu |
| sapi | load 0.00s, wall 0.03s | 0.391 s | 5.398 s | 0.074 | system default | system |

Additional measurements from the same session:

- **Chatterbox cold start (first reply after process start):** ~20–33 s total, made up of Python/PyTorch import (~10 s, outside the worker's timer), model load (~9–12 s, including the PerTh watermarker) and the first generation/warm-up (~10–20 s of CUDA kernel and watermarker warm-up). The session starts a background `warmup()` as soon as voice is on, so in a live session the first real reply is warm (~2.5–3 s synth) while the user is still speaking or typing. A cold **Preview voice** in the dashboard pays this once; later previews reuse the warm preview worker.
- **Chatterbox memory:** ~3.0 GB VRAM (peak during generation) and ~2.5 GB system RAM for the worker. The dashboard preview worker and a live session each load their own copy (~6 GB VRAM total) on a 24 GB card.
- **Voice switching in the worker:** Chatterbox computes conditionals for a new reference clip on first use (~2–3 s extra); the built-in and recently used voices are cached. Switching from the built-in voice to `nova` took 5.1 s for a 5.3 s reply; `atlas` took 3.0 s for 6.2 s of audio; switching back to the built-in voice restored the original conditionals correctly.
- **Kokoro:** first call in a process includes the 1.5 s model load (~3.4 s total end-to-end including Python start in a preview); later 1.2–1.4 s for 4–6 s of audio while running a speed of 1.1×. Changing voice (`af_heart` → `am_michael` → `bf_emma`) has no reload cost.
- **SAPI:** 0.39–0.54 s per reply including PowerShell startup.
- **Live dashboard end-to-end (run `20261230-165928`):** start session with `auto` → first reply after 30.2 s (includes the free-model turn and 20–30 s TTS warm-up) with `tts_engine=chatterbox`, `voice=default`, `speech-1.wav`; switch settings live to `kokoro`/`am_michael`/1.1× → second reply in 14.1 s (free-model latency varies; Kokoro synthesis itself is ~1.2 s) with `tts_engine=kokoro`, `tts_voice=am_michael`, `speech-2.wav`; two `config` events with the latest recording the new TTS settings; no `audio_error`/`model_error`/`stt_error`.

Numbers vary with free-model latency, text length and GPU clocks; RTF here is `wall / audio duration`, so lower is faster. Chatterbox was not faster than Kokoro on this box, but its voice quality and expressiveness are noticeably higher, which is why it is preferred when quality matters and Kokoro handles instant/fast cases and machines without a GPU.

## 4. How engines are selected

`apps/screen-agent/local_speech.py` is the single entry point. Every call reads the shared settings (`tts_engine`, `tts_voice`, `tts_speed`), with `TTS_ENGINE`/`TTS_VOICE`/`TTS_SPEED` environment overrides.

- `auto` (default) tries available engines in the order **chatterbox → kokoro → piper → sapi** and falls back to the next engine if one fails (e.g. CUDA out of memory), returning `fallback_from`/`fallback_error` in the result info. The fallback is reported in the console, in the preview message, and in the reply event when applicable.
- **Voice-aware routing in `auto`:** selecting a Kokoro voice (e.g. `am_michael`) tries Kokoro first, and selecting a Chatterbox reference clip (e.g. `nova` or an uploaded voice) tries Chatterbox first. An empty voice uses the normal order.
- An **explicit engine** is used exactly as chosen; if it is unavailable or fails there is no silent fallback, and the error explains how to install it or fix it.
- `tts_speed` (0.5–2.0) applies to Kokoro (`speed`), Piper (`--length_scale 1/speed`) and SAPI (`Rate`), and is ignored by Chatterbox Turbo, which has no speed parameter.
- **Engine-specific voice defaults:** Chatterbox `""`/`default` → its built-in `conds.pt` voice; Kokoro `""` or an unknown id → `af_heart`; SAPI `""` → system default; Piper `""` → first `.onnx` in `.data/models/piper` or `PIPER_MODEL`.

| Environment variable | Default | Purpose |
|---|---|---|
| `TTS_ENGINE` | `auto` | Override `tts_engine` |
| `TTS_VOICE` | `""` | Override `tts_voice` |
| `TTS_SPEED` | `1.0` | Override `tts_speed` |
| `CHATTERBOX_PYTHON` | `.tts-venv` Python | Use a different interpreter for the Chatterbox worker |
| `CHATTERBOX_DEVICE` | `cuda` when available, else `cpu` | Force `cpu`/`cuda` in the worker |
| `CHATTERBOX_TIMEOUT` | `240` s | Per-synthesis worker timeout (cold load on slow disks can be longer) |
| `KOKORO_MODEL`, `KOKORO_VOICES` | `.data/models/kokoro/...` | Alternate Kokoro ONNX files |
| `PIPER_CLI`, `PIPER_MODEL` | `piper` on PATH, `.data/models/piper/*.onnx` | Optional Piper CLI/model |
| `SAPI_VOICE`, `SAPI_RATE` | system default, `1` | Still honoured when `tts_voice` is empty and speed is 1.0 |
| `HF_HUB_OFFLINE` | unset | Set to 1 to stop the worker checking Hugging Face once the model is cached |

`tts_engine`, `tts_voice` and `tts_speed` are stored in `apps/screen-agent/.data/settings.json` alongside the model settings. Changing them while a session is live marks a settings change, emits a fresh full `config` event before the next turn (now including `tts_engine`, `tts_voice`, `tts_speed`), and the next reply uses the new engine/voice. `reply` events include `tts_engine` and `tts_voice` when audio was written, plus `tts_fallback_from` if the auto chain fell back.

## 5. Installation

```powershell
# From the repository root
just speech setup                  # Kokoro files + Chatterbox Turbo venv (auto-detects NVIDIA GPU)
just speech setup --cpu            # force CPU PyTorch (no NVIDIA GPU)
just speech setup --warmup         # also load + warm Chatterbox once (downloads model weights)
just speech setup --force          # rebuild .tts-venv
```

What `scripts/setup_speech.py` does (idempotent):

1. Ensures `apps/screen-agent/.venv` exists (`uv sync --locked --python 3.12`).
2. Downloads Kokoro files to `apps/screen-agent/.data/models/kokoro/`:
   - `kokoro-v1.0.onnx` (325 MB) and `voices-v1.0.bin` (28 MB) from the `thewh1teagle/kokoro-onnx` `model-files-v1.1` release.
   - The `kokoro-onnx` Python package is a normal dependency of the agent venv (installed by `just install`).
3. Creates a dedicated `apps/screen-agent/.tts-venv` (Python 3.12) and installs:
   - `torch==2.6.0` + `torchaudio==2.6.0` from `https://download.pytorch.org/whl/cu124` when `nvidia-smi` is present on Windows/Linux, `.../whl/cpu` otherwise, or PyPI wheels on macOS;
   - `chatterbox-tts==0.1.7` with `--no-deps` plus the minimal inference set actually needed for English Turbo: `numpy<2`, `librosa==0.11.0`, `s3tokenizer`, `transformers==5.2.0`, `diffusers==0.29.0`, `resemble-perth`, `conformer==0.3.2`, `safetensors==0.5.3`, `pyloudnorm`, `omegaconf`, `huggingface_hub`, `soundfile`. Skipping Chatterbox's declared `gradio`, `spacy-pkuseg`, `pykakasi` and full dependency set keeps the venv around 3 GB instead of much larger; these are not imported by `chatterbox.tts_turbo`.
   - Writes `.tts-venv/.gpt-live-tts.json` on success so reruns skip already-complete installs.
4. Verifies imports (`torch`, `torchaudio`, `soundfile`, `chatterbox.tts_turbo`) and reports CUDA availability.

Why a separate venv? `chatterbox-tts 0.1.7` pins `numpy<2` for Python < 3.13, `torch==2.6.0` and `transformers==5.2.0`; keeping it out of the main agent venv avoids conflicts (the main venv uses `numpy 2.x` and `kokoro-onnx`), keeps `just install` fast and works on machines without a GPU. The first Chatterbox load downloads the model (`ResembleAI/chatterbox-turbo`, ~2 GB) from Hugging Face into the standard cache unless it is already there.

Check and exercise it:

```powershell
just speech doctor                  # engines, models, settings, SAPI voices
just speech voices chatterbox       # built-in + included + uploaded clips
just speech voices kokoro           # 54 labelled voices
just speech voices sapi             # installed Windows SAPI voices
just speech say "Hello from the screen agent." hello.wav
just speech say "Hello from Kokoro." hello-kokoro.wav --engine kokoro --voice am_michael --speed 1.1
just speech bench                   # latency table; add --engine kokoro or --json
just speech tts "Hello" out.wav     # ElevenLabs when ELEVENLABS_API_KEY is set, else local auto
```

`speak.py` (and `just speech tts`) still uses ElevenLabs first when `ELEVENLABS_API_KEY` is set, preserving the upstream path. `just speech say` and the live session always use local engines; a local request for a non-`.wav` output from `speak.py` writes a sibling `.wav`.

## 6. Voices and voice cloning

- **Chatterbox Turbo:** the built-in Turbo voice needs no reference clip. For other voices, provide a 5–120 s clean speech clip (16-bit PCM WAV, mono or stereo, ≥8 kHz). Conditionals are computed once per voice and cached in the worker. Four ready-to-use reference clips ship in `apps/screen-agent/voices/` (`nova`, `atlas`, `emma`, `echo`). They were generated locally with Kokoro voices (`af_heart`, `am_michael`, `bf_emma`, `am_puck`) so the app offers multiple voices immediately without shipping third-party recordings; each is 12–15 s, verified to work as a Chatterbox prompt. Because the prompts are synthetic, cloned results inherit that slightly synthetic timbre; human reference recordings usually clone even better.
- **Uploading voices from the dashboard:** **Voice & speech → Upload WAV** sends the file to `POST /api/voices?name=<stem>` (raw `audio/wav`, max 25 MB). The server validates the name (letters, digits, spaces, `.`, `_`, `-`; not `default`), RIFF/WAVE header, 1–2 channels, 16-bit PCM, ≥8 kHz and 5–120 s duration, then writes atomically to `apps/screen-agent/.data/voices/<stem>.wav`. Uploaded voices appear under **Your voices** in the dropdown; uploading while Kokoro/SAPI/Piper is selected automatically switches the engine to Chatterbox and selects the new voice. To remove a voice, delete its file from `.data/voices/`.
- **Kokoro:** 54 fixed voices (IDs like `af_heart`, `am_michael`, `bf_emma`; prefixes `af`/`am` = US English female/male, `bf`/`bm` = UK, others are Spanish/French/Hindi/Italian/Japanese/Portuguese/Chinese). All are listed with labels in the dashboard and `just speech voices kokoro`.
- **SAPI:** installed voices come from `System.Speech` (e.g. Microsoft David Desktop, Microsoft Zira Desktop). Select one in the Voice dropdown or set `tts_voice` directly in `settings.json`.
- **Piper:** put `.onnx` voice models in `.data/models/piper/` (or set `PIPER_MODEL`/`tts_voice` to a path) and make sure `piper` is on `PATH` or `PIPER_CLI` points to it.

**Consent and watermarking:** only clone voices you have permission to use. Every Chatterbox output is watermarked by the PerTh watermarker included in `chatterbox-tts` (it survives compression and common edits). The watermark is intentional and should not be removed when redistributing audio.

## 7. Dashboard preview and worker protocol

The dashboard's **Preview voice** uses `POST /api/tts/preview`. The server keeps one persistent `apps/screen-agent/tts_cli.py serve` process alive in the screen-agent venv; it reads JSON lines on stdin and writes JSON lines on stdout (library output goes to `.data/tts-preview.log`). Inside that process, `local_speech` reuses its own persistent Chatterbox worker (`tts_worker.py --engine chatterbox` in `.tts-venv`) or the in-process Kokoro/SAPI engines. The model therefore loads once per dashboard process and later previews are warm.

The same `tts_cli.py serve` worker also handles `{"cmd":"transcribe","path":…,"model":…}` for the **remote voice console** (`/remote`): `local_speech.transcribe_file` runs Whisper in the agent venv, so microphone clips uploaded from a MacBook or phone are transcribed locally on the PC without any paid STT key. See [remote-access.md](remote-access.md).

Request/response shapes are documented in [apps/dashboard/README.md](../apps/dashboard/README.md#http-api). Notes:

- Previews write to `.data/preview/voice-preview.wav` through a temporary file, so a failed preview never clobbers the previous good clip.
- `GET /api/tts/preview.wav` serves the current clip with `audio/wav` and `no-store`; the UI appends a timestamp query to defeat caching.
- Preview requests are serialized; one slow cold Chatterbox load blocks other previews for that time (the UI says the first load can take ~25 s). Sessions run in their own process with their own worker, so previews never block or alter a live session.
- Timeout: 360 s by default (`TTS_PREVIEW_TIMEOUT`); `CHATTERBOX_TIMEOUT` applies to the worker request.

## 8. Files

| File | Purpose |
|---|---|
| `apps/screen-agent/local_speech.py` | Engine resolution, text cleaning, Chatterbox worker client, Kokoro/Piper/SAPI engines, voice lists, WAV helpers, STT and microphone (unchanged STT) |
| `apps/screen-agent/tts_worker.py` | Persistent Chatterbox Turbo worker: loads model once, caches per-voice conditionals, saves 24 kHz WAV via `soundfile` |
| `apps/screen-agent/tts_cli.py` | `doctor`, `voices`, `say`, `bench`, `serve` (JSON-line preview worker); run with `uv run --locked python tts_cli.py ...` |
| `apps/screen-agent/local_live.py` | Starts TTS warm-up at session start, records `tts_engine`/`tts_voice` in `reply`, includes TTS fields in `config`, maps dashboard `/explain`/`/changes`/`/next` aliases, shuts down the worker at session end |
| `apps/screen-agent/voices/*.wav` | Four included Chatterbox reference clips (`nova`, `atlas`, `emma`, `echo`) |
| `apps/screen-agent/settings.py` | `tts_engine`, `tts_voice`, `tts_speed` defaults, env overrides and sanitising |
| `scripts/setup_speech.py` | Idempotent installer for Kokoro files and the Chatterbox `.tts-venv` |
| `apps/dashboard/server.py` | TTS settings validation, `/api/tts/voices`, `/api/voices`, `/api/tts/preview`, `/api/tts/preview.wav`, persistent preview worker |
| `apps/dashboard/index.html` | Command-deck Voice & speech strip: engine, voice, speed slider, preview player, WAV upload, availability hint |
| `just/speech/mod.just` | `setup`, `doctor`, `voices`, `say`, `bench` recipes |

## 9. Limitations and troubleshooting

| Symptom | Check / fix |
|---|---|
| `Chatterbox Turbo is not installed` | Run `just speech setup`; it creates `apps/screen-agent/.tts-venv`. Check `just speech doctor`. |
| `Chatterbox worker exited: ...` | Read `apps/screen-agent/.data/tts-worker.log` (last line is shown in the error). Common causes: missing CUDA DLLs (install CPU PyTorch with `just speech setup --cpu --force`), out of VRAM (close other GPU apps or use Kokoro/SAPI), Hugging Face download blocked (first run needs network unless the cache is populated). |
| First reply or preview is slow (~20–35 s) | Expected cold start: Python/PyTorch import, model load and CUDA/watermarker warm-up. Sessions warm up in the background at start; the dashboard preview worker stays warm after the first preview. |
| A Chatterbox reference clip is rejected | Needs 16-bit PCM WAV, 1–2 channels, ≥8 kHz and 5–120 s. Re-encode with `ffmpeg -i in.mp3 -ac 1 -ar 24000 -sample_fmt s16 out.wav`. |
| Selected a voice but heard another | In `auto`, a Kokoro voice id routes to Kokoro and a Chatterbox reference clip routes to Chatterbox. Pick the engine explicitly if you want a specific SAPI/Piper voice; check `tts_voice` still exists (deleted uploads fall back to the engine default). |
| Chatterbox says it ignores CFG/exaggeration/min_p | Turbo does not support those knobs; the worker only uses the supported sampling defaults (`temperature=0.8`, `top_k=1000`, `top_p=0.95`, `repetition_penalty=1.2`). Speed is also not supported by Turbo. |
| Kokoro fails to load | `just speech doctor` shows whether the model and voices files exist under `.data/models/kokoro/`; rerun `just speech setup`. Check `kokoro_onnx` imports in `apps/screen-agent/.venv`. |
| SAPI has no voice named X | The PowerShell script falls back to the default voice when `SelectVoice` fails; choose a name listed by `just speech voices sapi`. |
| Voice change did not apply to the current reply | Settings apply before the next turn. The current reply finishes with the engine/voice it started with; the next `config` event and `reply.tts_engine` confirm the change. |
| CPU-only machine | Chatterbox works on CPU but is much slower (single-digit RTF); use `tts_engine: kokoro` or `sapi` in settings, or install PyTorch CPU with `just speech setup --cpu`. |
