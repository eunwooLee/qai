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

② 취소(정지)는 아직 이 경로에 없다
───────────────────────────────────────────────────────────────────────────────
플러그인 쪽 취소는 cancel_registry(게이트웨이 프로세스 내부 threading.Event)로 동작한다.
MCP 는 **다른 프로세스**라 그 신호가 닿지 않는다. 정지 UX 를 MCP 경로에서도 살리려면
별도 배선이 필요하다(예: app_server 가 thread_id 로 취소 신호를 세우고 여기서 감시).
지금은 플러그인 경로가 그대로 살아있으므로, MCP 이관을 완료하기 전에 반드시 해결한다.
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Optional

from pydantic import Field

from .._shared import post_artifact, relay_progress


def register(server) -> None:
    @server.tool(tags={"sql", "quality"})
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
        """
        # 무거운 모듈이라 호출 시점에 import 한다(서버 기동을 느리게 하지 않는다).
        from sql_agent_graph import run_sql_agent_graph

        stop_event = None
        drainer = None
        if thread_id:
            try:
                from sql_agent_graph import get_progress_queue
                queue = get_progress_queue(thread_id)   # 그래프와 공유(idempotent)
                stop_event = asyncio.Event()
                drainer = asyncio.create_task(relay_progress(thread_id, queue, stop_event))
            except Exception:
                drainer = None  # 진행표시 없이도 조회는 계속한다

        try:
            result = await run_sql_agent_graph(question, thread_id=thread_id)
        except Exception as e:
            return json.dumps({"error": str(e), "thread_id": thread_id}, ensure_ascii=False)
        finally:
            if stop_event is not None:
                stop_event.set()
            if drainer is not None:
                try:
                    await asyncio.wait_for(drainer, timeout=2)
                except Exception:
                    drainer.cancel()

        # 카드 재료를 UI 로 되쏜다(LLM 에게 줄 값이 아니라 화면용).
        if thread_id:
            await post_artifact(thread_id, {
                "sql": result.get("final_sql"),
                "result_id": result.get("result_id"),
                "keywords": result.get("keywords"),
                "log_file_path": str(result.get("log_file_path") or ""),
            })

        return json.dumps(
            {
                "thread_id": thread_id,
                "answer": result.get("final_answer"),
                "result_id": result.get("result_id"),
                "final_sql": result.get("final_sql"),
                "termination_reason": result.get("termination_reason"),
                "error": result.get("error"),
            },
            ensure_ascii=False,
            default=str,
        )
