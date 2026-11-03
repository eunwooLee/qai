"""[디버그 전용, app_server 에 미마운트] Hermes gateway 단독 점검용 프록시 라우터.

⚠️ 실제 서비스 경로가 아니다. React 채팅은 hermes_bridge/hermes_session_agent.py (stream_agent
드롭인) 를 탄다 — 진행 UI(stage/reasoning)까지 포함하는 정식 경로.

이 파일은 그 앞 단계에서 "게이트웨이가 살아있고 인증이 맞는지"만 curl/Postman 등으로
빠르게 찔러보기 위한 것이다(README_gateway.md 의 "② gateway 단독 테스트" 참고).
필요할 때만 아래처럼 임시로 마운트해서 쓴다(상시 마운트 불필요):
    from hermes_bridge.gateway_proxy import router as hermes_debug_router
    app.include_router(hermes_debug_router)

실측 확인된 Run API (hermes 0.18.2):
    POST /v1/runs            {"input": "..."} (+옵션 session_id/instructions/conversation_history)
                             → {"run_id": "...", "status": "started"}   (Bearer 인증 필수)
    GET  /v1/runs/{id}       → {"object":"hermes.run","status":"running|completed|failed",
                                "output": "...", "session_id","model","usage",...}
    GET  /v1/runs/{id}/events→ SSE (assistant.delta / tool.started / tool.completed / run.completed)

환경변수:
    HERMES_API_URL   기본 http://127.0.0.1:8642
    HERMES_API_KEY   = gateway 의 API_SERVER_KEY (Bearer 토큰)
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import AsyncGenerator, Optional

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

# Starlette 기본 JSONResponse 는 "application/json"만 보내고 charset 을 명시하지 않는다.
# Windows PowerShell 5.1 의 Invoke-RestMethod 는 charset 이 없으면 응답을 ISO-8859-1 로
# 잘못 디코딩해 한글이 깨진다(mojibake). charset=utf-8 을 명시해 해결한다.
class UTF8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"

HERMES_API_URL = os.getenv("HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/")
from hermes_bridge.hermes_session_agent import GATEWAY_TRUST_ENV  # 루프백이면 프록시를 타지 않는다
HERMES_API_KEY = os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY", "")

# 폴링 상한(무한루프 방지). 필요시 조정.
_POLL_INTERVAL_SEC = 0.8
_POLL_MAX_SEC = 180
_TERMINAL = {"completed", "failed", "cancelled", "canceled", "error"}

router = APIRouter(prefix="/hermes", tags=["hermes"])


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {HERMES_API_KEY}",
        "Content-Type": "application/json",
    }


class AskRequest(BaseModel):
    question: str
    session_id: Optional[str] = None       # 멀티턴: 같은 대화 이어가기
    instructions: Optional[str] = None      # per-run 추가 지시(선택)


def _run_body(req: "AskRequest") -> dict:
    body: dict = {"input": req.question}
    if req.session_id:
        body["session_id"] = req.session_id
    if req.instructions:
        body["instructions"] = req.instructions
    return body


@router.post("/ask", response_class=UTF8JSONResponse)
async def ask(req: AskRequest):
    """단순 요청/응답 — Hermes run 을 만들고 완료까지 폴링해 최종 답변을 반환한다.

    진행상황(스트리밍)이 필요 없는 호출용. 진행 UI 는 /ask/stream 사용.
    """
    async with httpx.AsyncClient(timeout=30, trust_env=GATEWAY_TRUST_ENV) as client:
        try:
            r = await client.post(f"{HERMES_API_URL}/v1/runs", headers=_headers(), json=_run_body(req))
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"Hermes /v1/runs 호출 실패: {e}")
        run_id = r.json().get("run_id")
        if not run_id:
            raise HTTPException(status_code=502, detail=f"run_id 없음: {r.text}")

        waited = 0.0
        while waited < _POLL_MAX_SEC:
            await asyncio.sleep(_POLL_INTERVAL_SEC)
            waited += _POLL_INTERVAL_SEC
            pr = await client.get(f"{HERMES_API_URL}/v1/runs/{run_id}", headers=_headers())
            pr.raise_for_status()
            st = pr.json()
            if st.get("status") in _TERMINAL:
                return {
                    "run_id": run_id,
                    "status": st.get("status"),
                    "answer": st.get("output"),
                    "session_id": st.get("session_id"),
                    "usage": st.get("usage"),
                }
        raise HTTPException(status_code=504, detail=f"run 타임아웃({_POLL_MAX_SEC}s): {run_id}")


@router.post("/ask/stream")
async def ask_stream(req: AskRequest):
    """진행 UI 용 — Hermes run 을 만들고 /events SSE 를 프론트로 패스스루한다.

    프론트는 이 SSE 로 tool.started/completed·assistant.delta·run.completed 를 받는다.
    (디버그 전용 — 실제 진행 UI 2계층 병합은 hermes_session_agent.stream_agent 가 담당한다)
    """
    async def gen() -> AsyncGenerator[str, None]:
        async with httpx.AsyncClient(timeout=None, trust_env=GATEWAY_TRUST_ENV) as client:
            try:
                r = await client.post(f"{HERMES_API_URL}/v1/runs", headers=_headers(), json=_run_body(req))
                r.raise_for_status()
            except httpx.HTTPError as e:
                yield f"data: {json.dumps({'event': 'error', 'detail': str(e)}, ensure_ascii=False)}\n\n"
                return
            run_id = r.json().get("run_id")
            yield f"data: {json.dumps({'event': 'run.started', 'run_id': run_id}, ensure_ascii=False)}\n\n"
            # Hermes 의 SSE 를 그대로 프론트로 전달
            async with client.stream(
                "GET", f"{HERMES_API_URL}/v1/runs/{run_id}/events", headers=_headers()
            ) as resp:
                async for line in resp.aiter_lines():
                    if line:
                        yield line + "\n"
                    else:
                        yield "\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/health", response_class=UTF8JSONResponse)
async def health():
    """gateway 연결 상태 점검."""
    try:
        async with httpx.AsyncClient(timeout=5, trust_env=GATEWAY_TRUST_ENV) as client:
            r = await client.get(f"{HERMES_API_URL}/v1/models", headers=_headers())
        return {"hermes_api_url": HERMES_API_URL, "reachable": r.status_code == 200, "status_code": r.status_code}
    except httpx.HTTPError as e:
        return {"hermes_api_url": HERMES_API_URL, "reachable": False, "error": str(e)}
