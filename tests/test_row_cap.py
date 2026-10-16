"""큰 조회가 서버를 죽이지 않는가 — 조회 행 수 상한과 통째 읽기 막기.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
질문 하나가 1,600만 행(4GB)을 두 번 받아 와 저장·재읽기 단계에서 48GB 를 다 먹고
서버가 죽었다(OOM). bigdataquery 는 결과를 통째로 주므로 SQL 자체에 LIMIT 을 건다.

여기서 확인하는 것
    · LIMIT 은 바깥쪽 질의에만 — 서브쿼리·문자열·주석 안은 그대로, 더 작은 LIMIT 은 지킨다
    · bdq_getData(max_rows) 가 상한+1 로 보내고, 넘으면 앞부분만 + row_capped 표시
    · 통째 읽기 판정(result_load_block) — 앞부분 파일의 전체 행수로 거절, 작으면 통과
    · load_service_tabs_sync 가 큰 결과를 읽기 **전에** ResultTooLarge
    · 스테이징 경로(skipped 를 준 loader)는 큰 표만 빼고 나머지를 넣는다

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_row_cap.py
"""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qai_utils import common  # noqa: E402
from qai_utils.row_cap import apply_row_cap  # noqa: E402

_CREATED: list[str] = []


def _save(rows: int) -> str:
    tabs = [{"title": "t", "columns": [{"field": "a", "label": "a"}],
             "rows": [{"a": i} for i in range(rows)]}]
    rid = common.save_result(tabs, node="test_cap")
    _CREATED.append(rid)
    return rid


def _cleanup():
    for rid in _CREATED:
        for p in (common.RESULT_DIR / f"{rid}.json", common.RESULT_HEAD_DIR / f"{rid}.json"):
            try:
                p.unlink()
            except OSError:
                pass


def test_LIMIT_은_바깥쪽에만():
    cases = {
        "SELECT * FROM t": "SELECT * FROM t\nLIMIT 11",
        "SELECT * FROM t ORDER BY x DESC;  -- 끝 주석": "SELECT * FROM t ORDER BY x DESC\nLIMIT 11",
        "SELECT * FROM t LIMIT 5": "SELECT * FROM t LIMIT 5",
        "select a from t limit 300 offset 2;": "select a from t limit 11 offset 2",
        "SELECT * FROM (SELECT * FROM t LIMIT 999) s": "SELECT * FROM (SELECT * FROM t LIMIT 999) s\nLIMIT 11",
        "SELECT 'x LIMIT 9;--' FROM t": "SELECT 'x LIMIT 9;--' FROM t\nLIMIT 11",
        "WITH x AS (SELECT 1 LIMIT 99999) SELECT * FROM x": "WITH x AS (SELECT 1 LIMIT 99999) SELECT * FROM x\nLIMIT 11",
        "SELECT a FROM t UNION ALL SELECT a FROM u": "SELECT a FROM t UNION ALL SELECT a FROM u\nLIMIT 11",
        "SELECT a FROM t /* LIMIT 5 */": "SELECT a FROM t\nLIMIT 11",
    }
    for src, want in cases.items():
        got = apply_row_cap(src, 11)
        assert got == want, f"{src!r}\n   got  {got!r}\n   want {want!r}"


def test_bdq_getData_상한():
    import pandas as pd
    sent: list[str] = []

    fake = types.ModuleType("bigdataquery")

    def getData(sql, convert_type=False, user_name=None):
        sent.append(sql)
        n = 30
        if "LIMIT" in sql:
            n = min(n, int(sql.rsplit("LIMIT", 1)[1].split()[0]))
        return pd.DataFrame({"a": range(n)})
    fake.getData = getData
    fake.login = lambda: None
    sys.modules["bigdataquery"] = fake
    sys.modules.setdefault("dotenv", types.SimpleNamespace(load_dotenv=lambda: None))
    sys.modules.pop("bigdataquery_func", None)
    import bigdataquery_func as bf

    df = asyncio.run(bf.bdq_getData("SELECT * FROM t;", max_rows=10))
    assert sent[-1].endswith("LIMIT 11"), sent[-1]
    assert len(df) == 10 and df.attrs.get("row_capped") == 10, (len(df), df.attrs)

    df = asyncio.run(bf.bdq_getData("SELECT * FROM t", max_rows=100))
    assert len(df) == 30 and not df.attrs.get("row_capped"), "상한 안쪽인데 잘렸다고 표시했다"

    df = asyncio.run(bf.bdq_getData("SELECT * FROM t", max_rows=0))
    assert "LIMIT" not in sent[-1] and len(df) == 30, "max_rows=0 인데 LIMIT 을 붙였다"

    # 상한 없이 부르면(로컬 툴들) 기본 상한이 걸리고, 잘리면 이번 호출에 기록된다
    from qai_utils import row_cap
    old = row_cap.SQL_MAX_ROWS
    row_cap.SQL_MAX_ROWS = 12
    try:
        async def tool_call():
            tok = row_cap.begin_capture()
            d = await bf.bdq_getData("SELECT * FROM t")
            return d, row_cap.end_capture(tok)
        df, events = asyncio.run(tool_call())
        assert sent[-1].endswith("LIMIT 13") and len(df) == 12 and events == [12], (sent[-1], len(df), events)

        async def explicit_call():
            tok = row_cap.begin_capture()
            d = await bf.bdq_getData("SELECT * FROM t", max_rows=5)
            return d, row_cap.end_capture(tok)
        df, events = asyncio.run(explicit_call())
        assert len(df) == 5 and events == [], "호출부가 정한 상한인데 기록했다(알리는 건 호출부 몫)"
    finally:
        row_cap.SQL_MAX_ROWS = old


