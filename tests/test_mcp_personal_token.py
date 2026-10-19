"""개인 MCP 토큰 — 사람마다 발급하고, 그 토큰으로 들어온 호출은 loginid 로 남는가.

    · 발급하면 wave_ 로 시작하는 토큰이 생기고, 재발급하면 이전 것은 폐기된다
    · lookup 은 유효한 토큰만 loginid 로 — 폐기·모르는 토큰은 None, 쓴 시각을 남긴다
    · mcp_auth.decide: 개인 토큰이면 통과하고 이름이 loginid(service-token:<loginid>)
    · 판정은 1분 기억하되, forget_token 하면 재발급이 바로 반영된다
    · 조회가 터지면 거부하되 그 판정은 기억하지 않는다

실행:  python3 tests/test_mcp_personal_token.py   (SQLAlchemy 가 없으면 저장소 쪽은 건너뛴다)
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qai_utils import mcp_auth  # noqa: E402

try:
    import sqlalchemy
    from sqlalchemy import create_engine, text
except ImportError:                                               # pragma: no cover
    sqlalchemy = None

_DDL = """CREATE TABLE mcp_tokens (token TEXT PRIMARY KEY, user_id TEXT NOT NULL,
    loginid TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT)"""


def _store():
    engine = create_engine("sqlite://", future=True, connect_args={"check_same_thread": False},
                           poolclass=sqlalchemy.pool.StaticPool)
    with engine.begin() as conn:
        conn.execute(text(_DDL))
    fake = types.ModuleType("db_connect")
    fake.get_engine_eve = lambda: engine
    sys.modules["db_connect"] = fake
    sys.modules.pop("qai_store", None)
    import qai_store
    return qai_store, engine


def test_발급_재발급_조회():
    if sqlalchemy is None:
        print("  skip  SQLAlchemy 없음")
        return
    s, engine = _store()
    assert s.get_mcp_token("u1") is None
    a, revoked = s.issue_mcp_token("u1", "hong.gd")
    assert a["token"].startswith("wave_") and revoked == []
    assert s.get_mcp_token("u1")["token"] == a["token"]
    assert s.lookup_mcp_token(a["token"]) == "hong.gd"
    with engine.begin() as conn:
        used = conn.execute(text("SELECT last_used_at FROM mcp_tokens WHERE token=:t"), {"t": a["token"]}).scalar()
    assert used, "쓴 시각을 안 남겼다"

    b, revoked = s.issue_mcp_token("u1", "hong.gd")
    assert revoked == [a["token"]] and b["token"] != a["token"]
    assert s.lookup_mcp_token(a["token"]) is None, "재발급했는데 이전 토큰이 산다"
    assert s.lookup_mcp_token(b["token"]) == "hong.gd"
    assert s.lookup_mcp_token("wave_nope") is None and s.lookup_mcp_token("plain") is None
    s.issue_mcp_token("u2", "lee.b")
    assert s.get_mcp_token("u1")["token"] == b["token"], "남의 발급이 내 토큰을 건드렸다"


def test_접속_판정():
    import os
    os.environ.pop("QAI_MCP_AUTH", None)
    os.environ["QAI_MCP_TOKENS"] = "shared:sharedtok"
    calls = []

    def lookup(tok):
        calls.append(tok)
        return {"wave_ok": "hong.gd"}.get(tok)
    mcp_auth.set_personal_lookup(lookup)
    try:
        h = lambda t: {"authorization": f"Bearer {t}"}
        assert mcp_auth.decide(client_host="10.0.0.5", headers=h("sharedtok")) == (True, "service-token:shared")
        assert mcp_auth.decide(client_host="10.0.0.5", headers=h("wave_ok")) == (True, "service-token:hong.gd")
        ok, why = mcp_auth.decide(client_host="10.0.0.5", headers=h("wave_bad"))
        assert not ok and "폐기" in why, why
        n = len(calls)
        mcp_auth.decide(client_host="10.0.0.5", headers=h("wave_ok"))
        assert len(calls) == n, "1분 안인데 DB 를 또 봤다"
        mcp_auth.forget_token("wave_ok")
        mcp_auth.decide(client_host="10.0.0.5", headers=h("wave_ok"))
        assert len(calls) == n + 1, "forget_token 뒤에도 기억한 판정을 썼다"

        def boom(tok):
            raise RuntimeError("db down")
        mcp_auth.set_personal_lookup(boom)
        assert mcp_auth.decide(client_host="10.0.0.5", headers=h("wave_ok"))[0] is False
        mcp_auth.set_personal_lookup(lookup)
        assert mcp_auth.decide(client_host="10.0.0.5", headers=h("wave_ok"))[0] is True, \
            "DB 오류 판정을 기억했다"
    finally:
        mcp_auth.set_personal_lookup(None)
        os.environ.pop("QAI_MCP_TOKENS", None)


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
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
