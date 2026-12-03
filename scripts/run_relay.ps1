param(
    [int]$Port = 8080,
    [string]$HostAddress = "0.0.0.0"
)

$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $PSScriptRoot
Set-Location $ROOT
$python = Join-Path $ROOT ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

if (-not $env:RELAY_API_KEYS -or -not $env:RELAY_AGENT_TOKEN) {
    throw "Set RELAY_API_KEYS and RELAY_AGENT_TOKEN first. Generate them with: python scripts\relay_keys.py"
}

Write-Host "EasyRVC Relay -> http://${HostAddress}:${Port}" -ForegroundColor Cyan
& $python -m uvicorn relay.server:app --host $HostAddress --port $Port