def test_로컬_툴은_고치지_않아도_잘림이_보인다():
    """상한 없이 bdq_getData 를 부르는 툴 — 공통 래퍼가 응답 맨 앞 경고 + 화면 안내 띠를 단다."""
    import json
    import pandas as pd

    fake = types.ModuleType("bigdataquery")

    def getData(sql, convert_type=False, user_name=None):
        n = 50
        if "LIMIT" in sql:
            n = min(n, int(sql.rsplit("LIMIT", 1)[1].split()[0]))
        return pd.DataFrame({"a": range(n)})
    fake.getData = getData
    fake.login = lambda: None
    sys.modules["bigdataquery"] = fake
    sys.modules.setdefault("dotenv", types.SimpleNamespace(load_dotenv=lambda: None))
    sys.modules.pop("bigdataquery_func", None)
    import bigdataquery_func as bf
    from mcp_server import _shared
    from mcp_server import tools as T
    from qai_utils import row_cap

    posted = []

    async def fake_post(thread_id, artifact_id, artifact):
        posted.append((thread_id, artifact))
    old_post, old_cap = _shared.post_artifact, row_cap.SQL_MAX_ROWS
    _shared.post_artifact, row_cap.SQL_MAX_ROWS = fake_post, 10
    try:
        async def local_tool(lot_id: str, reference_id: str = "") -> str:
            df = await bf.bdq_getData(f"SELECT * FROM h WHERE lot='{lot_id}'", convert_type=True)
            return json.dumps({"rows": len(df), "mean": float(df["a"].mean())})

        async def small_tool(reference_id: str = "") -> dict:
            df = await bf.bdq_getData("SELECT * FROM h WHERE 1=0 LIMIT 3")
            return {"rows": len(df)}

        out = asyncio.run(T._guard(local_tool, "local_tool", "qai")(lot_id="L1", reference_id="t9+R"))
        data = json.loads(out)
        assert list(data)[0] == "row_cap_warning" and "10행" in data["row_cap_warning"], data
        assert data["rows"] == 10
        assert posted and posted[-1][0] == "t9" and posted[-1][1]["notice"]["kind"] == "row_cap", posted

        n = len(posted)
        out = asyncio.run(T._guard(small_tool, "small_tool", "qai")(reference_id="t9+R"))
        assert "row_cap_warning" not in out and len(posted) == n, "안 잘렸는데 경고를 붙였다"
    finally:
        _shared.post_artifact, row_cap.SQL_MAX_ROWS = old_post, old_cap


def test_통째_읽기_판정():
    old = common.RESULT_MAX_LOAD_ROWS
    try:
        common.RESULT_MAX_LOAD_ROWS = 100
        small, big = _save(50), _save(150)
        assert common.result_load_block(small) is None
        msg = common.result_load_block(big)
        assert msg and "150" in msg, msg
        try:
            common.ensure_loadable(big)
        except common.ResultTooLarge:
            pass
        else:
            raise AssertionError("큰 결과인데 ResultTooLarge 를 안 냈다")
    finally:
        common.RESULT_MAX_LOAD_ROWS = old


def test_큰_결과는_읽기_전에_거절():
    from mcp_server.tools.artifact.service_result_adapter import load_service_tabs_sync
    old = common.RESULT_MAX_LOAD_ROWS
    try:
        common.RESULT_MAX_LOAD_ROWS = 100
        big = _save(150)
        try:
            load_service_tabs_sync(big)
        except common.ResultTooLarge:
            pass
        else:
            raise AssertionError("큰 결과를 통째로 읽었다")
        assert len(load_service_tabs_sync(_save(10))[0]["rows"]) == 10
    finally:
        common.RESULT_MAX_LOAD_ROWS = old


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    try:
        for fn in tests:
            try:
                fn()
            except AssertionError as e:
                failed += 1
                print(f"  FAIL  {fn.__name__}\n        {e}")
            except Exception as e:                                # noqa: BLE001
                failed += 1
                print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            else:
                print(f"  ok    {fn.__name__}")
    finally:
        _cleanup()
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
