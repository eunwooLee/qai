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

# Hermes 소스 패치(MCP call_tool 병렬) 자동 적용 — 멱등이라 이미 돼 있으면 그냥 넘어간다.
# pip 재설치/업그레이드를 하면 site-packages 가 덮어써져 패치가 사라지므로,
# 기동 때마다 확인해 스스로 낫게 한다. 자세한 내용: patches\apply_mcp_parallel.py
# 실패해도 게이트웨이는 띄운다 — 병렬이 안 될 뿐 동작은 한다(경고만 남긴다).
python "$repo\patches\apply_mcp_parallel.py"
if ($LASTEXITCODE -ne 0) {
    Write-Host "[start-gateway] ⚠️ MCP 병렬 패치 미적용 (exit=$LASTEXITCODE)." -ForegroundColor Yellow
    Write-Host "   Hermes 버전이 바뀌어 패턴이 안 맞을 수 있습니다 — patches\apply_mcp_parallel.py 확인." -ForegroundColor Yellow
    Write-Host "   MCP 툴 호출이 서버당 1개씩 직렬 처리됩니다(동작에는 지장 없음)." -ForegroundColor Yellow
}

hermes gateway run
