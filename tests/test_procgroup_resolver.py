"""공법·스텝으로 공정을 찾는 규칙이 맞는가 (mcp_server/tools/common/procgroup_resolver.py).

대상은 그 파일의 **계층 0~2**(정규화 · 판정 · 기준표)다. 계층 3~4(주석·MCP 계약)는
test_procgroup_tool.py 가 본다.

무엇을 지키나
───────────────────────────────────────────────────────────────────────────────
사용자는 공법만 주거나("T1 공법 공정흐름도"), 스텝만 준다("AB1234 스텝 CPK").
조회 툴은 공정(process_group_name)을 필요로 한다. 그 변환을 툴마다 각자 하면
규칙이 갈린다 — 오늘 tabs=None 사고가 정확히 그렇게 났다(espec 은 조기반환,
lot 은 계약통일, sql 은 try/except, metro 는 아무것도 안 함).

기준표는 (공정, 공법, 스텝접두사) 이고 공정이 같으면 접두사도 같다:

    A | T1 | XX
    A | T2 | XX
    B | S1 | YY

즉 **공법 → 공정은 N:1**, 접두사는 공정당 하나다.

여기서 지키는 것
  · 공법으로 찾는다 / 스텝 앞 2자리로 찾는다 / 둘 다 주면 합집합
  · **못 찾은 입력을 따로 알려준다** — 조용히 버리면 사용자는 결과가 준 건지
    조건이 빠진 건지 알 수 없다
  · 하나로 안 좁혀져도 전부 돌려준다(임의로 고르지 않는다)
  · 문자열 하나든 리스트든 받는다 — 문자열을 순회해 글자로 쪼개지 않는다
  · **예외를 던지지 않는다** — 툴 예외는 Hermes 서킷브레이커를 건드린다
  · **계층이 유지된다** — 다른 모듈이 필요한 층만 골라 쓸 수 있어야 하고,
    판정 층은 DB 를 건드리지 않아야 한다

마지막 둘이 진짜 회귀 지점이다. 앞의 것이 다 맞아도 문자열을 쪼개거나 예외를
던지면 오늘 겪은 사고가 그대로 재현된다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_procgroup_resolver.py
"""

from __future__ import annotations

import sys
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

import pandas as pd  # noqa: E402

from mcp_server.tools.common import procgroup_resolver as R  # noqa: E402

# 실제 기준표 모양 — 공정이 같으면 접두사도 같다.
TABLE = pd.DataFrame([
    {"process_group_name": "A", "process_id": "T1", "step_prefixes": "XX"},
    {"process_group_name": "A", "process_id": "T2", "step_prefixes": "XX"},
    {"process_group_name": "B", "process_id": "S1", "step_prefixes": "YY"},
    {"process_group_name": "B", "process_id": "S2", "step_prefixes": "YY"},
    {"process_group_name": "C", "process_id": "U1", "step_prefixes": "ZZ"},
])


def _r(**kw):
    return R.resolve_process_group(table=TABLE, **kw)


# ── 공법으로 ─────────────────────────────────────────────────────────────────

def test_process_id_finds_group():
    out = _r(process_ids=["T1"])
    assert out["process_group_names"] == ["A"], out


def test_two_process_ids_of_same_group_collapse():
    """T1 과 T2 는 같은 공정이다 — 공정이 두 번 나오면 안 된다."""
    out = _r(process_ids=["T1", "T2"])
    assert out["process_group_names"] == ["A"], out


def test_process_ids_across_groups():
    out = _r(process_ids=["T1", "S1"])
    assert out["process_group_names"] == ["A", "B"], out


def test_process_id_is_case_and_space_insensitive():
    out = _r(process_ids=["  t1  "])
    assert out["process_group_names"] == ["A"], out


# ── 스텝으로 ─────────────────────────────────────────────────────────────────

def test_step_uses_first_two_chars():
    out = _r(step_seqs=["XX1234"])
    assert out["process_group_names"] == ["A"], out


def test_steps_of_same_prefix_collapse():
    out = _r(step_seqs=["XX1234", "XX9999"])
    assert out["process_group_names"] == ["A"], out


def test_step_shorter_than_two_chars_is_unmatched():
    """1글자는 접두사를 못 만든다 — 조용히 무시하지 않고 unmatched 로 알린다."""
    out = _r(step_seqs=["X"])
    assert out["process_group_names"] == [], out
    assert out["unmatched"] == ["X"], out


