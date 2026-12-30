set working-directory := "../../apps/dashboard"
set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# Open the dashboard and control surface on the newest run
[default]
serve *args:
    uv run --no-project python server.py {{ args }}

# Play a recorded run again at a chosen speed (no paid call)
replay run="latest" speed="1" backend_model="":
    uv run --no-project python server.py --replay "{{ run }}" --speed "{{ speed }}" --backend-model "{{ backend_model }}"

# Play the bundled herdr mode run: a pi agent created, steered, viewed and deleted by voice
sample speed="2":
    uv run --no-project python server.py --replay fixtures/herdr-voice-agent.jsonl --speed "{{ speed }}"

# Test the dashboard offline
check:
    uv run --no-project python -m unittest discover -s tests -v
