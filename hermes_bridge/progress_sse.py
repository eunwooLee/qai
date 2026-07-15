"""Hermes 진행 UI 사이드 채널 (참조 구현).

목적:
    Hermes를 상위 Agent Runtime으로 쓰면, Hermes SSE(/v1/runs/{id}/events)는 **툴 경계**
    이벤트(tool.started/completed)만 준다. `query_quality_data` 툴 **내부**의 SQL 세부 단계
    (키워드추출→SQL생성→검증→조회→분석)는 Hermes가 볼 수 없다.

    그 세부 단계는 기존 sql_agent_graph 가 이미 get_progress_queue(thread_id) 로 내보내고 있으므로,
    이 라우터가 그 큐를 **Hermes를 우회해** 프론트로 직접 SSE 중계한다.
    → 진행 UI 2계층: (coarse) Hermes Run SSE + (fine) 이 사이드 채널.

상관관계 키:
    thread_id. Hermes run_id 를 thread_id 로 쓰면 프론트/툴/이 라우터가 같은 진행큐를 공유한다.
    (quality_plugin.tools._resolve_thread_id 참고)

이 파일은 기존 app_server.py 를 수정하지 않는 **추가** 모듈이다. 실제 연결은 아래 README 참고
(app.include_router). 이 컨테이너엔 qai 런타임 의존성이 없어 실행 검증은 실제 환경에서 수행한다.
"""

from __future__ import annotations

import asyncio
import json
from typing import AsyncGenerator

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from sql_agent_graph import get_progress_queue

router = APIRouter(prefix="/hermes", tags=["hermes-progress"])


# NOTE: langgraph_agent.NODE_LABELS 의 SQL 관련 하위집합을 그대로 미러링한다.
# (langgraph_agent 는 import 시 그래프 구성 등 부작용이 있어 여기선 직접 import 하지 않는다.)
SQL_NODE_LABELS: dict[str, tuple[str, str]] = {
    "keyword_collector":  ("key",          "키워드 추출 중"),
    "selector":           ("table_view",   "테이블 선정 중"),
    "table_validator":    ("fact_check",   "테이블 검증 중"),
    "selector_retry_all": ("replay",       "테이블 재탐색 중"),
    "column_selector":    ("view_column",  "컬럼 선정 중"),
    "generator":          ("code",         "SQL 생성 중"),
    "validator":          ("rule",         "SQL 검증 중"),
    "patcher":            ("build_circle", "SQL 수정 중"),
    "executor":           ("play_circle",  "빅데이터쿼리 실행 중"),
    "result_evaluator":   ("fact_check",   "결과 평가 중"),
    "concluder":          ("summarize",    "결과 정리 중"),
}


def _sse(payload: dict) -> str:
    """dict 를 SSE data 라인으로 직렬화."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def progress_event_stream(thread_id: str) -> AsyncGenerator[str, None]:
    """get_progress_queue(thread_id) 를 기존 프론트 계약({event:stage,...})으로 중계.

    sql_agent_graph 는 진행을 {"node": name} 으로 넣고, 종료 시 None sentinel 을 넣는다
    (_close_progress_queue). 이 제너레이터는 None 을 받으면 done 을 내보내고 종료한다.
    """
    queue = get_progress_queue(thread_id)
    yield _sse({"event": "connected", "thread_id": thread_id})
    while True:
        ev = await queue.get()
        if ev is None:  # 종료 sentinel
            yield _sse({"event": "done", "thread_id": thread_id})
            return
        node = ev.get("node")
        labelled = SQL_NODE_LABELS.get(node)
        if labelled:
            icon, label = labelled
            yield _sse({"event": "stage", "node": node, "icon": icon, "label": label})


@router.get("/progress/{thread_id}")
async def progress(thread_id: str) -> StreamingResponse:
    """프론트가 이 엔드포인트를 thread_id(=Hermes run_id) 로 구독한다.

    주의(정합성): 이벤트 유실을 막으려면 프론트가 Hermes run 을 시작하기 **직전/직후**에
    이 SSE 를 열어 유일 소비자로 붙어야 한다. get_progress_queue 는 키별 단일 큐이므로
    소비자는 하나여야 한다.
    """
    return StreamingResponse(
        progress_event_stream(thread_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
