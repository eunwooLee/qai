"""hermes_context — 세션 맥락 재수집(읽기 전용).

session_id를 잃었거나 새 컨텍스트에서 대화를 재개할 때, 호출자 LLM이
"그 세션에서 무엇을 나눴고 어떤 결과가 있었는지"를 한 번에 회수한다.

소스는 둘이다(04 §1.1):
    1차  GET /api/sessions/{id}/messages — 게이트웨이 전사(터 순서·역할 보존)
    2차  qai_reference/sessions/{id}.json — 참조체인 폴백(게이트웨이가 세션을
        이미 지웠거나 연결이 안 될 때 질문 프리뷰라도 회수)

읽기 전용이라 세션 락을 잡지 않는다 — 진행 중인 ask 턴과 겹쳐도 부분
전사를 읽을 뿐이고, 게이트웨이가 순차 처리하므로 무결성 영향이 없다.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Optional

import httpx

from .ask import _api_url, _extract_result_ids, _headers, _to_ref8
# ask.py 상단 주석과 같은 이유 — 지역 import 로는 fastmcp 가 애노테이션을 해석 못 한다.
from fastmcp import Context

__all__ = ["context", "register"]

_SESSION_INDEX_DIR = Path(__file__).resolve().parents[1] / "qai_reference" / "sessions"

_TURN_CHARS = 300


def _turn_summary(messages) -> list:
    """전사 → {role, content_summary} 목록. 공백 접합 + 300자 절단."""
    turns = []
    for m in (messages if isinstance(messages, list) else []):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        content = m.get("content")
        if not role or not isinstance(content, str) or not content.strip():
            continue
        turns.append({"role": role,
                      "content_summary": " ".join(content.split())[:_TURN_CHARS]})
    return turns


def _refs_from_index(session_id: str) -> list:
    """qai_reference/sessions/{id}.json → [{reference_id, created_at, user_message}].

    reference_store 는 temp+os.replace 로 원자 기록하므로 락 없이 읽어도
    찢어진 JSON 을 읽지 않는다. 파일이 없거나 깨졌으면 [](조용히).
    """
    path = _SESSION_INDEX_DIR / f"{session_id}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(payload, dict):
        return []
    refs = []
    for item in payload.get("references", []):
        if isinstance(item, dict) and item.get("reference_id"):
            refs.append({"reference_id": str(item["reference_id"]),
                         "created_at": str(item.get("created_at", "")),
                         "user_message": str(item.get("user_message", ""))})
    return refs


def _result(status: str, session_id: str, turns: list, refs: list,
            data_refs: list, warnings: list) -> dict:
    return {"status": status, "session_id": session_id, "turns": turns,
            "refs": refs, "data_refs": data_refs, "warnings": warnings}


async def context(*, session_id: str, limit: int = 500,
                  timeout_s: int = 30, ctx=None) -> dict:
    """세션의 대화 맥락과 결과 참조를 회수한다. 반환 스키마는 04 §1.1."""
    session_id = (session_id or "").strip()
    warnings: list[str] = []
    if not session_id:
        return _result("error", "", [], [], [], ["session_id가 비어 있다"])
    # 남의 세션(웹 대화 포함)을 읽지 못하게 — 형식과 주인을 본다(owner.py).
    from .owner import access_problem, bad_session_id
    problem = bad_session_id(session_id)
    if not problem:
        try:
            problem = await asyncio.to_thread(access_problem, session_id, claim=False)
        except Exception as e:                                    # noqa: BLE001
            problem = f"세션 주인 확인 실패({type(e).__name__}: {e}) — 잠시 뒤 다시 시도"
    if problem:
        return _result("error", session_id, [], [], [], [problem])
    try:
        limit = max(1, min(500, int(limit)))
    except (TypeError, ValueError):
        limit = 500

    turns: list = []
    data_refs: list = []
    gateway_ok = False
    try:
        async with httpx.AsyncClient(timeout=float(timeout_s or 30),
                                     trust_env=False) as client:
            r = await client.get(f"{_api_url()}/api/sessions/{session_id}/messages",
                                 headers=_headers(), params={"limit": limit})
        if r.status_code == 404:
            warnings.append("게이트웨이에 해당 세션이 없다(404) — 참조체인 폴백만 반환한다")
        elif r.status_code >= 400:
            warnings.append(f"전사 조회 실패 {r.status_code}: {r.text[:200]}")
        else:
            gateway_ok = True
            # 실측: 게이트웨이 응답은 {"object":"list","data":[...]} — 키는 data.
            # run.completed 전사와 형태만 다른 같은 엔드포인트 계열이라 messages 도 폴백으로 받는다.
            payload = r.json() or {}
            msgs = payload.get("data") if isinstance(payload, dict) else None
            if msgs is None:
                msgs = payload.get("messages") if isinstance(payload, dict) else None
            turns = _turn_summary(msgs)
            refs8 = []
            for rid in _extract_result_ids(msgs):
                ref = _to_ref8(rid)
                if ref and ref not in refs8:
                    refs8.append(ref)
            data_refs = refs8
    except httpx.HTTPError as e:
        warnings.append(f"게이트웨이 연결 오류: {e}")

    refs = _refs_from_index(session_id)
    if not gateway_ok and not refs:
        return _result("error", session_id, [], [], [], warnings)
    return _result("ok" if gateway_ok else "partial", session_id,
                   turns, refs, data_refs, warnings)


def register(server) -> None:
    """fastmcp 서버에 hermes_context 를 등록한다 — mcp_server.build_hermes_server() 이 호출."""

    @server.tool(
        name="hermes_context",
        description=(
            "hermes_ask로 진행한 세션의 대화 맥락을 읽기 전용으로 회수한다. "
            "session_id는 있지만 이전 대화 내용을 잃었을 때(컨텍스트 압축 후, 새 대화 시작) "
            "turns(역할별 발화 요약)·refs(질문 단위 참조체인)·data_refs(결과 표 핸들)를 "
            "돌려받아 후속 질문을 이어갈 수 있다. 대화가 게이트웨이에서 지워졌으면 "
            "참조체인만으로 partial 상태로 반환한다."
        ),
    )
    async def hermes_context(
        session_id: str,
        limit: int = 500,
        timeout_s: int = 30,
        ctx: Context = None,
    ) -> dict:
        return await context(session_id=session_id, limit=limit,
                             timeout_s=timeout_s, ctx=ctx)
