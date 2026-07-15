"""Quality Plugin — 등록 진입점.

Hermes는 플러그인 로드 시 이 모듈의 register(ctx) 를 호출한다.
여기서 schemas.py 의 스키마와 tools.py 의 핸들러를 ctx.register_tool 로 연결한다.

⚠️ 설치된 Hermes에서 검증 필요:
  - ctx.register_tool(...) 의 정확한 키워드 인자(name/toolset/schema/handler,
    async Tool 시 is_async=True, 내장 툴 덮어쓸 때만 override=True).
    확정된 부분: name/toolset/schema/handler 및 handler(args, **kw)->json 문자열.
"""

from __future__ import annotations

from typing import Any

from .schemas import QAI_CALCULATOR_SCHEMA, QUERY_QUALITY_DATA_SCHEMA
from .tools import qai_calculator_handler, query_quality_data_handler


def register(ctx: Any) -> None:
    # PoC-0: 동기 스모크테스트 Tool
    ctx.register_tool(
        name="qai_calculator",
        toolset="quality",
        schema=QAI_CALCULATOR_SCHEMA,
        handler=qai_calculator_handler,
    )
    # PoC-1: async 업무 Tool (내부에서 run_sql_agent_graph 실행)
    # ⚠️ async Tool 의 정확한 등록 방식(is_async 키 이름/필요 여부)은 설치된 Hermes 로 검증.
    ctx.register_tool(
        name="query_quality_data",
        toolset="quality",
        schema=QUERY_QUALITY_DATA_SCHEMA,
        handler=query_quality_data_handler,
        is_async=True,
    )
