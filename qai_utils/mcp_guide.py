"""MCP 가이드 — 사이드바 [MCP 가이드] 가 보여 주는 설정과 내려받는 설정 스크립트(ps1).

OpenCode·Roo 에 우리 MCP 두 개(qai, qai-sql)를 붙이는 설정을 만든다. 화면에는 복사용
JSON 을, 버튼으로는 그 설정을 사용자 PC 에 넣어 주는 PowerShell 스크립트를 준다.

토큰을 프론트 코드에 넣지 않는 이유
───────────────────────────────────────────────────────────────────────────────
프론트에 박으면 토큰이 git 과 공개 JS 번들에 그대로 남는다. 그래서 로그인한 사람만
받는 /api/mcp-guide 가 서버 .env 에서 읽어 준다.

    QAI_MCP_GUIDE_TOKEN    가이드·스크립트에 넣을 토큰. QAI_MCP_TOKENS 에도 등록돼 있어야
                           실제로 붙는다(mcp_auth.py). 비우면 가이드에는 자리표시만 나오고,
                           스크립트는 실행할 때 토큰을 묻는다.
    QAI_MCP_PUBLIC_BASE    MCP 주소의 앞부분(예 https://qai-...samsungds.net). 비우면 접속한
                           주소(프록시의 X-Forwarded-* 포함)에서 만든다.

타임아웃 단위가 다르다 (⚠️ 헷갈리기 쉽다)
───────────────────────────────────────────────────────────────────────────────
    OpenCode  timeout = **밀리초**. 1.18 기준 도구 목록과 **도구 실행** 모두에 쓰인다
              (안 주면 실행은 MCP SDK 기본 60초). 15분이면 900000 — 900 은 0.9초다.
    Roo       timeout = **초**. 도구 호출에 쓰인다(기본 60). 15분이면 900.
"""

from __future__ import annotations

import json
import os
from typing import Mapping

ENV_TOKEN = "QAI_MCP_GUIDE_TOKEN"
ENV_BASE = "QAI_MCP_PUBLIC_BASE"

TOKEN_PLACEHOLDER = "<관리자에게 받은 토큰>"
SQL_TIMEOUT_SEC = 900                    # qai-sql 은 오래 도는 조회가 있다 — 15분

OPENCODE_DIR = r"%USERPROFILE%\.config\opencode"
OPENCODE_FILE = OPENCODE_DIR + r"\opencode.json"
ROO_FILE = (r"%APPDATA%\Code\User\globalStorage\rooveterinaryinc.roo-cline"
            r"\settings\mcp_settings.json")

SCRIPT_NAME = "wave-mcp-setup.ps1"


def guide_token() -> str:
    return (os.getenv(ENV_TOKEN) or "").strip()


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
    return {"qai": f"{base}/mcp", "qai-sql": f"{base}/mcp-sql"}


def opencode_config(base: str, token: str) -> dict:
    """OpenCode 의 opencode.json 전체(복사해서 그대로 쓰는 모양)."""
    u = urls(base)
    auth = {"Authorization": f"Bearer {token or TOKEN_PLACEHOLDER}"}
    return {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {
            "qai": {"enabled": True, "type": "remote", "url": u["qai"], "headers": auth},
            "qai-sql": {"enabled": True, "type": "remote", "url": u["qai-sql"], "headers": auth,
                        "timeout": SQL_TIMEOUT_SEC * 1000},          # 밀리초
        },
    }


def roo_config(base: str, token: str) -> dict:
    """Roo(VS Code) 의 mcp_settings.json 전체."""
    u = urls(base)
    auth = {"Authorization": f"Bearer {token or TOKEN_PLACEHOLDER}"}
    return {
        "mcpServers": {
            "qai": {"type": "streamable-http", "url": u["qai"], "headers": auth},
            "qai-sql": {"type": "streamable-http", "url": u["qai-sql"], "headers": auth,
                        "timeout": SQL_TIMEOUT_SEC},                 # 초
        },
    }


def guide(base: str, token: str) -> dict:
    """/api/mcp-guide 응답."""
    return {
        "urls": urls(base),
        "has_token": bool(token),
        "opencode": {"dir": OPENCODE_DIR, "file": OPENCODE_FILE,
                     "json": json.dumps(opencode_config(base, token), ensure_ascii=False, indent=2)},
        "roo": {"file": ROO_FILE,
                "json": json.dumps(roo_config(base, token), ensure_ascii=False, indent=2)},
        "script_name": SCRIPT_NAME,
        "run_command": (f'powershell -ExecutionPolicy Bypass -File '
                        f'"$env:USERPROFILE\\Downloads\\{SCRIPT_NAME}"'),
    }


def _ps_str(value: str) -> str:
    """PowerShell 작은따옴표 문자열 — 안에서는 ' 만 '' 로 바꾸면 된다($ 등은 그대로)."""
    return "'" + value.replace("'", "''") + "'"


