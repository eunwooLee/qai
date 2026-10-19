"""/mcp · /mcp-sql 접근 판정 — 게이트웨이는 통과, 외부는 토큰.

왜 단순히 "인증을 건다" 로 안 되나
───────────────────────────────────────────────────────────────────────────────
Hermes 게이트웨이는 **기동할 때** config.yaml 의 URL 로 /mcp 에 붙는다. 그 시점엔
토큰을 실을 방법이 없다. 그냥 인증을 걸면:

    게이트웨이 접속 → 거부 → 3회 재시도 후 parking(자동 재접속 없음)
    → 툴 목록 0개 → 챗은 뜨는데 조회·분석이 통째로 사라진다

재배포 전까지 그 상태로 남는다. 그래서 **루프백은 통과**시킨다:

    127.0.0.1 / ::1 에서 온 요청   → 통과 (게이트웨이. 같은 컨테이너)
    그 외                          → QAI_MCP_TOKENS 에 등록된 토큰만 통과

지금과 비교해 나빠지는 건 없다 — 현재는 루프백이든 외부든 전부 통과다.
외부만 새로 막는 것이다.

⚠️ 게이트웨이가 루프백이 아닌 경로로 붙는 배포라면 QAI_MCP_TRUSTED_HOSTS 에 그
   호스트를 넣어야 한다. 넣지 않으면 위의 parking 이 그대로 난다. 그래서 거부는
   **반드시 로그에 남긴다** — 배포 로그에서 곧바로 원인이 보이게.

왜 SSO 가 아니라 정적 토큰인가
───────────────────────────────────────────────────────────────────────────────
처음엔 SSO 토큰을 재사용하려 했는데 실제로는 못 쓴다:

  · SSO 토큰은 **브라우저 로그인 흐름**으로만 받는다. 사용자가 자기 토큰 값을
    알 방법이 없다(개발자도구에서 꺼내는 건 테스트지 사용법이 아니다).
  · 만료된다. 그런데 MCP 클라이언트는 설정 파일에 값을 **고정**해 둔다:
        { "mcpServers": { "qai": { "url": "...", "headers": {"Authorization": "..."} } } }
    여기에 만료되는 값을 넣을 수 없다.
  · 봇·CI 는 로그인 자체를 못 한다.

그래서 **이름 붙인 정적 토큰**만 받는다. 발급·배포는 사람이 한다(env).

이름을 붙이는 이유: 정적 토큰의 약점은 "누가 썼는지 모른다" 는 것이다. 토큰마다
이름을 두면 로그에 그 이름이 남아 최소한의 추적이 된다. 부서·팀 단위로 나눠
주면 유출 시 그 줄만 지우면 된다.

⚠️ 토큰이 공유되는 것은 막지 못한다. 값만 알면 누구든 쓸 수 있는 bearer 토큰의
   성질이다.

개인 토큰 (사이드바 [MCP 가이드] 에서 발급)
───────────────────────────────────────────────────────────────────────────────
QAI 로그인 후 사람마다 발급한 토큰(qai_store.mcp_tokens, `wave_` 로 시작)도 받는다.
정적 토큰과 맞지 않으면 등록된 조회 함수(set_personal_lookup)로 DB 를 본다 —
맞으면 이름이 **loginid** 가 되어 이력·로그에 그대로 남는다. MCP 요청은 자주
오므로 결과를 1분 기억한다(PERSONAL_CACHE_SEC). 재발급하면 forget_token 으로 바로 지운다.

환경변수
───────────────────────────────────────────────────────────────────────────────
    QAI_MCP_AUTH           off/0/false 면 검사를 끈다(비상 스위치). 기본은 켜짐.
    QAI_MCP_TRUSTED_HOSTS  쉼표 구분. 기본 "127.0.0.1,::1,localhost"
    QAI_MCP_TOKENS         "이름:토큰" 을 쉼표로. 예 "alice:ab12,ci-bot:cd34"
                           이름 없이 토큰만 줘도 된다(로그에 이름이 안 남는다).

비상 스위치를 두는 이유: 운영/개발 서버는 배포만 가능해 셸이 없다. 인증 때문에
툴이 사라지면 손으로 못 고친다 — env 하나로 되돌릴 길을 남긴다.
"""

from __future__ import annotations

import hmac
import os
from typing import Mapping

