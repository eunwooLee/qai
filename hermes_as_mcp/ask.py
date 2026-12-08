"""hermes_ask — 외부 CLI 에이전트(OpenCode 등)를 위한 Hermes 품질 Q&A MCP 툴.

게이트웨이 세션 API(POST /api/sessions → 409=재사용, POST /api/sessions/{id}/chat/stream)
를 래핑해 한 턴을 돌리고, 호출자(LLM)가 이해할 수 있는 구조화 결과를 반환한다.

설계 계약(04 §1.1 — 최우선 원본):
    · 세션별 asyncio.Lock — 동일 session_id 동시 호출 직렬화. 3원칙: finally release,
      획득 상한(_LOCK_WAIT_S), lock map 정리. 대기 사실은 warnings에 기록.
    · reasoning — SSE tool.progress(tool_name="_cot") 델타 누적 + ctx.report_progress
      릴레이 + 완결 시 답변 중복 제거. "_thinking"(답변 echo)은 웹과 동일 정책으로 버림.
      dedup 로직은 웹의 _dedup_reasoning 을 ~15줄로 재구현한다(private import 금지).
    · warnings — "답변은 나왔지만 완전하지 않은 사유"만. 남발 금지(경고 1건이 호출자
      LLM의 실패 오판을 유도할 수 있다).
    · 타임아웃 — timeout_s 경과 시 SSE 소비 취소(연결 종단 = 게이트웨이 런 중단) 후
      최선의 stop 호출, 부분 결과 + status="timeout".
    · usage — run.completed 의 usage는 Hermes 에이전트 LLM만 집계한다(C6 실측).
      SQL 파이프라인 내부 LLM은 미포함 — note 필드로 명시.
    · download_url — QAI_PUBLIC_BASE_URL·QAI_S3_* 가 갖춰졌을 때만
      qai_store.create_download_token 으로 조립(조건부, C7 사용자 결정).
      미설정 시 result_id+ref만 반환하고 조용히 지나간다(설정법은 README).

무수정 원칙: hermes_bridge/*·mcp_server/tools/*·mcp_server/_shared.py 등 기존 파일은
1줄도 고치지 않는다. import 는 읽기 전용으로만 — _ground_question(용어집 매핑)은
명시적으로 재사용 승인됨. 나머지 bridge private 함수는 여기서 재구현한다.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Optional

import httpx

# 모듈 상단 import 여야 한다 — "from __future__ import annotations" 때문에 애노테이션이
# 문자열로 남고, fastmcp 는 함수의 __globals__ 에서 Context 를 해석한다. register() 안의
# 지역 import 로는 해석이 안 돼 툴 스키마 생성이 실패한다(실측).
from fastmcp import Context

__all__ = ["ask", "register"]

_MCP_SYSTEM_PROMPT = Path(__file__).parent / "prompts" / "mcp_system.md"

# ── 설정 ──────────────────────────────────────────────────────────────────────
# 읽기 시점을 늦춰 .env 로드 순서에 영향받지 않게 한다(bridge 는 import 시점에 읽어
# "키가 비어 있습니다" 경험이 있음 — hermes_session_agent.py:52-57).
_MIN_TIMEOUT_S = 30
_MAX_TIMEOUT_S = 1800


def _api_url() -> str:
    return (os.getenv("HERMES_API_URL") or "http://127.0.0.1:8642").rstrip("/")


def _api_key() -> str:
    return os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY") or ""


def _headers() -> dict:
    return {"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"}


def _lock_wait_s() -> float:
    try:
        return max(1.0, float(os.getenv("QAI_HERMES_LOCK_WAIT_S") or "600"))
    except ValueError:
        return 600.0


def _download_ttl_s() -> int:
    try:
        return max(60, int(os.getenv("QAI_HERMES_DOWNLOAD_TTL_S") or "3600"))
    except ValueError:
        return 3600


# ── 호출자 모델 매칭(모델 추종 + 폴백) ────────────────────────────────────────
# 외부 에이전트가 질문에 쓴 모델로 Hermes 내부 에이전트도 돌린다. 호출자가 model
# 인자(또는 x-agent-model 계열 헤더)로 자기 모델을 전달하면 그 모델로 라우팅하고,
# 게이트웨이가 지원하지 않는 모델이거나 전달하지 않으면 QAI_HERMES_FALLBACK_MODEL
# (기본 Gausso3.7)로 폴백한다.
# ⚠️ 웹 기본(models.yaml default = WAVE-LLM)과 **일부러 다르다** — 외부 MCP 는 GaussO3.7 로
#    돌리기로 했다(2026-12-08). models.yaml 의 GaussO3.7 alias 와 글자까지 같아야 한다.
_FALLBACK_MODEL = os.getenv("QAI_HERMES_FALLBACK_MODEL", "Gausso3.7")


def _static_model_routes() -> list:
    """게이트웨이 /v1/models 조회 실패 시 대비 목록 = models.yaml 의 alias(config.yaml
    model_routes 키와 같다). 이름을 여기 따로 적어 두면 모델을 바꿀 때 이쪽만 옛 이름으로 남는다."""
    try:
        from qai_utils import model_registry
        return [str(m["alias"]) for m in model_registry.models()]
    except Exception:
        return [_FALLBACK_MODEL]
_MODEL_ROUTES_TTL_S = 300.0
_model_routes_cache: dict = {"routes": None, "at": 0.0}


def _norm_model(name: str) -> str:
    """호출자 표기 흡수: 'codemate/CodeLLMMax'·'GaussO3.7-260914'·'gausso_3.7' 등
    다양한 표기를 게이트웨이 alias 와 비교 가능한 형태로 통일한다."""
    base = str(name or "").strip()
    if not base:
        return ""
    base = base.split("/")[-1].strip()      # provider 접두 제거
    base = re.sub(r"-\d{6,}$", "", base)    # 버전 날짜 접미 제거(…-260914)
    return re.sub(r"[-_ ]", "", base).lower()


def _match_route(caller: str, routes) -> Optional[str]:
    """정규화한 호출자 모델명을 게이트웨이 alias 와 대소문자·기호 무시 매칭."""
    key = _norm_model(caller)
    if not key:
        return None
    for route in routes:
        if _norm_model(route) == key:
            return route
    return None


def _caller_model_from_headers(ctx) -> str:
    """MCP HTTP 전송 계층의 호출자 모델 힌트 헤더(x-agent-model 등)를 읽는다(있으면)."""
    try:
        req = getattr(getattr(ctx, "request_context", None), "request", None)
        headers = getattr(req, "headers", None)
        if headers:
            for key in ("x-agent-model", "x-caller-model", "x-model"):
                value = headers.get(key)
                if value:
                    return str(value)
    except Exception:
        pass
    return ""


async def _gateway_model_routes(client: httpx.AsyncClient) -> list:
    """게이트웨이가 서빙하는 모델 alias 목록(/v1/models). 실패 시 정적 목록 폴백."""
    now = time.time()
    if _model_routes_cache["routes"] and now - _model_routes_cache["at"] < _MODEL_ROUTES_TTL_S:
        return _model_routes_cache["routes"]
    try:
        r = await client.get(f"{_api_url()}/v1/models", headers=_headers(), timeout=10)
        if r.status_code == 200:
            data = r.json().get("data") or []
            ids = [str(m.get("id")) for m in data if m.get("id")]
            if ids:
                _model_routes_cache["routes"] = ids
                _model_routes_cache["at"] = now
                return ids
    except Exception:
        pass
    return _static_model_routes()


async def _resolve_model(requested: Optional[str], ctx, client: httpx.AsyncClient,
                         warnings: list) -> str:
    """호출자 모델 → 게이트웨이 alias 결정.

    1) model 인자 (최우선 — 호출 에이전트가 자기 모델을 반드시 전달한다)
    2) x-agent-model / x-caller-model / x-model 헤더 (전송 계층 힌트)
    3) 지원 목록에 없거나 둘 다 없으면 _FALLBACK_MODEL(Gausso3.7)
    """
    routes = await _gateway_model_routes(client)
    caller = (requested or "").strip() or _caller_model_from_headers(ctx)
    if not caller:
        warnings.append(
            f"호출자 모델 미지정 — 폴백 모델 {_FALLBACK_MODEL} 사용"
            "(호출 에이전트가 질문에 쓴 모델을 model 인자로 전달하면 그 모델로 라우팅)")
        return _FALLBACK_MODEL
    route = _match_route(caller, routes)
    if route:
        return route
    warnings.append(f"호출자 모델 '{caller}'은(는) Hermes 게이트웨이 미지원 — "
                    f"폴백 모델 {_FALLBACK_MODEL} 사용")
    return _FALLBACK_MODEL


# 세션별 락 — app_server 프로세스 전역. 서버 인스턴스가 하나뿐이라 교차가 없다.
_LOCKS: dict[str, asyncio.Lock] = {}

# 진행 릴레이 최소 간격(초). 토큰마다 보내면 MCP 세션에 소음이 된다.
_PROGRESS_INTERVAL_S = 2.0

# 조회·분석으로 치지 않는 Hermes 메타 툴(라우팅/스킬 열람). tool_calls 에는 남기되
# analysis_summary·result_id 매핑에서는 제외한다.
_META_TOOLS = {"tool_search", "tool_describe", "skills_list", "skill_view",
               "clarify", "_cot", "_thinking"}

_FALLBACK_RULES = (
    "[응답 언어] 최종 답변과 해석·요약은 반드시 자연스러운 한국어로 작성한다. "
    "식별자(SQL·컬럼명·LOT ID)만 원문 그대로 둔다.\n"
    "[도구] 등록된 품질 툴만 사용하고, 조회 결과에 없는 내용은 지어내지 않는다.\n"
    "[되묻기 금지] clarify 툴을 쓰지 않는다. 확인이 필요한 사항은 답변 맨 마지막에 "
    "'## 확인이 필요한 사항'으로 남긴다.\n"
    "[메일] 메일 준비·발송은 수행하지 않는다. 결과는 텍스트로만 답한다.\n"
    "[구조] 결론 먼저, 근거·수치를 뒤에."
)


# ── 시스템 프롬프트 조립 ───────────────────────────────────────────────────────


def _system_rules() -> str:
    """prompts/mcp_system.md — 없으면 최소 폴백 지침으로 동작한다."""
    try:
        text = _MCP_SYSTEM_PROMPT.read_text(encoding="utf-8").strip()
        if text:
            return text
    except Exception as e:
        print(f"[hermes-mcp] 시스템 프롬프트 로드 실패(폴백 사용): {e!r}", flush=True)
    return _FALLBACK_RULES


def _system_message(session_id: str) -> str:
    """MCP 전용 규칙 + 도메인 그라운딩. 세션은 ephemeral system_message 로만 오염 안 시킨다."""
    parts = [_system_rules()]
    try:
        from qai_utils.domain_context import common_context, domain_overview
        for fn in (common_context, domain_overview):
            try:
                text = (fn() or "").strip()
            except Exception:
                text = ""
            if text:
                parts.append(text)
    except Exception as e:
        # 그라운딩은 '있으면 더 좋은' 부가 정보 — 없어도 질문은 막히지 않는다.
        print(f"[hermes-mcp] 도메인 컨텍스트 없이 진행: {e!r}", flush=True)
    return "\n\n".join(parts)


def _ground(text: str) -> str:
    """질문에 용어집 매핑 적용 — hermes_bridge._ground_question 읽기 전용 재사용(승인)."""
    try:
        from hermes_bridge.hermes_session_agent import _ground_question
        return _ground_question(text)
    except Exception:
        return text


# ── SSE 파싱(bridge _parse_sse_block 재구현 — private import 금지) ─────────────


def _parse_sse_block(block: str) -> Optional[dict]:
    """SSE 블록 → data JSON. `event:` 라인은 data 에 없으면 채운다. keepalive → None."""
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


# ── 순수 헬퍼(단위 테스트 대상) ────────────────────────────────────────────────


def _dedup_reasoning(parts: list, answer: str) -> list:
    """최종 답변과 중복인 '추론' 조각 제거 — 웹 _dedup_reasoning 로직 재구현.

    Hermes 는 reasoning 을 content 가 있는 모든 assistant 메시지에 대해 발화한다 —
    최종 답변도 500자 컷으로 한 번 더 온다. 그대로 두면 reasoning 배열에 답변이
    복제되어 들어가 호출자 LLM 토큰을 낭비하므로, 답변 앞부분과 일치하는 조각은 걷어낸다.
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


