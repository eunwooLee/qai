"""qai_calculator — 수식 계산.

화면에 그릴 결과물이 없어(스칼라 한 줄) post_artifact 도 thread_id 도 쓰지 않는다.
즉시 끝나므로 @_cancel.cancellable 도, async 도 필요 없다 — 툴의 최소 형태다.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

# LLM 이 읽는 문구 — 이 툴을 고를지 판단하는 근거다(아래 함수 docstring 은 개발자용).
_DESCRIPTION = (
    "수학 표현식을 계산한다. 예: '100 + 200', '(50 * 3) / 2', '2 ** 10', '100 % 7'. "
    "숫자와 + - * / ( ) ** % 만 다룬다 — 데이터 조회나 통계 요약에는 쓰지 않는다."
)


def qai_calculator(
    expression: Annotated[
        str, Field(description="계산할 수식. 숫자와 + - * / ( ) ** % 만 허용.")
    ],
) -> str:
    """qai_tools.calculator(@tool)를 그대로 재사용 — 로직을 중복 구현하지 않는다."""
    from qai_tools.calculator import calculator
    return str(calculator.invoke({"expression": expression}))


def register(server) -> None:
    server.tool(
        qai_calculator,
        name="qai_calculator",
        tags={"common"},
        description=_DESCRIPTION,
    )
