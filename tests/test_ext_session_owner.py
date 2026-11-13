"""외부 CLI 위임(hermes_ask) 세션 주인 — 토큰으로 주인을 적고, 그 주인으로 PRP 권한을 본다.

    · 처음 hermes_ask 를 부른 토큰이 세션(ext-…) 주인이 된다. 다른 토큰은 이어 쓰지 못한다
    · 토큰 없이(127.0.0.1) 붙으면 주인 있는 세션은 못 쓴다. 주인 없는 세션은 쓴다
    · hermes_context 는 자기 세션만 읽는다(기록하지 않는다)
    · session_id 는 ext- 로 시작하는 값만 — 웹 대화 ID·경로 문자는 막는다
    · 게이트웨이가 품질 툴을 부를 때(호출자=게이트웨이) 세션 주인의 사번으로 판정한다

실행:  python3 -m pytest tests/test_ext_session_owner.py
"""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sqlalchemy  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

_DDL = [
    """CREATE TABLE app_users (id TEXT PRIMARY KEY, username TEXT, loginid TEXT,
        sabun TEXT, deptname TEXT)""",
    """CREATE TABLE ext_sessions (session_id TEXT PRIMARY KEY, caller_name TEXT NOT NULL,
        user_id TEXT, created_at TEXT NOT NULL, last_used_at TEXT)""",
]


def _store():
    engine = create_engine("sqlite://", future=True, connect_args={"check_same_thread": False},
                           poolclass=sqlalchemy.pool.StaticPool)
    with engine.begin() as conn:
        for d in _DDL:
            conn.execute(text(d))
        conn.execute(text("INSERT INTO app_users VALUES ('u1','홍길동','hong.gd','11111','품질')"))
        conn.execute(text("INSERT INTO app_users VALUES ('u2','김품질','kim.pq','22222','품질')"))
    fake = types.ModuleType("db_connect")
    fake.get_engine_eve = lambda: engine
    fake.get_engine_adam = lambda: engine
    sys.modules["db_connect"] = fake
    sys.modules.pop("qai_store", None)
    import qai_store
    return qai_store


def _as(kind: str, name: str = ""):
    from qai_utils import mcp_caller
    return mcp_caller.set_caller(mcp_caller.Caller(kind=kind, name=name, reason="test"))


def _reset(tok):
    from qai_utils import mcp_caller
    mcp_caller.reset_caller(tok)


def test_처음_부른_토큰이_주인():
    s = _store()
    assert s.claim_ext_session("ext-a", "hong.gd") == "hong.gd"
    assert s.claim_ext_session("ext-a", "hong.gd") == "hong.gd"
    assert s.claim_ext_session("ext-a", "kim.pq") == "hong.gd", "다른 토큰이 주인을 바꿨다"
    row = s.get_ext_session_owner("ext-a")
    assert row["sabun"] == "11111" and row["caller_name"] == "hong.gd"
    assert s.get_ext_session_owner("ext-none") is None


def test_이어쓰기_허용_거절():
    _store()
    from hermes_as_mcp.owner import access_problem
    t = _as("external", "hong.gd")
    try:
        assert access_problem("ext-b", claim=True) == ""
    finally:
        _reset(t)
    t = _as("external", "kim.pq")
    try:
        assert "다른 사용자" in access_problem("ext-b", claim=True)
        assert "다른 사용자" in access_problem("ext-b", claim=False)
    finally:
        _reset(t)
    t = _as("internal", "gateway")                 # 토큰 없이 127.0.0.1
    try:
        assert "개인 토큰" in access_problem("ext-b", claim=True)
        assert access_problem("ext-free", claim=True) == "", "주인 없는 세션은 써야 한다"
    finally:
        _reset(t)


def test_context_는_기록하지_않는다():
    s = _store()
    from hermes_as_mcp.owner import access_problem
    t = _as("external", "hong.gd")
    try:
        assert "세션 기록이 없다" in access_problem("ext-c", claim=False)
    finally:
        _reset(t)
    assert s.get_ext_session_owner("ext-c") is None, "읽기만 했는데 주인이 생겼다"


def test_session_id_형식():
    from hermes_as_mcp.owner import bad_session_id
    assert bad_session_id("ext-mcp-1700000000-ab12cd34") == ""
    assert bad_session_id("3f2b6c1e-1111-2222-3333-444455556666"), "웹 대화 ID 가 통과했다"
    assert bad_session_id("ext-../../etc/x"), "경로 문자가 통과했다"
    assert bad_session_id("")


def test_게이트웨이_호출이면_세션_주인_사번():
    s = _store()
    s.claim_ext_session("ext-d", "kim.pq")
    from qai_utils import common
    t = _as("internal", "gateway")
    try:
        assert common._caller_sabun("ext-d") == "22222"
        assert common._caller_sabun("ext-unknown") == ""
    finally:
        _reset(t)
    t = _as("external", "hong.gd")                 # 개인 토큰 직접 호출은 토큰 주인
    try:
        assert common._caller_sabun("ext-d") == "11111"
    finally:
        _reset(t)


def test_hermes_ask_는_게이트웨이_전에_막는다():
    _store()
    from hermes_as_mcp import ask as a
    out = asyncio.run(a.ask(question="질문", session_id="3f2b6c1e-1111-2222-3333-444455556666"))
    assert out["status"] == "error" and "ext-" in out["warnings"][0]
    import qai_store
    qai_store.claim_ext_session("ext-e", "hong.gd")
    t = _as("external", "kim.pq")
    try:
        out = asyncio.run(a.ask(question="질문", session_id="ext-e"))
    finally:
        _reset(t)
    assert out["status"] == "error" and "다른 사용자" in out["warnings"][0]
