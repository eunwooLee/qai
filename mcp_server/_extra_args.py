"""툴 스키마에 없는 인자는 떼고 실행한다 — MCP 서버 공통 안전망(미들웨어).

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
LLM 은 가끔 툴에 없는 인자를 하나 더 붙인다. 실측(quality_tmax_*_tttm):

    Invalid arguments for tool 'quality_tmax_fdc_tttm':
      unexpected_keyword_argument ('thread_id',) input='cb994e20-…'

reference_id(`{thread_id}+REF_…`)의 앞부분을 떼어 thread_id 로 따로 붙였거나, 그 인자를
받는 다른 툴을 보고 따라 한 것이다. FastMCP 는 모르는 인자가 하나라도 있으면 **툴을 돌리지
않고** 거절한다 — 나머지 인자가 다 맞아도 호출 한 번이 통째로 버려지고, 모델은 오류를 읽고
다시 부른다. 같은 질문에서 TTTM 툴 다섯 개가 한꺼번에 이렇게 튕겼다.

툴마다 막을 수는 없다(어떤 이름을 붙일지 모른다). 그래서 서버 한 곳에서:

  · 스키마 properties 에 없는 인자 → 떼고 실행한다. 뗀 것은 로그에 남긴다.
  · 필수 인자 누락·타입 오류 → 그대로 FastMCP 가 거절한다(여기서 손대지 않는다).
    그건 모델이 고쳐야 하는 실수다 — 떼어서 될 일이 아니다.
  · 스키마가 추가 인자를 허용(additionalProperties)하거나 properties 를 알 수 없으면
    → 손대지 않는다.

`args` 로 묶인 툴에 펼친 인자가 오는 경우(missing_argument ('args',))는 여기서 고치지
않는다 — 필수 인자 누락이라 떼어도 실패한다. 그건 tools/_flat_args.py 로 툴 쪽을 펼친다.
"""

from __future__ import annotations

try:
    from fastmcp.server.middleware import Middleware
except Exception:                                                  # noqa: BLE001
    Middleware = object                                           # fastmcp 없음 — 쓰이지 않는다


class DropUnknownArgs(Middleware):
    def __init__(self, server, name: str = ""):
        self._server = server
        self._name = name or getattr(server, "name", "")

    async def _properties(self, tool_name: str):
        """(properties 이름 집합, 추가 인자 허용 여부). 모르면 (None, True)."""
        try:
            tool = await self._server.get_tool(tool_name)
        except Exception:                                         # noqa: BLE001
            return None, True
        schema = getattr(tool, "parameters", None) or {}
        props = schema.get("properties")
        if not isinstance(props, dict):
            return None, True
        extra_ok = schema.get("additionalProperties") not in (None, False)
        return set(props), extra_ok

    async def on_call_tool(self, context, call_next):
        msg = context.message
        arguments = dict(getattr(msg, "arguments", None) or {})
        if arguments:
            props, extra_ok = await self._properties(msg.name)
            if props is not None and not extra_ok:
                unknown = sorted(k for k in arguments if k not in props)
                if unknown:
                    for k in unknown:
                        arguments.pop(k, None)
                    print(f"[MCP:{self._name}] 툴 '{msg.name}' 에 없는 인자를 떼고 실행: {unknown}",
                          flush=True)
                    context = context.copy(message=msg.model_copy(update={"arguments": arguments}))
        return await call_next(context)


def install(server, name: str = "") -> bool:
    """서버에 붙인다. fastmcp 가 미들웨어를 모르면(구버전) 조용히 넘어간다 — 붙지 않아도
    예전처럼 FastMCP 가 거절할 뿐이다."""
    add = getattr(server, "add_middleware", None)
    if not callable(add) or Middleware is object:
        return False
    try:
        add(DropUnknownArgs(server, name))
        return True
    except Exception as e:                                        # noqa: BLE001
        print(f"[MCP:{name}] 인자 정리 미들웨어 설치 실패(무시): {e!r}", flush=True)
        return False
