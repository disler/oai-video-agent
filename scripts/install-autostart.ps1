# Start the GPT-Live dashboard automatically at Windows logon.
#
# Creates (or removes with -Remove) a shortcut in the current user's Startup
# folder that runs apps/dashboard/launcher.py --no-open with pythonw.exe.
# The server starts hidden on 127.0.0.1:8765; Tailscale Serve (if configured)
# then exposes https://<pc>.<tailnet>.ts.net to remote devices.
param(
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Launcher = Join-Path $Repo "apps\dashboard\launcher.py"
$Icon = Join-Path $Repo "apps\dashboard\icon.ico"
$Startup = [Environment]::GetFolderPath("Startup")
$ShortcutPath = Join-Path $Startup "GPT-Live Dashboard.lnk"

if ($Remove) {
    if (Test-Path $ShortcutPath) {
        Remove-Item $ShortcutPath -Force
        Write-Output "Removed $ShortcutPath"
    } else {
        Write-Output "No autostart shortcut at $ShortcutPath"
    }
    exit 0
}

if (-not (Test-Path $Launcher)) { throw "Launcher not found: $Launcher" }
if (-not $Startup) { throw "Could not locate the Windows Startup folder." }

$python = Get-Command python.exe -ErrorAction SilentlyContinue
if (-not $python) { throw "python.exe was not found on PATH." }
$PythonW = Join-Path (Split-Path $python.Source) "pythonw.exe"
if (-not (Test-Path $PythonW)) { $PythonW = $python.Source }

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $PythonW
$shortcut.Arguments = "`"$Launcher`" --no-open"
$shortcut.WorkingDirectory = $Repo
$shortcut.IconLocation = "$Icon,0"
$shortcut.Description = "GPT-Live Screen Agent dashboard (background server on 127.0.0.1:8765)"
$shortcut.WindowStyle = 7
$shortcut.Save()
Write-Output "Created $ShortcutPath"
Write-Output "  target: $PythonW `"$Launcher`" --no-open"
