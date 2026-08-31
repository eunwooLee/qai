"""/mcp · /mcp-sql 접근 판정 — 게이트웨이는 통과, 외부는 SSO.

왜 단순히 "인증을 건다" 로 안 되나
───────────────────────────────────────────────────────────────────────────────
Hermes 게이트웨이는 **기동할 때** config.yaml 의 URL 로 /mcp 에 붙는다. 그 시점엔
사용자가 없어서 SSO 토큰도 없다. 그냥 인증을 걸면:

    게이트웨이 접속 → 401 → 3회 재시도 후 parking(자동 재접속 없음)
    → 툴 목록 0개 → 챗은 뜨는데 조회·분석이 통째로 사라진다

재배포 전까지 그 상태로 남는다. 그래서 **루프백은 통과**시킨다:

    127.0.0.1 / ::1 에서 온 요청   → 통과 (게이트웨이. 같은 컨테이너)
    그 외                          → SSO 토큰 검사, permission == "Y" 만 통과

지금과 비교해 나빠지는 건 없다 — 현재는 루프백이든 외부든 전부 통과다.
외부만 새로 막는 것이다.

⚠️ 게이트웨이가 루프백이 아닌 경로로 붙는 배포라면 QAI_MCP_TRUSTED_HOSTS 에 그
   호스트를 넣어야 한다. 넣지 않으면 위의 parking 이 그대로 난다. 그래서 거부는
   **반드시 로그에 남긴다** — 배포 로그에서 곧바로 원인이 보이게.

왜 SSO 만으로는 안 되나 — 서비스 토큰이 같이 필요하다
───────────────────────────────────────────────────────────────────────────────
SSO 토큰은 **브라우저로 로그인해야** 받고, 만료된다. 그런데 MCP 클라이언트는
설정 파일에 값을 고정해 둔다:

    { "mcpServers": { "qai": { "url": "...", "headers": {"Authorization": "..."} } } }

여기에 만료되는 값을 넣을 수 없다. 봇·CI 처럼 사람이 없는 쪽은 아예 로그인을
못 한다. 그래서 **이름 붙인 정적 토큰**을 따로 받는다.

이름을 붙이는 이유: 정적 토큰의 약점은 "누가 썼는지 모른다" 는 것이다. 토큰마다
이름을 두면 로그에 그 이름이 남아 최소한의 추적이 된다.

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
from typing import Callable, Mapping

ENV_MODE = "QAI_MCP_AUTH"
ENV_TRUSTED = "QAI_MCP_TRUSTED_HOSTS"
ENV_TOKENS = "QAI_MCP_TOKENS"

DEFAULT_TRUSTED = ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")

# 토큰을 실어 보낼 수 있는 헤더들. 표준 MCP 클라이언트는 Authorization 을 쓰고,
# 사내 도구는 sso_token 이름에 익숙하다 — 둘 다 받는다.
_TOKEN_HEADERS = ("authorization", "x-sso-token", "sso-token", "sso_token")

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
    """헤더에서 SSO 토큰을 뽑는다. 없으면 빈 문자열.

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
    verify: Callable[[str], tuple[str, str]],
) -> tuple[bool, str]:
    """접근 허용 여부와 이유를 돌려준다. (allowed, reason)

    verify 는 app_server._verify_sso_token 과 같은 계약이다:
        토큰 → (permission, reason). 예외를 던지지 않고 실패 시 ("N", 이유).

    ⚠️ 예외를 던지지 않는다. 여기서 터지면 /mcp 가 500 이 되고, 게이트웨이는
       그것도 접속 실패로 세어 parking 한다.
    """
    if not auth_enabled():
        return True, "auth-disabled"

    # ⚠️ 루프백 통과에는 조건이 하나 더 있다.
    #    앞에 프록시(vite dev, nginx)가 있으면 그 프록시가 127.0.0.1 로 붙으므로
    #    **외부 요청이 루프백으로 위장**되어 인증을 통째로 건너뛴다.
    #    프록시를 거친 요청에는 X-Forwarded-For 가 붙고, 게이트웨이의 직접 호출에는
    #    없다 — 그걸로 가른다.
    #    (직접 호출자가 XFF 를 지어내면 더 **엄격**해질 뿐이라 안전한 방향이다.)
    if is_trusted(client_host) and not _via_proxy(headers):
        return True, "trusted-host"

    token = extract_token(headers)
    if not token:
        return False, "토큰 없음 (Authorization: Bearer <토큰>)"

    # 정적 토큰을 먼저 본다 — 네트워크를 안 타고, MCP 클라이언트 설정에
    # 고정해 둘 수 있는 유일한 값이다.
    name = match_service_token(token)
    if name is not None:
        return True, f"service-token:{name}"

    try:
        permission, reason = verify(token)
    except Exception as e:                      # verify 가 계약을 어겨도 막지 않는다
        return False, f"검증 실패: {type(e).__name__}: {e}"

    if str(permission).upper() != "Y":
        return False, f"권한 없음: {reason}"
    return True, "sso-ok"
