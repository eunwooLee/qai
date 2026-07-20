"""Hermes 기반 stream_agent — langgraph_agent.stream_agent 의 드롭인 대체.

app_server.py 의 producer 는 async 제너레이터가 다음 계약으로 이벤트를 yield 한다고 가정한다:
    {"event": "stage", "node", "icon", "label"}   ← 진행표시(프론트 PendingMessage)
    {"event": "done",  "answer", "payload", "last_node"}  ← 최종(1회)

이 파일은 **동일한 계약**을 그대로 지키되 내부를 Hermes 게이트웨이 Run API 로 구현한다.
→ thread 저장 / reconnect / 프론트 전부 수정 없이 재사용. AGENT_BACKEND=hermes 로 스왑.

Hermes 게이트웨이(0.18.2) 이벤트 필드 — 실제 소스(gateway/platforms/api_server.py)로 검증:
    tool.started        {"event","run_id","tool","preview"}
    tool.completed      {"event","run_id","tool","duration","error"}
    reasoning.available {"event","run_id","text"}
    run.completed       {"event","run_id","output","usage"}     ← 최종 답변은 output
    run.failed          {"event","run_id","error"}
  /v1/runs/{id}/events 프레이밍: `data: {json.dumps(event)}\n\n` (완료 시 None 센티넬로 종료)

환경변수:
    HERMES_API_URL   기본 http://127.0.0.1:8642
    HERMES_API_KEY   = 게이트웨이 API_SERVER_KEY (Bearer)
"""

from __future__ import annotations

import json
import os
from typing import AsyncGenerator, List, Optional

import httpx

HERMES_API_URL = os.getenv("HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/")
HERMES_API_KEY = os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY", "")

# Hermes 툴 이름 → (material-symbol 아이콘, 한글 라벨).
# 기존 langgraph_agent.NODE_LABELS 톤에 맞춰 프론트에서 동일하게 보이도록 한다.
_TOOL_STAGE = {
    "query_quality_data":       ("database",             "데이터 조회 중"),
    "get_lot_info":             ("inventory_2",          "LOT 이력 조회 중"),
    "cpk_ppk_calculation":      ("rule",                 "공정능력(Cpk/Ppk) 계산 중"),
    "spc_grade_item":           ("tune",                 "SPC 등급 조회 중"),
    "spc_integrated_setting":   ("tune",                 "SPC 설정 조회 중"),
    "audit_alarm":              ("notifications_active",  "알람 이력 조회 중"),
    "search_quality_documents": ("auto_stories",         "문서 검색 중"),
    "qai_calculator":           ("calculate",            "계산 중"),
}
_DEFAULT_TOOL_STAGE = ("build", "Tool 실행 중")
_ANALYZE_STAGE = ("psychology", "질문 분석 중")
_REASON_STAGE = ("psychology", "LLM 추론 중")


def _headers() -> dict:
    return {"Authorization": f"Bearer {HERMES_API_KEY}", "Content-Type": "application/json"}


def _to_conversation_history(history) -> List[dict]:
    """qai thread messages → Hermes conversation_history [{role,content}].

    멀티유저 안전 패턴(plan): 대화이력은 FastAPI/DB 가 관리하고 매 요청 주입한다
    (Hermes 자체 메모리 OFF → 세션 간 교차오염 회피).
    """
    out: List[dict] = []
    for m in history or []:
        role = m.get("role") if isinstance(m, dict) else None
        content = m.get("content") if isinstance(m, dict) else None
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            out.append({"role": role, "content": content})
    return out


def _parse_sse_data(block: str) -> Optional[dict]:
    """SSE 블록에서 `data:` 라인의 JSON 을 파싱. keepalive(`: ...`)/빈 블록은 None."""
    data_line = None
    for line in block.split("\n"):
        if line.startswith("data:"):
            data_line = line[5:].strip()
    if not data_line:
        return None
    try:
        return json.loads(data_line)
    except Exception:
        return None


