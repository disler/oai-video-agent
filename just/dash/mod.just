set working-directory := "../../apps/dashboard"
set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# Open the dashboard and control surface on the newest run
[default]
serve *args:
    uv run --no-project python server.py {{ args }}

# Open the dashboard in a desktop app window, starting the server in the background if needed
open *args:
    uv run --no-project python launcher.py {{ args }}

# Stop the background dashboard server started by the desktop launcher
stop:
    uv run --no-project python launcher.py --stop

# Report whether the background dashboard server is running
status:
    uv run --no-project python launcher.py --status

# Create a Desktop shortcut with the app icon (Windows)
[windows]
shortcut name="GPT-Live Screen Agent":
    powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "{{ justfile_directory() }}/scripts/create-shortcut.ps1" -Name "{{ name }}"

# Start the dashboard server hidden automatically at Windows logon
[windows]
autostart:
    powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "{{ justfile_directory() }}/scripts/install-autostart.ps1"

# Remove the Windows logon autostart shortcut
[windows]
no-autostart:
    powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "{{ justfile_directory() }}/scripts/install-autostart.ps1" -Remove

# Play a recorded run again at a chosen speed (no paid call)
replay run="latest" speed="1" backend_model="":
    uv run --no-project python server.py --replay "{{ run }}" --speed "{{ speed }}" --backend-model "{{ backend_model }}"

# Play the bundled herdr mode run: a pi agent created, steered, viewed and deleted by voice
sample speed="2":
    uv run --no-project python server.py --replay fixtures/herdr-voice-agent.jsonl --speed "{{ speed }}"

# Test the dashboard offline
check:
    uv run --no-project python -m unittest discover -s tests -v
