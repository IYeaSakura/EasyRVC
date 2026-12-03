param(
    [string]$Relay = $env:RELAY_URL,
    [string]$Token = $env:RELAY_AGENT_TOKEN,
    [string]$Local = $env:EASYRVC_URL,
    [string]$AgentId = $env:RELAY_AGENT_ID,
    [string]$Name = $env:RELAY_AGENT_NAME
)

$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $PSScriptRoot
Set-Location $ROOT
$python = Join-Path $ROOT ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }
if (-not $Relay) { $Relay = "http://127.0.0.1:8080" }
if (-not $Local) { $Local = "http://127.0.0.1:7860" }
if (-not $AgentId) { $AgentId = "local-gpu" }
if (-not $Name) { $Name = "本地 GPU" }
if (-not $Token) { throw "Set RELAY_AGENT_TOKEN or pass -Token" }

& $python -m relay.agent --relay $Relay --token $Token --local $Local --id $AgentId --name $Name