def _done(answer: str, *, label: str, detail: str, model: Optional[str],
          last_node: Optional[str], usage: Optional[dict] = None,
          reasoning: Optional[list] = None) -> dict:
    payload = {"status": {"label": label, "detail": detail[:200], "model": model or "gpt-oss"}}
    if usage:
        payload["usage"] = usage
    # 추론 누적본을 payload 에 실으면 app_server 가 메시지에 그대로 저장한다
    # → 새로고침/재접속 후에도 '추론 과정' 패널이 남는다(영속).
    if reasoning:
        payload["reasoning"] = reasoning
    return {"event": "done", "answer": answer, "payload": payload, "last_node": last_node}


async def stream_agent(
    content: str,
    model: Optional[str] = None,
    history=None,
    thread_id: Optional[str] = None,
) -> AsyncGenerator[dict, None]:
    """Hermes 게이트웨이로 한 run 을 돌리며 진행 stage → 최종 done 을 yield."""
    body: dict = {"input": content}
    ch = _to_conversation_history(history)
    if ch:
        body["conversation_history"] = ch

    last_node: Optional[str] = None
    answer = ""
    usage: dict = {}
    errored: Optional[str] = None
    reasoning_parts: List[str] = []   # 추론 텍스트 누적(패널 영속용)

    try:
        async with httpx.AsyncClient(timeout=None) as client:
            r = await client.post(f"{HERMES_API_URL}/v1/runs", headers=_headers(), json=body)
            if r.status_code >= 400:
                yield _done(
                    f"AI 응답 오류: Hermes /v1/runs {r.status_code}",
                    label="Q:AI · Error", detail=r.text or str(r.status_code),
                    model=model, last_node=None,
                )
                return
            run_id = r.json().get("run_id")
            if not run_id:
                yield _done("AI 응답 오류: run_id 없음", label="Q:AI · Error",
                            detail=r.text, model=model, last_node=None)
                return

            # 시작 즉시 '질문 분석 중' 한 컷 (기존 recall_router 톤).
            yield {"event": "stage", "node": "agent",
                   "icon": _ANALYZE_STAGE[0], "label": _ANALYZE_STAGE[1]}

            async with client.stream(
                "GET", f"{HERMES_API_URL}/v1/runs/{run_id}/events", headers=_headers()
            ) as resp:
                buffer = ""
                async for chunk in resp.aiter_text():
                    buffer += chunk
                    while "\n\n" in buffer:
                        block, buffer = buffer.split("\n\n", 1)
                        evt = _parse_sse_data(block)
                        if not evt:
                            continue
                        etype = evt.get("event")
                        if etype == "tool.started":
                            tool = evt.get("tool") or ""
                            icon, label = _TOOL_STAGE.get(tool, _DEFAULT_TOOL_STAGE)
                            last_node = tool or last_node
                            yield {"event": "stage", "node": tool, "icon": icon, "label": label}
                        elif etype == "reasoning.available":
                            text = (evt.get("text") or "").strip()
                            # 진행 pill 은 '추론 중' 으로 갱신하고,
                            # 실제 추론 본문은 별도 reasoning 이벤트로 흘려 패널에 쌓는다.
                            yield {"event": "stage", "node": "agent",
                                   "icon": _REASON_STAGE[0], "label": _REASON_STAGE[1]}
                            if text:
                                reasoning_parts.append(text)
                                yield {"event": "reasoning",
                                       "index": len(reasoning_parts) - 1, "text": text}
                        elif etype == "run.completed":
                            answer = evt.get("output", "") or answer
                            usage = evt.get("usage", {}) or usage
                        elif etype == "run.failed":
                            errored = evt.get("error", "agent run failed")
                        elif etype == "run.cancelled":
                            errored = errored or "취소됨"
    except httpx.HTTPError as e:
        yield _done(f"Hermes 연결 오류: {e}", label="Q:AI · Error",
                    detail=str(e), model=model, last_node=last_node)
        return

    if errored:
        yield _done(f"AI 응답 오류: {errored}", label="Q:AI · Error",
                    detail=str(errored), model=model, last_node=last_node)
        return

    answer = answer or "분석 완료"
    yield _done(answer, label="Q:AI · Hermes", detail=answer,
                model=model, last_node=last_node, usage=usage,
                reasoning=reasoning_parts or None)
