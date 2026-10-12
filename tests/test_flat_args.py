"""flat_args — `args: XxxArgs` 툴을 펼친 인자로 노출하는 데코레이터.

이 테스트가 지키는 것
───────────────────────────────────────────────────────────────────────────────
LLM 이 {"args": {...}} 를 펼쳐서 보내 "missing_argument ('args',)" 로 툴이 돌기도 전에
거절됐다(quality_tmax_fdc_tttm). 펼치면 스키마와 LLM 이 보내는 모양이 같아진다.

  · 시그니처에 args 대신 모델 필드가 나오고, 다른 인자(reference_id 등)는 그대로다
  · 위에 겹쳐 감싸는 functools.wraps(cancellable·_guard)도 펼친 시그니처를 본다
  · 호출되면 모델로 다시 묶어 원래 함수에 넘긴다 — 툴 본문은 손대지 않는다
  · 리스트 기본값을 호출끼리 나눠 쓰지 않는다
  · 필드가 툴 인자와 겹치면 등록 시점에 실패한다

fastmcp 3.4.5 실측(스키마 생성·펼친 호출·타입 거절)은 따로 확인했다 — 이 환경에는
fastmcp 가 없어 여기서는 시그니처와 동작만 본다.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import sys
from pathlib import Path
from typing import Annotated, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pydantic import BaseModel, Field  # noqa: E402

from mcp_server.tools._flat_args import flat_args, is_flat  # noqa: E402


class Filter(BaseModel):
    field: str
    operator: str
    value: list[str] | str


class TttmArgs(BaseModel):
    data_level: Optional[str] = Field(None, description="조회 데이터 레벨")
    top: Optional[int] = Field(None, description="상위 N건", ge=1)
    filters: Optional[List[Filter]] = Field(None, description="동적 필터")
    tables: list[str] = Field(default_factory=lambda: ["ALL"], description="테이블")


@flat_args(TttmArgs)
async def tool(args: TttmArgs,
               reference_id: Annotated[str, Field(description="ref")],
               source_refs: Annotated[list[str] | None, Field(description="refs")] = None) -> str:
    args.tables.append("X")
    return f"{args.data_level}|{args.top}|{len(args.filters or [])}|{args.tables}|{reference_id}|{source_refs}"


def _wrap(fn):
    @functools.wraps(fn)
    async def w(*a, **k):
        return await fn(*a, **k)
    return w


def test_signature_is_flat():
    params = inspect.signature(tool).parameters
    assert "args" not in params
    assert list(params) == ["data_level", "top", "filters", "tables", "reference_id", "source_refs"]
    assert params["reference_id"].default is inspect.Parameter.empty, "필수 인자가 선택이 됐다"
    assert params["data_level"].default is None


def test_outer_wraps_see_flat_signature():
    """register 가 cancellable·_guard 로 겹쳐 감싼다 — fastmcp 는 맨 바깥의 시그니처를 읽는다."""
    outer = _wrap(_wrap(tool))
    assert "args" not in inspect.signature(outer).parameters
    assert "data_level" in outer.__annotations__ and "args" not in outer.__annotations__
    assert is_flat(outer)


def test_call_rebuilds_model():
    out = asyncio.run(tool(data_level="SUMMARY_LINE", top=5, reference_id="R1",
                           filters=[{"field": "AREA", "operator": "in", "value": ["CVD"]}]))
    assert out.startswith("SUMMARY_LINE|5|1|"), out
    assert out.endswith("|R1|None")


def test_list_default_not_shared():
    d = inspect.signature(tool).parameters["tables"].default
    a = asyncio.run(tool(reference_id="R", tables=d))
    b = asyncio.run(tool(reference_id="R", tables=d))
    assert a == b == "None|None|0|['ALL', 'X']|R|None", (a, b)


def test_field_description_kept():
    ann = inspect.signature(tool).parameters["top"].annotation
    meta = ann.__metadata__[0]
    assert meta.description == "상위 N건"
    assert any(getattr(m, "ge", None) == 1 for m in meta.metadata), "제약(ge)이 빠졌다"


def test_sync_tool():
    @flat_args(TttmArgs)
    def calc(args: TttmArgs, reference_id: str) -> str:
        return f"{args.top}-{reference_id}"
    assert calc(top=3, reference_id="R") == "3-R"


def test_clash_fails_at_registration():
    class Bad(BaseModel):
        reference_id: str = "x"
    try:
        @flat_args(Bad)
        async def t(args: Bad, reference_id: str) -> str:
            return ""
    except TypeError as e:
        assert "겹칩니다" in str(e)
    else:
        raise AssertionError("필드가 툴 인자와 겹치는데 등록됐다")


def test_requires_args_param():
    try:
        @flat_args(TttmArgs)
        async def t(reference_id: str) -> str:
            return ""
    except TypeError:
        pass
    else:
        raise AssertionError("args 가 없는 함수에 붙었다")


def test_original_is_reachable_for_direct_callers():
    out = asyncio.run(tool.original(args=TttmArgs(top=2), reference_id="R"))
    assert out.startswith("None|2|0|"), out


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
