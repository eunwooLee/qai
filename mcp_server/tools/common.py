"""범용 툴 — 특정 도메인에 속하지 않는 것들."""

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