ENV_MODE = "QAI_MCP_AUTH"
ENV_TRUSTED = "QAI_MCP_TRUSTED_HOSTS"
ENV_TOKENS = "QAI_MCP_TOKENS"

DEFAULT_TRUSTED = ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")

# 토큰을 실어 보낼 수 있는 헤더들. 표준 MCP 클라이언트는 Authorization 을 쓰고,
# 사내 도구는 sso_token 이름에 익숙하다 — 둘 다 받는다.
_TOKEN_HEADERS = ("authorization", "x-sso-token", "sso-token", "sso_token",
                  "x-qai-token")

_FALSY = frozenset({"0", "off", "false", "no"})


def auth_enabled() -> bool:
    """기본은 켜짐. 명시적으로 꺼야만 꺼진다(빠뜨리면 닫히는 쪽)."""
    return os.getenv(ENV_MODE, "").strip().lower() not in _FALSY


def trusted_hosts() -> frozenset[str]:
    raw = os.getenv(ENV_TRUSTED, "").strip()
    if not raw:
        return frozenset(DEFAULT_TRUSTED)
    hosts = [h.strip().lower() for h in raw.split(",") if h.strip()]
    return frozenset(hosts) if hosts else frozenset(DEFAULT_TRUSTED)


def is_trusted(client_host: str | None) -> bool:
    return bool(client_host) and str(client_host).strip().lower() in trusted_hosts()


def service_tokens() -> dict[str, str]:
    """{토큰: 이름}. 형식은 "이름:토큰" 을 쉼표로 이은 것.

    이름을 생략하면 토큰 앞 4자를 이름 대신 쓴다 — 로그에 전체 토큰이 남지
    않게 하면서 어느 것인지는 구분되게.
    """
    raw = os.getenv(ENV_TOKENS, "").strip()
    if not raw:
        return {}
    out: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        name, sep, token = item.partition(":")
        if sep:
            name, token = name.strip(), token.strip()
        else:
            token, name = name.strip(), ""
        if token:
            out[token] = name or f"{token[:4]}…"
    return out


def match_service_token(token: str) -> str | None:
    """정적 토큰이면 그 이름을, 아니면 None.

    hmac.compare_digest 로 비교한다 — 길이·내용에 따라 시간이 달라지면
    토큰을 한 글자씩 맞춰 볼 수 있다.
    """
    if not token:
        return None
    # ⚠️ bytes 로 비교한다. compare_digest 는 non-ASCII **문자열**에
    #    TypeError 를 던진다 — 한글이 든 토큰 하나로 /mcp 가 500 이 되고,
    #    게이트웨이는 그것도 접속 실패로 세어 parking 한다(실측으로 잡힌 버그).
    raw = token.encode("utf-8", "surrogatepass")
    for known, name in service_tokens().items():
        if hmac.compare_digest(raw, known.encode("utf-8", "surrogatepass")):
            return name
    return None


PERSONAL_CACHE_SEC = 60.0
_personal_lookup = None                      # callable(token) -> 이름 | None (app_server 가 등록)
_personal_cache: dict[str, tuple[float, str | None]] = {}
_PERSONAL_CACHE_MAX = 2000


def set_personal_lookup(fn) -> None:
    """개인 토큰 조회 함수를 등록한다(qai_store.lookup_mcp_token). None 이면 끈다."""
    global _personal_lookup
    _personal_lookup = fn
    _personal_cache.clear()


def forget_token(token: str) -> None:
    """기억해 둔 판정을 지운다 — 재발급·폐기를 1분 기다리지 않고 바로 반영한다."""
    _personal_cache.pop(token, None)


def match_personal_token(token: str) -> str | None:
    """개인 토큰이면 주인 이름(loginid), 아니면 None. **예외를 올리지 않는다.**

    DB 가 잠깐 안 되면 None(거부) 이지만 그 판정은 기억하지 않는다 — 다음 요청에서 다시 본다.
    """
    if not token or _personal_lookup is None:
        return None
    import time as _time
    now = _time.monotonic()
    hit = _personal_cache.get(token)
    if hit and now - hit[0] < PERSONAL_CACHE_SEC:
        return hit[1]
    try:
        name = _personal_lookup(token)
    except Exception as e:                                        # noqa: BLE001
        print(f"[mcp-auth] 개인 토큰 조회 실패(이번만 거부): {e!r}", flush=True)
        return None
    if len(_personal_cache) >= _PERSONAL_CACHE_MAX:
        _personal_cache.clear()
    _personal_cache[token] = (now, name or None)
    return name or None


