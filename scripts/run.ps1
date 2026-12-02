param(
    [int]$Port = 7860,
    [string]$HostAddress = "127.0.0.1",
    [switch]$Open
)

$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $PSScriptRoot
Set-Location $ROOT

$python = Join-Path $ROOT ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    $python = "C:\Users\Yae_S\.conda\envs\net_sakurain\python.exe"
}
if (-not (Test-Path $python)) {
    throw "找不到 Python。请先创建 .venv 或修改 scripts\run.ps1 中的解释器路径。"
}

if (-not (Test-Path "models\feiyu\FeiyuVoice-RVC-v2.pth")) {
    Write-Host "[!] Feiyu 权重未下载。运行：python scripts\download_models.py --all" -ForegroundColor Yellow
}
if (-not (Test-Path "assets\base\contentvec\pytorch_model.bin")) {
    Write-Host "[!] ContentVec 未下载。运行：python scripts\download_models.py --base" -ForegroundColor Yellow
}

$url = "http://${HostAddress}:${Port}"
Write-Host "EasyRVC -> $url" -ForegroundColor Cyan
if ($Open) { Start-Process $url }

& $python -m uvicorn app.main:app --host $HostAddress --port $Port
