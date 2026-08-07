"""Hermes **세션-네이티브** stream_agent — langgraph_agent.stream_agent 의 드롭인 대체 (A1).

hermes_agent.py(/v1/runs, stateless)와 **출력 계약은 100% 동일**하되, 백엔드를 Hermes 의
세션 엔드포인트로 바꾼 버전이다. 프론트/producer 는 손대지 않는다(AGENT_BACKEND=hermes_session).

왜 세션인가 (A1)
────────────────────────────────────────────────────────────────────────────
- /v1/runs 는 stateless → 매 요청 conversation_history 를 우리가 통째로 주입해야 함.
- 세션(/api/sessions/{id}/chat/stream)은 Hermes 가 SessionDB 로 대화이력을 **직접 관리** →
  멀티턴/재질문이 Hermes 기본 machinery 로 처리되고, 뒤에 A2(멀티모델 턴 전환)로 확장 가능.

세션 경로 이벤트 스키마 — 실제 소스(gateway/platforms/api_server._handle_session_chat_stream)로 확인:
    run.started            {"user_message":{...}}
    message.started        {"message":{"id","role"}}
    assistant.delta        {"message_id","delta"}          ← 답변 토큰(=/v1/runs 의 message.delta)
    tool.progress          {"message_id","tool_name","delta"}  ← 추론(reasoning.available 을 여기로)
    tool.started           {"message_id","tool_name","preview","args"}
    tool.completed         {"message_id","tool_name",...}
    assistant.completed    {"content", ...}                ← 최종 답변 본문
    run.completed          {"messages"(턴 전사),"usage"}
    error                  {"message"}
    done                   {}                              ← 종료 센티넬
  프레이밍: `data: {json}\n\n` (SSE). chat/stream 은 **POST 1회로 바로 스트리밍**(runs 처럼
  POST 후 별도 GET /events 아님).

주의(실측 #2): reasoning 토큰단위 실시간 여부는 tool.progress 가 증분이냐 완결본이냐에 달림.
  이 파서는 **둘 다 안전**하다(증분이면 조각들이 누적, 완결본이면 한 조각). PoC 로 확정.

환경변수:
    HERMES_API_URL   기본 http://127.0.0.1:8642
    HERMES_API_KEY   = 게이트웨이 API_SERVER_KEY (Bearer)
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from typing import AsyncGenerator, Optional

import httpx

# hermes_agent 의 검증된 헬퍼/상수 재사용(중복 정의 방지).
from hermes_bridge.hermes_agent import (
    HERMES_API_URL,
    HERMES_API_KEY,
    _TOOL_STAGE,
    _DEFAULT_TOOL_STAGE,
    _ANALYZE_STAGE,
    _REASON_STAGE,
    _KOREAN_RESPONSE_INSTRUCTION,
    _headers,
    _done,
    _dedup_reasoning,
)


# 프론트/앱이 보내는 모델 표기(대소문자·공백 제각각)를 config 의 model_routes alias 로
# 정규화한다. 매칭되는 route 가 게이트웨이에 없으면(=아직 미설정) 게이트웨이가 무시하고
# 기본 모델로 답하므로, 값이 뭐든 보내도 안전하다(A2 config 전에도 무해).
_MODEL_ALIAS = {
    "gpt-oss": "gpt-oss", "gpt_oss": "gpt-oss", "gptoss": "gpt-oss",
    "gausso4": "gausso4", "gausso4.1": "gausso4", "gausso4-1": "gausso4", "gauss": "gausso4",
}


def _model_alias(model: Optional[str]) -> Optional[str]:
    if not model or not isinstance(model, str) or not model.strip():
        return None
    key = model.strip().lower().replace(" ", "-")
    return _MODEL_ALIAS.get(key, key)


# ── 도메인 그라운딩 (langgraph_agent 에 있던 것을 세션 경로로 이식) ────────────
# 기존 LangGraph 경로는 앞단에서 도메인 용어·개념(domain_overview)과 값 해석 규칙
# (common_context)을 프롬프트에 주입하고, 질문 자체에도 용어집 매핑(apply_grounding)을
# 적용했다. 세션 경로(A1)엔 이게 빠져 있어 "스노우 제품" 같은 사내 용어를 못 알아듣거나
# 코드값을 지어내는 문제가 있었다. 여기서 동일하게 주입한다.
#
# 여기 넣는 것은 **매 질문에 필요한 것만**이다. 사용법·데이터 안내(capabilities,
# guide.md+data.md ≈4KB)는 "뭘 할 수 있어?" 류 메타 질문에만 필요하므로 매 턴 붙이지
# 않고 qai-capabilities 스킬로 뺐다(Hermes progressive disclosure — 필요할 때만 로드).
# 반면 도메인 용어·개념은 질문 해석의 전제라 스킬로 빼면 순환 문제가 생겨(도메인을
# 몰라야 도메인이 필요한지 판단) 여기서 매 턴 준다. ≈800토큰.


def _thread_id_instruction(thread_id: str) -> str:
    """MCP 툴에 상관키(thread_id)를 넘기게 하는 지시문.

    왜 프롬프트로 주는가
    ───────────────────────────────────────────────────────────────────────────
    MCP 툴은 **선언한 파라미터만** 받고, Hermes 는 MCP 서버로 세션 정보를 보내지 않는다
    (tools/mcp_tool.py 확인 — config 의 정적 headers + protocol version 만 전송).
    반면 게이트웨이 내장 플러그인은 kwargs['session_id'] 로 이 값을 공짜로 받았다.
    → MCP 경로에서는 에이전트가 파라미터로 채워주는 수밖에 없어, 여기서 값을 알려준다.

    이 값이 없으면 조회 자체는 되지만 **진행 표시와 결과 표/SQL 카드가 화면에 안 뜬다**
    (app_server 가 thread_id 로 아티팩트를 해당 대화에 매칭하기 때문).
    """
    return (
        "[대화 ID — 도구 호출 시 필수]\n"
        f"현재 대화 ID: {thread_id}\n"
        "데이터 조회 도구에 thread_id 파라미터가 있으면 **반드시 위 값을 그대로** 전달한다.\n"
        "이 값이 있어야 조회 진행 상황과 결과 표가 사용자 화면에 표시된다.\n"
        "값을 지어내거나 바꾸지 않는다. 사용자에게 이 ID 를 언급하지도 않는다."
    )


# 결과 손잡이(ref) 사용법. 조회 툴이 표를 파일로 저장하고 요약만 돌려주므로,
# 표 자체를 더 봐야 하는 후속 질문은 analyze_result 로 다시 열어야 답할 수 있다.
# 매 턴 들어가는 문구라 짧게 유지한다.
_RESULT_REF_INSTRUCTION = (
    "[결과 손잡이(ref)]\n"
    "조회 도구는 결과를 파일로 저장하고 8자리 ref 를 돌려준다(표 전체는 반환하지 않는다).\n"
    "저장된 표를 더 들여다봐야 하면 analyze_result 에 그 ref 를 **글자 그대로** 전달한다.\n"
    "결과가 여러 개면 각 결과의 title 을 보고 알맞은 ref 를 고른다. ref 를 지어내지 않는다.\n"
    "조회가 **잘못돼서 다시 조회**하는 경우에는 supersedes 에 그 잘못된 조회의 ref 를 넣는다 "
    "(버려진 표가 화면에 남지 않게). 서로 다른 것을 조회할 때는 넣지 않는다 — 둘 다 보여야 한다.\n"
    "사용자에게 ref 값을 노출하지 않는다."
)


def _domain_system_prompt(thread_id: Optional[str] = None) -> str:
    """한국어 지침 + 값 해석 규칙 + 도메인 배경지식(+대화 ID)을 합쳐 반환.

    도메인 파일이 없거나 import 가 실패해도 한국어 지침만으로 안전하게 동작한다
    (그라운딩은 '있으면 더 좋은' 부가 정보이지 필수 의존성이 아니다).
    """
    parts = [_KOREAN_RESPONSE_INSTRUCTION]
    try:
        from qai_utils.domain_context import common_context, domain_overview
        for fn in (common_context, domain_overview):
            try:
                text = (fn() or "").strip()
            except Exception:
                text = ""
            if text:
                parts.append(text)
    except Exception:
        pass  # 도메인 컨텍스트 없이도 동작
    if thread_id:
        parts.append(_thread_id_instruction(thread_id))
    parts.append(_RESULT_REF_INSTRUCTION)
    return "\n\n".join(parts)


def _ground_question(text: str) -> str:
    """질문에 용어집 매핑을 적용한다(예: "스노우 제품" → "SNOW(스노우) 제품").
    LLM 없이 코드로 확정 처리하므로 정확·무비용. 실패 시 원문 그대로."""
    try:
        from qai_utils.domain_context import apply_grounding
        return apply_grounding(text) or text
    except Exception:
        return text


def _parse_sse_block(block: str) -> Optional[dict]:
    """SSE 블록에서 data: JSON 파싱. event: 라인이 따로 있으면 data 에 병합.

    세션 스트림은 payload.event 로 종류를 실어주지만(_event_payload), 방어적으로
    `event:` 라인도 함께 읽어 data 에 없으면 채운다. keepalive(`: ...`)/빈 블록 → None.
    """
    event_name = None
    data_line = None
    for line in block.split("\n"):
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_line = line[5:].strip()
    if not data_line:
        return None
    try:
        data = json.loads(data_line)
    except Exception:
        return None
    if isinstance(data, dict) and not data.get("event") and event_name:
        data["event"] = event_name
    return data


async def _ensure_session(client: httpx.AsyncClient, session_id: str,
                          model: Optional[str]) -> Optional[str]:
    """세션이 없으면 생성. 있으면(409) 그대로 재사용 → 멀티턴 이력이 이어진다.

    반환: 에러 메시지(문자열) 또는 None(성공).
    """
    body: dict = {"id": session_id}
    if model:
        body["model"] = model
    try:
        r = await client.post(f"{HERMES_API_URL}/api/sessions", headers=_headers(),
                              json=body, timeout=30)
    except httpx.HTTPError as e:
        return f"세션 생성 연결 오류: {e}"
    if r.status_code == 409:
        return None  # 이미 존재 = 정상(같은 thread 의 다음 턴)
    if r.status_code >= 400:
        return f"세션 생성 실패 {r.status_code}: {r.text[:200]}"
    return None


async def stream_agent(
    content: str,
    model: Optional[str] = None,
    history=None,
    thread_id: Optional[str] = None,
) -> AsyncGenerator[dict, None]:
    """Hermes 세션으로 한 턴을 돌리며 진행 stage/token/reasoning → 최종 done 을 yield.

    출력 계약은 hermes_agent.stream_agent 와 동일(프론트 무변경):
        {"event":"stage",  "node","icon","label"}
        {"event":"token",  "delta"}
        {"event":"reasoning","delta"}
        {"event":"done",   "answer","payload","last_node"}
    """
    # 세션 id = thread_id (상관키). fine_progress(quality_plugin) 도 이 값으로 되쏜다.
    session_id = thread_id or f"qai_{int(time.time())}_{uuid.uuid4().hex[:8]}"

    # 답변 언어 고정 + 도메인 그라운딩은 ephemeral system_message 로 준다
    # (대화이력 DB 를 오염시키지 않으면서 매 턴 확실히 적용된다).
    # history 는 세션이 native 로 관리하므로 여기서 주입하지 않는다(A1 의 핵심).
    # 질문 자체에도 용어집 매핑을 적용해 사내 용어를 코드와 함께 전달한다.
    body: dict = {"message": _ground_question(content),
                  "system_message": _domain_system_prompt(session_id)}
    # 멀티모델(A2): 선택 모델을 model_routes alias 로 실어보낸다. model_route_patch 가
    # 세션 경로에서 이 값을 route 로 주입한다(미설정이면 게이트웨이가 무시 → 기본 모델).
    alias = _model_alias(model)
    if alias:
        body["model"] = alias

    state = {"answer": "", "answer_stream": "", "reasoning_stream": "", "usage": {}, "errored": None}
    reasoning_parts: list = []          # tool.progress 완결본 폴백용
    artifacts: list = []                # 툴이 되쏜 답변 카드 재료(툴 호출당 1개)
    last_node_box = {"v": None}
    _SENTINEL = object()

    try:
        async with httpx.AsyncClient(timeout=None) as client:
            err = await _ensure_session(client, session_id, model)
            if err:
                yield _done(f"AI 응답 오류: {err}", label="Q:AI · Error",
                            detail=err, model=model, last_node=None)
                return

            merged: "asyncio.Queue" = asyncio.Queue()

            async def _coarse() -> None:
                """세션 chat/stream(POST) SSE 를 파싱해 merged 로 흘린다."""
                try:
                    async with client.stream(
                        "POST", f"{HERMES_API_URL}/api/sessions/{session_id}/chat/stream",
                        headers=_headers(), json=body,
                    ) as resp:
                        if resp.status_code >= 400:
                            txt = (await resp.aread()).decode("utf-8", "replace")
                            state["errored"] = f"chat/stream {resp.status_code}: {txt[:200]}"
                            return
                        buffer = ""
                        async for chunk in resp.aiter_text():
                            buffer += chunk
                            while "\n\n" in buffer:
                                block, buffer = buffer.split("\n\n", 1)
                                evt = _parse_sse_block(block)
                                if not evt:
                                    continue
                                etype = evt.get("event")
                                if etype == "assistant.delta":
                                    # 답변 토큰 — 실시간 스트리밍(=/v1/runs message.delta).
                                    delta = evt.get("delta")
                                    if delta:
                                        state["answer_stream"] += delta
                                        await merged.put({"event": "token", "delta": delta})
                                elif etype == "tool.progress":
                                    # tool.progress 는 두 종류로 온다(tool_name 으로 구분):
                                    #  · "_cot"      → 진짜 사고과정(reasoning_stream_patch 가
                                    #                  agent.reasoning_callback 로 흘린 실시간 CoT델타)
                                    #  · "_thinking" → 답변 content echo(reasoning.available 원본).
                                    #                  answer 와 중복이라 추론패널엔 안 씀(무시).
                                    delta = evt.get("delta") or ""
                                    if delta and evt.get("tool_name") == "_cot":
                                        state["reasoning_stream"] += delta
                                        reasoning_parts.append(delta)
                                        await merged.put({"event": "reasoning", "delta": delta})
                                elif etype == "tool.started":
                                    tool = evt.get("tool_name") or ""   # 세션은 tool_name 필드
                                    icon, label = _TOOL_STAGE.get(tool, _DEFAULT_TOOL_STAGE)
                                    last_node_box["v"] = tool or last_node_box["v"]
                                    await merged.put({"event": "stage", "node": tool,
                                                      "icon": icon, "label": label})
                                elif etype == "assistant.completed":
                                    state["answer"] = evt.get("content", "") or state["answer"]
                                elif etype == "run.completed":
                                    state["usage"] = evt.get("usage", {}) or state["usage"]
                                    if not state["answer"]:
                                        # 폴백: 턴 전사에서 마지막 assistant 메시지.
                                        msgs = evt.get("messages")
                                        if isinstance(msgs, list):
                                            for m in reversed(msgs):
                                                if isinstance(m, dict) and m.get("role") == "assistant" \
                                                        and isinstance(m.get("content"), str):
                                                    state["answer"] = m["content"]
                                                    break
                                elif etype == "error":
                                    state["errored"] = evt.get("message") or "session chat failed"
                finally:
                    await merged.put(_SENTINEL)

            async def _fine() -> None:
                """quality_plugin 이 되쏜 SQL 세부 진행(fine_progress 큐)을 merged 로 합류."""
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
                            await merged.put(item)  # 이미 {event:stage,...} 로 매핑돼 옴
                except asyncio.CancelledError:
                    pass

            coarse_task = asyncio.create_task(_coarse())
            fine_task = asyncio.create_task(_fine())

            # 시작 즉시 '질문 분석 중' 한 컷(기존 UX 동일).
            yield {"event": "stage", "node": "agent",
                   "icon": _ANALYZE_STAGE[0], "label": _ANALYZE_STAGE[1]}
            try:
                while True:
                    item = await merged.get()
                    if item is _SENTINEL:   # coarse 종료 = 턴 완료
                        break
                    yield item
            finally:
                for t in (coarse_task, fine_task):
                    t.cancel()
                await asyncio.gather(coarse_task, fine_task, return_exceptions=True)
                if thread_id:
                    try:
                        from hermes_bridge.fine_progress import drop_fine_queue, pop_artifacts
                        artifacts = pop_artifacts(thread_id)
                        drop_fine_queue(thread_id)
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

    answer = state["answer"] or state["answer_stream"] or "분석 완료"
    # 추론 패널 영속본: 스트리밍으로 누적한 추론. 답변과 중복인 조각(완결본 echo)은 제거.
    reasoning_final = None
    if state["reasoning_stream"].strip():
        cleaned = _dedup_reasoning([state["reasoning_stream"]], answer)
        reasoning_final = cleaned or None
    elif reasoning_parts:
        reasoning_final = _dedup_reasoning(reasoning_parts, answer) or None
    # 카드가 여러 장이면 개수를 붙인다("데이터 응답 · 2건").
    status_detail = f"데이터 응답 · {len(artifacts)}건" if len(artifacts) > 1 else (
        "데이터 응답" if artifacts else "일반 응답")
    yield _done(answer, label="Q:AI · Hermes", detail=status_detail,
                model=model, last_node=last_node_box["v"], usage=state["usage"],
                reasoning=reasoning_final, artifacts=artifacts)
