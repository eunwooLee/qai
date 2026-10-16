"""MCP 가이드 — 사이드바 [MCP 가이드] 가 보여 주는 설정과 내려받는 설정 스크립트(ps1).

OpenCode·Roo 계열(Roo, Zoo Code 등)에 우리 MCP 두 개(wave, wave-sql)를 붙이는 설정을
만든다. 화면에는 복사용 JSON 을, 버튼으로는 그 설정을 사용자 PC 에 넣어 주는
PowerShell 스크립트를 준다.

토큰·주소는 서버가 준다
───────────────────────────────────────────────────────────────────────────────
로그인한 사람만 받는 /api/mcp-guide 가 내려 준다(프론트 코드에 박지 않는다).

    QAI_MCP_GUIDE_TOKEN    가이드·스크립트에 넣을 토큰. 비우면 DEFAULT_TOKEN(부서 공용 키).
                           QAI_MCP_TOKENS 에도 등록돼 있어야 실제로 붙는다(mcp_auth.py).
    QAI_MCP_PUBLIC_BASE    MCP 주소의 앞부분(예 https://qai-...samsungds.net). 비우면 접속한
                           주소(프록시의 X-Forwarded-* 포함)에서 만든다.

타임아웃 단위가 다르다 (⚠️ 헷갈리기 쉽다)
───────────────────────────────────────────────────────────────────────────────
    OpenCode  timeout = **밀리초**. 1.18 기준 도구 목록과 **도구 실행** 모두에 쓰인다
              (안 주면 실행은 MCP SDK 기본 60초). 15분이면 900000 — 900 은 0.9초다.
    Roo       timeout = **초**. 도구 호출에 쓰인다(기본 60). 15분이면 900.

스크립트가 설정 파일을 고치는 방식
───────────────────────────────────────────────────────────────────────────────
    · 없으면 새로 만든다(OpenCode 는 opencode.jsonc — 기본 파일 이름).
    · 있으면 **글자 그대로 끝에 끼워 넣는다** — mcp / mcpServers 블록의 닫는 } 앞에
      wave·wave-sql 만 붙인다. 다른 MCP·주석·들여쓰기는 한 글자도 안 바뀐다.
      블록이 없으면 파일 끝 } 앞에 블록째 붙인다.
    · 이미 같은 값이면 손대지 않는다(다시 돌려도 안전).
    · 값이 다르거나(토큰 교체 등) 예전 이름(qai·qai-sql — 같은 주소)이 남아 있으면
      그 항목을 바꾸거나 지워야 해서 파일을 다시 쓴다(이때만 주석이 빠진다).
    · 손대기 전에는 언제나 .bak-날짜 로 백업한다.
"""

from __future__ import annotations

import json
import os
from typing import Mapping

ENV_TOKEN = "QAI_MCP_GUIDE_TOKEN"
ENV_BASE = "QAI_MCP_PUBLIC_BASE"

TOKEN_PLACEHOLDER = "<관리자에게 받은 토큰>"
SQL_TIMEOUT_SEC = 900                    # wave-sql 은 오래 도는 조회가 있다 — 15분

# 클라이언트 설정에 쓰는 이름(사용자 PC 쪽 별칭). 서버 쪽 이름과는 상관없다.
NAME = "wave"
NAME_SQL = "wave-sql"
# 예전 안내에서 쓰던 이름 — 같은 주소를 가리키면 스크립트가 지운다(도구가 두 벌 생기지 않게).
OLD_NAMES = ("qai", "qai-sql")

