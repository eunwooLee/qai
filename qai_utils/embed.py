"""다른 사내 사이트에 WAVE 를 띄우는 위젯(embed) — 허용 사이트와 로그인 연결.

구성
───────────────────────────────────────────────────────────────────────────────
    상대 사이트  <script src="https://WAVE/embed.js">
                 → 오른쪽 아래 버튼 + 팝업(iframe: /embed). 화면 캡처도 여기서(embed.js).
    /embed       팝업 안의 미니 WAVE(frontend/src/EmbedApp.jsx).
    이 모듈      ① 어느 사이트 안에서 /embed 가 열려도 되는지(embed_sites.yaml · QAI_EMBED_ORIGINS)
                 ② 위젯 로그인 — 두 가지
                    a) 상대 사이트가 이미 가진 SSO 토큰을 넘겨받는다(로그인 0회)
                    b) 작은 창 로그인 — 일회용 코드로 작은 창의 로그인 결과를 위젯이 받아 간다

허용 사이트 — embed_sites.yaml(주소·id·이름) + .env 의 QAI_EMBED_ORIGINS(주소만, 쉼표로 여러 개)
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
import re
import secrets
import threading
import time
from pathlib import Path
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


SITES_FILE = Path(__file__).resolve().parent.parent / "embed_sites.yaml"
_TOKEN_KEY_RE = re.compile(r"[A-Za-z0-9_.:-]{1,100}")   # 사이트 저장소의 키 이름 하나 — 그 이름만 읽는다
_sites_cache: dict = {"mtime": None, "sites": []}


def sites() -> list[dict[str, str]]:
    """embed_sites.yaml 의 [{origin, id, name}]. 파일이 바뀌면 다시 읽는다(mtime).

    잘못된 항목은 건너뛰고 로그에 남긴다. 파일을 못 읽으면 마지막으로 읽은 목록을 쓴다 — 오타 하나로
    모든 사이트의 위젯이 닫히면 안 된다."""
    try:
        mtime = SITES_FILE.stat().st_mtime_ns
    except OSError:
        return []
    if _sites_cache["mtime"] == mtime:
        return _sites_cache["sites"]
    _sites_cache["mtime"] = mtime             # 실패해도 같은 파일을 요청마다 다시 읽지 않게
    try:
        import yaml
        out: list[dict[str, str]] = []
        for x in (yaml.safe_load(SITES_FILE.read_text(encoding="utf-8")) or {}).get("sites") or []:
            x = x if isinstance(x, dict) else {}
            o = normalize_origin(x.get("origin") or "")
            # 영문이 아닌 주소(채우지 않은 【 】 등)는 응답 헤더에 못 넣는다
            if not o or not o.isascii() or any(o == y["origin"] for y in out):
                print(f"[embed] embed_sites.yaml 항목 건너뜀(주소가 틀렸거나 겹침): {x!r}", flush=True)
                continue
            key = str(x.get("token_key") or "").strip()
            if key and not _TOKEN_KEY_RE.fullmatch(key):
                print(f"[embed] embed_sites.yaml token_key 무시(모양이 틀림): {key!r}", flush=True)
                key = ""
            out.append({"origin": o, "id": str(x.get("id") or "").strip()[:64],
                        "name": " ".join(str(x.get("name") or "").split())[:100], "token_key": key})
        _sites_cache["sites"] = out
    except Exception as e:                                        # noqa: BLE001
        print(f"[embed] embed_sites.yaml 읽기 실패(이전 목록 유지): {e!r}", flush=True)
    return _sites_cache["sites"]


def allowed_origins() -> list[str]:
    raw = os.getenv("QAI_EMBED_ORIGINS", "")
    out = [s["origin"] for s in sites()]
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


# ── 어디서 물었나 · 사이트 전용 스킬 ─────────────────────────────────────────────

def site_of(origin: object) -> dict[str, str]:
    """주소 → {site_origin, site_id, site_name}. 목록에 없는 사이트면 id·이름은 ''."""
    o = normalize_origin(origin or "")
    hit = next((x for x in sites() if x["origin"] == o), None) if o else None
    return {"site_origin": o, "site_id": hit["id"] if hit else "", "site_name": hit["name"] if hit else ""}


def token_key_of(origin: object) -> str:
    """사이트가 SSO 토큰을 넣어 두는 저장소 키 이름(embed_sites.yaml 의 token_key). 없으면 ''.

    embed.js 가 사이트 페이지의 localStorage(없으면 sessionStorage)에서 **이 이름 하나만** 읽어
    WAVE_SSO 와 같은 길(/api/embed/sso → SSO 검증)로 넘긴다 — 사이트는 코드를 넣지 않아도 된다."""
    o = normalize_origin(origin or "")
    hit = next((x for x in sites() if x["origin"] == o), None) if o else None
    return hit.get("token_key", "") if hit else ""


def clean_source(raw: object) -> dict[str, str]:
    """화면이 보낸 출처 {kind, origin} → {source, site_origin, site_id, site_name}.

    모르는 값이면 전부 ''(배포 전에 열어 둔 화면 등) — 웹으로 넘겨짚지 않는다. 기록과 편의를
    위한 값이지 권한이 아니다: 브라우저가 보내는 값이라 본인이 꾸밀 수 있다."""
    if not isinstance(raw, dict) or raw.get("kind") not in ("web", "widget"):
        return {"source": "", **site_of("")}
    return {"source": raw["kind"], **site_of(raw.get("origin") if raw["kind"] == "widget" else "")}


def site_label(ref: object) -> str:
    """사람에게 보일 사이트 이름 — 주소나 id 로 찾고, 목록에 없으면 받은 값(주소는 앞의 https:// 빼고)."""
    text = str(ref or "").strip()
    if "://" in text:
        s = site_of(text)
        return s["site_name"] or s["site_id"] or text.split("://", 1)[1].rstrip("/")
    hit = next((x for x in sites() if x["id"].casefold() == text.casefold()), None) if text else None
    return (hit["name"] if hit else "") or text


def same_site(a: str, b: str) -> bool:
    """두 주소가 같은 사이트인가 — 주소가 같거나, 목록에서 id 가 같다(운영·개발 주소)."""
    x, y = site_of(a), site_of(b)
    return bool(x["site_origin"]) and (x["site_origin"] == y["site_origin"]
                                       or bool(x["site_id"]) and x["site_id"].casefold() == y["site_id"].casefold())


def site_matches(refs: list[str], origin: str) -> bool:
    """공용 스킬의 sites(목록의 id 또는 주소)에 지금 사이트가 있나. 비어 있으면 어디서나."""
    sid = site_of(origin)["site_id"].casefold()
    return not refs or any(same_site(r, origin) if "://" in r else bool(sid) and r.casefold() == sid for r in refs)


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
