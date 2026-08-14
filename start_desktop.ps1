$ErrorActionPreference = "Stop"

$projectPath = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonPath = Join-Path $projectPath ".venv\Scripts\python.exe"
$appPath = Join-Path $projectPath "desktop_app.py"

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Projektets virtuelle Python-miljø blev ikke fundet: $pythonPath"
}

# Genindlæs Windows PATH, så en nylig FFmpeg-installation kan findes.
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
    [Environment]::GetEnvironmentVariable("Path", "User")

Set-Location -LiteralPath $projectPath
& $pythonPath $appPath
