# 사내 게이트웨이 인증 점검 — Hermes 를 빼고 "헤더만" 직접 때려본다.
#
# 언제 쓰나: `hermes chat` 이 HTTP 401 "No API key found in request" 로 죽을 때.
# 이 스크립트는 원인을 세 갈래로 갈라준다.
#   ① .hermes/.env 자체가 없거나 값이 비었다        → 여기서 바로 잡힌다(clone 직후 대부분)
#   ② 값은 있는데 게이트웨이가 거부한다             → 티켓 발급/권한 문제
#   ③ 값도 맞고 직접 호출은 200 인데 hermes 만 401  → hermes 가 헤더를 안 싣는 것
#                                                     (config 의 extra_headers 무시)
#
# 사용: .\scripts\check-gateway-auth.ps1
#       .\scripts\check-gateway-auth.ps1 -BaseUrl http://apigw.samsungds.net:8000/gpt-oss/1/gpt-oss-120b/v1 -Model openai/gpt-oss
#
# PowerShell 5.1 / 7 양쪽에서 동작한다. curl 별칭 문제를 피하려고 Invoke-WebRequest 를 쓴다.

[CmdletBinding()]
param(
    [string]$BaseUrl = "http://apigw.samsungds.net:8000/model-32/1/gausso4-1/v1",
    [string]$Model   = "GaussO4.1",
    [string]$EnvFile                      # 기본값: <repo>\.hermes\.env
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
if (-not $EnvFile) { $EnvFile = Join-Path $repo ".hermes\.env" }

function Write-Head($text) { Write-Host "`n$text" -ForegroundColor Cyan }
function Write-Ok  ($text) { Write-Host "  OK   $text" -ForegroundColor Green }
function Write-Bad ($text) { Write-Host "  FAIL $text" -ForegroundColor Red }
function Write-Warn($text) { Write-Host "  WARN $text" -ForegroundColor Yellow }

# 값 자체는 절대 찍지 않는다 — 화면 공유·로그 붙여넣기로 크레덴셜이 새지 않게.
function Mask($v) {
    if ([string]::IsNullOrWhiteSpace($v)) { return "(비어 있음)" }
    $head = $v.Substring(0, [Math]::Min(4, $v.Length))
    return "$head... (길이 $($v.Length))"
}

# ── 1) .hermes\.env 읽기 ────────────────────────────────────────────────────
# hermes 가 하는 것과 같은 일을 흉내 낸다: KEY=VALUE 를 읽어 프로세스 환경에 올린다.
# (PowerShell 은 .env 를 자동으로 안 읽는다 — 그래서 "hermes 는 되는데 curl 은 안 되네"
#  같은 착각이 생긴다.)
Write-Head "[1] $EnvFile"
$fromEnvFile = @{}
if (Test-Path $EnvFile) {
    Write-Ok "파일 있음"
    foreach ($line in Get-Content $EnvFile -Encoding UTF8) {
        if ($line -match '^\s*#') { continue }
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
            $k = $Matches[1]
            $v = $Matches[2].Trim().Trim('"').Trim("'")
            $fromEnvFile[$k] = $v
        }
    }
    Write-Host "       키 $($fromEnvFile.Count)개 파싱됨"
} else {
    Write-Bad "파일 없음 — 이게 원인일 가능성이 가장 높다."
    Write-Host "       .hermes\.gitignore 가 config.yaml/plugins 말고 전부 제외하므로" -ForegroundColor DarkGray
    Write-Host "       clone 으로는 절대 따라오지 않는다. 직접 만들어야 한다." -ForegroundColor DarkGray
    Write-Host "       양식: hermes_bridge\README.md 2절" -ForegroundColor DarkGray
}

