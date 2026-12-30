set working-directory := "../.."
set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# List speech commands
[default]
default:
    @just --list speech

# Install local TTS models and the Chatterbox Turbo venv (Kokoro + Chatterbox; pass --cpu or --warmup)
[windows]
setup *args:
    python scripts/setup_speech.py {{ args }}

# Install local TTS models and the Chatterbox Turbo venv (Kokoro + Chatterbox; pass --cpu or --warmup)
[unix]
setup *args:
    python3 scripts/setup_speech.py {{ args }}

# Show available local speech engines, models and voices
doctor:
    uv run --project apps/screen-agent --locked apps/screen-agent/tts_cli.py doctor

# List voices the dashboard can offer for an engine (auto, chatterbox, kokoro, piper, sapi)
voices engine="auto":
    uv run --project apps/screen-agent --locked apps/screen-agent/tts_cli.py voices --engine "{{ engine }}"

# Synthesize text locally to a WAV file (engine auto, chatterbox, kokoro, piper or sapi)
say text output engine="auto" voice="" speed="1.0":
    uv run --project apps/screen-agent --locked apps/screen-agent/tts_cli.py say "{{ text }}" "{{ output }}" --engine "{{ engine }}" --voice "{{ voice }}" --speed "{{ speed }}"

# Benchmark local TTS engines on fixed sentences (add --engine chatterbox etc.)
bench *args:
    uv run --project apps/screen-agent --locked apps/screen-agent/tts_cli.py bench {{ args }}

# Generate speech (ElevenLabs when ELEVENLABS_API_KEY is set, otherwise local TTS: Chatterbox / Kokoro / SAPI)
[unix]
tts text output:
    uv run --project apps/screen-agent --locked apps/screen-agent/speak.py "{{ text }}" "{{ output }}"

# Generate speech (ElevenLabs when ELEVENLABS_API_KEY is set, otherwise local TTS: Chatterbox / Kokoro / SAPI)
[windows]
tts text output:
    uv run --project apps/screen-agent --locked apps/screen-agent/speak.py "{{ text }}" "{{ output }}"

# Transcribe audio to text (ElevenLabs when ELEVENLABS_API_KEY is set, otherwise local Whisper)
[unix]
stt input output:
    uv run --project apps/screen-agent --locked apps/screen-agent/transcribe.py "{{ input }}" "{{ output }}"

# Transcribe audio to text (ElevenLabs when ELEVENLABS_API_KEY is set, otherwise local Whisper)
[windows]
stt input output:
    uv run --project apps/screen-agent --locked apps/screen-agent/transcribe.py "{{ input }}" "{{ output }}"

# Generate Calculator voice prompts (macOS demo)
[unix]
prompts:
    just speech tts "What app am I in? Keep watching and briefly narrate as I type." apps/screen-agent/.data/prompts/open.mp3
    just speech tts "Read the expression on screen and tell me the answer before I press Enter." apps/screen-agent/.data/prompts/solve.mp3
    just speech tts "I pressed Enter. What result do you see now?" apps/screen-agent/.data/prompts/result.mp3
