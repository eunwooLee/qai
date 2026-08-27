"""SQL 생성이 사용자가 고른 모델을 쓰는가.

무엇이 문제였나
───────────────────────────────────────────────────────────────────────────────
모델 선택은 게이트웨이 세션에만 실린다. SQL 생성은 MCP 툴 안에서 별도 LLM 을
띄우므로 그 경로 밖이고, 툴 호출 인자에도 모델이 없다:

    result = await run_sql_agent_graph(question, thread_id=..., progress_key=...)
                                       ↑ model 이 없다 → 기본값 "GPT-OSS"

그래서 UI 에서 무엇을 골라도 SQL 은 늘 같은 모델로 돌았다. **에러가 아니라
조용한 무시**라 눈에 안 띈다 — 답은 나오는데 고른 모델이 아닐 뿐이다.

여기서 지키는 것
───────────────────────────────────────────────────────────────────────────────
  · 넘긴 모델이 그대로 돌아온다(턴이 바뀌면 갱신된다)
  · 못 찾으면 막지 않는다 — 호출부 기본값으로 돈다
  · 툴이 **실제로** run_sql_agent_graph 에 model 을 넘긴다  ← 핵심

마지막이 진짜 회귀 지점이다. 앞의 둘이 다 맞아도 툴이 안 읽으면 아무 일도
일어나지 않는다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_model_handoff.py
"""

from __future__ import annotations

import ast
import sys
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils import model_handoff as mh  # noqa: E402

QUERY_TOOL = REPO_ROOT / "mcp_server" / "tools" / "sql" / "query.py"


# ── 전달 자체 ────────────────────────────────────────────────────────────────

def test_round_trip():
    mh.clear()
    mh.set_model("thread-1", "GaussO4.1")
    assert mh.get_model("thread-1") == "GaussO4.1"


def test_next_turn_overwrites():
    """같은 대화에서 모델을 바꾸면 다음 턴부터 그것을 쓴다."""
    mh.clear()
    mh.set_model("thread-1", "GaussO4.1")
    mh.set_model("thread-1", "Gemma4")
    assert mh.get_model("thread-1") == "Gemma4"


def test_get_does_not_consume():
    """한 턴에서 툴이 여러 번 불릴 수 있다 — 병렬 조회가 실제로 있다."""
    mh.clear()
    mh.set_model("thread-1", "GaussO4.1")
    assert mh.get_model("thread-1") == "GaussO4.1"
    assert mh.get_model("thread-1") == "GaussO4.1", "두 번째 조회에서 사라졌다"


def test_threads_do_not_mix():
    mh.clear()
    mh.set_model("thread-a", "GaussO4.1")
    mh.set_model("thread-b", "Gemma4")
    assert mh.get_model("thread-a") == "GaussO4.1"
    assert mh.get_model("thread-b") == "Gemma4"


def test_missing_returns_default():
    """못 찾았다고 조회를 막지 않는다 — 호출부 기본값으로 돈다."""
    mh.clear()
    assert mh.get_model("없는-thread") is None
    assert mh.get_model("없는-thread", "GPT-OSS") == "GPT-OSS"


def test_blank_inputs_are_ignored():
    """빈 값을 넣어 기존 선택을 지워버리면 안 된다."""
    mh.clear()
    mh.set_model("thread-1", "GaussO4.1")
    mh.set_model("thread-1", "")
    mh.set_model("thread-1", "   ")
    mh.set_model("", "Gemma4")
    assert mh.get_model("thread-1") == "GaussO4.1"
    assert mh.get_model("") is None


def test_expired_entry_is_dropped():
    mh.clear()
    mh.set_model("thread-1", "GaussO4.1")
    with _patched_ttl(-1):
        assert mh.get_model("thread-1") is None


def test_does_not_grow_without_bound():
    """턴이 끝나도 안 지우므로 상한이 없으면 계속 쌓인다."""
    mh.clear()
    for i in range(mh.MAX_ENTRIES + 50):
        mh.set_model(f"thread-{i}", "GaussO4.1")
        time.sleep(0)
    assert len(mh._SELECTED) <= mh.MAX_ENTRIES, len(mh._SELECTED)


class _patched_ttl:
    def __init__(self, value: int):
        self.value = value

    def __enter__(self):
        self.saved = mh.TTL_SECONDS
        mh.TTL_SECONDS = self.value

    def __exit__(self, *exc):
        mh.TTL_SECONDS = self.saved


