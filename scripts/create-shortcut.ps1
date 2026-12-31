# Create a Windows Desktop shortcut for GPT-Live Screen Agent.
#
# The shortcut runs apps/dashboard/launcher.py with pythonw.exe (no console
# window) and uses apps/dashboard/icon.ico. Start it later from the Desktop or
# recreate it with `just dash shortcut`.
param(
    [string]$Name = "GPT-Live Screen Agent",
    [string]$Destination = [Environment]::GetFolderPath("Desktop"),
    [switch]$StartMenu
)

$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Launcher = Join-Path $Repo "apps\dashboard\launcher.py"
$Icon = Join-Path $Repo "apps\dashboard\icon.ico"

if (-not (Test-Path $Launcher)) { throw "Launcher not found: $Launcher" }
if (-not (Test-Path $Icon)) { throw "Icon not found: $Icon" }

$PythonW = $null
$python = Get-Command python.exe -ErrorAction SilentlyContinue
if ($python) {
    $candidate = Join-Path (Split-Path $python.Source) "pythonw.exe"
    if (Test-Path $candidate) { $PythonW = $candidate }
}
if (-not $PythonW) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $PythonW = $cmd.Source }
}
if (-not $PythonW) {
    # Fall back to python.exe hidden via a tiny wrapper shortcut to the launcher.
    $PythonW = $python.Source
}
if (-not $PythonW) { throw "Python was not found on PATH. Install Python 3.11+ or uv and retry." }

$targets = @()
if ($Destination) { $targets += (Join-Path $Destination "$Name.lnk") }
if ($StartMenu) {
    $programs = [Environment]::GetFolderPath("Programs")
    if ($programs) { $targets += (Join-Path $programs "$Name.lnk") }
}

$shell = New-Object -ComObject WScript.Shell
foreach ($path in $targets) {
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $PythonW
    $shortcut.Arguments = "`"$Launcher`""
    $shortcut.WorkingDirectory = $Repo
    $shortcut.IconLocation = "$Icon,0"
    $shortcut.Description = "GPT-Live Screen Agent - local voice and screen agent dashboard"
    $shortcut.WindowStyle = 1
    $shortcut.Save()
    Write-Output "Created $path"
    Write-Output "  target: $PythonW `"$Launcher`""
    Write-Output "  icon:   $Icon"
}
