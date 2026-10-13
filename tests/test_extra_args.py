"""MCP 공통 안전망 — 툴 스키마에 없는 인자는 떼고 실행한다(mcp_server/_extra_args.py).

실측: 모델이 TTTM 툴 다섯 개에 thread_id 를 붙여 보내 FastMCP 가 전부 거절했다
(unexpected_keyword_argument ('thread_id',)). 나머지 인자가 다 맞아도 호출이 통째로 버려졌다.

  · 스키마에 없는 인자만 뗀다 — 있는 인자는 그대로
  · 추가 인자를 허용하는 스키마·스키마를 모르는 툴은 손대지 않는다
  · 서버를 만들 때 자동으로 붙는다

fastmcp 3.4.5 실측(떼고 실행 / 필수 누락·타입 오류는 그대로 거절)은 따로 확인했다 —
이 환경에는 fastmcp 가 없어 가짜 서버·컨텍스트로 동작만 본다.
"""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mcp_server._extra_args import DropUnknownArgs  # noqa: E402


class _Msg:
    def __init__(self, name, arguments):
        self.name, self.arguments = name, arguments

    def model_copy(self, update):
        return _Msg(self.name, update.get("arguments", self.arguments))


class _Ctx:
    def __init__(self, msg):
        self.message = msg

    def copy(self, message):
        return _Ctx(message)


class _Server:
    def __init__(self, schemas):
        self.schemas = schemas

    async def get_tool(self, name):
        s = self.schemas.get(name)
        return types.SimpleNamespace(parameters=s) if s is not None else None


def _run(schema, args, name="t"):
    mw = DropUnknownArgs(_Server({name: schema}), "qai")
    seen = {}

    async def call_next(ctx):
        seen["args"] = ctx.message.arguments
        return "ok"
    asyncio.run(mw.on_call_tool(_Ctx(_Msg(name, args)), call_next))
    return seen["args"]


SCHEMA = {"type": "object", "properties": {"data_level": {}, "reference_id": {}},
          "required": ["reference_id"]}


def test_unknown_arg_is_dropped():
    got = _run(SCHEMA, {"data_level": "SUMMARY_LINE", "reference_id": "R", "thread_id": "cb99"})
    assert got == {"data_level": "SUMMARY_LINE", "reference_id": "R"}


def test_known_args_untouched():
    args = {"data_level": "X", "reference_id": "R"}
    assert _run(SCHEMA, dict(args)) == args


def test_missing_required_is_not_hidden():
    """필수 누락은 떼어서 될 일이 아니다 — 그대로 넘겨 FastMCP 가 거절하게 둔다."""
    assert _run(SCHEMA, {"data_level": "X"}) == {"data_level": "X"}


def test_additional_properties_allowed_is_untouched():
    schema = {**SCHEMA, "additionalProperties": True}
    args = {"reference_id": "R", "extra": 1}
    assert _run(schema, dict(args)) == args


def test_unknown_tool_is_untouched():
    mw = DropUnknownArgs(_Server({}), "qai")
    seen = {}

    async def call_next(ctx):
        seen["a"] = ctx.message.arguments
    asyncio.run(mw.on_call_tool(_Ctx(_Msg("none", {"a": 1})), call_next))
    assert seen["a"] == {"a": 1}


def test_installed_on_every_server():
    src = (ROOT / "mcp_server" / "__init__.py").read_text(encoding="utf-8")
    new = src.split("def _new(", 1)[1].split("\ndef ", 1)[0]
    assert "_install_drop_unknown(server" in new, "서버를 만들 때 안전망이 안 붙는다"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:                                    # noqa: BLE001
            failed += 1
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
