set working-directory := "../../apps/screen-agent"
set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# List commands for this computer
[default]
default:
    @just --list agent

# Build the macOS Calculator and screen stream helpers
[unix]
build:
    mkdir -p .data
    swiftc calculator.swift -o .data/calculator
    swiftc screen.swift -o .data/screen

# Windows uses the bundled Python screen helper (screen_windows.py) and Pillow
[windows]
build:
    Write-Output "Windows uses the bundled Python screen helper; nothing to compile."

# Test without connecting to paid services
check:
    uv run --locked python -m unittest discover -s tests -v

# Run the macOS Calculator demo (macOS only)
[unix]
demo expression="37+58":
    uv run --locked python agent.py demo "{{ expression }}"

# Share main display and microphone. With OmniRoute settings this uses the free local loop.
[unix]
talk seconds="300":
    uv run --locked python agent.py talk "{{ seconds }}"

# Share main display and microphone. With OmniRoute settings this uses the free local loop.
[windows]
talk seconds="300":
    uv run --locked python agent.py talk "{{ seconds }}"

# Speak or type about screen, run agents by voice in herdr or pi mode. With OmniRoute settings this uses the free local loop.
[unix]
live target="display" minutes="120" agents="herdr" *options:
    uv run --locked python agent.py live "{{ target }}" "{{ minutes }}" --agents "{{ agents }}" {{ options }}

# Speak or type about screen, run pi agents (free OmniRoute loop by default on Windows)
[windows]
live target="display" minutes="120" agents="pi" *options:
    uv run --locked python agent.py live "{{ target }}" "{{ minutes }}" --agents "{{ agents }}" {{ options }}

# Same as live, with voice-started agents booted by your ipi shell function (herdr, macOS)
[unix]
live-ipi target="display" minutes="120" *options:
    uv run --locked python agent.py live "{{ target }}" "{{ minutes }}" --agents herdr --pi ipi {{ options }}

# Close voice-started agents and delete their scratch work, so names are free again
reset *options:
    uv run --locked python agent.py reset {{ options }}

# Ask typed questions about screen; OmniRoute settings use the free local loop
[unix]
watch target="display" agents="herdr" *options:
    uv run --locked python agent.py watch "{{ target }}" --agents "{{ agents }}" {{ options }}

# Ask typed questions about screen; free OmniRoute loop by default on Windows
[windows]
watch target="display" agents="pi" *options:
    uv run --locked python agent.py watch "{{ target }}" --agents "{{ agents }}" {{ options }}

# Explain one local window once (macOS Calculator window)
[unix]
explain target="calculator":
    printf '%s\n' /explain /quit | uv run --locked python agent.py watch "{{ target }}"

# Explain the main display once
[windows]
explain target="display":
    "/explain`n/quit" | uv run --locked python agent.py watch "{{ target }}" --agents pi

# Read a local transcript offline
review run="latest":
    uv run --locked python review.py --local "{{ run }}"

# List visible windows by application
windows:
    uv run --locked python agent.py windows
