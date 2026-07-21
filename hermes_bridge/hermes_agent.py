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

import asyncio
import json
import os
from typing import AsyncGenerator, List, Optional

import httpx

HERMES_API_URL = os.getenv("HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/")
HERMES_API_KEY = os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY", "")

# 401 디버깅용 — 값은 절대 안 남기고 길이/앞자리만. uvicorn 이 실제로 이 프로세스에서
# 어떤 키를 물고 있는지(파일 내용이 아니라 "지금 메모리에 로드된 값")를 기동 로그로 즉시 확인.
if HERMES_API_KEY:
    print(f"[hermes_agent] HERMES_API_URL={HERMES_API_URL}  "
          f"HERMES_API_KEY len={len(HERMES_API_KEY)} prefix={HERMES_API_KEY[:4]!r}", flush=True)
else:
    print("[hermes_agent] WARNING: HERMES_API_KEY / API_SERVER_KEY 가 비어 있습니다 "
          "(.env 를 못 찾았거나 로드 전에 import 된 상태일 수 있음)", flush=True)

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
          reasoning: Optional[list] = None, artifacts: Optional[dict] = None) -> dict:
    # detail 은 상태줄(AssistantStatus)에 그대로 뜨는 **짧은 문구**다. 답변 본문을 넣으면
    # 안 된다(답변은 message.content / insights 로 렌더된다). 안전하게 한 줄·길이 제한.
    detail_line = (detail or "").splitlines()[0][:80] if detail else ""
    payload = {"status": {"label": label, "detail": detail_line, "model": model or "gpt-oss"}}
    if usage:
        payload["usage"] = usage
    # 추론 누적본을 payload 에 실으면 app_server 가 메시지에 그대로 저장한다
    # → 새로고침/재접속 후에도 '추론 과정' 패널이 남는다(영속).
    if reasoning:
        payload["reasoning"] = reasoning
    # 답변은 **항상** insights 로 싣는다 → 기존 InsightCard(마크다운 카드)에 담긴다.
    # langgraph 의 모든 노드(일반응답·SQL·에러)가 insights=[answer] 를 넣는 것과 동일.
    # (insights 가 있으면 프론트가 answer-group 카드를 렌더 → 인사말/일반답변도 카드로 뜸)
    if answer:
        payload["insights"] = [answer]
    # 툴이 되쏜 카드 재료가 있으면 SqlCard/TablesCard 재료도 함께
    # (result_id: get_lot_info/cpk/spc/SQL 공통 → TablesCard 풀스크린 렌더).
    if artifacts:
        for k in ("sql", "result_id", "tabs", "keywords", "log_file_path"):
            if artifacts.get(k):
                payload[k] = artifacts[k]
    return {"event": "done", "answer": answer, "payload": payload, "last_node": last_node}


