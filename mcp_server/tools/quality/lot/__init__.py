"""LOT 도메인 — ROOT LOT ID 기준 이력/정보 조회.

    get_lot_info.py   quality_lot_get_lot_info

이전 mcp_server/tools/lot/ 은 사내 qai_tools.get_lot_info(@tool)를 스레드에서
감싸 부르는 얇은 어댑터였다. 여기서는 조회 로직 자체를 서비스로 들고 오면서
reference/data_ref 체계(_common.finish_tool_execution)에 붙였다.
"""

from __future__ import annotations


def register(server) -> None:
    from . import get_lot_info
    get_lot_info.register(server)
