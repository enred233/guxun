$ErrorActionPreference = "Stop"
$BackendDir = Split-Path -Parent $PSScriptRoot
$VenvDir = Join-Path $BackendDir ".venv"
$Activate = Join-Path $VenvDir "Scripts\Activate.ps1"
$Python = Join-Path $VenvDir "Scripts\python.exe"

if (-not (Test-Path $Python)) {
    throw "Virtual environment not found. Create it with: python -m venv backend\.venv"
}

$LogDir = Join-Path $BackendDir "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

Set-Location $BackendDir
. $Activate
$Process = Start-Process -FilePath $Python `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000") `
    -WorkingDirectory $BackendDir `
    -NoNewWindow -Wait -PassThru
exit $Process.ExitCode
