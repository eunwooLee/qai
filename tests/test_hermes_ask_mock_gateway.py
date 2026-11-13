"""hermes_ask 전 구간 — 가짜 게이트웨이(세션 API·SSE)를 띄워 질문 한 턴을 끝까지 돌린다.

실제 LLM 답변의 품질이 아니라 **우리 코드**를 본다:
    · 세션 생성 → chat/stream SSE 를 받아 answer / reasoning / tool_calls / usage 로 정리하는가
    · 중간 말은 reasoning 으로, 최종 답변만 answer 로 가는가(추론과 답변 중복 제거)
    · 전사의 result_id 가 tool_calls 에 붙고 8자리 ref 가 생기는가(메타 툴은 건너뜀)
    · 개인 토큰 호출이면 세션 주인이 기록되는가
    · 게이트웨이가 늦으면 timeout 으로 부분 결과를 돌려주는가

실행:  python3 -m pytest tests/test_hermes_ask_mock_gateway.py
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sqlalchemy  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

RID = "lot_20261103_120000_ab12cd34-0000-0000-0000-000000000000"
SEEN: dict = {}


def _sse(evt: dict) -> str:
    return f"event: {evt['event']}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"


def _gateway(slow: bool = False) -> FastAPI:
    app = FastAPI()

    @app.get("/v1/models")
    async def models():
        return {"data": [{"id": "Gausso3.7"}, {"id": "CodeLLMMax"}]}

    @app.post("/api/sessions")
    async def create(req: Request):
        SEEN["session"] = await req.json()
        return {"id": SEEN["session"]["id"]}

    @app.post("/api/sessions/{sid}/chat/stream")
    async def stream(sid: str, req: Request):
        SEEN["chat"] = await req.json()

        async def gen():
            run = {"run_id": "run-1"}
            yield _sse({"event": "tool.progress", "tool_name": "_cot",
                        "delta": "LOT 위치를 확인하려면 LOT 조회 툴이 필요하다.", **run})
            yield _sse({"event": "assistant.delta", "delta": "LOT 정보를 조회하겠습니다.", **run})
            yield _sse({"event": "tool.started", "tool_name": "skill_view", **run})
            yield _sse({"event": "tool.completed", "tool_name": "skill_view", **run})
            yield _sse({"event": "tool.started", "tool_name": "mcp_qai_quality_lot_info",
                        "preview": '{"lot_id": "ABC123"}', **run})
            if slow:
                await asyncio.sleep(60)
            yield _sse({"event": "tool.completed", "tool_name": "mcp_qai_quality_lot_info", **run})
            answer = "ABC123 LOT 은 현재 PHOTO 공정(STEP 120)에 있습니다."
            yield _sse({"event": "assistant.delta", "delta": answer, **run})
            yield _sse({"event": "tool.progress", "tool_name": "_thinking", "delta": answer, **run})
            yield _sse({"event": "assistant.completed", "content": answer, **run})
            yield _sse({"event": "run.completed", "usage": {"input_tokens": 120, "output_tokens": 30},
                        "messages": [
                            {"role": "user", "content": "ABC123 어디야"},
                            {"role": "tool", "content": json.dumps(json.dumps({"result_id": RID}))},
                            {"role": "assistant", "content": answer}], **run})
            yield _sse({"event": "done", **run})

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.post("/v1/runs/{rid}/stop")
    async def stop(rid: str):
        SEEN["stopped"] = rid
        return {"ok": True}

    return app


def _serve(app) -> tuple[str, uvicorn.Server]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", server


def _store():
    engine = create_engine("sqlite://", future=True, connect_args={"check_same_thread": False},
                           poolclass=sqlalchemy.pool.StaticPool)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE app_users (id TEXT PRIMARY KEY, username TEXT, loginid TEXT, "
                          "sabun TEXT, deptname TEXT)"))
        conn.execute(text("CREATE TABLE ext_sessions (session_id TEXT PRIMARY KEY, caller_name TEXT NOT NULL, "
                          "user_id TEXT, created_at TEXT NOT NULL, last_used_at TEXT)"))
        conn.execute(text("INSERT INTO app_users VALUES ('u1','홍길동','hong.gd','11111','품질')"))
    fake = types.ModuleType("db_connect")
    fake.get_engine_eve = lambda: engine
    fake.get_engine_adam = lambda: engine
    sys.modules["db_connect"] = fake
    sys.modules.pop("qai_store", None)
    import qai_store
    return qai_store


def _ask(monkeypatch, url: str, **kw):
    monkeypatch.setenv("HERMES_API_URL", url)
    monkeypatch.setenv("HERMES_API_KEY", "test-key")
    monkeypatch.delenv("QAI_PUBLIC_BASE_URL", raising=False)
    from hermes_as_mcp import ask as a
    from qai_utils import mcp_caller
    a._model_routes_cache.update(routes=None, at=0.0)
    tok = mcp_caller.set_caller(mcp_caller.Caller(kind="external", name="hong.gd", reason="test"))
    try:
        return asyncio.run(a.ask(question="ABC123 LOT 어디 있어?", model="codemate/CodeLLMMax", **kw))
    finally:
        mcp_caller.reset_caller(tok)


def test_한_턴을_끝까지_정리한다(monkeypatch):
    store = _store()
    url, server = _serve(_gateway())
    try:
        out = _ask(monkeypatch, url)
    finally:
        server.should_exit = True

    assert out["status"] == "ok", out["warnings"]
    assert out["answer"] == "ABC123 LOT 은 현재 PHOTO 공정(STEP 120)에 있습니다."
    joined = "\n".join(out["reasoning"])
    assert "LOT 조회 툴이 필요" in joined and "LOT 정보를 조회하겠습니다." in joined
    assert "PHOTO 공정" not in joined, "답변이 reasoning 에 중복으로 들어갔다"

    calls = out["context"]["tool_calls"]
    assert [c["name"] for c in calls] == ["skill_view", "mcp_qai_quality_lot_info"]
    lot = calls[1]
    assert lot["status"] == "completed" and lot["result_id"] == RID
    assert lot["ref"] == "ab12cd34" and "ABC123" in lot["args_summary"]
    assert "result_id" not in calls[0], "메타 툴에 결과가 붙었다"
    assert out["context"]["data_refs"] == ["ab12cd34"]
    assert out["context"]["analysis_summary"][0].startswith("mcp_qai_quality_lot_info")

    assert out["context"]["model"] == "CodeLLMMax", "호출자 모델을 따르지 않았다"
    assert SEEN["chat"]["model"] == "CodeLLMMax" and SEEN["chat"]["system_message"]
    assert out["context"]["usage"]["input_tokens"] == 120 and "note" in out["context"]["usage"]
    assert out["session_id"].startswith("ext-mcp-") and out["warnings"] == []
    assert store.get_ext_session_owner(out["session_id"])["sabun"] == "11111", "세션 주인을 안 적었다"


def test_늦으면_timeout_과_부분_결과(monkeypatch):
    from hermes_as_mcp import ask as a
    _store()
    monkeypatch.setattr(a, "_MIN_TIMEOUT_S", 1)
    url, server = _serve(_gateway(slow=True))
    try:
        out = _ask(monkeypatch, url, timeout_s=2)
    finally:
        server.should_exit = True
    assert out["status"] == "timeout"
    assert any("timeout_s=2" in w for w in out["warnings"])
    assert [c["status"] for c in out["context"]["tool_calls"]] == ["completed", "running"]
    assert SEEN.get("stopped") == "run-1", "시간 초과 때 게이트웨이 실행을 멈추지 않았다"