def _dedup_reasoning(parts: List[str], answer: str) -> List[str]:
    """최종 답변과 중복인 '추론' 조각 제거.

    Hermes(conversation_loop)는 reasoning.available 을 content 가 있는 **모든** assistant
    메시지에 대해 발화한다 — 최종 답변 텍스트도 500자 컷으로 한 번 더 온다. 그대로 두면
    추론 패널에 답변이 복제되어 보이므로, 답변의 앞부분과 일치하는 조각은 걷어낸다.
    """
    if not parts:
        return parts
    a = (answer or "").strip()
    out = []
    for p in parts:
        ps = (p or "").strip()
        if ps and a and (a.startswith(ps[:400]) or ps.startswith(a[:400])):
            continue  # 답변 중복분
        out.append(p)
    return out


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
    if thread_id:
        # 상관키: 이 session_id 로 quality_plugin 이 SQL 세부 진행(fine)을 FastAPI 로 되쏜다
        # (fine_progress.py 수신 → 같은 thread_id 큐 → 아래 _fine 태스크가 병합).
        body["session_id"] = thread_id

    # 코루틴 간 공유 상태(제너레이터 본체 ↔ coarse 태스크).
    state = {"answer": "", "answer_stream": "", "reasoning_stream": "", "usage": {}, "errored": None}
    reasoning_parts: List[str] = []
    artifacts: dict = {}              # 툴이 되쏜 답변 카드 재료(sql/result_id 등)
    last_node_box = {"v": None}
    # 진단: reasoning.delta 와 message.delta 중 뭐가 먼저 오는지(순서 규명용).
    _ord = {"n": 0, "reasoning_at": None, "answer_at": None}
    _SENTINEL = object()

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

            merged: "asyncio.Queue" = asyncio.Queue()

            async def _coarse() -> None:
                """Hermes Run SSE(툴 경계·추론·완료)를 merged 로 흘린다."""
                try:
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
                                    last_node_box["v"] = tool or last_node_box["v"]
                                    await merged.put({"event": "stage", "node": tool,
                                                      "icon": icon, "label": label})
                                elif etype == "message.delta":
                                    # 답변 토큰(한 글자~단어씩) — 실시간 스트리밍용.
                                    # 프론트가 자라나는 답변으로 렌더 → 터미널 같은 속도감.
                                    delta = evt.get("delta")
                                    if delta:
                                        _ord["n"] += 1
                                        if _ord["answer_at"] is None:
                                            _ord["answer_at"] = _ord["n"]
                                            _think = "<think" in delta or "reasoning" in delta.lower()
                                            print(f"[ORDER] first message.delta @seq {_ord['n']} "
                                                  f"has_think_tag={_think} preview={delta[:40]!r}", flush=True)
                                        state["answer_stream"] += delta
                                        await merged.put({"event": "token", "delta": delta})
                                elif etype == "reasoning.delta":
                                    # 진짜 추론(chain-of-thought) 델타 — reasoning_stream_patch 가
                                    # 게이트웨이에서 흘려준다. 실시간으로 패널에 누적.
                                    delta = evt.get("text") or ""
                                    if delta:
                                        _ord["n"] += 1
                                        if _ord["reasoning_at"] is None:
                                            _ord["reasoning_at"] = _ord["n"]
                                            print(f"[ORDER] first reasoning.delta @seq {_ord['n']} "
                                                  f"preview={delta[:40]!r}", flush=True)
                                        state["reasoning_stream"] += delta
                                        await merged.put({"event": "reasoning", "delta": delta})
                                elif etype == "reasoning.available":
                                    # 이건 '보이는 content'(주로 최종 답변)라 패널 본문으론 안 쓴다
                                    # (진짜 추론은 reasoning.delta). 진행 pill 만 '추론 중' 으로.
                                    await merged.put({"event": "stage", "node": "agent",
                                                      "icon": _REASON_STAGE[0], "label": _REASON_STAGE[1]})
                                elif etype == "run.completed":
                                    state["answer"] = evt.get("output", "") or state["answer"]
                                    state["usage"] = evt.get("usage", {}) or state["usage"]
                                elif etype == "run.failed":
                                    state["errored"] = evt.get("error", "agent run failed")
                                elif etype == "run.cancelled":
                                    state["errored"] = state["errored"] or "취소됨"
                finally:
                    await merged.put(_SENTINEL)

            async def _fine() -> None:
                """게이트웨이가 되쏜 SQL 세부 진행(fine_progress 큐)을 merged 로 합류."""
                if not thread_id:
                    return
                try:
                    from hermes_bridge.fine_progress import get_fine_queue
                except Exception:
                    return
                q = get_fine_queue(thread_id)
                try:
                    while True:
                        item = await q.get()
                        if item:
                            await merged.put(item)  # 이미 {event:stage,icon,label} 로 매핑돼 옴
                except asyncio.CancelledError:
                    pass

            coarse_task = asyncio.create_task(_coarse())
            fine_task = asyncio.create_task(_fine())

            # 시작 즉시 '질문 분석 중' 한 컷.
            yield {"event": "stage", "node": "agent",
                   "icon": _ANALYZE_STAGE[0], "label": _ANALYZE_STAGE[1]}
            try:
                while True:
                    item = await merged.get()
                    if item is _SENTINEL:      # coarse 종료 = run 완료 → 병합 종료
                        break
                    yield item
            finally:
                for t in (coarse_task, fine_task):
                    t.cancel()
                await asyncio.gather(coarse_task, fine_task, return_exceptions=True)
                if thread_id:
                    try:
                        from hermes_bridge.fine_progress import drop_fine_queue, pop_artifacts
                        artifacts = pop_artifacts(thread_id)  # drop 전에 회수(드롭이 함께 지움)
                        drop_fine_queue(thread_id)
                        print(f"[hermes_agent] done thread={thread_id} "
                              f"artifact_keys={sorted(artifacts.keys())} "
                              f"| ORDER reasoning_first_seq={_ord['reasoning_at']} "
                              f"answer_first_seq={_ord['answer_at']} "
                              f"reasoning_len={len(state['reasoning_stream'])}", flush=True)
                    except Exception:
                        pass
    except httpx.HTTPError as e:
        yield _done(f"Hermes 연결 오류: {e}", label="Q:AI · Error",
                    detail=str(e), model=model, last_node=last_node_box["v"])
        return

    if state["errored"]:
        yield _done(f"AI 응답 오류: {state['errored']}", label="Q:AI · Error",
                    detail=str(state["errored"]), model=model, last_node=last_node_box["v"])
        return

    # run.completed 의 output 이 정답. 비었으면 스트리밍으로 모은 토큰으로 폴백.
    answer = state["answer"] or state["answer_stream"] or "분석 완료"
    # 추론 패널 영속본: reasoning.delta 로 실시간 누적한 진짜 CoT.
    # (구식 reasoning.available 누적본이 있으면 폴백으로만 사용 — 답변 중복분은 제거)
    reasoning_final = None
    if state["reasoning_stream"].strip():
        reasoning_final = [state["reasoning_stream"]]
    elif reasoning_parts:
        reasoning_final = _dedup_reasoning(reasoning_parts, answer) or None
    # 상태줄 문구(짧게) — 답변 본문 아님. 카드가 있으면 "데이터 응답", 아니면 "일반 응답".
    status_detail = "데이터 응답" if (artifacts.get("sql") or artifacts.get("result_id")) else "일반 응답"
    yield _done(answer, label="Q:AI · Hermes", detail=status_detail,
                model=model, last_node=last_node_box["v"], usage=state["usage"],
                reasoning=reasoning_final, artifacts=artifacts)
