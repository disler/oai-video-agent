set working-directory := "../.."
set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# List speech commands
[default]
default:
    @just --list speech

# Generate speech (ElevenLabs when ELEVENLABS_API_KEY is set, otherwise local Windows SAPI)
[unix]
tts text output:
    uv run --project apps/screen-agent --locked apps/screen-agent/speak.py "{{ text }}" "{{ output }}"

# Generate speech (ElevenLabs when ELEVENLABS_API_KEY is set, otherwise local Windows SAPI)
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