def test_step_and_process_are_unioned():
    out = _r(process_ids=["T1"], step_seqs=["YY0001"])
    assert out["process_group_names"] == ["A", "B"], out


# ── 못 찾은 것 ───────────────────────────────────────────────────────────────

def test_unmatched_is_reported_not_dropped():
    """조용히 버리면 '데이터가 없는 것'과 '조건이 빠진 것'을 구분할 수 없다."""
    out = _r(process_ids=["T1", "없는공법"])
    assert out["process_group_names"] == ["A"], out
    assert out["unmatched"] == ["없는공법"], out


def test_matched_shows_what_hit_what():
    out = _r(process_ids=["T1", "S1"])
    assert out["matched"] == {"T1": ["A"], "S1": ["B"]}, out


def test_nothing_given_returns_empty():
    out = _r()
    assert out["process_group_names"] == [] and out["unmatched"] == [], out


# ── 여러 공정에 걸릴 때 ──────────────────────────────────────────────────────

def test_ambiguous_prefix_returns_all():
    """접두사가 두 공정에 걸리면 **둘 다** 준다 — 임의로 하나를 고르면
    틀렸을 때 조용히 틀린다."""
    table = pd.concat([TABLE, pd.DataFrame([
        {"process_group_name": "D", "process_id": "V1", "step_prefixes": "XX"},
    ])], ignore_index=True)
    out = R.resolve_process_group(table=table, step_seqs=["XX1234"])
    assert out["process_group_names"] == ["A", "D"], out
    assert out["matched"]["XX1234"] == ["A", "D"], out


# ── 입력 형태 ────────────────────────────────────────────────────────────────

def test_bare_string_is_not_split_into_characters():
    """문자열을 그대로 순회하면 'T1' → ['T','1'] 이 되어 조용히 빗나간다
    (line_converter 에서 실제로 났던 사고)."""
    out = _r(process_ids="T1")
    assert out["process_group_names"] == ["A"], out


def test_bare_string_step():
    out = _r(step_seqs="XX1234")
    assert out["process_group_names"] == ["A"], out


def test_none_and_blanks_are_ignored():
    out = _r(process_ids=["T1", None, "", "   "])
    assert out["process_group_names"] == ["A"], out
    assert out["unmatched"] == [], out


def test_numeric_step_is_accepted():
    """스텝이 숫자로 올 수 있다 — str 로 안 바꾸면 [:2] 에서 죽는다."""
    table = pd.DataFrame([
        {"process_group_name": "N", "process_id": "P1", "step_prefixes": "12"},
    ])
    out = R.resolve_process_group(table=table, step_seqs=[123456])
    assert out["process_group_names"] == ["N"], out


# ── 기준표가 이상할 때 — 죽지 않는다 ────────────────────────────────────────

def test_empty_table_reports_unmatched():
    out = R.resolve_process_group(table=pd.DataFrame(), process_ids=["T1"])
    assert out["process_group_names"] == [], out
    assert out["unmatched"] == ["T1"], out


def test_missing_columns_reports_reason():
    """컬럼 이름이 바뀌면 KeyError 로 죽는 게 아니라 이유를 돌려준다."""
    bad = pd.DataFrame([{"foo": 1, "bar": 2}])
    out = R.resolve_process_group(table=bad, process_ids=["T1"])
    assert out["unmatched"] == ["T1"], out
    assert "reason" in out and "step_prefixes" in out["reason"], out


def test_null_prefix_does_not_crash():
    table = pd.DataFrame([
        {"process_group_name": "A", "process_id": "T1", "step_prefixes": None},
    ])
    out = R.resolve_process_group(table=table, process_ids=["T1"])
    assert out["process_group_names"] == ["A"], out   # 공법으로는 여전히 찾는다


def test_db_failure_does_not_raise():
    """DB 가 죽어도 예외를 던지지 않는다 — 툴 예외는 Hermes 서킷브레이커를
    건드려 qai 서버의 **모든 툴**이 차단된다."""
    R.clear_cache()
    import builtins
    real_import = builtins.__import__

    def boom(name, *a, **kw):
        if name == "db_connect":
            raise ImportError("DB 없음")
        return real_import(name, *a, **kw)

    builtins.__import__ = boom
    try:
        out = R.resolve_process_group(process_ids=["T1"])
    finally:
        builtins.__import__ = real_import
        R.clear_cache()
    assert out["process_group_names"] == [], out
    assert out["unmatched"] == ["T1"], out