# ── 2) 필수 값 확인 ─────────────────────────────────────────────────────────
# 우선순위는 hermes 와 같게: 이미 프로세스 환경에 있으면 그것, 없으면 .env.
Write-Head "[2] 인증 헤더에 들어갈 값"
$names = @("CREDENTIAL_KEY", "SEND_SYSTEM_NAME", "USER_ID")
$vals  = @{}
foreach ($n in $names) {
    $v = [Environment]::GetEnvironmentVariable($n)
    $src = "프로세스 환경"
    if ([string]::IsNullOrWhiteSpace($v) -and $fromEnvFile.ContainsKey($n)) {
        $v = $fromEnvFile[$n]; $src = ".env"
    }
    $vals[$n] = $v
    if ([string]::IsNullOrWhiteSpace($v)) { Write-Bad "$n = (없음)" }
    else { Write-Host "  OK   $n = $(Mask $v)  [$src]" -ForegroundColor Green }
}
if ([string]::IsNullOrWhiteSpace($vals["CREDENTIAL_KEY"])) {
    Write-Bad "CREDENTIAL_KEY 가 없으면 x-dep-ticket 이 빈 값으로 나가고 게이트웨이는 401 을 준다."
}

Write-Head "[3] 환경"
if ($env:HERMES_HOME) { Write-Ok "HERMES_HOME = $($env:HERMES_HOME)" }
else { Write-Warn "HERMES_HOME 미설정 — hermes 가 ~\.hermes 를 본다(레포 설정이 아님)" }
try { Write-Host "       $(hermes --version 2>&1)" } catch { Write-Warn "hermes 명령을 찾을 수 없음" }

# ── 4) 게이트웨이 직접 호출 ─────────────────────────────────────────────────
$uri  = "$($BaseUrl.TrimEnd('/'))/chat/completions"
$body = @{
    model      = $Model
    messages   = @(@{ role = "user"; content = "ping" })
    max_tokens = 5
} | ConvertTo-Json -Depth 5 -Compress

function Invoke-Probe($headers, $label) {
    Write-Host "`n  --- $label" -ForegroundColor White
    try {
        $r = Invoke-WebRequest -Uri $uri -Method POST -Headers $headers `
                               -ContentType "application/json" -Body $body `
                               -UseBasicParsing -TimeoutSec 30
        Write-Ok "HTTP $([int]$r.StatusCode)"
        $preview = $r.Content
        if ($preview.Length -gt 300) { $preview = $preview.Substring(0, 300) + "..." }
        Write-Host "       $preview" -ForegroundColor DarkGray
        return [pscustomobject]@{ Code = [int]$r.StatusCode; Body = $r.Content }
    } catch {
        # 401/403 은 예외로 던져진다. 본문(게이트웨이 메시지)이 진단의 핵심이라 꺼내 읽는다.
        # PS7 은 ErrorDetails.Message 에, PS5.1 은 응답 스트림에 들어 있다.
        $code = -1; $text = $_.Exception.Message
        $resp = $_.Exception.Response
        if ($resp) {
            try { $code = [int]$resp.StatusCode } catch { }
            if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
                $text = $_.ErrorDetails.Message
            } elseif ($resp.PSObject.Methods.Name -contains "GetResponseStream") {
                $sr = New-Object System.IO.StreamReader($resp.GetResponseStream())
                $text = $sr.ReadToEnd(); $sr.Close()
            }
        }
        Write-Bad "HTTP $code"
        Write-Host "       $text" -ForegroundColor DarkGray
        return [pscustomobject]@{ Code = $code; Body = $text }
    }
}

Write-Head "[4] $uri"

# Accept 는 업스트림(모델 서버)이 필수로 요구한다 — 빼면 인증과 무관하게 HTTP 422
# ("loc":["header","Accept"])가 떨어져 인증 판정이 흐려진다. OpenAI SDK 는 이 헤더를
# 자동으로 붙이기 때문에 hermes 경로에서는 드러나지 않고, 손으로 부를 때만 걸린다.
# 두 호출 모두에 넣어 **차이가 인증 헤더 하나뿐**이 되게 한다(대조군의 의미).
$common = @{ "Accept" = "application/json" }