# 게이트웨이 전사의 tool content 는 JSON 문자열이 값으로 들어간 이중 직렬화 형태다
# (실측: \"result_id\": \"tool_...\"). 원시 JSON 과 이스케이프 JSON 을 모두 매칭한다.
_RESULT_ID_RE = re.compile(r'\\*"result_id\\*"\s*:\s*\\*"([^"\\]+)')


def _extract_result_ids(messages) -> list:
    """run.completed 턴 전사에서 result_id 를 순서대로 추출(중복 제거).

    세션 경로의 tool.started/completed 에는 결과 payload 가 없어(probe 실측:
    preview/args=null), 결과의 result_id 는 전사의 tool 메시지에서만 얻을 수 있다.
    전사는 턴의 실제 순서를 보존하므로 추출 순서 = 툴 결과 순서.
    """
    out: list[str] = []
    for m in (messages if isinstance(messages, list) else []):
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if not isinstance(content, str) or "result_id" not in content:
            continue
        for match in _RESULT_ID_RE.finditer(content):
            rid = match.group(1)
            if rid not in out:
                out.append(rid)
    return out


def _args_summary(evt: dict) -> str:
    """tool.started 의 args/preview 를 한 줄 요약으로 — 후속질문 맥락의 핵심 재료."""
    for key in ("preview", "args"):
        v = evt.get(key)
        if not v:
            continue
        if isinstance(v, str):
            s = v.strip()
        else:
            try:
                s = json.dumps(v, ensure_ascii=False)
            except Exception:
                s = str(v)
        if s:
            return s[:300]
    return ""