OPENCODE_DIR = r"%USERPROFILE%\.config\opencode"
# OpenCode 는 opencode.jsonc 를 기본으로 만든다(opencode.json 도 읽는다). 새로 만들 때는 jsonc.
OPENCODE_FILE = OPENCODE_DIR + r"\opencode.jsonc"
# 탐색기 주소창에 그대로 붙일 수 있는 경로 — 사내 Zoo Code 가 먼저, 원본 Roo 가 다음.
ROO_FILES = (
    ("Zoo Code", r"%APPDATA%\Code\User\globalStorage\codemate.zoo-code\settings\mcp_settings.json"),
    ("Roo", r"%APPDATA%\Code\User\globalStorage\rooveterinaryinc.roo-cline\settings\mcp_settings.json"),
)
# Roo 계열 확장 — 사내 배포판(Zoo Code)은 ID 가 다르다. 이 밖에도 globalStorage 아래
# settings\mcp_settings.json 이 이미 있는 확장은 스크립트가 같이 찾는다.
ROO_EXT_IDS = ("rooveterinaryinc.roo-cline", "codemate.zoo-code")

SCRIPT_NAME = "wave-mcp-setup.ps1"

# 부서 공용 키 — 가이드를 보는 사람(로그인한 부서원)이 그대로 쓰는 값이라 기본값으로 둔다.
# 바꿀 때는 .env 의 QAI_MCP_GUIDE_TOKEN 으로 덮는다(코드 수정·재빌드 없이).
DEFAULT_TOKEN = "aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0uV"

_TOKEN_SLOT = "__WAVE_TOKEN__"           # 스크립트가 실행할 때 실제 토큰으로 바꾼다


def guide_token() -> str:
    return (os.getenv(ENV_TOKEN) or "").strip() or DEFAULT_TOKEN


