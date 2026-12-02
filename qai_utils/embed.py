"""다른 사내 사이트에 WAVE 를 띄우는 위젯(embed) — 허용 사이트와 로그인 연결.

구성
───────────────────────────────────────────────────────────────────────────────
    상대 사이트  <script src="https://WAVE/embed.js" data-site="spc">
                 → 오른쪽 아래 버튼 + 팝업(iframe: /embed). 화면 캡처도 여기서(embed.js).
    /embed       팝업 안의 미니 WAVE(frontend/src/EmbedApp.jsx).
    이 모듈      ① 어느 사이트 안에서 /embed 가 열려도 되는지(QAI_EMBED_ORIGINS)
                 ② 위젯 로그인 — 두 가지
                    a) 상대 사이트가 이미 가진 SSO 토큰을 넘겨받는다(로그인 0회)
                    b) 작은 창 로그인 — 일회용 코드로 작은 창의 로그인 결과를 위젯이 받아 간다

허용 사이트 — .env 의 QAI_EMBED_ORIGINS(쉼표로 여러 개, 예: https://spc.example.net)
───────────────────────────────────────────────────────────────────────────────
비어 있으면 **어디에도 못 띄운다**(WAVE 자기 주소만). 이 목록은 두 곳에 쓰인다:
  · /embed 응답의 Content-Security-Policy: frame-ancestors — 목록 밖 사이트의 iframe 은 브라우저가 막는다
  · 상대 사이트가 SSO 토큰을 넘길 때 그 사이트 주소 확인

작은 창 로그인 코드는 **메모리에만** 둔다(5분, 한 번 받아 가면 지운다, 동시에 MAX_PENDING_CODES 개까지).
코드는 누구나 받을 수 있으므로, 작은 창은 자기를 연 쪽(opener)이 그 코드를 기다리던 위젯인지 확인한 뒤에만
로그인을 넘긴다(frontend/src/main.jsx → /api/embed/login/complete 의 origin). app_server 를
여러 프로세스로 띄우면 공유가 안 되니 그때는 DB 로 옮겨야 한다(지금은 한 프로세스).
"""
from __future__ import annotations

import os
import secrets
import threading
import time
from urllib.parse import urlsplit

LOGIN_CODE_TTL = 300          # 작은 창 로그인 코드 유효 시간(초)
MAX_PENDING_CODES = 2000      # 동시에 들고 있는 코드 상한 — 로그인 없이 부르는 주소라 마구 불러 메모리를 채우지 못하게

_codes: dict[str, dict] = {}  # code → {"created": t, "token": 세션토큰|None}
_lock = threading.Lock()


def normalize_origin(value: str) -> str:
    """'https://Spc.Example.net/path' → 'https://spc.example.net'. 모양이 틀리면 ''."""
    try:
        p = urlsplit(str(value or "").strip())
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.hostname:
        return ""
    host = p.hostname.lower()
    default = {"http": 80, "https": 443}[p.scheme]
    port = f":{p.port}" if p.port and p.port != default else ""
    return f"{p.scheme}://{host}{port}"


def allowed_origins() -> list[str]:
    raw = os.getenv("QAI_EMBED_ORIGINS", "")
    out: list[str] = []
    for part in raw.split(","):
        o = normalize_origin(part)
        if o and o not in out:
            out.append(o)
    return out


def is_allowed(origin: str) -> bool:
    o = normalize_origin(origin)
    return bool(o) and o in allowed_origins()


def frame_ancestors() -> str:
    """/embed 응답 헤더 값. 목록이 비면 WAVE 자기 주소만('self')."""
    return "frame-ancestors " + " ".join(["'self'", *allowed_origins()])


# ── 작은 창 로그인 ──────────────────────────────────────────────────────────────

def _sweep(now: float) -> None:
    for k in [k for k, v in _codes.items() if now - v["created"] > LOGIN_CODE_TTL]:
        _codes.pop(k, None)


def start_login() -> str:
    """위젯이 작은 창을 열기 전에 받는 일회용 코드. 상한을 넘으면 '' (호출한 쪽이 429)."""
    code = secrets.token_urlsafe(24)
    now = time.time()
    with _lock:
        _sweep(now)
        if len(_codes) >= MAX_PENDING_CODES:
            return ""
        _codes[code] = {"created": now, "token": None}
    return code


def complete_login(code: str, session_token: str) -> bool:
    """작은 창에서 로그인이 끝나면 — 위젯용으로 새로 만든 세션 토큰을 코드에 묶는다."""
    now = time.time()
    with _lock:
        _sweep(now)
        entry = _codes.get(str(code or ""))
        if not entry or entry["token"]:
            return False
        entry["token"] = session_token
        return True


def poll_login(code: str) -> tuple[str, str | None]:
    """('pending'|'done'|'expired', 토큰). 'done' 은 한 번만 — 받아 가면 코드를 지운다."""
    now = time.time()
    with _lock:
        _sweep(now)
        entry = _codes.get(str(code or ""))
        if not entry:
            return "expired", None
        if not entry["token"]:
            return "pending", None
        _codes.pop(code, None)
        return "done", entry["token"]


# ── 상대 사이트가 넘긴 SSO 토큰 ────────────────────────────────────────────────

_ID_KEYS = ("loginid", "loginId", "login_id", "userid", "userId", "user_id", "epid", "id")


def sso_identity(result: dict) -> str:
    """SSO 검증 응답에서 사용자 아이디를 찾는다(없으면 ''). 응답 모양을 다 알지 못해 후보 키를 본다."""
    if not isinstance(result, dict):
        return ""
    for k in _ID_KEYS:
        v = result.get(k)
        if isinstance(v, (str, int)) and str(v).strip():
            return str(v).strip()
    for nested in ("user", "data", "userInfo"):
        v = result.get(nested)
        if isinstance(v, dict):
            found = sso_identity(v)
            if found:
                return found
    return ""