# ④-A 대조군 — 인증 헤더를 **일부러 빼고** 보낸다.
#     "헤더가 없을 때 이 게이트웨이가 정확히 뭐라고 하는지"를 눈으로 확인하기 위한 것.
#     hermes 로그의 메시지가 이것과 똑같다면 = hermes 도 헤더를 안 보내고 있다는 뜻.
#     (실측: 401 {"message":"No API key found in request"})
$plain = Invoke-Probe $common "대조군: 인증 헤더 없이"

# ④-B 본 검사 — .env 값으로 헤더를 실어 보낸다.
# [string] 캐스팅은 필수 — 값이 $null 이면 헤더 추가 단계에서 예외가 나고,
# "빈 값으로 보냈을 때 게이트웨이가 뭐라 하는지"를 못 보게 된다(그게 알고 싶은 것인데).
$authed = $common.Clone()
$authed["x-dep-ticket"]     = [string]$vals["CREDENTIAL_KEY"]
$authed["Send-System-Name"] = [string]$vals["SEND_SYSTEM_NAME"]
$authed["User-Id"]          = [string]$vals["USER_ID"]
$authed["User-Type"]        = [string]$vals["USER_ID"]
$probe = Invoke-Probe $authed "본 검사: x-dep-ticket 실어서"
$code  = $probe.Code

# ── 5) 판정 ─────────────────────────────────────────────────────────────────
Write-Head "[5] 판정"
if ($code -eq -1) {
    Write-Bad "응답 자체를 못 받았다 — 네트워크/프록시/VPN 을 볼 것."
    Write-Host "       사내망 직결이어야 한다. 프록시가 잡혀 있으면:" -ForegroundColor Gray
    Write-Host '        $env:NO_PROXY = "apigw.samsungds.net"' -ForegroundColor Gray
} elseif ($code -eq 401 -or $code -eq 403) {
    # 인증 계층에서 막혔다. 대조군과 **메시지가 같은지**가 갈림길이다 —
    # 같으면 헤더가 아예 안 갔다는 뜻이고(값이 빈 것), 다르면 값이 거부된 것이다.
    Write-Bad "헤더를 실어도 인증에서 막혔다."
    if ($plain.Body -and $probe.Body -and ($plain.Body.Trim() -eq $probe.Body.Trim())) {
        Write-Host "       대조군과 응답이 동일하다 → x-dep-ticket 이 빈 값으로 나갔다." -ForegroundColor Gray
        Write-Host "       → .hermes\.env 의 CREDENTIAL_KEY 를 채울 것. 티켓 문제가 아니다." -ForegroundColor Gray
    } else {
        Write-Host "       대조군과 응답이 다르다 → 헤더는 갔는데 값이 거부됐다." -ForegroundColor Gray
        Write-Host "       → 티켓이 만료/오타이거나 이 모델에 대한 권한이 없다." -ForegroundColor Gray
    }
} else {
    # 200 이든 422 든, 401/403 이 아니면 **인증 계층은 통과**한 것이다.
    # (422 는 업스트림 모델 서버의 요청 검증 오류 — 인증과 무관하다.)
    Write-Ok "인증 통과 (HTTP $code). 이 PC 의 티켓은 유효하다."
    if ($code -ne 200) {
        Write-Warn "다만 200 은 아니다 — 요청 형식 문제다. 위 본문 참고(인증과 무관)."
    }
    Write-Host "       그런데도 hermes 가 401 'No API key found in request' 를 낸다면," -ForegroundColor Gray
    Write-Host "       hermes 가 config.yaml 의 extra_headers 를 안 싣고 있는 것이다." -ForegroundColor Gray
    Write-Host "       → hermes 로그에 'unknown config keys ignored: extra_headers' 가 뜨는지 확인." -ForegroundColor Gray
    Write-Host "       → 뜬다면 hermes 버전 문제다(우리 검증 기준은 0.18.2)." -ForegroundColor Gray
}
Write-Host ""