def _to_ref8(result_id: str) -> str:
    """result_id → 8자리 핸들. mcp_server._shared.make_ref 읽기 전용 재사용.

    make_ref 계약: result_id 에서 8자리 hex 를 유도할 수 없으면 새 난수를 뽑는다
    (해시가 아니라 핸들일 뿐 — 결과 파일명 되짚기는 resolve_ref 가 맡는다).
    mcp_server import 실패 시에도 같은 동작으로 폴백한다.
    """
    try:
        from mcp_server._shared import make_ref
        return make_ref(result_id)
    except Exception:
        head = str(result_id).rsplit("_", 1)[-1].split("-", 1)[0].lower()
        if re.fullmatch(r"[0-9a-f]{8}", head):
            return head
        return uuid.uuid4().hex[:8]


def _download_url(result_id: str, session_id: str, reference_id: Optional[str],
                  warnings: list) -> str:
    """조건부 download_url — QAI_PUBLIC_BASE_URL·QAI_S3_* 가 갖춰졌을 때만 발급.

    미설정은 경고를 만들지 않는다(04: "미설정 시 result_id+수신 안내만 반환" — warnings
    남발 금지). 설정법은 README. 발급 실패만 경고로 남긴다.
    """
    base = (os.getenv("QAI_PUBLIC_BASE_URL") or "").rstrip("/")
    if not base:
        return ""
    try:
        from qai_utils import s3_export
        if not s3_export.enabled():
            return ""
        from qai_store import create_download_token
        raw = create_download_token(
            result_id=result_id, fmt="xlsx",
            issued_to="hermes-mcp", issued_via="hermes-mcp",
            reference_id=reference_id or None,
            thread_id=session_id,
            ttl_seconds=_download_ttl_s(),
        )
        # 완성된 URL 을 그대로 준다 — "뒤에 &fmt= 를 붙이세요"라고 시키면 모델이 틀린다
        # (mcp_server/tools/_observe 와 동일 계약). xlsx 기본, json/csv 는 &fmt= 로.
        return f"{base}/api/download?t={raw}"
    except Exception as e:
        warnings.append(f"download_url 발급 실패(무시): {e!r}")
        return ""


