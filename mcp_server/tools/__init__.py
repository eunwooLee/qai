"""Q:AI MCP 툴 — 도메인별 패키지로 나눠 관리한다.

구조
───────────────────────────────────────────────────────────────────────────────
    mcp_server/
      __init__.py        서버 조립(build_server/build_app/lifespan)
      _shared.py         공용 헬퍼(아티팩트 되쏘기, ref 생성·역추적)
      _cancel.py         정지 신호(턴 단위)
      tools/
        __init__.py      ← 여기. register_all()/register_sql() 이 도메인을 모아 등록
        common/          범용(계산기, analyze_result)     → /mcp
        quality/         품질 업무(lot/ … 하위 도메인)      → /mcp
        espec/           E-SPEC 공정흐름도                  → /mcp
        sql/             SQL 파이프라인(query_quality_data) → /mcp-sql (별도 서버)
        artifact/        reference/data_ref 저장소(툴 아님)

등록 대상이 서버 두 개로 갈린 이유는 mcp_server/__init__.py 상단 참고
(요약: Hermes 는 MCP 서버당 동시성 예산이 하나라, 느린 SQL 과 빠른 조회를
같은 서버에 두면 빠른 쪽이 느린 쪽 뒤에서 기다린다).

도메인 하나 = 패키지 하나, 규약은 `register(server)` 하나뿐이다. 파일이든 폴더든
그 함수만 있으면 되므로, 툴이 하나일 땐 모듈로 두다가 커지면 폴더로 승격하면 된다
(예: common.py → common/{calculator,analyze_result}.py).

툴 작성 규약 — 함수는 **모듈 레벨**, 등록은 파일 맨 아래
───────────────────────────────────────────────────────────────────────────────
    _DESCRIPTION = "..."                      # LLM 이 읽는다(툴 선택 근거)

    async def my_tool(arg: Annotated[...]) -> str:
        \"\"\"개발자용 구현 메모.\"\"\"
        ...

    def register(server) -> None:
        server.tool(_cancel.cancellable(my_tool), name="my_tool",
                    tags={...}, description=_DESCRIPTION)

`@server.tool` 데코레이터를 쓰지 않는 이유는 하나다 — 그 데코레이터는 server 인스턴스가
필요하고, server 는 register() 안에만 있으므로 **툴 함수가 register() 안에 갇힌다.**
그러면 모듈 밖에서 import 할 수 없어 두 가지가 막힌다:

  · 툴 → 툴 호출. 예를 들어 lot 툴이 common 의 analyze_result 를 부르려면 함수 참조가
    필요한데, 중첩돼 있으면 얻을 방법이 없다(로직을 밖으로 빼고 툴은 껍데기로 두는
    우회책은 시그니처가 두 곳에 생겨 스키마가 어긋난다 — 옛 schemas.py 문제의 재발).
  · 유닛테스트. 서버를 흉내 내 데코레이터를 가로채야 했다.

부수적으로 description 이 docstring 에서 분리돼, docstring 을 개발자용으로 쓸 수 있다
(같은 자리에 LLM 과 개발자 두 독자가 겹치지 않는다).

⚠️ 툴 → 툴 호출 시 안쪽 함수를 _cancel.cancellable 로 다시 감싸지 말 것.
   바깥 툴이 이미 감싸져 있어 정지 신호가 안쪽 await 까지 전달된다.
   반환은 JSON 문자열이므로 받는 쪽에서 json.loads 한 번 하면 된다.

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


def _register(server, mods) -> None:
    """도메인 하나가 실패해도 나머지는 등록한다.

    특정 체크아웃에 qai 함수가 없거나 한 모듈에 문법 오류가 나도 나머지 툴은
    살아 있어야 한다. 실패는 로그로 남긴다(조용히 사라지면 "툴이 왜 없지"를
    추적할 수 없다).
    """
    for mod in mods:
        try:
            mod.register(server)
        except Exception as e:
            print(f"[MCP] 툴 등록 실패({mod.__name__}): {e!r}", flush=True)


def register_all(server) -> None:
    """가볍고 짧은 툴을 등록한다(mcp_server.build_server 용).

    새 도메인을 추가할 때 아래 두 줄에만 이름을 넣으면 된다(자동 탐색을 쓰지 않는 이유:
    등록 순서가 툴 목록 순서라 예측 가능해야 하고, 실수로 만든 모듈이 조용히
    툴로 올라오는 일이 없어야 한다).

    ⚠️ SQL 은 여기 없다 — register_sql() 로 **별도 서버**에 등록한다.
       Hermes 는 MCP 서버당 동시성 예산을 하나 두므로, 수 분짜리 SQL 을 같은 서버에
       두면 짧은 조회들이 그 뒤에서 기다린다(mcp_server/__init__.py 상단 설명).
    """
    from . import common, espec, quality

    _register(server, (common, quality, espec))


def register_sql(server) -> None:
    """SQL 파이프라인만 등록한다(mcp_server.build_sql_server 용).

    실행시간·메모리가 나머지 툴과 자릿수가 달라 동시성 예산을 따로 받는다.
    """
    from . import sql

    _register(server, (sql,))
