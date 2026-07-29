"""FastAPI 수신부 — 게이트웨이 플러그인이 보내는 SQL '세부 진행(fine)'을 받는다.

배경:
    Hermes 게이트웨이(별도 프로세스)에서 quality_plugin 이 sql_agent_graph 를 실행한다.
    그 내부 세부단계(키워드추출→SQL생성→검증→조회→분석)는 sql_agent_graph 의
    get_progress_queue(thread_id) 로 흐르지만, 그 큐는 **게이트웨이 프로세스**에만 있어
    FastAPI 가 직접 못 읽는다(프로세스 벽).

해법(2계층 진행 UI 중 fine):
    플러그인이 그 큐를 draining 해 이 엔드포인트로 HTTP POST 한다. 상관키는 thread_id
    (= Hermes run 의 session_id = FastAPI 의 thread_id). 여기서 node→(icon,label) 로
    매핑해 **프로세스-로컬 큐**에 넣으면, hermes_agent.stream_agent 가 coarse(Hermes Run
    SSE)와 병합해 프론트로 흘린다. (coarse=툴 경계, fine=이 채널)

주의: sql_agent_graph 를 분해해 하위 툴로 만들면 각 단계가 Hermes tool.started 로 나와
    이 사이드채널은 불필요해진다(그때 제거). 지금은 SQL 통짜라 필요.
"""

from __future__ import annotations

import asyncio
import os
from typing import Dict, Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

# thread_id -> fine 진행 이벤트 큐 (FastAPI 프로세스-로컬; stream_agent 와 같은 이벤트루프)
_fine_queues: Dict[str, "asyncio.Queue"] = {}

# thread_id -> 답변 카드용 아티팩트(sql/result_id/keywords 등).
# 툴 결과물은 게이트웨이 프로세스에 갇혀 있으므로, 플러그인이 완료 시 여기로 되쏘고
# stream_agent 가 done payload 에 병합한다 → 기존 SqlCard/TablesCard/InsightCard 가 그대로 뜬다.
_artifacts: Dict[str, dict] = {}


def pop_artifacts(thread_id: str) -> dict:
    return _artifacts.pop(thread_id, {})


def get_fine_queue(thread_id: str) -> "asyncio.Queue":
    q = _fine_queues.get(thread_id)
    if q is None:
        q = asyncio.Queue()
        _fine_queues[thread_id] = q
    return q


def drop_fine_queue(thread_id: str) -> None:
    _fine_queues.pop(thread_id, None)
    _artifacts.pop(thread_id, None)   # 비정상 종료 시 잔여물 누수 방지


# sql_agent_graph 노드명 → (material-symbol 아이콘, 한글 라벨).
# langgraph_agent.NODE_LABELS 의 SQL 하위집합을 그대로 미러(프론트에서 동일하게 보이도록).
SQL_NODE_LABELS: Dict[str, tuple] = {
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
_DEFAULT_STAGE = ("database", "데이터 조회 중")

# 선택적 공유 시크릿(폐쇄망이면 생략 가능). 설정 시 플러그인도 같은 값을 헤더로 보내야 한다.
_PROGRESS_TOKEN = os.getenv("QAI_PROGRESS_TOKEN", "")

router = APIRouter(prefix="/internal/hermes", tags=["hermes-fine-progress"])


class FineProgress(BaseModel):
    thread_id: str
    node: Optional[str] = None
    artifact: Optional[dict] = None   # 완료 시 1회: {"sql","result_id","keywords",...}


@router.post("/progress")
async def fine_progress(
    body: FineProgress,
    x_progress_token: Optional[str] = Header(default=None),
):
    """게이트웨이 플러그인 → 세부 진행/아티팩트 수신.

    - node: 진행 1건 → (icon,label) 매핑 후 프로세스-로컬 큐에 적재(stream_agent 가 병합).
    - artifact: 답변 카드 재료(sql/result_id 등) → 보관했다가 done payload 에 병합.
    """
    if _PROGRESS_TOKEN and x_progress_token != _PROGRESS_TOKEN:
        raise HTTPException(status_code=401, detail="bad progress token")
    if body.artifact:
        cur = _artifacts.setdefault(body.thread_id, {})
        cur.update({k: v for k, v in body.artifact.items() if v not in (None, "", [], {})})
        # 스트리밍 중에도 코드/테이블을 먼저 띄우려면 artifact 를 라이브로 흘려야 한다.
        # fine 큐에 실어 stream_agent 가 즉시 프론트로 전달(해석 스트리밍보다 먼저 도착).
        get_fine_queue(body.thread_id).put_nowait({"event": "artifact", "artifact": dict(cur)})
    if body.node:
        icon, label = SQL_NODE_LABELS.get(body.node, _DEFAULT_STAGE)
        get_fine_queue(body.thread_id).put_nowait({
            "event": "stage", "node": body.node, "icon": icon, "label": label, "fine": True,
        })
    return {"ok": True}
