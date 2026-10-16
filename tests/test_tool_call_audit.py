"""툴 호출 이력 — 시작할 때 질문과 함께 먼저 남고, 끝나면 그 줄이 갱신되는가.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
1,600만 행 조회가 서버를 죽였는데 호출이 끝나지 못해 로그에도 DB 에도 누가 무엇을
물었는지 남지 않았다. 이제 시작 때 'running' + 질문으로 먼저 쓰고, 끝나면 갱신한다.

    · start_tool_call → status=running, question 이 남는다
    · record_tool_call(call_id=) → 같은 줄이 ok 로 바뀌고 question 은 그대로
    · call_id 가 없거나 그 줄이 없으면 새로 쓴다(다운로드 발급 등)
    · _input_text — question 인자가 우선, 없으면 상관키를 뺀 나머지 인자
    · _guard 를 지난 호출 하나가 시작·종료 한 줄로 남는다
    · question 은 사람이 대화창에 쓴 질문, tool_input 은 LLM 이 툴에 넘긴 인자

실행:  python3 tests/test_tool_call_audit.py   (SQLAlchemy 가 없으면 건너뛴다)
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import sqlalchemy
    from sqlalchemy import create_engine, text
except ImportError:                                               # pragma: no cover
    sqlalchemy = None

_DDL = """CREATE TABLE mcp_tool_calls (
    id TEXT PRIMARY KEY, tool_name TEXT NOT NULL, server TEXT NOT NULL DEFAULT '',
    caller_kind TEXT NOT NULL DEFAULT '', caller_name TEXT NOT NULL DEFAULT '',
    user_id TEXT, loginid TEXT NOT NULL DEFAULT '', reference_id TEXT, thread_id TEXT,
    result_id TEXT, status TEXT NOT NULL DEFAULT 'ok', duration_ms INT NOT NULL DEFAULT 0,
    result_chars INT NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '', question TEXT,
    tool_input TEXT, created_at TEXT NOT NULL)"""
_DDL_MSG = """CREATE TABLE chat_messages (
    id TEXT PRIMARY KEY, thread_id TEXT, role TEXT, content TEXT, created_at TEXT)"""


def _store():
    engine = create_engine("sqlite://", future=True, connect_args={"check_same_thread": False},
                           poolclass=sqlalchemy.pool.StaticPool)
    with engine.begin() as conn:
        conn.execute(text(_DDL))
        conn.execute(text(_DDL_MSG))
    fake = types.ModuleType("db_connect")
    fake.get_engine_eve = lambda: engine
    sys.modules["db_connect"] = fake
    sys.modules.pop("qai_store", None)
    import qai_store
    return qai_store, engine


def _rows(engine):
    with engine.begin() as conn:
        return [r._asdict() for r in conn.execute(text("SELECT * FROM mcp_tool_calls ORDER BY created_at"))]


def _skip() -> bool:
    if sqlalchemy is None:
        print("  skip  SQLAlchemy 없음")
        return True
    return False


def test_시작에_질문과_running_끝나면_갱신():
    if _skip():
        return
    s, engine = _store()
    cid = s.start_tool_call(tool_name="query_quality_data", server="qaisql",
                            caller_kind="external", caller_name="hong",
                            question="KSL19 라인 SPC SPEC 기준정보 전부")
    r = _rows(engine)
    assert len(r) == 1 and r[0]["status"] == "running" and r[0]["question"].startswith("KSL19"), r
    s.record_tool_call(tool_name="query_quality_data", server="qaisql", call_id=cid,
                       status="ok", duration_ms=1234, result_id="rid1")
    r = _rows(engine)
    assert len(r) == 1, "시작 줄을 갱신하지 않고 새 줄을 썼다"
    assert r[0]["status"] == "ok" and r[0]["duration_ms"] == 1234 and r[0]["result_id"] == "rid1"
    assert r[0]["question"].startswith("KSL19"), "끝날 때 질문이 지워졌다"


def test_시작_줄이_없으면_새로_쓴다():
    if _skip():
        return
    s, engine = _store()
    s.record_tool_call(tool_name="download.issued", detail="fmt=xlsx")
    s.record_tool_call(tool_name="x", call_id="no-such-id", question="q")
    r = _rows(engine)
    assert [x["tool_name"] for x in r] == ["download.issued", "x"] and r[1]["question"] == "q", r


def test_입력_요약():
    from mcp_server.tools import _input_text
    assert _input_text({"question": " 불량률 ", "reference_id": "a+b"}) == "불량률"
    got = json.loads(_input_text({"lot_id": "L1", "reference_id": "a+b", "supersedes": None}))
    assert got == {"lot_id": "L1"}, got
    assert _input_text({"reference_id": "a+b"}) == ""


def test_가드를_지난_호출이_한_줄로_남는다():
    if _skip():
        return
    s, engine = _store()
    from mcp_server import tools as T

    async def my_tool(question: str, reference_id: str = "") -> str:
        rows = _rows(engine)
        assert rows and rows[0]["status"] == "running", "실행 중인데 시작 기록이 없다"
        return json.dumps({"result_id": "r9"})

    with engine.begin() as conn:
        conn.execute(text("INSERT INTO chat_messages VALUES "
                          "('m1','t1','user','지난주 질문','2026-01-01T00:00:00'),"
                          "('m2','t1','assistant','답','2026-01-01T00:00:01'),"
                          "('m3','t1','user','KSL19 라인별 불량률 좀 보여줘','2026-01-01T00:01:00'),"
                          "('m4','t2','user','남의 대화','2026-01-01T00:02:00')"))

    guarded = T._guard(my_tool, "my_tool", "qaisql")
    asyncio.run(guarded(question="라인별 불량률", reference_id="t1+REF_1"))
    r = _rows(engine)
    assert len(r) == 1 and r[0]["status"] == "ok", r
    assert r[0]["question"] == "KSL19 라인별 불량률 좀 보여줘", "사람이 쓴 질문이 아니다"
    assert r[0]["tool_input"] == "라인별 불량률", "LLM 이 넘긴 입력이 안 남았다"
    assert r[0]["result_id"] == "r9" and r[0]["thread_id"] == "t1"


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
            import traceback
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            traceback.print_exc()
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
