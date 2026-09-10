"""Quality Plugin — Tool handlers.

기존 Q:AI 업무 함수를 import 해서 Hermes Tool 핸들러로 감싼다.
원칙:
  - 기존 함수/로직은 수정하지 않는다 (비파괴). 여기서는 호출만 한다.
  - 핸들러는 (args: dict, **kwargs) 를 받고 **JSON 문자열**을 반환한다.
    (adding-tools 가이드 기준: handler=lambda args, **kw: ...; 반환은 json.dumps 문자열)
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

# 이 파일 경로: <qai_root>/.hermes/plugins/quality_plugin/tools.py
# parents[0]=quality_plugin, [1]=plugins, [2]=.hermes, [3]=<qai_root>
_QAI_ROOT = Path(__file__).resolve().parents[3]
if str(_QAI_ROOT) not in sys.path:
    sys.path.insert(0, str(_QAI_ROOT))

# 기존 함수 재사용. calculator 는 LangChain @tool 객체이므로 .invoke 로 호출한다.
from qai_tools.calculator import calculator  # noqa: E402
from .rag_config import RAG_CONFIG


def qai_calculator_handler(args, **kwargs):
    """qai_calculator Tool 핸들러 — 기존 calculator(@tool)를 그대로 호출."""
    expression = (args or {}).get("expression", "")
    try:
        # LangChain @tool 은 .invoke({...}) 로 호출
        result = calculator.invoke({"expression": expression})
        return json.dumps({"result": result}, ensure_ascii=False)
    except Exception as e:  # 핸들러는 항상 JSON 문자열을 돌려줘야 함
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def _resolve_thread_id(args, kwargs) -> str:
    """진행 UI 상관용 thread_id 결정.

    우선순위:
      1) 명시적으로 넘어온 args["thread_id"]
      2) Hermes 핸들러 컨텍스트(kwargs)의 run/task 식별자
         ⚠️ 키 이름(run_id/task_id/ctx)은 설치된 Hermes 핸들러 시그니처로 검증 필요.
      3) 없으면 새로 생성

    이 thread_id 를 run_sql_agent_graph(thread_id=...) 로 넘기면 내부 진행이
    get_progress_queue(thread_id) 로 흐르고, FastAPI 사이드 채널이 같은 키로 프론트에 중계한다.
    """
    tid = (args or {}).get("thread_id")
    if tid:
        return str(tid)
    ctx = kwargs.get("ctx") or {}
    getter = ctx.get if isinstance(ctx, dict) else lambda k, d=None: getattr(ctx, k, d)
    for key in ("thread_id", "run_id", "task_id", "tool_call_id"):
        val = kwargs.get(key) or getter(key)
        if val:
            return str(val)
    return uuid.uuid4().hex


async def _relay_fine_progress(thread_id: str, progress_url: str, queue, stop_event) -> None:
    """sql_agent_graph 의 get_progress_queue 를 draining 해 FastAPI 로 POST 한다.

    이 핸들러는 게이트웨이 프로세스에서 돈다. 세부 진행은 프로세스 벽 때문에 FastAPI 가
    직접 못 읽으므로 HTTP 로 되쏜다(fine_progress.py 수신). 실패는 조용히 무시한다
    (진행표시는 부가기능 — 본 SQL 작업에 절대 영향 주지 않는다).
    """
    import asyncio
    try:
        import httpx
    except ImportError:
        return
    headers = {}
    tok = os.getenv("QAI_PROGRESS_TOKEN", "")
    if tok:
        headers["X-Progress-Token"] = tok
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=0.4)
                except asyncio.TimeoutError:
                    if stop_event.is_set():
                        break
                    continue
                if item is None:  # _close_progress_queue 센티넬
                    break
                node = item.get("node") if isinstance(item, dict) else None
                if not node:
                    continue
                try:
                    await client.post(progress_url,
                                      json={"thread_id": thread_id, "node": node},
                                      headers=headers)
                except Exception:
                    pass
    except Exception:
        pass


def _make_ref(result_id=None) -> str:
    """아티팩트 슬롯 키(8자리 hex). mcp_server._shared.make_ref 와 같은 규칙.

    여기서 4줄 복제하는 이유: 이 플러그인은 **게이트웨이 프로세스**에서 로드되고
    qai 모듈이 없는 체크아웃에서도 죽지 않아야 한다(파일 상단 설계 원칙).
    규칙이 바뀌면 _shared.make_ref 와 함께 고칠 것.
    """
    import re
    import uuid
    if result_id:
        head = str(result_id).rsplit("_", 1)[-1].split("-", 1)[0].lower()
        if re.fullmatch(r"[0-9a-f]{8}", head):
            return head
    return uuid.uuid4().hex[:8]


async def _post_artifact(thread_id: str, artifact: dict, artifact_id: str = None) -> None:
    """답변 카드 재료(result_id/sql/tabs 등)를 FastAPI(fine_progress)로 되쏜다.

    게이트웨이 프로세스의 툴 결과를 프론트 payload 로 옮기는 유일한 통로.
    실패는 무시(카드가 안 떠도 본 답변에는 영향 없음). QAI_PROGRESS_URL 미설정이면 조용히 스킵.

    artifact_id = 카드 슬롯 키. **툴 호출 1회 = 카드 1장**이므로 호출마다 하나씩 준다.
    한 질문에 툴이 여러 번 불려도 뒤 결과가 앞 결과를 덮어쓰지 않는다.
    """
    progress_url = os.getenv("QAI_PROGRESS_URL", "").strip()
    if not progress_url or not thread_id or not artifact:
        return
    try:
        import httpx
        headers = {}
        tok = os.getenv("QAI_PROGRESS_TOKEN", "")
        if tok:
            headers["X-Progress-Token"] = tok
        async with httpx.AsyncClient(timeout=3) as client:
            await client.post(
                progress_url,
                json={"thread_id": thread_id, "artifact": artifact,
                      "artifact_id": artifact_id or _make_ref(artifact.get("result_id"))},
                headers=headers,
            )
    except Exception:
        pass


def _extract_card_artifact(result) -> dict:
    """툴 반환값에서 프론트 렌더용 재료(result_id/tabs)를 뽑는다.

    quality @tool 들은 테이블을 파일로 저장하고 {"result_id","summary"|"tabs",...} JSON 을
    반환한다(get_lot_info 참고). 그 result_id 를 payload.result_id 로 넘기면 TablesCard 가
    풀스크린 포함 테이블을 렌더한다(langgraph tool 노드와 동일).
    """
    data = result
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return {}
    if not isinstance(data, dict):
        return {}
    art = {}
    if data.get("result_id"):
        art["result_id"] = data["result_id"]
    if data.get("tabs"):
        art["tabs"] = data["tabs"]
    return art


async def query_quality_data_handler(args, **kwargs):
    """query_quality_data Tool 핸들러 (async) — 기존 run_sql_agent_graph 를 그대로 호출.

    - run_sql_agent_graph 는 무거운 모듈이라 호출 시점에 lazy import 한다.
    - LLM 에게는 요약 텍스트 + 상관 id 만 돌려준다. 실제 표/데이터는 result_id 로
      프론트가 별도 렌더하므로 여기서 데이터프레임 원본은 반환하지 않는다.
    - QAI_PROGRESS_URL 이 설정돼 있으면 SQL 세부 진행(fine)을 FastAPI 로 되쏜다.
      상관키는 Hermes run 의 session_id(=FastAPI thread_id).
    """
    question = (args or {}).get("question", "")
    # 상관키 우선순위: Hermes run session_id → 기존 규칙.
    thread_id = kwargs.get("session_id") or _resolve_thread_id(args, kwargs)

    progress_url = os.getenv("QAI_PROGRESS_URL", "").strip()
    stop_event = None
    drainer = None
    import asyncio

    # (정지·Tool 취소) 이 실행의 취소 신호를 초기화·감시한다. 사용자가 정지하면
    # session_interrupt_patch 가 signal_cancel(thread_id) 로 이벤트를 세팅하고, 아래
    # 워처가 실행 중인 sql_agent_graph task 를 cancel → 그래프가 다음 await(노드 사이/
    # LLM/SQL)에서 CancelledError 로 끊긴다. (그래프는 전 노드가 async 라 취소가 먹는다.)
    cancel_ev = None
    watcher = None
    graph_task = None
    try:
        from . import cancel_registry
        cancel_registry.reset_cancel(thread_id)
        cancel_ev = cancel_registry.get_cancel_event(thread_id)
    except Exception:
        cancel_ev = None

    try:
        from sql_agent_graph import run_sql_agent_graph  # lazy import (heavy)

        if progress_url:
            from sql_agent_graph import get_progress_queue
            queue = get_progress_queue(thread_id)  # drainer 와 run 이 공유(idempotent)
            stop_event = asyncio.Event()
            drainer = asyncio.create_task(
                _relay_fine_progress(thread_id, progress_url, queue, stop_event)
            )

        graph_task = asyncio.ensure_future(run_sql_agent_graph(question, thread_id=thread_id))

        if cancel_ev is not None:
            async def _watch_cancel():
                try:
                    while not graph_task.done():
                        if cancel_ev.is_set():
                            graph_task.cancel()
                            return
                        await asyncio.sleep(0.2)
                except asyncio.CancelledError:
                    pass
            watcher = asyncio.ensure_future(_watch_cancel())

        try:
            result = await graph_task
        except asyncio.CancelledError:
            # 사용자 정지로 그래프가 중단됨(취소 신호가 세팅된 경우만 그렇게 취급).
            # 에이전트에 '중지됨' 툴 결과를 돌려주면 에이전트도 곧 멈춘다.
            if cancel_ev is not None and cancel_ev.is_set():
                return json.dumps(
                    {"cancelled": True, "thread_id": thread_id,
                     "answer": "사용자가 요청을 중지했습니다.",
                     "termination_reason": "cancelled_by_user"},
                    ensure_ascii=False,
                )
            raise  # 그 외 취소는 그대로 전파
    except Exception as e:
        return json.dumps({"error": str(e), "thread_id": thread_id}, ensure_ascii=False)
    finally:
        if watcher is not None:
            watcher.cancel()
        if stop_event is not None:
            stop_event.set()
        if drainer is not None:
            try:
                await asyncio.wait_for(drainer, timeout=2)
            except Exception:
                drainer.cancel()
        try:
            from . import cancel_registry
            cancel_registry.drop_cancel(thread_id)
        except Exception:
            pass

    # 답변 카드 재료(sql/result_id/keywords)를 FastAPI 로 되쏜다 → done payload 에 병합돼
    # 기존 SqlCard/TablesCard/InsightCard 가 langgraph 경로와 동일하게 뜬다.
    await _post_artifact(thread_id, {
        "sql": result.get("final_sql"),
        "result_id": result.get("result_id"),
        "keywords": result.get("keywords"),
        "log_file_path": str(result.get("log_file_path") or ""),
    })

    return json.dumps(
        {
            "thread_id": thread_id,  # 프론트가 이 키로 진행 SSE 를 매칭
            "answer": result.get("final_answer"),
            "result_id": result.get("result_id"),
            "final_sql": result.get("final_sql"),
            "termination_reason": result.get("termination_reason"),
            "error": result.get("error"),
        },
        ensure_ascii=False,
        default=str,
    )


# ── 공통 유틸: 기존 LangChain @tool 을 안전하게 lazy 호출 (async) ──────────────
async def _safe_invoke_langchain_tool(module_path: str, attr: str, invoke_args: dict,
                                      thread_id: str = None) -> str:
    """module_path.attr(@tool)을 lazy import 해 호출한다.

    LangChain @tool 은 동기(invoke)/비동기(ainvoke) 지원이 함수마다 다르다.
    (예: get_lot_info 는 async 전용 → sync invoke 시 "does not support sync invocation")
    ainvoke 는 sync tool 도 executor 로 감싸 실행하므로 **양쪽 다 안전**하다. ainvoke 로 통일한다.

    함수가 이 체크아웃에 없으면(ImportError/AttributeError) 플러그인을 깨뜨리지 않고
    "미연결" JSON 을 반환한다.
    """
    import importlib

    try:
        mod = importlib.import_module(module_path)
        tool_obj = getattr(mod, attr)
    except (ImportError, AttributeError) as e:
        return json.dumps(
            {
                "error": f"'{module_path}.{attr}' 가 현재 체크아웃에 없습니다(미연결).",
                "todo": "실제 함수가 있는 브랜치/환경에서 자동 연결됩니다.",
                "detail": str(e),
            },
            ensure_ascii=False,
        )
    import asyncio
    import inspect

    # 핵심: qai 의 일부 @tool(예: get_lot_info)은 내부에서 asyncio.run(_to_tabs(...)) 을 호출한다.
    # Hermes 는 async 이벤트루프에서 우리 핸들러를 부르므로, 그 안에서 그 함수를 그대로 돌리면
    # "asyncio.run() cannot be called from a running event loop" 로 터진다.
    # → 원 함수를 **별도 스레드**(도는 루프 없음)에서 실행해 내부 asyncio.run() 이 동작하게 한다.
    raw = getattr(tool_obj, "func", None)          # LangChain @tool 의 원 함수(동기)
    araw = getattr(tool_obj, "coroutine", None)    # 비동기 원함수(있으면)
    try:
        if callable(raw) and not inspect.iscoroutinefunction(raw):
            result = await asyncio.to_thread(lambda: raw(**invoke_args))
        elif callable(araw):
            # 비동기 원함수: 스레드 안에서 새 이벤트루프로 실행(내부 asyncio.run 충돌 회피)
            result = await asyncio.to_thread(lambda: asyncio.run(araw(**invoke_args)))
        elif hasattr(tool_obj, "ainvoke"):
            result = await tool_obj.ainvoke(invoke_args)
        else:
            result = await asyncio.to_thread(lambda: tool_obj(**invoke_args))
        # 테이블 결과(result_id/tabs)를 프론트로 되쏜다 → TablesCard(풀스크린) 렌더.
        art = _extract_card_artifact(result)
        if art:
            await _post_artifact(thread_id, art)
        return json.dumps({"result": result}, ensure_ascii=False, default=str)
    except Exception as e:  # 런타임 실패도 JSON 으로
        return json.dumps({"error": str(e)}, ensure_ascii=False)


# ── search_quality_documents (RAG, 실제 동작) ─────────────────────────────
def search_quality_documents_handler(args, **kwargs):
    """표준/절차/OCAP 문서 검색(RAG). mcp_server.tools.rag.ragaas_api.search_ragaas_docs 래핑.

    - dep_ticket = 게이트웨이 .env 의 CREDENTIAL_KEY(사내 인증값, LLM 인증과 공용),
      api_key = RAG_API_KEY(있으면). 둘 다 없으면 Config 기본값(placeholder → 실제 RAG 는
      "티켓 오류"로 거부되므로 운영에선 .env 로 실제 값을 넣어야 한다).
    - LLM 에게는 query, db_key, n만 노출한다.
    - 실패 시 **명확한 에러 문자열**을 돌려준다 → 에이전트가 파일 시스템 등 다른 수단으로
      우회하지 않고 "문서 검색 실패"로 사용자에게 보고하도록.
    """
    query = (args or {}).get("query", "")
    n = int((args or {}).get("n", 5) or 5)
    if not RAG_CONFIG:
        return json.dumps({"error": "문서 DB가 설정되어 있지 않습니다."}, ensure_ascii=False)

    # Hermes가 Tool 스키마의 enum을 보고 선택한 키를 사용한다.
    # 직접 호출 등으로 키가 없거나 잘못된 경우에는 첫 번째 설정으로 안전하게 폴백한다.
    requested_key = str((args or {}).get("db_key", "")).strip().lower()
    db_key = next(
        (key for key in RAG_CONFIG if key.lower() == requested_key),
        next(iter(RAG_CONFIG)),
    )
    rag_config = RAG_CONFIG[db_key]

    try:
        # RAG 는 MCP(/mcp-rag)로 이관됐다 — 클라이언트도 거기로 옮겼다.
        # 이 경로는 QAI_PLUGIN_KEEP_MIGRATED=1 롤백용이라 함수 안에서 늦게 import 한다.
        from mcp_server.tools.rag.ragaas_api import Config, search_ragaas_docs

        # dep-ticket = 사내 CREDENTIAL_KEY (게이트웨이 .env 에 이미 있는 값 하나로 LLM 인증·RAG 공용).
        dep_ticket = os.getenv("CREDENTIAL_KEY") or getattr(Config, "X_DEP_TICKET", "")
        api_key = os.getenv("RAG_API_KEY") or getattr(Config, "RAG_API_KEY", "")
        # 운영 RAG 함수의 파라미터명이 환경별로 다를 수 있으므로,
        # 기존 LangGraph 호출과 동일하게 위치 인자를 사용한다.
        raw = search_ragaas_docs(
            rag_config["index"],
            dep_ticket,
            api_key,
            query,
            n,
        )
        hits = (raw or {}).get("hits", {}).get("hits", [])
        docs = [h.get("_source", {}).get("merge_title_content", "") for h in hits]
        if not docs:
            return json.dumps(
                {"query": query, "documents": [],
                 "note": "검색 결과가 없습니다. (문서 인덱스에 해당 내용이 없거나 인증 문제)"},
                ensure_ascii=False)
        return json.dumps(
            {
                "query": query,
                "db_key": db_key,
                "document_db": rag_config["name"],
                "documents": docs,
            },
            ensure_ascii=False,
        )
    except Exception as e:
        # 명확한 실패 메시지 — 에이전트는 이걸 사용자에게 그대로 보고하고,
        # 파일/셸 등 다른 수단으로 우회하지 말 것.
        return json.dumps(
            {"error": f"문서 검색(RAG) 실패: {e}",
             "hint": "CREDENTIAL_KEY 인증 또는 RAG 서버 연결 문제일 수 있음. "
                     "다른 도구(파일 접근 등)로 대체하지 말고 이 실패를 사용자에게 알릴 것."},
            ensure_ascii=False)


# ── get_lot_info (@tool 존재, 본문은 DB 헬퍼 필요) ────────────────────────
async def get_lot_info_handler(args, **kwargs):
    a = args or {}
    return await _safe_invoke_langchain_tool(
        "qai_tools.get_lot_info",
        "get_lot_info",
        {
            "input_root_lot_id": a.get("input_root_lot_id", ""),
            "call_table_list": a.get("call_table_list", []),
        },
        thread_id=kwargs.get("session_id"),
    )


# ── 아래 3개: 현재 체크아웃에 함수 미존재 → 안전 lazy 호출(미연결 JSON) ──────
async def cpk_ppk_calculation_handler(args, **kwargs):
    return await _safe_invoke_langchain_tool(
        "qai_tools.cpk_ppk_calculation", "calculate_cpk_ppk_tool", args or {},
        thread_id=kwargs.get("session_id"),
    )


async def spc_grade_item_handler(args, **kwargs):
    return await _safe_invoke_langchain_tool(
        "qai_tools.spc_grade_item", "get_spc_grade_item_tool", args or {},
        thread_id=kwargs.get("session_id"),
    )


async def spc_integrated_setting_handler(args, **kwargs):
    return await _safe_invoke_langchain_tool(
        "qai_tools.spc_integrated_setting", "get_spc_integrated_setting_tool", args or {},
        thread_id=kwargs.get("session_id"),
    )


async def audit_alarm_handler(args, **kwargs):
    return await _safe_invoke_langchain_tool(
        "qai_tools.audit_alarm_tool", "audit_alarm_tool", args or {},
        thread_id=kwargs.get("session_id"),
    )
