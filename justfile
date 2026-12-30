set dotenv-load := true
set dotenv-override := true
set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# Run GPT-Live (or the local OmniRoute loop) on this computer
mod agent 'just/agent'

# Watch a session in the dashboard and control it from the browser
mod dash 'just/dash'

# Control and talk to the agent from your phone or laptop (token, Tailscale/Cloudflare hints)
mod remote 'just/remote'

# Deploy and run on a second Mac over SSH (MINI_HOST)
mod mini 'just/mini'

# Save speech and transcripts with ElevenLabs (or locally)
mod speech 'just/speech'

# List command groups
default:
    @just --list

# Open the architecture animation (presented in vview when it is installed)
[unix]
arch:
    f="{{ justfile_directory() }}/app_docs/architecture/live-agent-architecture.svg"; v="$HOME/.claude/skills/vview/scripts/vview.sh"; if [ -x "$v" ]; then "$v" --present "$f"; else open "$f"; fi

# Open the architecture animation
[windows]
arch:
    Start-Process "{{ justfile_directory() }}/app_docs/architecture/live-agent-architecture.svg"

# Install locked dependencies (macOS also builds the Swift helpers and steer)
[unix]
install: agent::build
    swift build -c release --package-path apps/steer
    cd apps/screen-agent && uv sync --locked --python 3.12

# Install locked dependencies (Windows uses the bundled Python screen helper)
[windows]
install: agent::build
    Set-Location apps/screen-agent; uv sync --locked --python 3.12

# Run offline checks
check: agent::check dash::check
