"""큰 결과가 서버 전체를 멈추지 않는가 — 나눠 쓰기와 앞부분 파일.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
데이터를 뽑는 동안 다른 버튼이 하나도 안 들었다. 운영 로그:

    [DIAG][WARN] event loop stalled ~4.36s ...
    "GET /api/result/tool_20261007_094629_... HTTP/1.1" 200 OK

json.dumps / json.loads 는 C 로 돌며 GIL 을 놓지 않는다. 스레드에 넘겨도 그동안
이벤트 루프와 다른 스레드가 전부 멈춘다. 카드 하나 띄울 때마다(GET /api/result)
결과 전체를 파싱했고, SQL 툴도 방금 쓴 파일을 제목 몇 개 얻으려고 통째로 다시 읽었다.

여기서 확인하는 것
    · 나눠 쓴 파일이 예전 한 번에 쓴 것과 **같은 데이터**인가(묶음 경계·빈 표·rows 없는 탭)
    · 큰 결과를 쓰는 동안 이벤트 루프가 오래 멈추지 않는가
    · 앞부분 파일에 앞 N행과 전체 행수가 있고, 없거나 이상한 id 면 None 인가
    · 툴 응답 요약(_tabs_sample)이 앞부분 파일로도 전체 행수·잘림 경고를 맞게 내는가
    · 카드 미리보기와 SQL 툴이 앞부분 파일을 먼저 읽는가
    · 보관기간 청소가 앞부분 폴더까지 지우는가

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_result_head.py
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils import common  # noqa: E402
from qai_utils.json_encoder import SafeEncoder  # noqa: E402

_CREATED: list[str] = []


def _save(tabs, node="test_head") -> str:
    rid = common.save_result(tabs, node=node)
    _CREATED.append(rid)
    return rid


def _cleanup():
    for rid in _CREATED:
        for p in (common.RESULT_DIR / f"{rid}.json", common.RESULT_HEAD_DIR / f"{rid}.json"):
            try:
                p.unlink()
            except OSError:
                pass
    _CREATED.clear()


def _rows(n, start=0):
    return [{"lot": f"LOT_{i:06d}", "v": i * 0.5, "note": f"측정 {i}"} for i in range(start, start + n)]


def _old_way(tabs) -> object:
    """예전 save_result 가 쓰던 내용 — 한 번에 json.dumps."""
    return json.loads(json.dumps({"tabs": tabs}, ensure_ascii=False, cls=SafeEncoder))


def test_나눠_쓴_파일이_예전과_같은_데이터다():
    b = common.RESULT_WRITE_BATCH
    cases = [
        [],
        [{"title": "빈 표", "columns": [], "rows": []}],
        [{"title": "rows 없음", "columns": [{"field": "a"}]}],
        [{"rows": _rows(3)}],                                        # rows 만 있는 탭
        [{"title": "경계", "columns": [{"field": "lot"}], "rows": _rows(b)}],
        [{"title": "경계+1", "rows": _rows(b + 1)},
         {"title": "둘째", "rows": _rows(2 * b + 7, start=10)}],
        [{"title": "특수값", "rows": [{"nan": float("nan"), "dt": datetime(2026, 10, 7, 9, 57),
                                     "q": 'a"b\\c', "nl": "x\ny"}]}],
    ]
    try:
        for tabs in cases:
            rid = _save(tabs)
            got = json.loads((common.RESULT_DIR / f"{rid}.json").read_text(encoding="utf-8"))
            assert got == _old_way(tabs), f"데이터가 달라졌다: {str(tabs)[:80]}"
    finally:
        _cleanup()


def test_반쯤_쓰인_파일을_남기지_않는다():
    try:
        rid = _save([{"title": "t", "rows": _rows(10)}])
        leftovers = [p.name for p in common.RESULT_DIR.glob(f"{rid}*.tmp")]
        leftovers += [p.name for p in common.RESULT_HEAD_DIR.glob(f"{rid}*.tmp")]
        assert not leftovers, f"임시 파일이 남았다: {leftovers}"
    finally:
        _cleanup()


def test_큰_결과를_쓰는_동안_서버가_오래_멈추지_않는다():
    """예전(한 번에 json.dumps)은 같은 크기에서 1초 넘게 멈췄다."""
    tabs = [{"title": "big", "columns": [], "rows": [
        {"lot": f"LOT_{r:07d}", "step": f"STEP_{r % 500:03d}", "item": f"ITEM_{r % 97}",
         "val": r * 0.1, "desc": f"설명 텍스트 {r} 번째 측정값"} for r in range(400_000)]}]

    async def go():
        gaps: list[float] = []
        stop = asyncio.Event()

        async def ticker():
            last = time.perf_counter()
            while not stop.is_set():
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        t = asyncio.create_task(ticker())
        rid = await asyncio.to_thread(common.save_result, tabs, "test_head")
        stop.set()
        await t
        return rid, max(gaps)

    try:
        rid, worst = asyncio.run(go())
        _CREATED.append(rid)
        assert worst < 0.5, f"쓰는 동안 이벤트 루프가 {worst:.2f}s 멈췄다"
    finally:
        _cleanup()


def test_앞부분_파일에_앞_N행과_전체_행수가_있다():
    try:
        n = common.RESULT_HEAD_ROWS
        rid = _save([{"title": "큰 표", "columns": [{"field": "lot"}], "rows": _rows(n + 50)},
                     {"title": "작은 표", "rows": _rows(3)}])
        head = common.load_result_head(rid)
        assert head is not None
        assert [t["title"] for t in head] == ["큰 표", "작은 표"]
        assert head[0]["total_rows"] == n + 50 and len(head[0]["rows"]) == n
        assert head[0]["columns"] == [{"field": "lot"}]
        assert head[1]["total_rows"] == 3 and len(head[1]["rows"]) == 3
    finally:
        _cleanup()


def test_앞부분_파일이_없거나_id_가_이상하면_None():
    assert common.load_result_head("tool_20200101_000000_nope") is None
    for bad in ("", "../x", "a/b", "a\\b", None):
        assert common.load_result_head(bad) is None, bad


def test_요약이_앞부분_파일로도_전체_행수를_맞게_낸다():
    try:
        rid = _save([{"title": "t", "columns": [{"field": "lot"}], "rows": _rows(500)}])
        sample = common._tabs_sample(common.load_result_head(rid), 20)[0]
        assert sample["row_count"] == 500, "앞부분 행수(200)를 전체로 알렸다 — 잘린 표를 전부로 오해한다"
        assert sample["truncated"] is True and "500" in sample["warning"]
        assert len(sample["rows"]) == 20
        # 원래 전체 tabs 로 만든 요약과 같아야 한다.
        full = common._tabs_sample([{"title": "t", "columns": [{"field": "lot"}],
                                     "rows": _rows(500)}], 20)[0]
        assert sample == json.loads(json.dumps(full, ensure_ascii=False))
    finally:
        _cleanup()


def test_카드_미리보기와_SQL_툴이_앞부분_파일을_먼저_읽는다():
    app = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    body = app[app.index("def get_result(result_id"):app.index('@app.get("/api/result/{result_id}/rows")')]
    assert body.index("_load_result_head(") < body.index("_load_cached("), \
        "카드 미리보기가 전체 파일부터 읽는다 — 그동안 서버 전체가 멈춘다"
    limit = int(app.split("PREVIEW_LIMIT = ")[1].split()[0])
    assert limit <= common.RESULT_HEAD_ROWS, "미리보기 행수가 앞부분 파일보다 많다"

    query = (REPO_ROOT / "mcp_server/tools/sql/query.py").read_text(encoding="utf-8")
    assert query.index("load_result_head, result_id") < query.index("await load_service_tabs(result_id)")


def test_보관기간_청소가_앞부분_폴더까지_지운다():
    from qai_utils import retention
    try:
        rid = _save([{"title": "t", "rows": _rows(2)}])
        head = common.RESULT_HEAD_DIR / f"{rid}.json"
        old = time.time() - 30 * 86400
        os.utime(head, (old, old))
        found = retention._expired_files(common.RESULT_DIR, time.time() - 7 * 86400)
        assert head in found, "앞부분 파일이 청소 대상에서 빠졌다 — 무한히 쌓인다"
    finally:
        _cleanup()



_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "tests", "frontend",
              "scripts"}   # scripts/ 는 손으로 돌리는 시험 스크립트 — 서버에서 안 돈다


def test_async_함수_안에서_save_result_를_그냥_부르지_않는다():
    """이벤트 루프 스레드가 직접 쓰면 쓰는 내내 서버 전체가 멈춘다 — save_result_async 를 쓴다.
    asyncio.run 도 찾는다 — async 함수 안에서는 부르는 즉시 RuntimeError 다.

    asyncio.to_thread(save_result, ...) 처럼 **넘기는** 것은 괜찮다(호출이 아니다).
    async 함수 안에 정의된 동기 함수에서 부르는 것도 괜찮다(그 함수는 스레드에서 돈다).
    """
    import ast

    names = {"save_result", "_save_result"}
    bad: list[str] = []
    for path in REPO_ROOT.rglob("*.py"):
        rel = path.relative_to(REPO_ROOT)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue

        def walk(node, in_async):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.AsyncFunctionDef):
                    walk(child, True)
                elif isinstance(child, (ast.FunctionDef, ast.Lambda)):
                    walk(child, False)
                else:
                    if in_async and isinstance(child, ast.Call):
                        f = child.func
                        name = f.id if isinstance(f, ast.Name) else (
                            f.attr if isinstance(f, ast.Attribute) else "")
                        if name in names:
                            bad.append(f"{rel}:{child.lineno} save_result → "
                                       f"await save_result_async(...)")
                        # async 함수 안의 asyncio.run 은 **매번** RuntimeError 다
                        # ("cannot be called from a running event loop").
                        # 바깥 try 가 삼키면 툴이 조용히 실패한다.
                        if (isinstance(f, ast.Attribute) and f.attr == "run"
                                and isinstance(f.value, ast.Name) and f.value.id == "asyncio"):
                            bad.append(f"{rel}:{child.lineno} asyncio.run → "
                                       f"await 로 직접 부를 것(예: await _to_tabs(...))")
                    walk(child, in_async)

        walk(tree, False)
    assert not bad, ("async 함수 안에서 이벤트 루프를 막거나 깨뜨리는 호출:\n          "
                     + "\n          ".join(bad))


# await 해야 값이 나오는 우리 함수들. await 를 빼먹으면 값 대신 **코루틴 객체**가
# 돌아오고, 그게 결과 dict 에 실려 저장되는 순간
#     "Object of type coroutine is not JSON serializable"
# 로 터진다 — 실수한 자리와 한참 떨어진 곳(응답 저장)에서 터져서 찾기 어렵다.
_NEEDS_AWAIT = {
    "save_result_async", "_to_tabs", "load_service_tabs", "save_service_tabs",
    "finish_tool_execution", "append_tool_execution", "prepare_source_data",
    "load_data_refs", "post_artifact", "bdq_getData", "run_sql_agent_graph",
}
# 코루틴을 **넘겨받아** 대신 돌려 주는 것들 — 여기 인자로 쓴 건 정상이다.
_RUNS_COROUTINE = {"run", "ensure_future", "create_task", "gather", "wait_for",
                   "shield", "run_coroutine_threadsafe", "run_until_complete"}


def test_await_해야_하는_함수를_await_없이_부르지_않는다():
    import ast

    bad: list[str] = []
    for path in REPO_ROOT.rglob("*.py"):
        rel = path.relative_to(REPO_ROOT)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        ok: set[int] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Await):
                ok.add(id(n.value))
            elif isinstance(n, ast.Call):
                f = n.func
                runner = f.attr if isinstance(f, ast.Attribute) else (
                    f.id if isinstance(f, ast.Name) else "")
                if runner in _RUNS_COROUTINE:
                    ok.update(id(a) for a in n.args)
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call) or id(n) in ok:
                continue
            f = n.func
            name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
            if name in _NEEDS_AWAIT:
                bad.append(f"{rel}:{n.lineno} {name}(...) — await 가 없다 "
                           f"(동기 함수 안이면 동기 버전을 쓴다: _to_tabs_sync / save_result)")
    assert not bad, "값 대신 코루틴 객체가 돌아온다:\n          " + "\n          ".join(bad)


def test_save_result_async_는_같은_파일을_쓴다():
    try:
        rid = asyncio.run(common.save_result_async([{"title": "t", "rows": _rows(5)}], "test_head"))
        _CREATED.append(rid)
        assert (common.RESULT_DIR / f"{rid}.json").is_file()
        assert common.load_result_head(rid)[0]["total_rows"] == 5
    finally:
        _cleanup()



def test_재조회로_버린_결과는_앞부분_파일도_지운다():
    from hermes_bridge import fine_progress
    from mcp_server.tools.sql._helpers import _discard
    try:
        rid = _save([{"title": "t", "rows": _rows(3)}], node="sql")
        fine_progress.upsert_artifact("thread-head", "refA", {"result_id": rid})
        _discard("thread-head", "refA")
        assert not (common.RESULT_DIR / f"{rid}.json").exists()
        assert not (common.RESULT_HEAD_DIR / f"{rid}.json").exists(), \
            "원본만 지우고 앞부분 파일을 남겼다"
    finally:
        fine_progress.pop_artifacts("thread-head")
        _cleanup()


def test_메일_첨부_행수는_앞부분이_아니라_전체_행수다():
    """메일 툴은 앞부분 파일로 표를 센다 — 200행에서 멈추면 카드에 틀린 행수가 뜬다."""
    import types
    from mcp_server.tools.common import prepare_mail as pm
    from qai_utils.mail_store import load_pending, save_body

    stub = types.ModuleType("qai_store")
    stub.get_thread_owner = lambda tid: {"user_id": "u-1", "loginid": "eunwooo.lee"}
    saved_store = sys.modules.get("qai_store")
    sys.modules["qai_store"] = stub

    async def fake_post(*a, **k):
        return None
    saved_post, pm.post_artifact = pm.post_artifact, fake_post
    try:
        rid = _save([{"title": "부적합", "columns": [{"field": "lot"}], "rows": _rows(500)}])
        body = save_body("<p>x</p>")
        args = pm.PrepareMailArgs(subject="s", body_id=body["body_id"],
                                  attachments=[pm.Attachment(result_id=rid)])
        res = json.loads(asyncio.run(pm.prepare_mail_mcp(args, "thread-head+REF_1")))
        rec = load_pending(res["pending_id"])
        assert rec["attachments"][0]["rows"] == 500, rec["attachments"][0]
        assert rec["attachments"][0]["filename"] == "부적합.xlsx"
    finally:
        pm.post_artifact = saved_post
        if saved_store is None:
            sys.modules.pop("qai_store", None)
        else:
            sys.modules["qai_store"] = saved_store
        _cleanup()


def test_DataFrame_에서_바로_쓴_파일이_예전과_바이트까지_같다():
    """save_df_result — 행 dict 목록을 통째로 만들지 않고 묶음마다 변환해 쓴다(SQL 저장).
    결과 파일·앞부분 파일이 save_result(_to_tabs_sync(...)) 와 **바이트까지** 같아야 한다
    (inf·NaN → null, 측정값 6자리, 날짜, dict 셀, 빈 표·None 표 건너뛰기)."""
    import numpy as np
    import pandas as pd
    n = common.RESULT_WRITE_BATCH * 2 + 345
    df = pd.DataFrame({
        "LOT": [f"L{i}" for i in range(n)],
        "VALUE": np.arange(n) / 7.0,
        "ucl": np.where(np.arange(n) % 7 == 0, np.nan, 1.23456789),
        "f": np.where(np.arange(n) % 5 == 0, np.inf, 0.5),
        "d": pd.date_range("2026-01-01", periods=n, freq="h"),
        "o": [None if i % 3 == 0 else ({"a": i} if i % 11 == 0 else "x") for i in range(n)],
    })
    for summary in ({"t1": df, "t2": pd.DataFrame({"a": [1, 2]})}, {"": df},
                    {"x": pd.DataFrame()}, {"x": None}):
        a = _save(common._to_tabs_sync(summary))
        b = common.save_df_result(summary, node="test_head")
        _CREATED.append(b)
        for d in (common.RESULT_DIR, common.RESULT_HEAD_DIR):
            assert (d / f"{a}.json").read_bytes() == (d / f"{b}.json").read_bytes(), (d, list(summary))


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
