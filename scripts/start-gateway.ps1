# Hermes 게이트웨이 실행 — HERMES_HOME 자동 설정(이 스크립트 위치 기준).
#
# ⚠️ 이 파일은 **UTF-8 BOM** 으로 저장해야 한다. Windows PowerShell 5.1 은 BOM 이
#    없는 .ps1 을 ANSI(한국어 로캘이면 cp949)로 읽어서 한글이 깨진다. 주석만
#    깨질 땐 무해하지만, 문자열 안의 한글이 깨지면 닫는 따옴표를 먹어
#    "문자열에 " 종결자가 없습니다" 로 파싱 자체가 무너진다(실제로 겪었다).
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

# ── 샌드박스 내부 Tool 차단 — 보안 통제라 위와 정책이 다르다 ────────────────────
# execute_code 로 도는 코드는 RPC 로 Hermes 내부 툴(terminal/read_file/write_file/
# patch/web_*)을 부를 수 있고, 그 RPC 는 **이 게이트웨이 프로세스가** 실행한다.
# 즉 자식을 아무리 격리해도 terminal("rm -rf ...") 한 줄이면 그대로 뚫린다.
# 게다가 원본은 fail-open 이라(교집합이 비면 전부 허용) 우리 config 처럼 해당 툴을
# 하나도 안 켠 경우 오히려 **7개가 전부 열린다**. 자세한 내용:
#   patches\apply_sandbox_toolgate.py
#
# ⚠️ 위의 병렬 패치와 달리 실패하면 **execute_code 를 막는다**(기동은 한다).
#    병렬 패치는 안 걸려도 느려질 뿐이지만, 이건 안 걸리면 격리가 0인 채로 뜬다.
#    그렇다고 기동을 멈추면 챗이 통째로 죽는다 — 위험한 건 execute_code 하나뿐인데
#    조회·분석까지 멈출 이유가 없다. 그 하나는 플러그인 훅이 막는다.
#    (start-gateway.sh 와 같은 정책이다.)
python "$repo\patches\apply_sandbox_toolgate.py"
$gateApplied = ($LASTEXITCODE -eq 0)
if ($gateApplied) {
    python "$repo\patches\apply_sandbox_toolgate.py" --verify
    $gateApplied = ($LASTEXITCODE -eq 0)
}

# ── 자식 프로세스 격리(bubblewrap) — 위와 같은 정책 ────────────────────────────
# 툴 게이트는 RPC 터널을 막았지만, 자식은 여전히 평범한 파이썬이라 표준 라이브러리로
# 레포 파일을 읽는다(실측: 에이전트가 os.listdir 로 사내 소스를 훑었다). 그 축을
# 이 패치가 닫는다. 자세한 내용: patches\apply_sandbox_exec.py
#
# 패치가 걸려도 **격리가 켜지는지**는 QAI_SANDBOX_EXEC 가 정한다:
#   (미설정) 로컬 Windows — bwrap 이 없으므로 경고만 남기고 그대로 실행
#   require  개발/운영     — 격리가 안 걸리면 execute_code 를 거부(나머지는 정상)
#
# 로컬에서 차단 동작을 시험하려면:
#   $env:QAI_SANDBOX_EXEC = 'require'; .\scripts\start-gateway.ps1
# Windows 에는 bwrap 이 없으므로 execute_code 만 막히고 나머지는 그대로 돈다.
if ($gateApplied) {
    python "$repo\patches\apply_sandbox_exec.py"
    $gateApplied = ($LASTEXITCODE -eq 0)
    if ($gateApplied) {
        python "$repo\patches\apply_sandbox_exec.py" --verify
        $gateApplied = ($LASTEXITCODE -eq 0)
    }
}

if (-not $gateApplied) {
    Write-Host ""
    Write-Host "[start-gateway] ⚠️ 샌드박스 격리 패치를 적용하지 못했습니다." -ForegroundColor Yellow
    Write-Host "   이대로면 execute_code 안의 코드가 게이트웨이 권한으로" -ForegroundColor Yellow
    Write-Host "   내부 Tool 을 부르거나 레포 파일을 읽을 수 있습니다(삭제·유출 가능)." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "   QAI_SANDBOX_EXEC=require 이면 플러그인이 execute_code 하나만 막습니다." -ForegroundColor Yellow
    Write-Host "   게이트웨이는 그대로 뜨고 조회·분석 등 나머지 기능은 정상입니다." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "   고치는 방법:" -ForegroundColor Yellow
    Write-Host "     1) Hermes 버전이 바뀌었으면 patches\ 아래 패처의 패턴을 갱신" -ForegroundColor Yellow
    Write-Host "     2) 코드 실행이 아예 필요 없다면 .hermes\config.yaml 의" -ForegroundColor Yellow
    Write-Host "        platform_toolsets 에서 code_execution 을 제거" -ForegroundColor Yellow
    Write-Host ""

    # ⚠️ 여기서 exit 하면 챗이 통째로 죽는다. 기본값은 그것만 막고 뜨는 것이고,
    #    기동 자체를 막고 싶으면 QAI_GATEWAY_FAIL_CLOSED=1 로 명시한다.
    if ($env:QAI_GATEWAY_FAIL_CLOSED -eq "1") {
        Write-Host "[start-gateway] ❌ QAI_GATEWAY_FAIL_CLOSED=1 — 기동을 멈춥니다." -ForegroundColor Red
        exit 1
    }
}

$policy = $env:QAI_SANDBOX_EXEC
if (-not $policy) { $policy = "(미설정 → auto)" }
Write-Host "[start-gateway] QAI_SANDBOX_EXEC=$policy" -ForegroundColor Cyan

hermes gateway run