def _analysis_summary(tool_calls: list) -> list:
    """수행한 분석 한 줄 목록 — answer(결과)와 달리 '무엇을 대상으로 무엇을 했는지'.

    LLM 추가 호출 0회: tool.started/completed 이벤트 템플릿 조립(04 §4.2 B2).
    """
    out = []
    for c in tool_calls:
        if c.get("name") in _META_TOOLS:
            continue
        line = f"{c.get('name')} — {c.get('args_summary') or '조건 정보 없음'}"
        if c.get("ref"):
            line += f" → 결과 저장(ref {c['ref']})"
        elif c.get("status") != "completed":
            line += " (미완료)"
        out.append(line)
    return out or ["데이터 조회 없이 답변 생성"]


def _followup_guide(session_id: str) -> str:
    return (
        f"후속 질문은 hermes_ask에 session_id='{session_id}'를 그대로 넘겨 재호출한다"
        "(세션이 대화이력을 기억해 멀티턴이 이어진다). 특정 결과 표를 다루려면 해당 ref를 "
        "인용한다(예: \"ref가 ab12cd34인 결과에서 UCL 초과 건만\"). 결과 파일은 "
        "tool_calls의 download_url을 그대로 받아 저장하면 된다."
    )


def _context(question, model, request_id, parent_task_id, tool_calls, data_refs,
             analysis_summary, usage, elapsed_ms) -> dict:
    return {"question": question, "model": model or "", "request_id": request_id or "",
            "parent_task_id": parent_task_id or "", "tool_calls": tool_calls,
            "data_refs": data_refs, "analysis_summary": analysis_summary,
            "usage": usage, "elapsed_ms": int(elapsed_ms)}


