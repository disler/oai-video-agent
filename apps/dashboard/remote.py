"""Remote access helper: dashboard token, tunnel hints and shareable URLs.

Standard library only. The token lives in ``apps/screen-agent/.data/dashboard-token.txt``
(ignored by git); setting the environment variable ``DASHBOARD_TOKEN`` overrides it.
The dashboard server reads the token on every request, so creating or rotating it
applies immediately without a restart.

    python remote.py token            create the token if missing and print it
    python remote.py token --rotate   replace the token
    python remote.py status [--json]  token state, local URL, Tailscale URL/hints
    python remote.py url [--json]     print the best remote voice console URL
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCREEN_AGENT = HERE.parent / "screen-agent"
DATA = SCREEN_AGENT / ".data"
TOKEN_PATH = DATA / "dashboard-token.txt"
DEFAULT_PORT = 8765
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def read_token() -> str:
    try:
        return TOKEN_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ensure_token(rotate: bool = False) -> str:
    if not rotate:
        existing = read_token()
        if existing:
            return existing
    token = secrets.token_urlsafe(24)
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".token.", dir=str(TOKEN_PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, TOKEN_PATH)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return token


def tailscale_exe() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for candidate in (
        Path(r"C:\Program Files\Tailscale\tailscale.exe"),
        Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def tailscale_info() -> dict:
    exe = tailscale_exe()
    if not exe:
        return {
            "installed": False,
            "connected": False,
            "dns_name": None,
            "ips": [],
            "serve_command": "tailscale serve --bg 8765",
        }
    info = {
        "installed": True,
        "connected": False,
        "dns_name": None,
        "ips": [],
        "serve_command": "tailscale serve --bg 8765",
    }
    try:
        done = subprocess.run(
            [exe, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            creationflags=NO_WINDOW,
        )
        if done.returncode == 0 and done.stdout.strip():
            status = json.loads(done.stdout)
            node = status.get("Self") or {}
            dns = str(node.get("DNSName") or "").rstrip(".")
            if dns:
                info["dns_name"] = dns
            ips = node.get("TailscaleIPs") or []
            if isinstance(ips, list):
                info["ips"] = [str(ip) for ip in ips if ip]
            info["connected"] = bool(status.get("BackendState") == "Running" or dns or info["ips"])
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    if not info["ips"]:
        try:
            done = subprocess.run(
                [exe, "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                creationflags=NO_WINDOW,
            )
            if done.returncode == 0:
                info["ips"] = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        except (OSError, subprocess.SubprocessError):
            pass
    return info


def tokens_state() -> dict:
    env_token = (os.environ.get("DASHBOARD_TOKEN") or "").strip()
    file_token = read_token()
    return {
        "token_configured": bool(env_token or file_token),
        "token_source": "env DASHBOARD_TOKEN" if env_token else ("file" if file_token else "none"),
        "token": env_token or file_token,
        "token_path": str(TOKEN_PATH),
        "env_override": bool(env_token),
    }


def urls(port: int = DEFAULT_PORT) -> dict:
    tokens = tokens_state()
    token = tokens.get("token") or ""
    suffix = f"?token={token}" if token else ""
    local = f"http://127.0.0.1:{port}"
    ts = tailscale_info()
    tailscale = None
    if ts.get("dns_name"):
        base = f"https://{ts['dns_name']}"
        tailscale = {
            "base": base,
            "remote": f"{base}/remote{suffix}",
            "overlay": f"{base}/overlay{suffix}",
            "dashboard": f"{base}/{suffix}",
        }
    return {
        **tokens,
        "port": port,
        "local_url": f"{local}/",
        "local_remote_url": f"{local}/remote",
        "local_overlay_url": f"{local}/overlay",
        "tailscale": tailscale,
        "tailscale_info": ts,
        "cloudflare_command": f"cloudflared tunnel --url http://127.0.0.1:{port}",
    }


def _print_status(info: dict) -> None:
    print("GPT-Live remote access")
    if info["env_override"]:
        print("  token:      configured from environment DASHBOARD_TOKEN (overrides the token file)")
    elif info["token_configured"]:
        print(f"  token:      configured in {info['token_path']}")
    else:
        print(f"  token:      not set (run `just remote token` before exposing the dashboard)")
    print(f"  local:      {info['local_url']}")
    print(f"  local voice console: {info['local_remote_url']}")
    print(f"  local overlay: {info['local_overlay_url']}")
    ts = info["tailscale_info"]
    if info.get("tailscale"):
        print(f"  tailscale:  {info['tailscale']['base']}")
        print(f"  remote:     {info['tailscale']['remote']}")
        print(f"  overlay:    {info['tailscale']['overlay']}")
        print(f"  dashboard:  {info['tailscale']['dashboard']}")
    elif ts.get("installed"):
        print("  tailscale:  installed, but no MagicDNS name or IP was found (is it connected?)")
    else:
        print("  tailscale:  CLI not found")
    print("")
    print("Expose this PC (pick one):")
    print(f"  Tailscale Serve:       {ts.get('serve_command', 'tailscale serve --bg 8765')}")
    print("                         then open the tailscale remote URL above (valid HTTPS).")
    print(f"  Cloudflare quick tunnel: {info['cloudflare_command']}")
    print("                         then open https://<printed-url>/remote?token=<token> (public URL; token required).")
    if not info["token_configured"]:
        print("")
        print("Create a token first: just remote token")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Remote access helper for GPT-Live.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("token", help="create or print the dashboard token")
    p.add_argument("--rotate", action="store_true", help="replace the existing token")
    p.add_argument("--quiet", action="store_true", help="print only the token")

    p = sub.add_parser("status", help="show token, local URL and tunnel hints")
    p.add_argument("--json", action="store_true")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)

    p = sub.add_parser("url", help="print the best remote voice console URL")
    p.add_argument("--json", action="store_true")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)

    args = parser.parse_args(argv)
    if args.command == "token":
        existed = bool(read_token())
        token = ensure_token(rotate=args.rotate)
        if args.quiet:
            print(token)
            return 0
        if args.rotate:
            print("Rotated the dashboard token. Old browser cookies are no longer valid.")
        elif existed:
            print("Dashboard token (existing):")
        else:
            print("Created dashboard token:")
        print(token)
        print(f"Stored in {TOKEN_PATH}")
        if os.environ.get("DASHBOARD_TOKEN"):
            print("Note: DASHBOARD_TOKEN is set in the environment and takes precedence over this file.")
        print("Use it at the login page or with ?token=<token> on first visit.")
        return 0
    if args.command == "status":
        info = urls(args.port)
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            _print_status(info)
        return 0
    if args.command == "url":
        info = urls(args.port)
        best = info["tailscale"]["remote"] if info.get("tailscale") else info["local_remote_url"]
        if args.json:
            print(json.dumps({"ok": True, "url": best, **info}, indent=2))
        else:
            print(best)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
