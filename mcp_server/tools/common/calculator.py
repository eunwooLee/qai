"""qai_calculator — 수식 계산.

화면에 그릴 결과물이 없어(스칼라 한 줄) post_artifact 도 thread_id 도 쓰지 않는다.
즉시 끝나므로 @_cancel.cancellable 도 필요 없다 — 툴의 최소 형태다.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field


def register(server) -> None:
    @server.tool(tags={"common"})
    def qai_calculator(
        expression: Annotated[
            str, Field(description="계산할 수식. 숫자와 + - * / ( ) ** % 만 허용.")
        ],
    ) -> str:
        """수학 표현식을 계산한다. 예: '100 + 200', '(50 * 3) / 2', '2 ** 10', '100 % 7'."""
        # 기존 qai_tools.calculator(@tool)를 그대로 재사용 — 로직을 중복 구현하지 않는다.
        from qai_tools.calculator import calculator
        return str(calculator.invoke({"expression": expression}))
