"""LOT 도메인 — LOT ID 기준 이력/정보 조회.

    get_lot_info.py   get_lot_info

플러그인(.hermes/plugins/quality_plugin)에 있던 것을 MCP 로 옮긴 것이다. 옮기면서
얻는 것: 정지 지원, 아티팩트 인메모리 전달(QAI_PROGRESS_URL 불필요), 실패/빈 표 필터,
그리고 ref 발급 — 이제 LOT 결과도 analyze_result 로 파고들 수 있다.
"""

from __future__ import annotations


def register(server) -> None:
    from . import get_lot_info
    get_lot_info.register(server)