# ── 접두사 저장 형식이 바뀌어도 ─────────────────────────────────────────────

def test_comma_separated_prefixes_are_handled():
    """지금은 한 행에 하나지만 컬럼명이 복수형이라, 나중에 바뀌어도
    조용히 빗나가지 않아야 한다."""
    table = pd.DataFrame([
        {"process_group_name": "M", "process_id": "W1", "step_prefixes": "AB,CD"},
    ])
    out = R.resolve_process_group(table=table, step_seqs=["CD0001"])
    assert out["process_group_names"] == ["M"], out


def test_json_array_prefixes_are_handled():
    table = pd.DataFrame([
        {"process_group_name": "M", "process_id": "W1", "step_prefixes": '["AB","CD"]'},
    ])
    out = R.resolve_process_group(table=table, step_seqs=["AB0001"])
    assert out["process_group_names"] == ["M"], out


# ── 캐시 ─────────────────────────────────────────────────────────────────────

def test_table_is_read_once_within_ttl():
    """툴 호출마다 SQL 을 던지면 안 된다."""
    R.clear_cache()
    calls = {"n": 0}

    def fake_load(force=False):
        calls["n"] += 1
        return TABLE

    saved = R.load_table
    R.load_table = fake_load
    try:
        R.resolve_process_group(process_ids=["T1"])
        R.resolve_process_group(process_ids=["T2"])
    finally:
        R.load_table = saved
        R.clear_cache()
    # load_table 자체가 캐시를 들고 있으므로 호출 횟수는 2 — 진짜 확인은 아래.
    assert calls["n"] == 2

    # 캐시 동작은 load_table 안에 있다: 같은 TTL 안에서는 DB 를 다시 안 읽는다.
    R.clear_cache()
    reads = {"n": 0}

    class FakeModule:
        @staticmethod
        def read_table(sql):
            reads["n"] += 1
            return TABLE

    sys.modules["db_connect"] = FakeModule  # type: ignore[assignment]
    try:
        R.resolve_process_group(process_ids=["T1"])
        R.resolve_process_group(process_ids=["T2"])
        assert reads["n"] == 1, f"DB 를 {reads['n']}번 읽었다 — 캐시가 안 먹는다"
    finally:
        sys.modules.pop("db_connect", None)
        R.clear_cache()


# ── 계층 ─────────────────────────────────────────────────────────────────────

def test_each_layer_is_callable_from_elsewhere():
    """다른 모듈이 필요한 층만 골라 import 할 수 있어야 한다.

    이름을 사유화(_ 붙이기)하거나 층을 합치면 호출부가 조용히 끊긴다 —
    그 자리를 여기서 못 박는다(파일 상단 계층 표와 같은 순서).
    """
    layers = {
        "0 정규화": ("norm", "step_prefix", "as_list", "split_prefixes"),
        "1 판정":   ("resolve_in_table", "known_process_groups", "known_process_ids"),
        "2 기준표": ("load_table", "clear_cache"),
        "3 해석":   ("resolve_process_group", "annotate", "resolve_with_context"),
        "4 MCP":    ("ResolveProcessGroupArgs", "resolve_process_group_mcp",
                     "register", "TOOL_NAME"),
    }
    for layer, names in layers.items():
        for name in names:
            assert hasattr(R, name), f"계층 {layer} 의 공개 이름이 사라졌다: {name}"


def test_judgement_layer_does_not_touch_db():
    """계층 1 은 DataFrame 만 받는다 — 여기서 DB 를 읽으면 표를 들고 있는
    호출부(다른 툴·테스트)가 쓸데없이 DB 에 묶인다."""
    R.clear_cache()
    import builtins
    real_import = builtins.__import__

    def boom(name, *a, **kw):
        if name == "db_connect":
            raise AssertionError("판정 층이 DB 를 건드렸다")
        return real_import(name, *a, **kw)

    builtins.__import__ = boom
    try:
        out = R.resolve_in_table(TABLE, process_ids=["T1"])
        assert R.known_process_groups(TABLE) == ["A", "B", "C"], R.known_process_groups(TABLE)
    finally:
        builtins.__import__ = real_import
    assert out["process_group_names"] == ["A"], out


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
