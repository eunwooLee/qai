"""범용 도메인 — 특정 업무(SQL/LOT/설비)에 매이지 않는 툴.

    calculator.py       qai_calculator
    analyze_result.py   analyze_result — 저장된 결과를 다시 열어본다.
                        SQL 이 만든 결과든 LOT/설비 툴이 만든 결과든 result_id 만
                        있으면 동작하므로 도메인에 두지 않고 여기 둔다.
"""

from __future__ import annotations


def register(server) -> None:
    from . import analyze_result, calculator
    for mod in (calculator, analyze_result):
        mod.register(server)