def _result(status: str, session_id: str, answer: str, reasoning: list,
            warnings: list, context: dict) -> dict:
    return {"status": status, "session_id": session_id, "answer": answer,
            "reasoning": reasoning, "warnings": warnings, "context": context,
            "followup_guide": _followup_guide(session_id)}


# ── SSE 이벤트 처리 ───────────────────────────────────────────────────────────


async def _relay_progress(state: dict, ctx) -> None:
    """_cot 델타를 ctx.report_progress 로 릴레이. 실패는 조용히 끈다(부가 기능)."""
    if ctx is None or state["ctx_dead"]:
        return
    now = time.time()
    if now - state["last_progress"] < _PROGRESS_INTERVAL_S:
        return
    state["last_progress"] = now
    tail = state["cot_buffer"][-160:].replace("\n", " ").strip()
    try:
        await ctx.report_progress(message=f"추론 중… {tail}" if tail else "추론 중…")
    except Exception:
        state["ctx_dead"] = True


async def _handle_event(evt: dict, state: dict, ctx, warnings: list) -> None:
    etype = evt.get("event")
    if etype == "assistant.delta":
        delta = evt.get("delta")
        if delta:
            state["answer_stream"] += delta
            state["segment"] += delta
    elif etype == "tool.progress":
        # "_cot"      → 진짜 사고과정 델타(reasoning_stream_patch).
        # "_thinking" → 답변 content echo — answer 와 중복이라 버린다(웹 동일 정책).
        if evt.get("tool_name") == "_cot":
            delta = evt.get("delta") or ""
            if delta:
                state["cot_buffer"] += delta
                await _relay_progress(state, ctx)
    elif etype == "tool.started":
        # 툴 직전까지의 말 = 중간 말 — 추론으로 옮긴다(웹 stream_agent 와 동일 계약).
        # 그래야 최종 answer 에 중간 말이 섞이지 않고 reasoning 에 맥락이 남는다.
        interim = state["segment"].strip()
        state["segment"] = ""
        if state["cot_buffer"].strip():
            state["reasoning_parts"].append(state["cot_buffer"])
            state["cot_buffer"] = ""
        if interim:
            state["reasoning_parts"].append(f"\n\n{interim}\n\n")
        name = str(evt.get("tool_name") or "")
        if name == "clarify" and not state["clarified"]:
            # C3 실측: clarify 가 불려도 런은 대기 없이 done 까지 간다 — 안전하지만
            # 답변은 임의 해석에 기반하므로 호출자가 사용자 확인 필요를 알아야 한다.
            state["clarified"] = True
            warnings.append(
                "clarify(되묻기) 툴이 호출됨 — 자동 호출 환경이라 답변이 오지 않아 "
                "에이전트가 임의 해석으로 진행함. 답변의 '확인이 필요한 사항'을 사용자에게 확인할 것")
        state["tool_calls"].append({"name": name, "args_summary": _args_summary(evt),
                                    "status": "running"})
    elif etype == "tool.completed":
        name = str(evt.get("tool_name") or "")
        for call in reversed(state["tool_calls"]):
            if call["name"] == name and call["status"] == "running":
                call["status"] = "completed"
                break
    elif etype == "assistant.completed":
        state["answer"] = evt.get("content", "") or state["answer"]
    elif etype == "run.completed":
        # usage 는 run.completed 에만 실린다(C2 실측 — done payload 에는 없음).
        state["usage"] = evt.get("usage", {}) or state["usage"]
        msgs = evt.get("messages")
        if isinstance(msgs, list):
            state["messages"] = msgs
    elif etype == "error":
        state["errored"] = evt.get("message") or "session chat failed"


