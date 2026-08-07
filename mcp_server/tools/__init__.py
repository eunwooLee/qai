"""Q:AI MCP 툴 — 도메인별 모듈로 나눠 관리한다.

구조
───────────────────────────────────────────────────────────────────────────────
    mcp_server/
      __init__.py        서버 조립(build_server/build_app/lifespan)
      _shared.py         공용 헬퍼(진행상황·아티팩트 되쏘기 등)
      tools/
        __init__.py      ← 여기. register_all() 이 도메인 모듈들을 모아 등록
        common.py        범용(계산기 등)
        sql.py           SQL 파이프라인(query_quality_data)
        result.py        저장된 결과 재조회(analyze_result) — 툴 연계의 뒷단
        quality.py       품질 도메인(CPK/SPC/LOT/알람) — 이관 예정

툴 이름에 네임스페이스를 붙이지 않는 이유
───────────────────────────────────────────────────────────────────────────────
fastmcp 의 `mount(sub, namespace="sql")` 를 쓰면 툴 이름이 `sql_query_quality_data`
가 되고, Hermes 가 다시 `mcp__qai__` 를 붙여 **`mcp__qai__sql_query_quality_data`**
가 된다. 접두사가 3중이라 길기만 하고 LLM 입장에서 얻는 게 없다.
→ **코드는 폴더로 나누고, 툴 이름은 평평하게** 둔다(`mcp__qai__query_quality_data`).
   논리적 묶음이 필요하면 이름 대신 `tags` 로 표시한다(이름 불변, 필터링 가능).

나중에 도메인별로 **서버 자체를 분리**(예: SQL 전용 서버를 별도 배포)하고 싶어지면
그때 mount/namespace 로 올리면 된다 — 지금 구조에서 모듈만 떼면 되도록 register()
시그니처를 통일해 뒀다.
"""

from __future__ import annotations


def register_all(server) -> None:
    """모든 도메인 모듈의 툴을 서버에 등록한다.

    새 도메인을 추가할 때 여기 한 줄만 늘리면 된다.
    개별 모듈 import 실패가 전체를 깨뜨리지 않도록 각각 보호한다
    (예: 특정 체크아웃에 qai 함수가 없어도 나머지 툴은 살아있게).
    """
    from . import common, result, sql

    for mod in (common, sql, result):
        try:
            mod.register(server)
        except Exception as e:  # 한 도메인이 실패해도 나머지는 등록
            print(f"[MCP] 툴 등록 실패({mod.__name__}): {e!r}", flush=True)