_PROXY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded", "x-forwarded-host")


def _via_proxy(headers: Mapping[str, str] | None) -> bool:
    """프록시를 거쳐 온 요청인가.

    프론트(vite/nginx)가 /mcp 를 app_server 로 넘기면 client host 가 127.0.0.1 이
    되어 루프백 통과에 걸린다 — 외부 요청이 인증을 건너뛴다. 프록시는 원 주소를
    이 헤더들에 남기므로 그것으로 가른다. 게이트웨이의 직접 호출에는 없다.
    """
    if not headers:
        return False
    lowered = {str(k).lower() for k, v in headers.items() if str(v).strip()}
    return any(h in lowered for h in _PROXY_HEADERS)


def extract_token(headers: Mapping[str, str] | None) -> str:
    """헤더에서 토큰을 뽑는다. 없으면 빈 문자열.

    `Authorization: Bearer xxx` 의 접두는 떼고 값만 돌려준다.
    """
    if not headers:
        return ""
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    for name in _TOKEN_HEADERS:
        value = lowered.get(name, "").strip()
        if not value:
            continue
        if name == "authorization":
            parts = value.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                return parts[1].strip()
            # Bearer 가 아니면 통째로 토큰으로 본다(사내 도구가 그렇게 보낼 수 있다).
            return value if len(parts) == 1 else ""
        return value
    return ""


def decide(
    *,
    client_host: str | None,
    headers: Mapping[str, str] | None,
) -> tuple[bool, str]:
    """접근 허용 여부와 이유를 돌려준다. (allowed, reason)

    ⚠️ 예외를 던지지 않는다. 여기서 터지면 /mcp 가 500 이 되고, 게이트웨이는
       그것도 접속 실패로 세어 parking 한다.
    """
    if not auth_enabled():
        return True, "auth-disabled"

    # ⚠️ 토큰을 **먼저** 본다. 루프백 통과를 앞에 두면 같은 PC 에서 도는 외부
    #    클라이언트(OpenCode·Roo 등)가 토큰을 들고 와도 그걸 확인조차 못 하고
    #    trusted-host(=internal)로 판정된다. 그러면 그 클라이언트는
    #      · 다운로드 링크를 못 받고(external 에만 싣는다)
    #      · reference_id 자동 생성도 못 받아 "reference_id 가 필요합니다" 를
    #        몇 번 받다가 아무 값이나 지어 넣는다(실측).
    #    신원을 **주소가 아니라 토큰으로** 정하면 같은 PC 에서도 깔끔히 갈린다:
    #      웹 게이트웨이 = 토큰 없음 → 아래 루프백 통과 → internal
    #      외부 Agent    = 토큰 있음 → service-token → external
    #    틀린 토큰을 들고 오면 거부한다 — 예전에는 루프백이면 그냥 통과했으므로
    #    이 순서가 더 엄격한 쪽이다.
    token = extract_token(headers)
    if token:
        name = match_service_token(token)
        if name is not None:
            return True, f"service-token:{name}"
        # 개인 토큰(MCP 가이드에서 발급) — 이름이 loginid 다.
        name = match_personal_token(token)
        if name:
            return True, f"service-token:{name}"
        return False, "등록되지 않은 토큰이거나 폐기된 개인 토큰 (QAI_MCP_TOKENS · MCP 가이드 확인)"

    # ⚠️ 루프백 통과에는 조건이 하나 더 있다.
    #    앞에 프록시(vite dev, nginx)가 있으면 그 프록시가 127.0.0.1 로 붙으므로
    #    **외부 요청이 루프백으로 위장**되어 인증을 통째로 건너뛴다.
    #    프록시를 거친 요청에는 X-Forwarded-For 가 붙고, 게이트웨이의 직접 호출에는
    #    없다 — 그걸로 가른다.
    #    (직접 호출자가 XFF 를 지어내면 더 **엄격**해질 뿐이라 안전한 방향이다.)
    if is_trusted(client_host) and not _via_proxy(headers):
        return True, "trusted-host"

    return False, "토큰 없음 (Authorization: Bearer <토큰>)"
