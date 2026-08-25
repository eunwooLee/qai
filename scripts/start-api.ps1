# FastAPI(app_server) 실행 — HERMES_HOME 자동 설정(이 스크립트 위치 기준).
# 사용: (hermes311 활성화된 PowerShell 에서)  .\scripts\start-api.ps1
#   AGENT_BACKEND / HERMES_API_* 는 qai\.env 에서 자동 로드된다(load_dotenv).

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$env:HERMES_HOME = Join-Path $repo ".hermes"   # gateway 와 동일 설정을 공유(진단/일관성)
$env:PYTHONUTF8 = "1"

Write-Host "[start-api] repo=$repo" -ForegroundColor Cyan
Set-Location $repo
uvicorn app_server:app --port 8001
