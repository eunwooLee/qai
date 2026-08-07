"""SQL 파이프라인 툴 — sql_agent_graph 를 MCP 툴로 노출.

플러그인(.hermes/plugins/quality_plugin/tools.py)의 query_quality_data 를 MCP 로 옮긴 것.
로직은 동일하고, 달라지는 건 아래 두 가지다.

① 상관키(thread_id) 를 **파라미터로 받는다**
───────────────────────────────────────────────────────────────────────────────
플러그인은 게이트웨이 안에서 돌아 kwargs["session_id"] 로 세션ID를 받을 수 있었다.
MCP 툴은 **선언한 파라미터만** 받고, Hermes 는 MCP 서버로 세션 정보를 보내지 않는다
(tools/mcp_tool.py 확인 — config 의 정적 headers + protocol version 만 전송).
→ thread_id 를 명시적 파라미터로 두고, 에이전트가 채우도록 system_message 에서 안내한다
   (hermes_session_agent 가 매 턴 현재 thread_id 를 알려준다).
   못 받으면 진행표시·카드만 빠지고 **조회 자체는 정상 동작**하도록 했다(치명적이지 않게).

② 취소(정지)는 같은 프로세스라 훨씬 단순하다
───────────────────────────────────────────────────────────────────────────────
정지 요청을 받는 app_server(/api/threads/{id}/cancel)와 이 툴이 **같은 프로세스**이므로,
_cancel 모듈의 이벤트 하나로 끝난다(게이트웨이 몽키패치·정지 API·HTTP 왕복 불필요).
그래프를 task 로 돌리고 워처가 신호를 감시하다 cancel() 한다.

취소는 협조적이다 — 그래프가 다음 await(노드 사이/LLM/SQL 대기)에 닿아야 끊긴다.
이미 실행 중인 DB 쿼리 자체는 스레드라 즉시 못 죽이지만, 다음 노드로는 안 넘어간다.

③ 한 턴에 여러 번 불릴 수 있다
───────────────────────────────────────────────────────────────────────────────
에이전트가 질문 하나에 이 툴을 두세 번 부르는 게 정상이다(서로 다른 조회).
그래서 실행마다 두 개의 키를 쓴다:

  execution_key  내부용. 진행상황 큐를 실행별로 갈라 서로 안 섞이게 한다(화면 표시용).
  ref            에이전트/화면용 8자리 핸들. result_id 에서 유도한다.
                 결과 카드의 슬롯 키이자, analyze_result 에 넘기는 인자다.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Annotated, Optional

from pydantic import Field

from .. import _cancel
from .._shared import make_ref, post_artifact, relay_progress


def register(server) -> None:
    @server.tool(tags={"sql", "quality"})
    @_cancel.cancellable          # 정지 지원(@server.tool 안쪽에 둔다)
    async def query_quality_data(
        question: Annotated[
            str, Field(description="품질 데이터에 대한 자연어 질문 "
                                   "(예: '최근 3개월 SNOW 라인 불량률').")
        ],
        thread_id: Annotated[
            Optional[str],
            Field(description="현재 대화 ID. 시스템 프롬프트에서 안내된 값을 그대로 넣는다. "
                              "이 값이 있어야 진행상황과 결과 표가 화면에 표시된다."),
        ] = None,
    ) -> str:
        """품질 데이터를 자연어 질문으로 조회한다(SQL 생성·검증·실행·해석까지 수행).

        표/SQL 은 화면에 별도로 렌더되므로, 반환값에는 요약과 상관 id 만 담는다.
        반환값의 `ref`(8자리) 는 이 조회 결과의 손잡이다 — 결과를 더 파고들 때
        analyze_result(ref=...) 로 **그대로** 넘긴다.
        """
        # 무거운 모듈이라 호출 시점에 import 한다(서버 기동을 느리게 하지 않는다).
        from sql_agent_graph import run_sql_agent_graph

        # 실행별 진행상황 큐 키. 같은 대화에서 이 툴이 병렬로 두 번 돌아도
        # 진행 표시가 섞이거나 서로의 큐를 닫지 않게 한다.
        execution_key = f"{thread_id or 'anon'}__{uuid.uuid4().hex[:8]}"

        stop_event = None
        drainer = None
        if thread_id:
            try:
                from sql_agent_graph import get_progress_queue
                queue = get_progress_queue(execution_key)   # 그래프와 공유(idempotent)
                stop_event = asyncio.Event()
                # 큐는 실행별(execution_key), 화면 전달은 대화별(thread_id).
                drainer = asyncio.create_task(relay_progress(thread_id, queue, stop_event))
            except Exception:
                drainer = None  # 진행표시 없이도 조회는 계속한다

        try:
            # 정지 감시·중지됨 응답은 @cancellable 이 담당한다.
            result = await run_sql_agent_graph(
                question, thread_id=thread_id, progress_key=execution_key
            )
        except Exception as e:
            return json.dumps({"error": str(e), "thread_id": thread_id}, ensure_ascii=False)
        finally:
            # 정지로 취소돼도 이 정리는 돌아야 진행표시 중계가 안 샌다.
            if stop_event is not None:
                stop_event.set()
            if drainer is not None:
                try:
                    await asyncio.wait_for(drainer, timeout=2)
                except Exception:
                    drainer.cancel()

        result_id = result.get("result_id")
        ref = make_ref(result_id)
        title = (result.get("title") or "").strip() or question[:60]
        profile = result.get("data_profile") or {}
        rows = profile.get("row_count")

        # 카드 재료를 UI 로 되쏜다(LLM 에게 줄 값이 아니라 화면용).
        # ref 가 슬롯 키 — 한 턴에 여러 번 불려도 카드가 각각 뜬다.
        if thread_id:
            await post_artifact(thread_id, ref, {
                "sql": result.get("final_sql"),
                "result_id": result_id,
                "keywords": result.get("keywords"),
                "log_file_path": str(result.get("log_file_path") or ""),
                "title": title,
                "rows": rows,
            })

        return json.dumps(
            {
                "thread_id": thread_id,
                # ref/title/rows: 결과가 여러 개일 때 에이전트가 **어느 것인지** 고르는 근거.
                # result_id 원본은 60자라 옮겨 적기 어려워 ref 를 앞세운다(둘 다 준다).
                "ref": ref,
                "title": title,
                "rows": rows,
                "answer": result.get("final_answer"),
                "result_id": result_id,
                "final_sql": result.get("final_sql"),
                "termination_reason": result.get("termination_reason"),
                "error": result.get("error"),
            },
            ensure_ascii=False,
            default=str,
        )
