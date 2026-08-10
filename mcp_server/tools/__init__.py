"""Q:AI MCP 툴 — 도메인별 패키지로 나눠 관리한다.

구조
───────────────────────────────────────────────────────────────────────────────
    mcp_server/
      __init__.py        서버 조립(build_server/build_app/lifespan)
      _shared.py         공용 헬퍼(아티팩트 되쏘기, ref 생성·역추적)
      _cancel.py         정지 신호(턴 단위)
      tools/
        __init__.py      ← 여기. register_all() 이 도메인 패키지들을 모아 등록
        common/          범용(계산기, analyze_result)
        sql/             SQL 파이프라인(query_quality_data)
        lot/             LOT 이력 — 이관 예정
        eqp/             설비·SPC — 이관 예정

도메인 하나 = 패키지 하나, 규약은 `register(server)` 하나뿐이다. 파일이든 폴더든
그 함수만 있으면 되므로, 툴이 하나일 땐 모듈로 두다가 커지면 폴더로 승격하면 된다
(예: common.py → common/{calculator,analyze_result}.py).

툴 이름에 네임스페이스를 붙이지 않는 이유
───────────────────────────────────────────────────────────────────────────────
fastmcp 의 `mount(sub, namespace="sql")` 를 쓰면 툴 이름이 `sql_query_quality_data`
가 되고, Hermes 가 다시 `mcp__qai__` 를 붙여 **`mcp__qai__sql_query_quality_data`**
가 된다. 접두사가 3중이라 길기만 하고 LLM 입장에서 얻는 게 없다.
→ **코드는 폴더로 나누고, 툴 이름은 평평하게** 둔다(`mcp__qai__query_quality_data`).
   논리적 묶음이 필요하면 이름 대신 `tags` 로 표시한다(이름 불변, 필터링 가능).

나중에 도메인별로 **서버 자체를 분리**(예: SQL 전용 서버를 별도 배포)하고 싶어지면
그때 mount/namespace 로 올리면 된다 — 지금 구조에서 패키지만 떼면 되도록 register()
시그니처를 통일해 뒀다.
"""

from __future__ import annotations


def register_all(server) -> None:
    """모든 도메인의 툴을 서버에 등록한다.

    새 도메인을 추가할 때 아래 두 줄에만 이름을 넣으면 된다(자동 탐색을 쓰지 않는 이유:
    등록 순서가 툴 목록 순서라 예측 가능해야 하고, 실수로 만든 모듈이 조용히
    툴로 올라오는 일이 없어야 한다).

    도메인 하나가 실패해도 나머지는 등록한다 — 특정 체크아웃에 qai 함수가 없거나
    한 모듈에 문법 오류가 나도 나머지 툴은 살아 있어야 한다.
    실패는 로그로 남긴다(조용히 사라지면 "툴이 왜 없지"를 추적할 수 없다).
    """
    from . import common, sql

    for mod in (common, sql):
        try:
            mod.register(server)
        except Exception as e:
            print(f"[MCP] 툴 등록 실패({mod.__name__}): {e!r}", flush=True)
