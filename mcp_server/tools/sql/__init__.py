"""SQL 도메인 — sql_agent_graph 를 MCP 툴로 노출.

    query.py      query_quality_data (툴 본체)
    _helpers.py   카드를 띄울지 판정하는 규칙 (표 유무·실패 여부·재조회 회수)

툴이 하나뿐이라 파일을 나눌 이유가 없어 보일 수 있지만, 판정 규칙은 실사용에서
가장 자주 손대는 부분이라(빈 결과·재조회·타임아웃) 툴 본문과 섞이면 둘 다 안 읽힌다.
"""

from __future__ import annotations


def register(server) -> None:
    from . import query
    query.register(server)
