"""MCP 호출자 신원 — 미들웨어의 판정을 툴 함수까지 나른다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
`/mcp` 로 들어온 요청이 **게이트웨이(내부)** 인지 **외부 MCP 클라이언트**인지는
app_server 의 `_mcp_access_control` 미들웨어가 이미 판정한다(`mcp_auth.decide`).
그런데 그 결과가 툴 함수까지 가지 않아서, 툴은 자기를 누가 불렀는지 모른다.

그걸 알아야 하는 자리가 둘이다:

  · 다운로드 링크    외부 호출에만 `download_url` 을 싣는다. 내부(웹)에 실으면
                     LLM 이 답변에 링크를 적어, 카드의 다운로드 버튼과 겹친다.
                     **웹 화면을 그대로 두려면 이 구분이 필수다.**
  · 감사 이력        누가 불렀는지를 남긴다. 내부는 loginid(참조 사슬로 되짚음),
                     외부는 MCP 토큰 이름.

왜 contextvar 인가
───────────────────────────────────────────────────────────────────────────────
인자로 흘리려면 모든 툴 시그니처에 하나씩 더 붙어야 하고, 그러면 fastmcp 가
그걸 **LLM 에게 보이는 스키마**에 넣는다(모델이 채워 넣을 수 있는 값이 된다 —
신원을 모델이 정하게 두는 셈이라 안 된다).

contextvar 는 요청 단위로 격리되고 태스크 생성 시 복사되므로 fastmcp 가
내부에서 태스크를 띄워도 따라간다. 같은 이유로 `quality_plugin/
session_isolation_patch.py` 도 contextvar 를 쓴다(거기 주석 참고 — os.environ 은
프로세스 전역이라 동시 사용자끼리 덮어쓴다).

⚠️ 기본값은 **unknown** 이고, unknown 은 외부로 치지 않는다. 미들웨어를 안 거친
   경로(유닛테스트, 직접 호출)에서 링크가 새로 생기거나 감사가 거짓 이름을
   남기지 않게 — 모르면 아무것도 더하지 않는 쪽으로 닫는다.
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass

__all__ = ["Caller", "from_decision", "set_caller", "reset_caller",
           "get_caller", "is_external"]


@dataclass(frozen=True)
class Caller:
    kind: str    # "internal" | "external" | "unknown"
    name: str    # internal: "gateway" · external: MCP 토큰 이름
    reason: str  # mcp_auth.decide 가 준 원문(로그·진단용)

    @property
    def label(self) -> str:
        """감사 로그에 남길 한 조각. 비어 있으면 kind 만."""
        return f"{self.kind}:{self.name}" if self.name else self.kind


_UNKNOWN = Caller(kind="unknown", name="", reason="unset")

_CALLER: contextvars.ContextVar[Caller] = contextvars.ContextVar(
    "qai_mcp_caller", default=_UNKNOWN
)


def from_decision(reason: str) -> Caller:
    """`mcp_auth.decide()` 의 두 번째 값(이유 문자열)을 Caller 로 옮긴다.

    decide 가 돌려주는 이유는 세 갈래다(qai_utils/mcp_auth.py):

        "trusted-host"          루프백 = 게이트웨이. 같은 컨테이너의 우리 프로세스.
        "service-token:<이름>"  등록된 정적 토큰 = 외부 클라이언트.
        "auth-disabled"         비상 스위치로 검사를 껐다.

    ⚠️ `auth-disabled` 를 외부로 보지 않는다. 그 스위치는 "인증이 툴을 죽였을 때
       되돌릴 길"로 둔 것이라(mcp_auth docstring), 그 상태에서 링크까지 새로
       나가기 시작하면 비상 조치가 더 큰 문제를 만든다.
    """
    reason = (reason or "").strip()
    if reason.startswith("service-token:"):
        return Caller(kind="external", name=reason.split(":", 1)[1].strip(), reason=reason)
    if reason == "trusted-host":
        return Caller(kind="internal", name="gateway", reason=reason)
    return Caller(kind="unknown", name="", reason=reason or "unset")


def set_caller(caller: Caller):
    """현재 컨텍스트에 신원을 심고 토큰을 돌려준다(reset_caller 로 되돌린다)."""
    return _CALLER.set(caller)


def reset_caller(token) -> None:
    """set_caller 가 준 토큰으로 되돌린다. 실패해도 삼킨다 — 요청은 이미 끝났다."""
    try:
        _CALLER.reset(token)
    except (ValueError, LookupError):
        # 다른 컨텍스트에서 reset 하면 ValueError. 요청 경계에서만 쓰므로
        # 실제로는 안 나지만, 여기서 터져 응답이 깨지면 안 된다.
        pass


def get_caller() -> Caller:
    return _CALLER.get()


def is_external() -> bool:
    """외부 MCP 클라이언트인가. **모르면 False** (닫히는 쪽)."""
    return _CALLER.get().kind == "external"
