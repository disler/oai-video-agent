# Keeping this fork in sync with upstream

This repository is a **fork** of
[`disler/oai-video-agent`](https://github.com/disler/oai-video-agent) with all
Windows + free-model customizations isolated on one branch,
`feat/windows-free-models`. Upstream `main` stays untouched, so upstream fixes
can be pulled in at any time and this branch rebased on top of them.

## Remotes and branches

| Remote | URL | Purpose |
|---|---|---|
| `origin` | `https://github.com/pmb2/oai-video-agent.git` | Your fork. Pushes of the custom branch go here. |
| `upstream` | `https://github.com/disler/oai-video-agent.git` | The original project. Read-only source of updates. |

| Branch | Tracks | Contents |
|---|---|---|
| `main` | `upstream/main` | Clean mirror of upstream. Never commit custom work here. |
| `feat/windows-free-models` | `origin/feat/windows-free-models` | All customizations: local OmniRoute loop, Windows speech/screen/steer helpers, dashboard control surface, docs, tests. |

Verify the setup at any time:

```powershell
git remote -v
git branch -vv
git log --oneline upstream/main..HEAD     # your commits on top of upstream
git diff --stat upstream/main...HEAD      # everything this branch changes
```

The fork was created from upstream `main` at `4ae0bce`. If you ever clone this
repository fresh, re-create the remotes with:

```powershell
git remote rename origin upstream
git remote add origin https://github.com/pmb2/oai-video-agent.git
git fetch origin
git switch feat/windows-free-models
git branch --set-upstream-to=origin/feat/windows-free-models
```

## Pulling upstream updates

Do this whenever `disler/oai-video-agent` publishes changes. Commit or stash
local work first.

```powershell
git fetch upstream
git switch feat/windows-free-models
git rebase upstream/main
# resolve conflicts if any (see below), then:
just check
git push --force-with-lease origin feat/windows-free-models
```

`--force-with-lease` is required because a rebase rewrites the branch's
commits; the lease makes the push fail if someone else pushed to the fork in the
meantime. Never use plain `--force`.

To keep the fork's `main` current as well:

```powershell
git switch main
git merge --ff-only upstream/main
git push origin main
git switch feat/windows-free-models
```

### Previewing what an update touches

```powershell
git fetch upstream
git log --oneline HEAD..upstream/main            # upstream commits you do not have yet
git diff --stat HEAD...upstream/main             # files upstream changed
git log --oneline upstream/main..HEAD            # your custom commits
```

Because all custom work is in commits on the feature branch, interactive rebase
works normally:

```powershell
git rebase -i upstream/main      # reorder, squash, or edit your commits
git range-diff upstream/main@{1}..HEAD@{1} upstream/main..HEAD   # compare before/after
```

## Where conflicts are likely

Upstream files this branch modifies (everything else is new files and should
apply cleanly):

| Area | Files | What this branch adds |
|---|---|---|
| Entry point / CLI | `apps/screen-agent/agent.py` | Local-loop `watch`/`talk`/`live`, Windows stdin reader, `windows` command, slash commands |
| Media | `apps/screen-agent/media.py` | Pillow display capture and `screen_windows.py` feed on Windows |
| Agents | `apps/screen-agent/pi_mode.py` | `.cmd` wrapping, `CREATE_NEW_PROCESS_GROUP`, `taskkill /T`, `PI_AGENT_PROVIDER`, `STEER_CLI` |
| Console | `apps/screen-agent/console.py` | UTF-8 reconfigure and ASCII fallback for redirected Windows streams |
| Speech | `apps/screen-agent/speak.py`, `transcribe.py` | Local fallback when `ELEVENLABS_API_KEY` is unset |
| Local loop / speech (new files) | `local_live.py`, `local_speech.py`, `settings.py`, `screen_windows.py`, `tts_worker.py`, `tts_cli.py`, `voices/*.wav`, `tests/test_local_live.py` | Local OmniRoute loop, pluggable TTS (Chatterbox Turbo/Kokoro/Piper/SAPI), worker, voices, tests |
| Dashboard | `apps/dashboard/{server.py,fold.py,index.html,remote.html,overlay.html,remote.py,README.md}`, `launcher.py`, `icon.{svg,png,ico}`, tests | Redesigned responsive UI, TTS settings/voices/upload/preview, remote voice console + compact galaxy-orb overlay + token auth + audio/transcribe endpoints, control API, free pricing, desktop launcher and shortcut artwork |
| Tasks / scripts | `justfile`, `just/agent/mod.just`, `just/speech/mod.just`, `just/dash/mod.just`, `just/remote/mod.just`, `scripts/setup_speech.py`, `scripts/create-shortcut.ps1`, `scripts/install-autostart.ps1` | `[windows]` recipes, PowerShell shell, TTS setup/doctor/voices/say/bench, launcher/shortcut/autostart commands, remote token/status/URL helpers |
| macOS apps (new files) | `macos/{GPTLive.swift,GPTLiveOverlay.swift,Info.plist,Overlay-Info.plist,build-app.sh,build-overlay.sh,install-overlay-login.sh,reset-mic-permission.sh,icon.png,config.example.json,README.md}` | Native `WKWebView` apps for the remote voice console and compact `/overlay` galaxy-orb widget: token config, microphone permission + recovery, dynamic resize/drag bridge, LaunchAgent login item, error/retry page, menus, icns build, ad-hoc signing |
| Docs / config | `README.md`, `.env.example`, `.claude/skills/steer/SKILL.md`, `docs/*.md` | Windows/free-model guide, TTS engine research, remote access guide, upstream workflow, alternatives review, Windows steer instructions |
| Tests | `apps/screen-agent/tests/*`, `apps/dashboard/tests/*` | Windows compatibility fixes plus local-loop, TTS, voice-upload/preview and control API tests |

When a conflict appears:

1. Read both sides. Upstream changes to the GPT-Live WebRTC path, herdr, or
   pricing/model tables must win; keep our additions as an extra branch next to
   them (for example an `if os.name == "nt"` path or a new optional field).
2. For `apps/dashboard/index.html` and `server.py`, keep upstream display
   changes and re-apply the Command deck, voice, launcher and API additions on
   top. `fold.py` must keep upstream billing math and the
   `FREE_PRICE`/`local_loop` overrides.
3. Keep `SETTINGS_DEFAULTS` in `apps/dashboard/server.py` identical to
   `DEFAULTS` in `apps/screen-agent/settings.py`; a test checks the contract.
4. After resolving: `git add <files>`, `git rebase --continue`, run `just check`,
   then push with `--force-with-lease`.

To abort a conflicted rebase and return to the previous state:

```powershell
git rebase --abort
```

## Testing after an update

```powershell
just check        # apps/screen-agent (183 tests, 47 skipped on Windows) + apps/dashboard (126 tests)
```

When OmniRoute, `pi` and a local TTS engine are available, also smoke-test the
real loop:

```powershell
cd apps\screen-agent
"Say one short sentence about this screen.`n/quit" | uv run --locked python agent.py watch display --agents pi --fps 1 --standby 0
just speech doctor          # engines/models available
just speech bench --engine kokoro   # quick latency check
```

and open the dashboard with `just dash` (or the desktop shortcut) to confirm
the Command deck can load models, pick an engine and voice, preview it, start a
session, answer a question, switch the live model/voice, and stop. For remote
use, `just remote token` and `just remote status` show the token and tunnel
hints; the `/remote` console can be tested locally at
`http://127.0.0.1:8765/remote` (start a session, upload a spoken WAV to
`/api/remote/voice`, and check `/api/remote/replies` + `/api/audio`). Details of
the manual end-to-end checks are in
[`windows-and-free-models.md`](windows-and-free-models.md),
[`tts-engines.md`](tts-engines.md) and
[`remote-access.md`](remote-access.md).

