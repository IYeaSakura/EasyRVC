# Thin wrapper: pick an interpreter, then hand over to ../main.py.
# All start-up logic lives in main.py so the two never drift apart.
param(
    [int]$Port = 7860,
    [string]$HostAddress = "127.0.0.1",
    [switch]$Open
)

$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $PSScriptRoot
Set-Location $ROOT

$python = Join-Path $ROOT ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = Join-Path $ROOT ".venv\bin\python" }
if (-not (Test-Path $python)) {
    Write-Host "[x] No virtualenv found. Create one first (see README: Install)." -ForegroundColor Red
    exit 1
}

$callArgs = @("main.py", "--host", $HostAddress, "--port", "$Port")
if ($Open) { $callArgs += "--open" } else { $callArgs += "--no-open" }

& $python @callArgs
