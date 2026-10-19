"""되묻기(clarify)와 끼어들기(실행 중 새 질문).

이 테스트가 지키는 것
───────────────────────────────────────────────────────────────────────────────
Hermes API 서버는 clarify 콜백을 안 넣어서 웹에서는 "Clarify tool is not available" 이
났다. 우리 콜백(게이트웨이 플러그인)과 app_server 의 대기 슬롯이 그 자리를 메운다.

  · 질문 카드가 오면 대기 슬롯이 열리고, 답하면 롱폴링이 그 답을 돌려준다
  · 정지·끼어들기는 기다리는 질문을 깨운다 — 안 그러면 에이전트가 답을 기다리며 정지를 못 본다
  · 다른 대화의 질문에는 답할 수 없다
  · 콜백은 실패를 예외가 아니라 모델에게 하는 말로 돌려준다(툴 오류로 세지 않게)
  · 콜백은 다른 플랫폼이 이미 넣은 콜백을 덮지 않는다
  · 끼어들기는 정지와 같은 interrupt 를 쓰되, 중간 답변을 "중단됨" 으로 남긴다
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from hermes_bridge import fine_progress as fp  # noqa: E402

app = FastAPI()
app.include_router(fp.router)
client = TestClient(app)


def _post_card(thread_id: str, cid: str, **extra):
    card = {"id": cid, "question": "어느 기간을 볼까요?", "choices": ["8월", "9월"],
            "status": "pending", **extra}
    r = client.post("/internal/hermes/progress", json={
        "thread_id": thread_id, "artifact": {"clarify": card}, "artifact_id": f"clarify::{cid}"})
    assert r.status_code == 200, r.text
    return card


def _reset(thread_id: str):
    fp.drop_fine_queue(thread_id)
    for k in [k for k, v in fp._clarify.items() if v["thread_id"] == thread_id]:
        fp._clarify.pop(k, None)
    fp.get_fine_queue(thread_id)        # 화면 스트림이 열린 상태(턴 진행 중)를 흉내낸다


def test_no_live_stream_drops_card_and_stage():
    """턴이 끝난 뒤(또는 화면 없는 호출) 온 카드·진행은 버린다 — 받아 두면 아무도 안 치우고,
    다음 턴 답변에 지난 카드가 붙는다."""
    _reset("t-z")
    fp.drop_fine_queue("t-z")
    r = client.post("/internal/hermes/progress", json={
        "thread_id": "t-z", "node": "executor", "artifact": {"sql": "S"}, "artifact_id": "a1"})
    assert r.status_code == 200 and r.json().get("dropped"), r.text
    assert "t-z" not in fp._fine_queues and fp.list_artifacts("t-z") == []


def test_card_opens_slot_and_answer_is_returned():
    _reset("t-a")
    _post_card("t-a", "c1")
    assert fp.pending_clarify("t-a")["card"]["id"] == "c1"
    r = client.get("/internal/hermes/clarify/c1", params={"thread_id": "t-a", "wait": 0.05})
    assert r.json()["status"] == "pending", "답이 없는데 pending 이 아니다"
    assert fp.resolve_clarify("t-a", "c1", "9월") == "answered"
    r = client.get("/internal/hermes/clarify/c1", params={"thread_id": "t-a", "wait": 5})
    assert r.json() == {"status": "answered", "answer": "9월"}
    assert fp.pending_clarify("t-a") is None


def test_answer_updates_card_for_screen_and_payload():
    _reset("t-b")
    _post_card("t-b", "c2")
    q = fp.get_fine_queue("t-b")
    while not q.empty():
        q.get_nowait()
    fp.resolve_clarify("t-b", "c2", "8월")
    ev = q.get_nowait()
    assert ev["event"] == "artifact" and ev["artifact"]["clarify"]["status"] == "answered"
    assert ev["artifact"]["clarify"]["answer"] == "8월"
    saved = fp.pop_artifacts("t-b")
    assert saved and saved[0]["clarify"]["answer"] == "8월", "답이 done payload 에 안 남는다"


def test_other_thread_cannot_answer():
    _reset("t-c")
    _post_card("t-c", "c3")
    assert fp.resolve_clarify("t-other", "c3", "x") == "missing"
    r = client.get("/internal/hermes/clarify/c3", params={"thread_id": "t-other", "wait": 0})
    assert r.json()["status"] == "missing"


def test_second_answer_is_rejected():
    _reset("t-d")
    _post_card("t-d", "c4")
    assert fp.resolve_clarify("t-d", "c4", "8월") == "answered"
    assert fp.resolve_clarify("t-d", "c4", "9월") == "answered"
    assert fp._clarify["c4"]["answer"] == "8월", "두 번째 답이 첫 답을 덮었다"


def test_stop_and_interrupt_wake_waiter():
    _reset("t-e")
    _post_card("t-e", "c5")
    _post_card("t-e", "c6")
    assert fp.cancel_clarifies("t-e", "interrupted") == 2
    r = client.get("/internal/hermes/clarify/c5", params={"thread_id": "t-e", "wait": 5})
    assert r.json()["status"] == "interrupted"


def test_plugin_marks_expired():
    _reset("t-f")
    _post_card("t-f", "c7")
    _post_card("t-f", "c7", status="expired")
    assert fp._clarify["c7"]["status"] == "expired"
    assert fp.resolve_clarify("t-f", "c7", "늦은 답") == "expired"


# ── 게이트웨이 쪽 콜백 ─────────────────────────────────────────────────────────

def _load_bridge():
    path = ROOT / ".hermes" / "plugins" / "quality_plugin" / "clarify_bridge.py"
    spec = importlib.util.spec_from_file_location("qai_clarify_bridge_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}

    def json(self):
        return self._data


def _with_fake_httpx(post, get, fn):
    import httpx
    saved = (httpx.post, httpx.get)
    httpx.post, httpx.get = post, get
    try:
        return fn()
    finally:
        httpx.post, httpx.get = saved


def test_callback_returns_user_answer(monkeypatch=None):
    import os
    os.environ["QAI_PROGRESS_URL"] = "http://127.0.0.1:8001/internal/hermes/progress"
    br = _load_bridge()
    posted, asked = [], []

    def post(url, json=None, **k):
        posted.append((url, json))
        return _Resp()

    def get(url, params=None, **k):
        asked.append(url)
        return _Resp(data={"status": "answered" if len(asked) > 1 else "pending", "answer": "9월"})

    cb = br.make_callback("t-x", lambda: None)
    out = _with_fake_httpx(post, get, lambda: cb("어느 기간?", ["8월", "9월"]))
    assert out == "9월"
    url, body = posted[0]
    assert url.endswith("/progress") and body["thread_id"] == "t-x"
    assert body["artifact"]["clarify"]["choices"] == ["8월", "9월"]
    assert body["artifact_id"].startswith("clarify::")
    assert asked[0].startswith("http://127.0.0.1:8001/internal/hermes/clarify/")


def test_callback_stops_when_agent_interrupted():
    import os
    os.environ["QAI_PROGRESS_URL"] = "http://127.0.0.1:8001/internal/hermes/progress"
    br = _load_bridge()
    agent = types.SimpleNamespace(_interrupt_requested=True)
    out = _with_fake_httpx(lambda *a, **k: _Resp(),
                           lambda *a, **k: (_ for _ in ()).throw(AssertionError("멈췄는데 계속 기다린다")),
                           lambda: br.make_callback("t-x", lambda: agent)("q", None))
    assert "멈췄" in out


def test_callback_without_card_route_tells_model_to_ask_in_answer():
    import os
    os.environ.pop("QAI_PROGRESS_URL", None)
    br = _load_bridge()
    out = br.make_callback("t-x", lambda: None)("q", None)
    assert "직접 물어보세요" in out
    os.environ["QAI_PROGRESS_URL"] = "http://127.0.0.1:8001/internal/hermes/progress"
    out = _with_fake_httpx(lambda *a, **k: _Resp(status=500), lambda *a, **k: _Resp(),
                           lambda: br.make_callback("t-x", lambda: None)("q", None))
    assert "직접 물어보세요" in out


def test_callback_reports_new_message_instead_of_answer():
    import os
    os.environ["QAI_PROGRESS_URL"] = "http://127.0.0.1:8001/internal/hermes/progress"
    br = _load_bridge()
    out = _with_fake_httpx(lambda *a, **k: _Resp(),
                           lambda *a, **k: _Resp(data={"status": "interrupted"}),
                           lambda: br.make_callback("t-x", lambda: None)("q", None))
    assert "새 요청" in out


def test_agent_ref_installs_callback_once():
    br = _load_bridge()
    ref = br.ClarifyAgentRef("t-y")
    agent = types.SimpleNamespace(clarify_callback=None)
    ref[0] = agent
    assert callable(agent.clarify_callback), "에이전트가 들어올 때 콜백이 안 꽂혔다"
    mine = lambda q, c: "mine"                                    # noqa: E731
    other = types.SimpleNamespace(clarify_callback=mine)
    ref2 = br.ClarifyAgentRef("t-y")
    ref2[0] = other
    assert other.clarify_callback is mine, "다른 플랫폼의 콜백을 덮었다"


def test_session_patch_uses_clarify_ref():
    src = (ROOT / ".hermes" / "plugins" / "quality_plugin" / "session_interrupt_patch.py").read_text(encoding="utf-8")
    assert "ClarifyAgentRef" in src


# ── app_server / 화면 연결 ─────────────────────────────────────────────────────

def test_server_wires_interrupt_and_clarify():
    src = (ROOT / "app_server.py").read_text(encoding="utf-8")
    assert '@app.post("/api/threads/{thread_id}/interrupt")' in src
    assert '@app.post("/api/threads/{thread_id}/clarify")\nasync def answer_clarify(' in src, \
        "답변 API 가 async 가 아니면 다른 스레드에서 이벤트를 깨운다"
    assert "async def _halt_run(" in src
    halt = src.split("async def _halt_run(", 1)[1].split("\n@app.", 1)[0]
    assert "cancel_clarifies" in halt, "정지·끼어들기가 기다리는 질문을 안 깨운다"
    assert "session_obj.interrupted = True" in halt and "session_obj.cancelled = True" in halt
    assert "if stream_session.interrupted:" in src, "끼어들기 답변을 중단됨으로 남기지 않는다"


def test_screen_routes_typed_text():
    src = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    body = src.split("const submitMessage = async (event) => {", 1)[1].split("const sendContent", 1)[0]
    assert "pendingClarify" in body and "answerClarify(" in body, "질문이 떠 있을 때 입력이 답으로 안 간다"
    assert "interruptAndSend(" in body, "실행 중 입력이 끼어들기로 안 간다"
    assert "/interrupt`" in src and "/clarify`" in src


def test_interrupted_hermes_notice_is_replaced():
    """끼어들기로 멈추면 Hermes 가 영어 안내문("Operation interrupted: waiting for model
    response (13.0s elapsed).")을 답으로 돌려준다 — 그대로 저장하면 화면에 영어가 뜬다."""
    src = (ROOT / "app_server.py").read_text(encoding="utf-8")
    block = src.split("if stream_session.interrupted:", 1)[1].split("append_message(", 1)[0]
    assert 'startswith("Operation interrupted")' in block
    assert "INTERRUPTED_ANSWER" in block


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:                                    # noqa: BLE001
            failed += 1
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
