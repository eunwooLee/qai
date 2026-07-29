# Hermes 게이트웨이 실행 — HERMES_HOME 자동 설정(이 스크립트 위치 기준).
# 사용: (hermes311 활성화된 PowerShell 에서)  .\scripts\start-gateway.ps1
#   conda 환경 활성화가 필요하면 먼저:  conda activate hermes311

$ErrorActionPreference = "Stop"
# scripts\ 의 부모 = 레포 루트
$repo = Split-Path -Parent $PSScriptRoot
$env:HERMES_HOME = Join-Path $repo ".hermes"
$env:PYTHONUTF8 = "1"                      # Windows 한글 코드페이지(cp949) 문제 예방

Write-Host "[start-gateway] HERMES_HOME=$($env:HERMES_HOME)" -ForegroundColor Cyan
Set-Location $repo
hermes gateway run