async def _consume_stream(client: httpx.AsyncClient, session_id: str, body: dict,
                          state: dict, ctx, warnings: list) -> None:
    """chat/stream SSE 를 끝까지 소비한다. 종료 조건: done/error/서버 종단.

    read timeout 을 걸지 않는다(None) — 턴의 총 상한은 호출부의 asyncio.wait_for
    (timeout_s) 이 지배하고, SSE 가 침묵하는 구간(긴 SQL)을 read timeout 이 끊으면
    안 되기 때문이다(bridge 도 스트림은 timeout=None).
    """
    buffer = ""
    async with client.stream("POST",
                             f"{_api_url()}/api/sessions/{session_id}/chat/stream",
                             headers=_headers(), json=body) as resp:
        if resp.status_code >= 400:
            txt = (await resp.aread()).decode("utf-8", "replace")
            state["errored"] = f"chat/stream {resp.status_code}: {txt[:200]}"
            return
        async for chunk in resp.aiter_text():
            buffer += chunk
            while "\n\n" in buffer:
                block, buffer = buffer.split("\n\n", 1)
                evt = _parse_sse_block(block)
                if not evt:
                    continue
                if not state["run_id"] and evt.get("run_id"):
                    state["run_id"] = str(evt.get("run_id"))
                await _handle_event(evt, state, ctx, warnings)


# ── 코어 ──────────────────────────────────────────────────────────────────────


async def _ask_locked(client: httpx.AsyncClient, session_id: str, question: str,
                      model: Optional[str], timeout_s: int, request_id: Optional[str],
                      parent_task_id: Optional[str], ctx, warnings: list,
                      t0: float) -> dict:
    empty = _context(question, model, request_id, parent_task_id, [], [], [], {}, 0)

    # 세션 보장 — 409 는 "이미 있음 = 재사용"(C1 실측). 멀티턴 이력은 게이트웨이가 관리.
    body_session: dict = {"id": session_id}
    if model:
        body_session["model"] = model
    try:
        r = await client.post(f"{_api_url()}/api/sessions", headers=_headers(),
                              json=body_session, timeout=30)
    except httpx.HTTPError as e:
        return _result("error", session_id, "", [], warnings + [f"세션 생성 연결 오류: {e}"], empty)
    if r.status_code not in (200, 201, 409):
        return _result("error", session_id, "", [],
                       warnings + [f"세션 생성 실패 {r.status_code}: {r.text[:200]}"], empty)

    # 매 턴 ephemeral system_message — 대화이력 DB 를 오염시키지 않으면서 규칙 확실히 적용.
    body: dict = {"message": _ground(question),
                  "system_message": _system_message(session_id)}
    if model:
        body["model"] = model

    state = {"answer": "", "answer_stream": "", "segment": "",
             "cot_buffer": "", "reasoning_parts": [],
             "usage": {}, "errored": None, "run_id": "",
             "tool_calls": [], "messages": None,
             "last_progress": 0.0, "ctx_dead": False, "clarified": False}

    timed_out = False
    try:
        await asyncio.wait_for(_consume_stream(client, session_id, body, state, ctx, warnings),
                               timeout=timeout_s)
    except asyncio.TimeoutError:
        # wait_for 가 SSE 소비를 취소한다 → httpx 스트림 종단 → 게이트웨이가 클라이언트
        # 절연을 감지해 런을 중단한다. run_id 를 이미 봤으면 최선의 stop 도 한 번 더.
        timed_out = True
        if state["run_id"]:
            try:
                await client.post(f"{_api_url()}/v1/runs/{state['run_id']}/stop",
                                  headers=_headers(), timeout=10)
            except Exception:
                pass  # 최선 노력 — 세션 런 레지스트리에 없으면 무시

    if timed_out:
        status = "timeout"
        warnings.append(f"timeout_s={timeout_s} 경과로 중단 — 이때까지 수신한 부분 결과만 반환한다")
    elif state["errored"]:
        status = "error"
        warnings.append(str(state["errored"]))
    else:
        status = "ok"

    # answer — assistant.completed → 전사 폴백 → 마지막 segment(중간 말은 이미 옮겼으므로
    # 최종 답변 직전 조각만 남는다) 순서. 웹과 동일한 우선순위.
    answer = state["answer"]
    if not answer and state["messages"]:
        for m in reversed(state["messages"]):
            if isinstance(m, dict) and m.get("role") == "assistant" \
                    and isinstance(m.get("content"), str) and m["content"].strip():
                answer = m["content"]
                break
    if not answer:
        answer = state["segment"].strip()
    if not answer and status == "ok":
        warnings.append("최종 답변을 수신하지 못함(assistant.completed 미수신) — 부분 결과만 반환한다")

    # reasoning 완결 — 남은 _cot 버퍼 flush 후 답변 중복 제거.
    if state["cot_buffer"].strip():
        state["reasoning_parts"].append(state["cot_buffer"])
    reasoning = [p for p in _dedup_reasoning(state["reasoning_parts"], answer)
                 if (p or "").strip()]

    # result_id → tool_calls 순차 매핑(전사 순서 = 툴 결과 순서). 메타 툴은 건너뛴다.
    result_iter = iter(_extract_result_ids(state["messages"]))
    for call in state["tool_calls"]:
        if call["name"] in _META_TOOLS:
            continue
        rid = next(result_iter, "")
        if rid:
            call["result_id"] = rid
            call["ref"] = _to_ref8(rid)
            dl = _download_url(rid, session_id, request_id, warnings)
            if dl:
                call["download_url"] = dl

    data_refs = [c["ref"] for c in state["tool_calls"] if c.get("ref")]
    analysis = _analysis_summary(state["tool_calls"])
    usage = dict(state["usage"] or {})
    if usage:
        # C6 실측: 이 usage 는 Hermes 에이전트 LLM만 집계한다. SQL 파이프라인 내부
        # LLM(ChatOpenAI 사내 게이트웨이 직접 호출)은 포함되지 않는다.
        usage["note"] = "Hermes 에이전트 LLM 사용량만 포함(SQL 파이프라인 내부 LLM 미포함)"

    ctx_block = _context(question, model, request_id, parent_task_id,
                         state["tool_calls"], data_refs, analysis, usage,
                         (time.time() - t0) * 1000)
    return _result(status, session_id, answer, reasoning, warnings, ctx_block)


