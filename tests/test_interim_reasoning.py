"""툴 호출 전의 "중간 말" 이 끝나고 사라지지 않는가 — 추론 패널로 옮겨지는가.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
한 질문 안에서 모델은 여러 번 말한다("조회해 보겠습니다" → 툴 → … → 최종 답변).
Hermes 는 그 말들을 전부 assistant.delta 로 이어 흘리고, 끝에는 마지막 답변만
준다. 그래서 진행 중에는 해석 칸에 중간 말이 보이다가 끝나는 순간 사라졌다.

여기서 확인하는 것
    · 툴이 시작되면 그 직전 말이 reasoning 으로 나가고 answer_reset 이 뒤따르는가
    · 최종 답변에는 중간 말이 섞이지 않는가
    · 끝난 뒤 저장되는 추론(payload.reasoning)에 중간 말이 순서대로 남는가 ← 새로고침 후에도
    · completed 가 비었을 때 폴백이 중간 말까지 붙여 쓰지 않는가
    · 툴 없이 바로 답하면 아무것도 옮기지 않는가
    · app_server 가 answer_reset 을 화면까지 넘기고, 재접속 replay 에는 넣지 않는가
    · 프론트의 스트림 처리 세 곳이 모두 answer_reset 을 아는가

Hermes 는 httpx.MockTransport 로 대신한다(실제 0.19 세션 스트림의 이벤트 모양).

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_interim_reasoning.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx  # noqa: E402

from hermes_bridge import hermes_session_agent as hsa  # noqa: E402


def _sse(events: list[dict]) -> bytes:
    return "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events).encode("utf-8")


def _run(events: list[dict]) -> list[dict]:
    """가짜 Hermes 로 한 턴을 돌려 브리지가 내보낸 이벤트를 모두 돌려준다."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/stream"):
            return httpx.Response(200, content=_sse(events),
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(409)                     # 세션 이미 있음 = 정상

    real = httpx.AsyncClient
    hsa.httpx.AsyncClient = lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k)
    try:
        async def go():
            return [e async for e in hsa.stream_agent("질문", model="GaussO3.7")]
        return asyncio.run(go())
    finally:
        hsa.httpx.AsyncClient = real


def _delta(text):
    return {"event": "assistant.delta", "delta": text}


def _tool(name):
    return {"event": "tool.started", "tool_name": name}


def _cot(text):
    return {"event": "tool.progress", "tool_name": "_cot", "delta": text}


FINAL = "B 제품 Step 3 의 CPK 는 0.92 로 기준(1.33) 미달입니다."

TURN = [
    _cot("사용자가 CPK 를 묻는다."),
    _delta("SPC 데이터를 "), _delta("조회해 보겠습니다."),
    _tool("spc_grade_item"),
    _delta("A grade 항목의 CPK 를 계산하겠습니다."),
    _tool("cpk_ppk_calculation"),
    _delta(FINAL),
    {"event": "assistant.completed", "content": FINAL},
    {"event": "run.completed", "usage": {}},
]


def test_툴_직전_말이_추론으로_옮겨지고_해석칸을_비운다():
    out = [e for e in _run(TURN) if e["event"] in ("reasoning", "answer_reset", "token")]
    kinds = [(e["event"], (e.get("delta") or "").strip()) for e in out]
    first_tool = kinds.index(("reasoning", "SPC 데이터를 조회해 보겠습니다."))
    assert kinds[first_tool + 1] == ("answer_reset", ""), f"옮긴 뒤 해석 칸을 안 비운다: {kinds}"
    assert ("reasoning", "A grade 항목의 CPK 를 계산하겠습니다.") in kinds
    assert sum(1 for k, _ in kinds if k == "answer_reset") == 2
    # 최종 답변은 마지막 reset 뒤에 토큰으로만 온다.
    last_reset = max(i for i, (k, _) in enumerate(kinds) if k == "answer_reset")
    assert [t for k, t in kinds[last_reset:] if k == "token"] == [FINAL]