## Recovering or moving the work

- The fork branch is the backup: `git push origin feat/windows-free-models`
  after every session of work.
- To export the custom changes as a patch series:
  `git format-patch upstream/main..HEAD -o ..\oai-video-patches`.
- To start over cleanly from upstream, keep the branch ref (or fork) as your
  safety net, then `git switch -c feat/windows-free-models-v2 upstream/main`
  and cherry-pick or squash from the old branch.
- Untracked local state is **not** in git by design:
  `.env`, `apps/screen-agent/.data/settings.json`, run folders under
  `apps/screen-agent/.data/runs/`, uploaded voices in `.data/voices/`, TTS
  models in `.data/models/`, the remote token in
  `.data/dashboard-token.txt`, `apps/screen-agent/.venv/`, the Chatterbox venv
  `apps/screen-agent/.tts-venv/`, `macos/config.json`, the Desktop `.lnk`
  shortcuts, the Windows Startup shortcut `GPT-Live Dashboard`, and the
  installed `~/Desktop/GPT-Live.app` on the MacBook. Recreate the environment
  with `copy .env.example .env`, `just install`, `just speech setup`,
  `just dash shortcut`, `just dash autostart` and (for remote use)
  `just remote token`; the Mac app is rebuilt with `macos/build-app.sh`. The
  dashboard writes `settings.json` on first save or it can be copied from the
  JSON block in [`windows-and-free-models.md`](windows-and-free-models.md).

## If `gh repo fork` returns HTTP 403

A fine-grained `GITHUB_TOKEN` without fork permission cannot create forks
(`Resource not accessible by personal access token`). Either fork in the GitHub
web UI, or use the keyring account token for the one command:

```powershell
$env:GH_TOKEN = gh auth token --user pmb2 --hostname github.com
gh repo fork disler/oai-video-agent --remote=false --clone=false
Remove-Item Env:GH_TOKEN
```

Then create the `origin`/`upstream` remotes as shown above. The fork for this
branch already exists at `github.com/pmb2/oai-video-agent`.

## If `git push` returns HTTP 403

On this machine the environment's fine-grained `GITHUB_TOKEN` can read GitHub
but cannot push to `pmb2/oai-video-agent` (`Permission to pmb2/oai-video-agent.git
denied to pmb2`). Push with the keyring account token for that one command:

```powershell
$env:GH_TOKEN = gh auth token --user pmb2 --hostname github.com
git -c credential.helper= -c "credential.helper=!gh auth git-credential" push -u origin feat/windows-free-models
Remove-Item Env:GH_TOKEN
```

For rebases use the same command with `--force-with-lease`. Alternatively, sign
in with `gh auth login` as `pmb2` and grant the token `Contents: read and write`
on the fork, or add the SSH key and switch `origin` to SSH.
