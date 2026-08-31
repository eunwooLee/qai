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

환경변수
───────────────────────────────────────────────────────────────────────────────
    QAI_MCP_AUTH           off/0/false 면 검사를 끈다(비상 스위치). 기본은 켜짐.
    QAI_MCP_TRUSTED_HOSTS  쉼표 구분. 기본 "127.0.0.1,::1,localhost"

비상 스위치를 두는 이유: 운영/개발 서버는 배포만 가능해 셸이 없다. 인증 때문에
툴이 사라지면 손으로 못 고친다 — env 하나로 되돌릴 길을 남긴다.
"""

from __future__ import annotations

import os
from typing import Callable, Mapping

ENV_MODE = "QAI_MCP_AUTH"
ENV_TRUSTED = "QAI_MCP_TRUSTED_HOSTS"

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

    if is_trusted(client_host):
        return True, "trusted-host"

    token = extract_token(headers)
    if not token:
        return False, "토큰 없음 (Authorization: Bearer <sso_token>)"

    try:
        permission, reason = verify(token)
    except Exception as e:                      # verify 가 계약을 어겨도 막지 않는다
        return False, f"검증 실패: {type(e).__name__}: {e}"

    if str(permission).upper() != "Y":
        return False, f"권한 없음: {reason}"
    return True, "sso-ok"
