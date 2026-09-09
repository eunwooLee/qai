"""Quality Plugin — 등록 진입점.

Hermes는 플러그인 로드 시 이 모듈의 register(ctx) 를 호출한다.
여기서 schemas.py 의 스키마와 tools.py 의 핸들러를 ctx.register_tool 로 연결한다.

⚠️ 설치된 Hermes에서 검증 필요:
  - ctx.register_tool(...) 의 정확한 키워드 인자(name/toolset/schema/handler,
    async Tool 시 is_async=True, 내장 툴 덮어쓸 때만 override=True).
    확정된 부분: name/toolset/schema/handler 및 handler(args, **kw)->json 문자열.
"""

from __future__ import annotations

import os
from typing import Any

from . import schemas as S
from . import tools as T


def register(ctx: Any) -> None:
    # (선택 기능·제거 가능) 게이트웨이에 실시간 추론 스트리밍 몽키패치를 적용.
    # 게이트웨이 프로세스에서만 먹고(그 외엔 안전 스킵), 실패해도 툴 등록엔 영향 없음.
    # 빼려면 이 try 블록만 지우면 됨. 자세한 내용: reasoning_stream_patch.py
    try:
        from . import reasoning_stream_patch
        reasoning_stream_patch.apply()
    except Exception:
        pass

    # (선택 기능·제거 가능) 세션 경로 멀티모델(A2): 요청 body["model"] 을 model_routes 와
    # 매칭해 세션 엔드포인트에서도 모델 전환이 되게 한다. 게이트웨이에서만 먹고 실패해도
    # 툴 등록엔 영향 없음. 자세한 내용: model_route_patch.py
    try:
        from . import model_route_patch
        model_route_patch.apply()
    except Exception:
        pass

    # (중요·멀티유저 격리) 동시 세션 교차오염(#46303) 차단: 세션ID 를 프로세스 전역
    # os.environ 에 미러링하는 것을 막고 contextvar 만 쓰게 한다. 자세한 내용:
    # session_isolation_patch.py  (효과는 scripts/poc_session_isolation.py 로 실증)
    try:
        from . import session_isolation_patch
        session_isolation_patch.apply()
    except Exception:
        pass

    # (중요·정지 UX) 세션 경로에서 '정지=클라이언트 끊김' 시 게이트웨이 에이전트를 실제로
    # 인터럽트해, 정지 후에도 LLM 재시도가 계속 도는 문제를 막는다. 게이트웨이에서만
    # 먹고 실패해도 툴 등록엔 영향 없음. 자세한 내용: session_interrupt_patch.py
    try:
        from . import session_interrupt_patch
        session_interrupt_patch.apply()
    except Exception:
        pass

    # (기능 안내) UI 사용가이드(frontend/src/docs)를 정본으로 qai-capabilities 스킬을
    # 생성한다. "뭘 할 수 있어?/무슨 데이터 있어?" 메타 질문에만 온디맨드로 로드되므로
    # 매 턴 프롬프트에 4KB 를 붙이지 않는다. 자세한 내용: capabilities_skill.py
    try:
        from . import capabilities_skill
        capabilities_skill.generate()
    except Exception as e:
        # 조용히 삼키면 "왜 스킬이 안 생기지?"를 진단할 수 없다 → 이유는 남긴다.
        print(f"[quality_plugin] qai-capabilities 생성 건너뜀: {e!r}", flush=True)

    # ── MCP 로 이관된 툴 — 기본적으로 등록하지 않는다 ──────────────────────
    # 아래 툴들은 MCP 서버(mcp_server/tools/)에도 있다. 둘 다 등록되면 LLM 이
    # 호출할 때마다 아무거나 골라 **결과가 들쭉날쭉**해진다. 실제로 한 답변 안에서
    # 1·3번째는 MCP, 2번째는 플러그인이 걸려 카드가 하나만 빠지는 사고가 났다
    # (플러그인 경로는 QAI_PROGRESS_URL 이 없으면 아티팩트를 조용히 버린다).
    #
    # 이관이 끝나 MCP 쪽이 기능적으로 앞서므로(정지·실패 필터·ref 발급·진단 로그)
    # **기본값을 '등록 안 함'으로 뒤집었다.** MCP 에 문제가 생기면
    # QAI_PLUGIN_KEEP_MIGRATED=1 로 예전 동작으로 되돌린다.
    _keep_migrated = os.getenv("QAI_PLUGIN_KEEP_MIGRATED", "").strip().lower() in ("1", "true", "yes")
    if not _keep_migrated:
        print("[quality_plugin] MCP 이관 툴 등록 생략 "
              "(qai_calculator, query_quality_data, get_lot_info) — MCP 서버 것만 사용. "
              "되돌리려면 QAI_PLUGIN_KEEP_MIGRATED=1", flush=True)
    else:
        print("[quality_plugin] ⚠️ MCP 이관 툴을 플러그인에도 등록한다 "
              "(QAI_PLUGIN_KEEP_MIGRATED=1) — MCP 와 중복이라 호출마다 다른 쪽이 걸릴 수 있다.",
              flush=True)
        # (sync) PoC-0 스모크테스트
        ctx.register_tool(
            name="qai_calculator",
            toolset="quality",
            schema=S.QAI_CALCULATOR_SCHEMA,
            handler=T.qai_calculator_handler,
        )

        # (async) PoC-1 핵심: 내부에서 run_sql_agent_graph 실행
        ctx.register_tool(
            name="query_quality_data",
            toolset="quality",
            schema=S.QUERY_QUALITY_DATA_SCHEMA,
            handler=T.query_quality_data_handler,
            is_async=True,
        )

        # LOT 조회 — mcp_server/tools/lot/get_lot_info.py 로 이관됨
        ctx.register_tool(
            name="get_lot_info",
            toolset="quality",
            schema=S.GET_LOT_INFO_SCHEMA,
            handler=T.get_lot_info_handler,
            is_async=True,
        )

    # RAG 는 MCP(/mcp-rag, qairag)로 이관됐다 — 여기서 등록하지 않는다.
    #
    # ⚠️ 둘 다 등록하면 LLM 이 호출할 때마다 아무거나 골라 **결과가 들쭉날쭉**해진다.
    #    위 _keep_migrated 블록의 사고와 같은 종류다(한 답변 안에서 어떤 호출은 MCP,
    #    어떤 호출은 플러그인이 걸렸다). 이관된 툴은 한쪽만 살린다.
    #    되돌려야 하면 QAI_PLUGIN_KEEP_MIGRATED=1 로 아래를 살린다.
    if _keep_migrated:
        ctx.register_tool(
            name="search_quality_documents",
            toolset="quality",
            schema=S.SEARCH_QUALITY_DOCUMENTS_SCHEMA,
            handler=T.search_quality_documents_handler,
        )

    # (async) 아래는 기존 LangChain @tool 을 ainvoke 로 호출(동기/비동기 모두 안전).
    #          이 체크아웃에 함수가 없으면 "미연결" JSON 을 반환.
    ctx.register_tool(
        name="cpk_ppk_calculation",
        toolset="quality",
        schema=S.CPK_PPK_CALCULATION_SCHEMA,
        handler=T.cpk_ppk_calculation_handler,
        is_async=True,
    )
    ctx.register_tool(
        name="spc_grade_item",
        toolset="quality",
        schema=S.SPC_GRADE_ITEM_SCHEMA,
        handler=T.spc_grade_item_handler,
        is_async=True,
    )
    ctx.register_tool(
        name="spc_integrated_setting",
        toolset="quality",
        schema=S.SPC_INTEGRATED_SETTING_SCHEMA,
        handler=T.spc_integrated_setting_handler,
        is_async=True,
    )
    ctx.register_tool(
        name="audit_alarm",
        toolset="quality",
        schema=S.AUDIT_ALARM_SCHEMA,
        handler=T.audit_alarm_handler,
        is_async=True,
    )