async def ask(*, question: str, session_id: Optional[str] = None,
              model: Optional[str] = None, timeout_s: int = 600,
              request_id: Optional[str] = None, parent_task_id: Optional[str] = None,
              ctx=None) -> dict:
    """Hermes 품질 에이전트에 한 턴을 위임한다. 반환 스키마는 04 §1.1."""
    t0 = time.time()
    warnings: list[str] = []
    question = (question or "").strip()
    session_id = (session_id or "").strip() or f"ext-mcp-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    try:
        timeout_s = max(_MIN_TIMEOUT_S, min(_MAX_TIMEOUT_S, int(timeout_s or 600)))
    except (TypeError, ValueError):
        timeout_s = 600

    if not question:
        empty = _context("", model, request_id, parent_task_id, [], [], [], {}, 0)
        return _result("error", session_id, "", [], ["question이 비어 있다"], empty)

    # ── 세션 주인(owner.py) — 형식 확인 후, 개인 토큰이면 주인으로 적고 남의 세션은 막는다.
    #    여기서 적은 주인으로 품질 툴이 PRP 권한을 판정한다(qai_utils.common._caller_sabun).
    from .owner import access_problem, bad_session_id
    problem = bad_session_id(session_id)
    if not problem:
        try:
            problem = await asyncio.to_thread(access_problem, session_id, claim=True)
        except Exception as e:                                    # noqa: BLE001
            problem = f"세션 주인 확인 실패({type(e).__name__}: {e}) — 잠시 뒤 다시 시도"
    if problem:
        empty = _context(question, model, request_id, parent_task_id, [], [], [], {}, 0)
        return _result("error", session_id, "", [], [problem], empty)

    # ── 세션별 락(3원칙) ──
    # setdefault 은 asyncio 단일 스레드라 원자적 — 두 호출이 같은 새 세션을 동시에
    # 잡아도 반드시 같은 락 객체를 얻는다.
    lock = _LOCKS.setdefault(session_id, asyncio.Lock())
    if lock.locked():
        wait_start = time.time()
        try:
            await asyncio.wait_for(lock.acquire(), timeout=_lock_wait_s())
        except asyncio.TimeoutError:
            empty = _context(question, model, request_id, parent_task_id, [], [], [], {}, 0)
            return _result("busy", session_id, "", [],
                           warnings + ["같은 세션의 이전 호출이 진행 중이라 락 획득 상한"
                                       f"({_lock_wait_s():.0f}초) 내에 시작하지 못했다"],
                           empty)
        waited = time.time() - wait_start
        if waited >= 1.0:
            warnings.append(f"같은 세션의 이전 호출이 진행 중이어서 {waited:.0f}초 대기 후 시작했다")
    else:
        await lock.acquire()  # 풀려 있으면 즉시 획득(await 사이 양보 없음 → 경합 없음)
    try:
        # trust_env=False — 사내 프록시(squid 403)를 거치지 않는 로컬 게이트웨이 호출.
        # timeout=None: 턴 총 상한은 wait_for(timeout_s) 이 지배한다.
        async with httpx.AsyncClient(timeout=None, trust_env=False) as client:
            # 호출자 모델 추종 — 호출 에이전트가 쓴 모델로 라우팅, 미지원 시 폴백.
            model = await _resolve_model(model, ctx, client, warnings)
            return await _ask_locked(client, session_id, question, model, timeout_s,
                                     request_id, parent_task_id, ctx, warnings, t0)
    except httpx.HTTPError as e:
        empty = _context(question, model, request_id, parent_task_id, [], [], [], {}, 0)
        return _result("error", session_id, "", [],
                       warnings + [f"Hermes 연결 오류: {e}"], empty)
    finally:
        lock.release()
        # map 정리 — 대기자가 없을 때만 제거. 대기자가 있으면 release 직후 locked() 가
        # False 로 보여 pop 되는데, 대기자는 이미 잡은 락 객체로 계속 직렬화된다.
        # (극히 드물게 새 호출이 새 락을 만들어 짧게 병렬이 될 수 있으나 세션 API 자체가
        #  순차 처리하므로 데이터 무결성엔 영향이 없다.)
        if not lock.locked():
            _LOCKS.pop(session_id, None)