def public_base(headers: Mapping[str, str], base_url: str) -> str:
    """MCP 주소 앞부분. .env 가 우선, 없으면 프록시가 알려 준 원래 주소, 그다음 요청 주소."""
    fixed = (os.getenv(ENV_BASE) or "").strip().rstrip("/")
    if fixed:
        return fixed
    host = (headers.get("x-forwarded-host") or "").split(",")[0].strip()
    proto = (headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    if host:
        return f"{proto or 'https'}://{host}"
    return base_url.rstrip("/")


def urls(base: str) -> dict[str, str]:
    return {NAME: f"{base}/mcp", NAME_SQL: f"{base}/mcp-sql"}


def opencode_servers(base: str, token: str) -> dict:
    u = urls(base)
    auth = {"Authorization": f"Bearer {token}"}
    return {
        NAME: {"enabled": True, "type": "remote", "url": u[NAME], "headers": auth},
        NAME_SQL: {"enabled": True, "type": "remote", "url": u[NAME_SQL], "headers": auth,
                   "timeout": SQL_TIMEOUT_SEC * 1000},              # 밀리초
    }


def roo_servers(base: str, token: str) -> dict:
    u = urls(base)
    auth = {"Authorization": f"Bearer {token}"}
    return {
        NAME: {"type": "streamable-http", "url": u[NAME], "headers": auth},
        NAME_SQL: {"type": "streamable-http", "url": u[NAME_SQL], "headers": auth,
                   "timeout": SQL_TIMEOUT_SEC},                     # 초
    }


def opencode_config(base: str, token: str) -> dict:
    """OpenCode 의 opencode.jsonc(또는 .json) 전체(복사해서 그대로 쓰는 모양)."""
    return {"$schema": "https://opencode.ai/config.json",
            "mcp": opencode_servers(base, token or TOKEN_PLACEHOLDER)}


def roo_config(base: str, token: str) -> dict:
    """Roo 계열의 mcp_settings.json 전체."""
    return {"mcpServers": roo_servers(base, token or TOKEN_PLACEHOLDER)}


def guide(base: str, token: str) -> dict:
    """/api/mcp-guide 응답."""
    return {
        "urls": urls(base),
        "names": [NAME, NAME_SQL],
        "has_token": bool(token),
        "opencode": {"dir": OPENCODE_DIR, "file": OPENCODE_FILE,
                     "json": json.dumps(opencode_config(base, token), ensure_ascii=False, indent=2)},
        "roo": {"files": [{"label": k, "path": v} for k, v in ROO_FILES],
                "json": json.dumps(roo_config(base, token), ensure_ascii=False, indent=2)},
        "script_name": SCRIPT_NAME,
        "run_command": (f'powershell -ExecutionPolicy Bypass -File '
                        f'"$env:USERPROFILE\\Downloads\\{SCRIPT_NAME}"'),
    }


def _ps_str(value: str) -> str:
    """PowerShell 작은따옴표 문자열 — 안에서는 ' 만 '' 로 바꾸면 된다($ 등은 그대로)."""
    return "'" + value.replace("'", "''") + "'"


def _entries_text(servers: dict, indent: int) -> str:
    """끼워 넣을 항목들 — `"wave": {...},\\n"wave-sql": {...}` (각 줄 indent 칸 들여쓰기)."""
    pad = " " * indent
    parts = []
    for name, val in servers.items():
        body = json.dumps(val, ensure_ascii=False, indent=2).replace("\n", "\n" + pad)
        parts.append(f"{pad}{json.dumps(name)}: {body}")
    return ",\n".join(parts)


def _block_text(key: str, servers: dict) -> str:
    """블록째 — `"mcp": { ... }` (루트에 이 키가 아예 없을 때)."""
    return f"  {json.dumps(key)}: {{\n{_entries_text(servers, 4)}\n  }}"


# ⚠️ PowerShell 5.1(회사 PC 기본) 기준으로 쓴다 — ?? · ?. · 삼항 연산자 금지.
# ⚠️ 설정 파일은 BOM 없는 UTF-8 로 쓴다. 5.1 의 Set-Content -Encoding UTF8 은 BOM 을
#    붙이는데, OpenCode(JSON.parse)는 BOM 이 있으면 설정을 못 읽는다.
# ⚠️ @' … '@ 안은 글자 그대로다(변수·이스케이프 없음). 닫는 '@ 는 줄 맨 앞이어야 한다.
_PS1 = r"""# WAVE MCP 설정 — OpenCode · Roo 계열(Roo, Zoo Code …) 에 wave / wave-sql 을 추가합니다.
#
# 실행:  powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\Downloads\wave-mcp-setup.ps1"
#
# 하는 일
#   · OpenCode : %USERPROFILE%\.config\opencode\opencode.jsonc (opencode.json 을 쓰고 있으면 그 파일도)
#   · Roo 계열 : %APPDATA%\<VS Code>\User\globalStorage\<확장>\settings\mcp_settings.json
#   기존 파일은 먼저 .bak-날짜 로 백업하고, 다른 MCP 뒤에 wave · wave-sql 만 덧붙입니다.
#   다른 설정·주석·들여쓰기는 그대로 둡니다. 이미 같은 값이면 손대지 않습니다.
param([string]$Token = "")

$ErrorActionPreference = "Stop"
$McpUrl    = __MCP_URL__
$McpSqlUrl = __MCP_SQL_URL__
$Names     = @(__NAMES__)
$OldNames  = @(__OLD_NAMES__)
$RooExtIds = @(__ROO_EXT_IDS__)

if (-not $Token) { $Token = __TOKEN__ }
if (-not $Token) { $Token = Read-Host "MCP 토큰을 입력하세요(관리자에게 받은 값)" }
$Token = $Token.Trim()
if (-not $Token) {
    Write-Host "토큰이 없어 중단합니다." -ForegroundColor Red
    exit 1
}
$TokenJson = $Token.Replace('\', '\\').Replace('"', '\"')

# ── 넣을 내용(서버가 만들어 둔 JSON 조각 — 토큰 자리만 채운다) ─────────────────────
$OcEntries = @'
__OC_ENTRIES__
'@
$OcBlock = @'
__OC_BLOCK__
'@
$OcNew = @'
__OC_NEW__
'@
$RooEntries = @'
__ROO_ENTRIES__
'@
$RooBlock = @'
__ROO_BLOCK__
'@
$RooNew = @'
__ROO_NEW__
'@
function Fill([string]$t) { return $t.Replace('__WAVE_TOKEN__', $TokenJson).Replace("`r`n", "`n") }

# ── JSONC 읽기 ─────────────────────────────────────────────────────────────────
# JSONC(주석·끝 쉼표 허용) → 객체. 5.1 의 ConvertFrom-Json 은 주석을 못 읽는다.
# ⚠️ 문자열 안의 // 는 남긴다 — "https://..." 주소가 주석으로 잘리면 안 된다.
function ConvertFrom-Jsonc([string]$Text) {
    $out = New-Object System.Text.StringBuilder
    $i = 0; $n = $Text.Length; $inStr = $false
    while ($i -lt $n) {
        $c = $Text[$i]
        if ($inStr) {
            [void]$out.Append($c)
            if ($c -eq [char]'\') {
                if ($i + 1 -lt $n) { [void]$out.Append($Text[$i + 1]) }
                $i += 2; continue
            }
            if ($c -eq [char]'"') { $inStr = $false }
            $i++; continue
        }
        if ($c -eq [char]'"') { $inStr = $true; [void]$out.Append($c); $i++; continue }
        if ($c -eq [char]'/' -and $i + 1 -lt $n -and $Text[$i + 1] -eq [char]'/') {
            while ($i -lt $n -and $Text[$i] -ne [char]"`n") { $i++ }
            continue
        }
        if ($c -eq [char]'/' -and $i + 1 -lt $n -and $Text[$i + 1] -eq [char]'*') {
            $end = $Text.IndexOf('*/', $i + 2)
            if ($end -lt 0) { $i = $n } else { $i = $end + 2 }
            continue
        }
        if ($c -eq [char]',') {
            # 끝 쉼표 — 다음 글자(공백·주석 건너뛰고)가 } 나 ] 면 버린다
            $j = $i + 1
            while ($j -lt $n) {
                if ([char]::IsWhiteSpace($Text[$j])) { $j++; continue }
                if ($Text[$j] -eq [char]'/' -and $j + 1 -lt $n -and $Text[$j + 1] -eq [char]'/') {
                    while ($j -lt $n -and $Text[$j] -ne [char]"`n") { $j++ }
                    continue
                }
                if ($Text[$j] -eq [char]'/' -and $j + 1 -lt $n -and $Text[$j + 1] -eq [char]'*') {
                    $e2 = $Text.IndexOf('*/', $j + 2)
                    if ($e2 -lt 0) { $j = $n } else { $j = $e2 + 2 }
                    continue
                }
                break
            }
            if ($j -lt $n -and ($Text[$j] -eq [char]'}' -or $Text[$j] -eq [char]']')) { $i++; continue }
        }
        [void]$out.Append($c); $i++
    }
    return ($out.ToString() | ConvertFrom-Json)
}

# 글자 위치 찾기 — 루트 객체의 닫는 } 와, 루트의 $Key 객체(있으면)의 여는·닫는 }.
# *Last 는 그 단계에서 마지막으로 나온 의미 있는 글자(주석·공백 제외) 위치 — 쉼표 붙일 자리.
function Get-JsoncLayout([string]$Text, [string]$Key) {
    $r = @{ RootOpen = -1; RootEnd = -1; RootLast = -1; KeyOpen = -1; KeyEnd = -1; KeyLast = -1 }
    $n = $Text.Length; $i = 0; $depth = 0; $inStr = $false
    $sb = $null; $lastStr = $null; $pending = $false; $inKey = $false
    while ($i -lt $n) {
        $c = $Text[$i]
        if ($inStr) {
            if ($c -eq [char]'\') {
                [void]$sb.Append($c)
                if ($i + 1 -lt $n) { [void]$sb.Append($Text[$i + 1]) }
                $i += 2; continue
            }
            if ($c -ne [char]'"') { [void]$sb.Append($c); $i++; continue }
            $inStr = $false
            if ($depth -eq 1) { $lastStr = $sb.ToString() }
            $level = $depth
        } elseif ($c -eq [char]'/' -and $i + 1 -lt $n -and $Text[$i + 1] -eq [char]'/') {
            while ($i -lt $n -and $Text[$i] -ne [char]"`n") { $i++ }
            continue
        } elseif ($c -eq [char]'/' -and $i + 1 -lt $n -and $Text[$i + 1] -eq [char]'*') {
            $e = $Text.IndexOf('*/', $i + 2)
            if ($e -lt 0) { $i = $n } else { $i = $e + 2 }
            continue
        } elseif ([char]::IsWhiteSpace($c)) {
            $i++; continue
        } elseif ($c -eq [char]'"') {
            $inStr = $true; $sb = New-Object System.Text.StringBuilder; $i++; continue
        } elseif ($c -eq [char]'{' -or $c -eq [char]'[') {
            $level = $depth
            if ($depth -eq 0 -and $r.RootOpen -lt 0) { $r.RootOpen = $i }
            if ($depth -eq 1 -and $pending -and $c -eq [char]'{') { $inKey = $true; $r.KeyOpen = $i }
            $pending = $false
            $depth++
        } elseif ($c -eq [char]'}' -or $c -eq [char]']') {
            $depth--
            $level = $depth
            if ($depth -eq 0 -and $c -eq [char]'}') { $r.RootEnd = $i; break }
            if ($inKey -and $depth -eq 1) { $r.KeyEnd = $i; $inKey = $false }
        } else {
            $level = $depth
            if ($depth -eq 1) {
                if ($c -eq [char]':') { $pending = ($lastStr -eq $Key) } else { $pending = $false }
            }
        }
        if ($level -eq 1) { $r.RootLast = $i }
        if ($inKey -and $level -eq 2) { $r.KeyLast = $i }
        $i++
    }
    return $r
}

# 끝에 끼워 넣은 글을 돌려준다. 자리를 못 찾으면 $null.
function Add-JsoncEntries([string]$Text, [string]$Key, [string]$Entries, [string]$Block) {
    $nl = "`n"
    if ($Text.Contains("`r`n")) { $nl = "`r`n" }
    $L = Get-JsoncLayout $Text $Key
    if ($L.RootOpen -lt 0 -or $L.RootEnd -lt 0) { return $null }
    if ($L.KeyOpen -ge 0) {
        if ($L.KeyEnd -lt 0) { return $null }
        $at = $L.KeyOpen; $comma = ""
        if ($L.KeyLast -ge 0) {
            $at = $L.KeyLast
            if ($Text[$L.KeyLast] -ne [char]',') { $comma = "," }
        }
        $add = $Entries
    } else {
        $at = $L.RootOpen; $comma = ""
        if ($L.RootLast -ge 0) {
            $at = $L.RootLast
            if ($Text[$L.RootLast] -ne [char]',') { $comma = "," }
        }
        $add = $Block
    }
    $ins = $comma + $nl + $add.Replace("`n", $nl)
    return $Text.Insert($at + 1, $ins)
}

function Write-TextNoBom([string]$Path, [string]$Text) {
    [System.IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

function Has-Prop($Obj, [string]$Name) {
    return ($null -ne $Obj) -and ($Obj.PSObject.Properties.Name -contains $Name)
}

# 설정 파일 하나에 wave · wave-sql 을 넣는다. 성공(또는 이미 최신)이면 $true.
function Install-Mcp([string]$Label, [string]$Path, [string]$Key, [string]$Entries, [string]$Block, [string]$NewText) {
    Write-Host ""
    Write-Host "[$Label] $Path"
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }

    $raw = ""
    if (Test-Path -LiteralPath $Path) { $raw = [System.IO.File]::ReadAllText($Path) }
    if (-not $raw.Trim()) {
        Write-TextNoBom $Path $NewText
        Write-Host "  새로 만들었습니다." -ForegroundColor Green
        return $true
    }
    try { $cfg = ConvertFrom-Jsonc $raw } catch {
        Write-Host "  기존 파일을 읽지 못했습니다(JSON 형식 오류). 파일은 건드리지 않았습니다." -ForegroundColor Yellow
        Write-Host "  WAVE 의 [MCP 가이드] > 직접 붙여넣기 로 추가해 주세요." -ForegroundColor Yellow
        return $false
    }
    $want = ConvertFrom-Json ("{" + $Entries + "}")
    $root = $null
    if (Has-Prop $cfg $Key) { $root = $cfg.$Key }

    # 예전 이름(qai · qai-sql) 중 우리 주소를 가리키는 것 — 두 벌이 되지 않게 지운다
    $old = @()
    foreach ($nm in $OldNames) {
        if ((Has-Prop $root $nm) -and (($root.$nm.url -eq $McpUrl) -or ($root.$nm.url -eq $McpSqlUrl))) { $old += $nm }
    }
    $present = $false; $same = $true
    foreach ($nm in $Names) {
        if (Has-Prop $root $nm) {
            $present = $true
            $a = ConvertTo-Json $root.$nm -Depth 20 -Compress
            $b = ConvertTo-Json $want.$nm -Depth 20 -Compress
            if ($a -ne $b) { $same = $false }
        } else { $same = $false }
    }
    if ($same -and $old.Count -eq 0) {
        Write-Host "  이미 설정돼 있습니다(바꿀 것 없음)." -ForegroundColor Green
        return $true
    }

    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    Copy-Item -LiteralPath $Path -Destination "$Path.bak-$stamp" -Force
    Write-Host "  기존 파일 백업: $Path.bak-$stamp"

    # 1) 끝에 끼워 넣기 — 나머지 글자(다른 MCP·주석·들여쓰기)는 그대로
    $keyIsNull = (Has-Prop $cfg $Key) -and ($null -eq $root)
    if ((-not $present) -and $old.Count -eq 0 -and (-not $keyIsNull)) {
        $text = Add-JsoncEntries $raw $Key $Entries $Block
        $ok = $false
        if ($null -ne $text) {
            try {
                $chk = ConvertFrom-Jsonc $text
                $ok = $true
                foreach ($nm in $Names) { if (-not (Has-Prop $chk.$Key $nm)) { $ok = $false } }
            } catch { $ok = $false }
        }
        if ($ok) {
            Write-TextNoBom $Path $text
            Write-Host ("  " + ($Names -join ", ") + " 을 맨 끝에 추가했습니다(다른 설정은 그대로).") -ForegroundColor Green
            return $true
        }
        Write-Host "  끝에 끼워 넣을 자리를 찾지 못해 파일을 다시 씁니다." -ForegroundColor Yellow
    }

    # 2) 다시 쓰기 — 값을 바꾸거나 예전 이름을 지워야 할 때
    if ($null -eq $root) {
        $cfg | Add-Member -NotePropertyName $Key -NotePropertyValue (New-Object PSObject) -Force
    }
    foreach ($nm in $old) { $cfg.$Key.PSObject.Properties.Remove($nm) }
    foreach ($nm in $Names) {
        $cfg.$Key | Add-Member -NotePropertyName $nm -NotePropertyValue $want.$nm -Force
    }
    Write-TextNoBom $Path ($cfg | ConvertTo-Json -Depth 32)
    if ($old.Count -gt 0) { Write-Host ("  예전 이름(" + ($old -join ", ") + ") 항목은 지웠습니다.") }
    Write-Host ("  " + ($Names -join ", ") + " 을 넣었습니다(파일을 다시 써서 주석은 빠졌습니다 — 원본은 백업에).") -ForegroundColor Green
    return $true
}

$done = @()

# ── OpenCode ─────────────────────────────────────────────────────────────
# opencode.jsonc(기본)와 opencode.json 중 **있는 것 모두**에 넣는다. 둘 다 없으면 jsonc 를 만든다.
$ocDir   = Join-Path $env:USERPROFILE ".config\opencode"
$ocFiles = @()
foreach ($f in @("opencode.jsonc", "opencode.json")) {
    $p = Join-Path $ocDir $f
    if (Test-Path -LiteralPath $p) { $ocFiles += $p }
}
if ($ocFiles.Count -eq 0) { $ocFiles = @(Join-Path $ocDir "opencode.jsonc") }
$ocOk = $false
foreach ($ocFile in $ocFiles) {
    if (Install-Mcp "OpenCode" $ocFile "mcp" (Fill $OcEntries) (Fill $OcBlock) (Fill $OcNew)) { $ocOk = $true }
}
if ($ocOk) { $done += "OpenCode" }

# ── Roo 계열(Roo, Zoo Code …) ─────────────────────────────────────────────
# %APPDATA% 아래 VS Code 폴더(Code, Code - Insiders …)마다 globalStorage 를 본다.
# 알려진 확장 ID 이거나, settings\mcp_settings.json 이 이미 있는 확장이면 넣는다.
$rooTargets = @()
if ($env:APPDATA -and (Test-Path -LiteralPath $env:APPDATA)) {
    foreach ($d in (Get-ChildItem -LiteralPath $env:APPDATA -Directory -ErrorAction SilentlyContinue)) {
        $gs = Join-Path $d.FullName "User\globalStorage"
        if (-not (Test-Path -LiteralPath $gs)) { continue }
        foreach ($ext in (Get-ChildItem -LiteralPath $gs -Directory -ErrorAction SilentlyContinue)) {
            $file = Join-Path $ext.FullName "settings\mcp_settings.json"
            if (($RooExtIds -contains $ext.Name.ToLower()) -or (Test-Path -LiteralPath $file)) {
                $rooTargets += , @($ext.Name, $file)
            }
        }
    }
}
if ($rooTargets.Count -gt 0) {
    $rooOk = $false
    foreach ($t in $rooTargets) {
        if (Install-Mcp ("Roo · " + $t[0]) $t[1] "mcpServers" (Fill $RooEntries) (Fill $RooBlock) (Fill $RooNew)) { $rooOk = $true }
    }
    if ($rooOk) { $done += "Roo" }
} else {
    Write-Host ""
    Write-Host "[Roo] Roo 계열 확장을 찾지 못해 건너뜁니다." -ForegroundColor Yellow
    Write-Host "  찾아본 곳: $env:APPDATA\<VS Code>\User\globalStorage\<확장>\settings\mcp_settings.json"
    Write-Host "  Roo 패널 > MCP 서버 > [전역 MCP 편집] 으로 연 파일에 직접 붙여넣어 주세요."
}

Write-Host ""
if ($done.Count -gt 0) {
    Write-Host ("완료: " + ($done -join ", ") + " — 프로그램(OpenCode / VS Code)을 다시 시작하면 적용됩니다.") -ForegroundColor Green
} else {
    Write-Host "바뀐 설정이 없습니다. 위 안내를 확인해 주세요." -ForegroundColor Yellow
}
Read-Host "엔터를 누르면 창이 닫힙니다" | Out-Null
"""


def setup_script(base: str, token: str) -> bytes:
    """내려받을 ps1 — **BOM 붙은 UTF-8, CRLF**. 5.1 은 BOM 이 없으면 한글을 깨뜨려 읽는다."""
    u = urls(base)
    oc = opencode_servers(base, _TOKEN_SLOT)
    roo = roo_servers(base, _TOKEN_SLOT)
    oc_new = json.dumps({"$schema": "https://opencode.ai/config.json", "mcp": oc},
                        ensure_ascii=False, indent=2)
    roo_new = json.dumps({"mcpServers": roo}, ensure_ascii=False, indent=2)
    text = (_PS1
            .replace("__MCP_URL__", _ps_str(u[NAME]))
            .replace("__MCP_SQL_URL__", _ps_str(u[NAME_SQL]))
            .replace("__NAMES__", ", ".join(_ps_str(n) for n in (NAME, NAME_SQL)))
            .replace("__OLD_NAMES__", ", ".join(_ps_str(n) for n in OLD_NAMES))
            .replace("__ROO_EXT_IDS__", ", ".join(_ps_str(n) for n in ROO_EXT_IDS))
            .replace("__TOKEN__", _ps_str(token))
            .replace("__OC_ENTRIES__", _entries_text(oc, 4))
            .replace("__OC_BLOCK__", _block_text("mcp", oc))
            .replace("__OC_NEW__", oc_new)
            .replace("__ROO_ENTRIES__", _entries_text(roo, 4))
            .replace("__ROO_BLOCK__", _block_text("mcpServers", roo))
            .replace("__ROO_NEW__", roo_new))
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    return b"\xef\xbb\xbf" + text.encode("utf-8")