# ── 배선: 툴이 실제로 넘기는가 ───────────────────────────────────────────────

def _run_call() -> ast.Call:
    """query.py 에서 run_sql_agent_graph 호출 노드를 찾는다."""
    tree = ast.parse(QUERY_TOOL.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "run_sql_agent_graph":
            return node
    raise AssertionError("query.py 에서 run_sql_agent_graph 호출을 못 찾았다")


def test_tool_passes_the_model_through():
    """툴이 model 을 넘기지 않으면 앞의 테스트가 다 통과해도 아무 일이 없다.

    넘기는 방식은 model= 이든 **extra 든 상관없다 — 없으면 안 된다는 것만 본다.
    """
    call = _run_call()
    keywords = {kw.arg for kw in call.keywords}
    assert "model" in keywords or None in keywords, (
        "run_sql_agent_graph 호출에 model 이 안 실린다 — 기본값이 그대로 먹는다. "
        f"지금 넘기는 것: {sorted(k for k in keywords if k)}")


def test_tool_reads_the_handoff():
    source = QUERY_TOOL.read_text(encoding="utf-8")
    assert "model_handoff" in source, (
        "query.py 가 model_handoff 를 안 읽는다 — 사용자의 선택이 닿지 않는다")


def test_app_server_records_the_choice():
    """넘겨주는 쪽이 빠지면 툴은 늘 기본값으로 돈다."""
    source = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    assert "model_handoff" in source, "app_server 가 선택 모델을 넘기지 않는다"
    assert "set_model" in source, "app_server 가 set_model 을 부르지 않는다"


def test_the_model_actually_reaches_the_graph():
    """툴을 **실제로 실행해서** run_sql_agent_graph 가 받은 인자를 본다.

    위 AST 검사는 코드 모양만 본다 — 넘기는 코드가 있어도 값이 None 이거나 조건이
    안 맞으면 결국 기본값으로 돈다. 여기서는 가짜 sql_agent_graph 를 심어 호출
    인자를 직접 확인한다(진짜 모듈은 무거워서 안 쓴다).
    """
    import asyncio
    import types

    seen: dict = {}
    fake = types.ModuleType("sql_agent_graph")

    async def _fake_run(question, **kw):
        seen.update(question=question, **kw)
        return {"result_id": "r1", "answer": "ok", "sql": "SELECT 1"}

    fake.run_sql_agent_graph = _fake_run
    fake.get_progress_queue = lambda key: asyncio.Queue()

    saved = sys.modules.get("sql_agent_graph")
    sys.modules["sql_agent_graph"] = fake
    try:
        mh.clear()
        mh.set_model("th-1", "GaussO4.1")
        from mcp_server.tools.sql.query import query_quality_data
        asyncio.run(query_quality_data(question="테스트", reference_id="th-1+REF_x"))
    finally:
        if saved is None:
            sys.modules.pop("sql_agent_graph", None)
        else:
            sys.modules["sql_agent_graph"] = saved

    assert seen.get("model") == "GaussO4.1", (
        f"고른 모델이 그래프에 안 닿았다 — 받은 인자: "
        f"{ {k: v for k, v in seen.items() if k != 'question'} }")


def test_no_selection_leaves_the_default_alone():
    """넘길 게 없으면 model 을 아예 안 넘긴다 — 호출부 기본값이 답이 된다.

    None 을 넘기면 ChatOpenAI(model=None) 이 되어 조회가 통째로 깨진다.
    """
    import asyncio
    import types

    seen: dict = {}
    fake = types.ModuleType("sql_agent_graph")

    async def _fake_run(question, **kw):
        seen.update(question=question, **kw)
        return {"result_id": "r1", "answer": "ok", "sql": "SELECT 1"}

    fake.run_sql_agent_graph = _fake_run
    fake.get_progress_queue = lambda key: asyncio.Queue()

    saved = sys.modules.get("sql_agent_graph")
    sys.modules["sql_agent_graph"] = fake
    try:
        mh.clear()                       # 아무것도 안 넘긴 상태
        from mcp_server.tools.sql.query import query_quality_data
        asyncio.run(query_quality_data(question="테스트", reference_id="th-2+REF_x"))
    finally:
        if saved is None:
            sys.modules.pop("sql_agent_graph", None)
        else:
            sys.modules["sql_agent_graph"] = saved

    assert "model" not in seen, f"선택이 없는데 model 을 넘겼다: {seen.get('model')!r}"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:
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
