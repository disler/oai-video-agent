set working-directory := "../.."
set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# List remote access commands
[default]
default:
    @just --list remote

# Create or print the dashboard token stored in apps/screen-agent/.data/dashboard-token.txt (Windows)
[windows]
token *args:
    python apps/dashboard/remote.py token {{ args }}

# Create or print the dashboard token stored in apps/screen-agent/.data/dashboard-token.txt
[unix]
token *args:
    python3 apps/dashboard/remote.py token {{ args }}

# Replace the dashboard token (invalidates old browser cookies on remote devices)
[windows]
rotate:
    python apps/dashboard/remote.py token --rotate

# Replace the dashboard token (invalidates old browser cookies on remote devices)
[unix]
rotate:
    python3 apps/dashboard/remote.py token --rotate

# Show token state, local URL, Tailscale URL and tunnel hints
[windows]
status *args:
    python apps/dashboard/remote.py status {{ args }}

# Show token state, local URL, Tailscale URL and tunnel hints
[unix]
status *args:
    python3 apps/dashboard/remote.py status {{ args }}

# Print the best remote voice console URL (Tailscale HTTPS when available, else localhost)
[windows]
url *args:
    python apps/dashboard/remote.py url {{ args }}

# Print the best remote voice console URL (Tailscale HTTPS when available, else localhost)
[unix]
url *args:
    python3 apps/dashboard/remote.py url {{ args }}