# ⚠️ PowerShell 5.1(회사 PC 기본) 기준으로 쓴다 — ?? · ?. · 삼항 연산자 금지.
# ⚠️ 설정 파일은 BOM 없는 UTF-8 로 쓴다. 5.1 의 Set-Content -Encoding UTF8 은 BOM 을
#    붙이는데, OpenCode(JSON.parse)는 BOM 이 있으면 설정을 못 읽는다.
_PS1 = r"""# WAVE MCP 설정 — OpenCode · Roo(VS Code) 에 qai / qai-sql 을 추가합니다.
#
# 실행:  powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\Downloads\wave-mcp-setup.ps1"
#
# 하는 일
#   · OpenCode : %USERPROFILE%\.config\opencode\opencode.json
#   · Roo      : %APPDATA%\Code\User\globalStorage\rooveterinaryinc.roo-cline\settings\mcp_settings.json
#   기존 파일은 먼저 .bak-날짜 로 백업하고, qai · qai-sql 항목만 추가하거나 바꿉니다.
#   다른 설정은 그대로 둡니다. Roo 가 설치돼 있지 않으면 건너뜁니다.
param([string]$Token = "")

$ErrorActionPreference = "Stop"
$McpUrl    = __MCP_URL__
$McpSqlUrl = __MCP_SQL_URL__
$SqlTimeoutSec = __SQL_TIMEOUT__

if (-not $Token) { $Token = __TOKEN__ }
if (-not $Token) { $Token = Read-Host "MCP 토큰을 입력하세요(관리자에게 받은 값)" }
$Token = $Token.Trim()
if (-not $Token) {
    Write-Host "토큰이 없어 중단합니다." -ForegroundColor Red
    exit 1
}
$Headers = [ordered]@{ Authorization = "Bearer $Token" }

function Write-JsonNoBom([string]$Path, $Obj) {
    $json = $Obj | ConvertTo-Json -Depth 32
    [System.IO.File]::WriteAllText($Path, $json, (New-Object System.Text.UTF8Encoding($false)))
}

# 설정 파일 하나에 서버 항목을 넣는다. 성공하면 $true.
function Update-McpConfig([string]$Label, [string]$Path, [string]$RootKey, $Servers, $NewBase) {
    Write-Host ""
    Write-Host "[$Label] $Path"
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    $cfg = $null
    if (Test-Path -LiteralPath $Path) {
        $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        Copy-Item -LiteralPath $Path -Destination "$Path.bak-$stamp" -Force
        Write-Host "  기존 파일 백업: $Path.bak-$stamp"
        $raw = [System.IO.File]::ReadAllText($Path)
        if ($raw.Trim()) {
            try {
                $cfg = $raw | ConvertFrom-Json
            } catch {
                Write-Host "  기존 파일을 읽지 못했습니다(주석이 들어간 JSON 등). 파일은 건드리지 않았습니다." -ForegroundColor Yellow
                Write-Host "  WAVE 의 [MCP 가이드] > 직접 붙여넣기 로 추가해 주세요." -ForegroundColor Yellow
                return $false
            }
        }
    }
    if ($null -eq $cfg) {
        $cfg = New-Object PSObject
        foreach ($k in $NewBase.Keys) { $cfg | Add-Member -NotePropertyName $k -NotePropertyValue $NewBase[$k] }
    }
    $hasRoot = $cfg.PSObject.Properties.Name -contains $RootKey
    if ((-not $hasRoot) -or ($null -eq $cfg.$RootKey)) {
        $cfg | Add-Member -NotePropertyName $RootKey -NotePropertyValue (New-Object PSObject) -Force
    }
    foreach ($name in $Servers.Keys) {
        $cfg.$RootKey | Add-Member -NotePropertyName $name -NotePropertyValue $Servers[$name] -Force
    }
    Write-JsonNoBom $Path $cfg
    Write-Host "  qai, qai-sql 을 넣었습니다." -ForegroundColor Green
    return $true
}

$done = @()

# ── OpenCode ─────────────────────────────────────────────────────────────
$ocDir  = Join-Path $env:USERPROFILE ".config\opencode"
$ocFile = Join-Path $ocDir "opencode.json"
if (Test-Path -LiteralPath (Join-Path $ocDir "opencode.jsonc")) {
    Write-Host ""
    Write-Host "[OpenCode] opencode.jsonc 가 있어 건너뜁니다(두 파일이 겹치지 않게)." -ForegroundColor Yellow
    Write-Host "  WAVE 의 [MCP 가이드] > 직접 붙여넣기 로 opencode.jsonc 에 추가해 주세요." -ForegroundColor Yellow
} else {
    $ocServers = [ordered]@{
        "qai"     = [ordered]@{ enabled = $true; type = "remote"; url = $McpUrl;    headers = $Headers }
        "qai-sql" = [ordered]@{ enabled = $true; type = "remote"; url = $McpSqlUrl; headers = $Headers;
                                timeout = $SqlTimeoutSec * 1000 }   # OpenCode 는 밀리초
    }
    $ocBase = [ordered]@{ '$schema' = "https://opencode.ai/config.json" }
    if (Update-McpConfig "OpenCode" $ocFile "mcp" $ocServers $ocBase) { $done += "OpenCode" }
}

# ── Roo (VS Code) ────────────────────────────────────────────────────────
$rooExt  = Join-Path $env:APPDATA "Code\User\globalStorage\rooveterinaryinc.roo-cline"
$rooFile = Join-Path $rooExt "settings\mcp_settings.json"
if (Test-Path -LiteralPath $rooExt) {
    $rooServers = [ordered]@{
        "qai"     = [ordered]@{ type = "streamable-http"; url = $McpUrl;    headers = $Headers }
        "qai-sql" = [ordered]@{ type = "streamable-http"; url = $McpSqlUrl; headers = $Headers;
                                timeout = $SqlTimeoutSec }          # Roo 는 초
    }
    if (Update-McpConfig "Roo" $rooFile "mcpServers" $rooServers ([ordered]@{})) { $done += "Roo" }
} else {
    Write-Host ""
    Write-Host "[Roo] VS Code 에 Roo 가 설치돼 있지 않아 건너뜁니다."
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
    text = (_PS1
            .replace("__MCP_URL__", _ps_str(u["qai"]))
            .replace("__MCP_SQL_URL__", _ps_str(u["qai-sql"]))
            .replace("__SQL_TIMEOUT__", str(SQL_TIMEOUT_SEC))
            .replace("__TOKEN__", _ps_str(token)))
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    return b"\xef\xbb\xbf" + text.encode("utf-8")
