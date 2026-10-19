"""FastAPI 수신부 — 게이트웨이 플러그인이 보내는 SQL '세부 진행(fine)'을 받는다.

배경:
    Hermes 게이트웨이(별도 프로세스)에서 quality_plugin 이 sql_agent_graph 를 실행한다.
    그 내부 세부단계(키워드추출→SQL생성→검증→조회→분석)는 sql_agent_graph 의
    get_progress_queue(thread_id) 로 흐르지만, 그 큐는 **게이트웨이 프로세스**에만 있어
    FastAPI 가 직접 못 읽는다(프로세스 벽).

해법(2계층 진행 UI 중 fine):
    플러그인이 그 큐를 draining 해 이 엔드포인트로 HTTP POST 한다. 상관키는 thread_id
    (= Hermes run 의 session_id = FastAPI 의 thread_id). 여기서 node→(icon,label) 로
    매핑해 **프로세스-로컬 큐**에 넣으면, hermes_session_agent.stream_agent 가 coarse(세션
    SSE)와 병합해 프론트로 흘린다. (coarse=툴 경계, fine=이 채널)

주의: sql_agent_graph 를 분해해 하위 툴로 만들면 각 단계가 Hermes tool.started 로 나와
    이 사이드채널은 불필요해진다(그때 제거). 지금은 SQL 통짜라 필요.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Dict, Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

# thread_id -> fine 진행 이벤트 큐 (FastAPI 프로세스-로컬; stream_agent 와 같은 이벤트루프)
_fine_queues: Dict[str, "asyncio.Queue"] = {}

# thread_id -> {artifact_id: 아티팩트}  (답변 카드 재료: sql/result_id/keywords 등)
#
# 왜 2단인가 — 한 질문에 툴이 여러 번 불릴 수 있다
# ─────────────────────────────────────────────────────────────────────────────
# 예전엔 thread 당 dict 하나라 두 번째 SQL 툴의 sql/result_id 가 첫 번째를 **덮어썼다**
# (카드가 1개만 뜨고 앞의 결과는 사라짐). 이제 artifact_id 로 슬롯을 나눠 담고
# stream_agent 가 done payload 의 artifacts[] 배열로 넘긴다 → 카드가 개수만큼 렌더된다.
#
# artifact_id 는 8자리 hex 다(mcp_server._shared.make_ref). 에이전트가 후속 툴
# (analyze_result 등)에 그대로 옮겨 적는 핸들이기도 해서 짧게 잡았다.
# 삽입 순서 = 툴 호출 순서 = 화면 카드 순서(dict 는 순서를 보존한다).
_artifacts: Dict[str, Dict[str, dict]] = {}


def upsert_artifact(thread_id: str, artifact_id: str, patch: dict) -> dict:
    """artifact_id 슬롯에 값을 병합하고, 병합된 아티팩트(id 포함)를 돌려준다.

    빈 값(None/""/[]/{})은 무시한다 — 부분 갱신이 기존 값을 지우지 않게.
    """
    slot = _artifacts.setdefault(thread_id, {}).setdefault(artifact_id, {"id": artifact_id})
    slot.update({k: v for k, v in (patch or {}).items() if v not in (None, "", [], {})})
    slot["id"] = artifact_id
    return dict(slot)


def drop_artifact(thread_id: str, artifact_id: str) -> dict | None:
    """아티팩트 슬롯 하나를 없앤다. 지워진 내용을 돌려준다(없었으면 None).

    쓰임 — 에이전트가 "직전 조회가 잘못됐다"며 다시 조회한 경우(supersedes).
    버려진 시도의 카드가 남아 있으면 사용자가 **틀린 표를 읽을** 수 있어서,
    이미 화면에 그려진 것도 라이브로 걷어낸다(fine 큐에 removed 표식).

    현재 턴의 슬롯만 대상이다 — 지난 턴 것은 이미 메시지로 저장돼 있어 여기 없다.
    덕분에 "저장된 답변의 카드를 지워버리는" 사고가 구조적으로 안 난다.
    """
    slot = _artifacts.get(thread_id) or {}
    removed = slot.pop(artifact_id, None)
    if removed is not None:
        try:
            get_fine_queue(thread_id).put_nowait(
                {"event": "artifact", "artifact": {"id": artifact_id, "removed": True}}
            )
        except Exception as e:
            print(f"[fine] 카드 회수 전송 실패(무시) thread={thread_id!r} "
                  f"ref={artifact_id!r}: {e!r}", flush=True)
    return removed


def list_artifacts(thread_id: str) -> list[dict]:
    """현재 턴의 아티팩트 목록(호출 순서). 비파괴 — 조회용."""
    return [dict(v) for v in _artifacts.get(thread_id, {}).values()]


def pop_artifacts(thread_id: str) -> list[dict]:
    """턴 종료 시 아티팩트를 회수한다(호출 순서 배열)."""
    return [dict(v) for v in _artifacts.pop(thread_id, {}).values()]


def get_fine_queue(thread_id: str) -> "asyncio.Queue":
    q = _fine_queues.get(thread_id)
    if q is None:
        q = asyncio.Queue()
        _fine_queues[thread_id] = q
    return q


def has_live_stream(thread_id: str) -> bool:
    """그 대화의 화면 스트림이 지금 열려 있나 — 스트림(hermes_session_agent._fine)이 턴 시작에
    큐를 만들고 턴 끝에 drop_fine_queue 로 치운다. 큐가 없으면 받을 화면이 없다."""
    return bool(thread_id) and thread_id in _fine_queues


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
    # E-SPEC 도메인. SQL 그래프의 노드는 아니지만 진행표시 채널이 같아 표를 공유한다
    # (여기 없으면 _DEFAULT_STAGE 로 떨어져 단계가 전부 "데이터 조회 중" 으로 보인다).
    "espec_login":        ("key",          "E-SPEC 로그인 중"),
    "espec_line_scan":    ("search",       "라인 탐색 중"),
    "espec_fetch":        ("database",     "공정흐름도 조회 중"),
    # LOT 도메인(quality/lot). ROOT LOT ID 확정과 이력 조회를 한 단계로 묶는다 —
    # 앞 단계가 1초도 안 걸려 화면에 스치기만 하고, 사용자가 기다리는 건 뒤쪽이다.
    "lot_fetch":          ("manage_search", "LOT 품질이력 조회 중"),
}
_DEFAULT_STAGE = ("database", "데이터 조회 중")

# 선택적 공유 시크릿(폐쇄망이면 생략 가능). 설정 시 플러그인도 같은 값을 헤더로 보내야 한다.
_PROGRESS_TOKEN = os.getenv("QAI_PROGRESS_TOKEN", "")

router = APIRouter(prefix="/internal/hermes", tags=["hermes-fine-progress"])


class FineProgress(BaseModel):
    thread_id: str
    node: Optional[str] = None
    artifact: Optional[dict] = None   # 완료 시 1회: {"sql","result_id","keywords",...}
    # 아티팩트 슬롯 키(8자리 hex). 한 턴에 여러 툴이 결과를 되쏠 때 서로 안 덮어쓰게 한다.
    # 구버전 플러그인은 안 보내므로, 그 경우 result_id 에서 유도하거나 새로 만든다.
    artifact_id: Optional[str] = None


@router.post("/progress")
async def fine_progress(
    body: FineProgress,
    x_progress_token: Optional[str] = Header(default=None),
):
    """게이트웨이 플러그인 → 세부 진행/아티팩트 수신.

    - node: 진행 1건 → (icon,label) 매핑 후 프로세스-로컬 큐에 적재(stream_agent 가 병합).
    - artifact: 답변 카드 재료(sql/result_id 등) → 슬롯에 보관했다가 done payload 에 병합.
    """
    if _PROGRESS_TOKEN and x_progress_token != _PROGRESS_TOKEN:
        raise HTTPException(status_code=401, detail="bad progress token")
    if not has_live_stream(body.thread_id):
        # 턴이 끝난 뒤(또는 화면 없는 호출) 온 것 — 받을 곳이 없다. 받아 두면 큐·슬롯이
        # 아무도 안 치운 채 남고, 다음 턴 답변에 지난 카드가 붙는다.
        return {"ok": True, "dropped": "no live stream"}
    if body.artifact:
        from mcp_server._shared import make_ref
        aid = body.artifact_id or make_ref(body.artifact.get("result_id"))
        card = body.artifact.get("clarify")
        if isinstance(card, dict) and card.get("id"):
            _open_clarify(body.thread_id, aid, card)
        merged = upsert_artifact(body.thread_id, aid, body.artifact)
        # 스트리밍 중에도 코드/테이블을 먼저 띄우려면 artifact 를 라이브로 흘려야 한다.
        # fine 큐에 실어 stream_agent 가 즉시 프론트로 전달(해석 스트리밍보다 먼저 도착).
        # 프론트는 id 로 슬롯을 찾아 병합한다(카드 1장 = 아티팩트 1개).
        get_fine_queue(body.thread_id).put_nowait({"event": "artifact", "artifact": merged})
    if body.node:
        icon, label = SQL_NODE_LABELS.get(body.node, _DEFAULT_STAGE)
        get_fine_queue(body.thread_id).put_nowait({
            "event": "stage", "node": body.node, "icon": icon, "label": label, "fine": True,
        })
    return {"ok": True}


# ── 되묻기(clarify) ─────────────────────────────────────────────────────────────
#
# Hermes 의 clarify 툴은 "질문을 띄우고 답이 올 때까지 에이전트 스레드를 멈추는" 일을
# 플랫폼 콜백에 맡긴다. CLI 는 input(), 메신저 게이트웨이는 버튼으로 하는데 **API 서버는
# 콜백을 안 넣어서** 웹에서는 "Clarify tool is not available" 이 났다.
#
# 우리 콜백(.hermes/plugins/quality_plugin/clarify_bridge.py)은 게이트웨이 프로세스에서 돈다:
#   1. 질문을 카드로 되쏜다 — 아티팩트 슬롯 "clarify::{id}" (POST /progress, 위 핸들러)
#      → 여기서 대기 슬롯이 열린다(_open_clarify)
#   2. GET /clarify/{id} 로 답을 기다린다(롱폴링). 프로세스 벽 때문에 HTTP 다.
#   3. 사용자가 카드에서 고르거나 입력창에 치면 app_server 가 resolve_clarify 로 깨운다.
#
# 카드를 아티팩트로 싣는 이유: 실시간 전달·재접속 replay·done payload 영속이 표 카드와
# 같은 길로 공짜로 따라온다. 답하면 같은 슬롯을 고쳐 다시 흘린다(카드가 "답변함" 으로 바뀜).
#
# 정지·끼어들기·시간 초과 때는 cancel_clarifies 로 깨운다 — 안 그러면 에이전트 스레드가
# 답을 기다리며 정지 신호를 못 본다.

_CLARIFY_TTL_SEC = 2 * 3600          # 이보다 오래된 슬롯은 정리한다(기다리는 쪽이 이미 포기했다)
_clarify: Dict[str, dict] = {}       # clarify_id -> {thread_id, artifact_id, card, status, answer, event, created}


def _gc_clarify() -> None:
    cutoff = time.time() - _CLARIFY_TTL_SEC
    for cid in [k for k, v in _clarify.items() if v["created"] < cutoff]:
        _clarify.pop(cid, None)


def _open_clarify(thread_id: str, artifact_id: str, card: dict) -> dict:
    _gc_clarify()
    cid = str(card.get("id"))
    slot = _clarify.get(cid)
    if slot is None:
        slot = _clarify[cid] = {"thread_id": thread_id, "artifact_id": artifact_id,
                                "card": dict(card), "status": card.get("status") or "pending",
                                "answer": None, "event": asyncio.Event(), "created": time.time()}
    else:
        # 플러그인이 상태를 고쳐 보낸 경우(시간 초과 → expired)
        slot["card"].update(card)
        if card.get("status") and card["status"] != "pending" and slot["status"] == "pending":
            slot["status"] = card["status"]
            slot["event"].set()
    return slot


def _push_card(slot: dict) -> None:
    """슬롯 상태를 카드에 반영해 화면으로 다시 흘린다(턴이 끝났으면 슬롯이 없어 조용히 넘어간다)."""
    card = {**slot["card"], "status": slot["status"]}
    if slot["answer"] is not None:
        card["answer"] = slot["answer"]
    tid, aid = slot["thread_id"], slot["artifact_id"]
    if aid not in (_artifacts.get(tid) or {}):
        return
    merged = upsert_artifact(tid, aid, {"clarify": card})
    q = _fine_queues.get(tid)
    if q is not None:
        q.put_nowait({"event": "artifact", "artifact": merged})


def pending_clarify(thread_id: str) -> dict | None:
    """이 대화에서 답을 기다리는 질문(가장 최근 것). 없으면 None."""
    found = [v for v in _clarify.values() if v["thread_id"] == thread_id and v["status"] == "pending"]
    return max(found, key=lambda v: v["created"]) if found else None


def resolve_clarify(thread_id: str, clarify_id: str, answer: str) -> str:
    """사용자 답을 넣고 기다리는 콜백을 깨운다. 반환: 처리 후 상태
    ("answered" / 이미 끝난 상태 그대로 / "missing")."""
    slot = _clarify.get(clarify_id)
    if slot is None or slot["thread_id"] != thread_id:
        return "missing"
    if slot["status"] != "pending":
        return slot["status"]
    slot["status"] = "answered"
    slot["answer"] = answer
    slot["event"].set()
    _push_card(slot)
    return "answered"


def cancel_clarifies(thread_id: str, status: str = "cancelled") -> int:
    """이 대화의 기다리는 질문을 모두 끝낸다(정지·끼어들기). 깨운 개수."""
    n = 0
    for slot in list(_clarify.values()):
        if slot["thread_id"] == thread_id and slot["status"] == "pending":
            slot["status"] = status
            slot["event"].set()
            _push_card(slot)
            n += 1
    return n


@router.get("/clarify/{clarify_id}")
async def wait_clarify(
    clarify_id: str,
    thread_id: str = "",
    wait: float = 10.0,
    x_progress_token: Optional[str] = Header(default=None),
):
    """게이트웨이 콜백의 롱폴링 — 답이 오거나 wait 초가 지나면 돌아간다.

    짧게 끊어 묻는 이유: 콜백이 그 사이 에이전트의 정지 플래그를 볼 수 있어야 한다
    (정지는 cancel_clarifies 로도 깨우지만, 게이트웨이 단독 정지 경로까지 대비)."""
    if _PROGRESS_TOKEN and x_progress_token != _PROGRESS_TOKEN:
        raise HTTPException(status_code=401, detail="bad progress token")
    slot = _clarify.get(clarify_id)
    if slot is None:
        return {"status": "missing", "answer": None}
    if thread_id and slot["thread_id"] != thread_id:
        return {"status": "missing", "answer": None}
    if slot["status"] == "pending":
        try:
            await asyncio.wait_for(slot["event"].wait(), timeout=max(0.0, min(wait, 25.0)))
        except asyncio.TimeoutError:
            pass
    return {"status": slot["status"], "answer": slot["answer"]}