# ── fastmcp 등록 ──────────────────────────────────────────────────────────────


def register(server) -> None:
    """fastmcp 서버에 hermes_ask 를 등록한다 — mcp_server.build_hermes_server() 이 호출."""

    @server.tool(
        name="hermes_ask",
        description=(
            "품질 데이터(불량률·수율·LOT·설비·계측/SPC·사고·인터락·RACB·NPW 등)나 "
            "표준/절차 문서에 대한 질문·분석을 내부 Hermes 품질 에이전트에 위임한다. "
            "품질 데이터가 필요한 질문은 스스로 SQL을 짜거나 값을 지어내지 말고 이 툴로 "
            "위임한다. "
            "[모델 추종] 호출하는 에이전트는 현재 질문에 사용 중인 자기 모델명을 반드시 "
            "model 인자로 전달한다(예: CodeLLMMax, Gausso3.7, codemate/CodeLLMPro). "
            "Hermes 내부 에이전트가 같은 모델로 답한다. 게이트웨이가 지원하지 않는 "
            "모델이면 Gausso3.7로 폴백되며 실제 사용 모델은 context.model, 사유는 "
            "warnings에 담긴다. "
            "반환된 context.session_id를 저장했다가 후속 질문에 session_id "
            "인자로 재전달하면 같은 대화가 이어진다. 특정 결과를 다룰 때는 해당 ref를 "
            "인용한다. 수행한 분석 목록은 context.analysis_summary, 결과 파일은 "
            "tool_calls[].download_url, 상세 근거는 reasoning 배열에 있다."
        ),
    )
    async def hermes_ask(
        question: str,
        session_id: Optional[str] = None,
        model: Optional[str] = None,
        timeout_s: int = 600,
        request_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        ctx: Context = None,
    ) -> dict:
        return await ask(question=question, session_id=session_id, model=model,
                         timeout_s=timeout_s, request_id=request_id,
                         parent_task_id=parent_task_id, ctx=ctx)