def test_최종_답변에는_중간_말이_없다():
    done = _run(TURN)[-1]
    assert done["event"] == "done"
    assert done["answer"] == FINAL, done["answer"]
    assert done["payload"]["insights"] == [FINAL]


def test_저장되는_추론에_중간_말이_순서대로_남는다():
    reasoning = "".join(_run(TURN)[-1]["payload"].get("reasoning") or [])
    order = [reasoning.find(t) for t in (
        "사용자가 CPK 를 묻는다.", "SPC 데이터를 조회해 보겠습니다.",
        "A grade 항목의 CPK 를 계산하겠습니다.")]
    assert -1 not in order, f"추론에 빠진 말이 있다: {reasoning!r}"
    assert order == sorted(order), f"순서가 틀렸다: {reasoning!r}"
    assert FINAL not in reasoning, "최종 답변이 추론에 복제됐다"


def test_completed_가_비면_마지막_조각만_답이_된다():
    turn = [e for e in TURN if e["event"] != "assistant.completed"]
    assert _run(turn)[-1]["answer"] == FINAL


def test_툴_없이_바로_답하면_아무것도_안_옮긴다():
    out = _run([_delta("안녕하세요. "), _delta("무엇을 도와드릴까요?"),
                {"event": "assistant.completed", "content": "안녕하세요. 무엇을 도와드릴까요?"},
                {"event": "run.completed", "usage": {}}])
    assert not [e for e in out if e["event"] in ("answer_reset", "reasoning")]
    assert out[-1]["answer"] == "안녕하세요. 무엇을 도와드릴까요?"
    assert "reasoning" not in out[-1]["payload"]


def test_말없이_툴부터_부르면_reset_을_안_보낸다():
    out = _run([_tool("get_lot_info"), _delta(FINAL),
                {"event": "assistant.completed", "content": FINAL},
                {"event": "run.completed", "usage": {}}])
    assert not [e for e in out if e["event"] == "answer_reset"]


def test_app_server_가_answer_reset_을_넘기고_replay_하지_않는다():
    src = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    sse = src[src.index("async def _sse_from_session"):src.index("_SSE_HEADERS =")]
    assert '"answer_reset"' in sse, "SSE 로 화면에 안 넘긴다"
    producer = src[src.index("async def producer():"):]
    assert '"answer_reset"' in producer[:producer.index('"done"')], "producer 가 버린다"
    buffered = src[src.index("def put(self, event: dict):"):src.index("def close(self):")]
    assert "answer_reset" not in buffered, \
        "재접속 replay 에 넣으면 지난 reset 이 지금 보이는 답변까지 지운다"


def test_프론트_스트림_처리_세_곳이_모두_answer_reset_을_안다():
    src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    tokens = src.count('evt.event === "token"')
    resets = src.count('evt.event === "answer_reset"')
    assert tokens == resets == 3, f"token 처리 {tokens}곳, answer_reset 처리 {resets}곳"



def test_프론트는_짧은_말을_해석칸에_바로_띄우지_않는다():
    """중간 말은 대개 한 줄이다. 일정 길이 전에는 해석 칸에 안 띄워야 깜빡이지 않는다."""
    import re
    src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    m = re.search(r"const ANSWER_HOLD_CHARS = (\d+);", src)
    assert m, "해석 칸 보류 길이가 없다"
    assert 60 <= int(m.group(1)) <= 300, f"보류 길이가 이상하다: {m.group(1)}"
    assert "pendingAnswerRaw.length >= ANSWER_HOLD_CHARS" in src, \
        "해석 칸이 길이와 상관없이 바로 뜬다 — 중간 말이 떴다 사라진다"
    # 짧은 중간 말 예시가 실제로 보류 길이보다 짧아야 의미가 있다.
    assert len("SPC 데이터를 조회해 보겠습니다.") < int(m.group(1))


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
