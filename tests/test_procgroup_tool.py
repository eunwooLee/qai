"""resolve_process_group MCP 툴 계층이 맞는가.

무엇을 지키나
───────────────────────────────────────────────────────────────────────────────
규칙 자체(공법→공정, 스텝 앞 2자리)는 test_procgroup_resolver.py 가 지킨다.
여기서 지키는 것은 **툴 계약** — LLM 이 다음 행동을 정할 수 있는 형태로 나오는가:

  · 공법으로 찾으면 matched_as 가 'process_id' 라고 말해 준다
  · 이미 공정을 준 값은 unmatched 로 떨어지지 않는다
    (떨어지면 LLM 이 "그런 공정이 없다"로 읽어 오답을 낸다)
  · 공법을 step_seqs 로 잘못 넣어 **우연히 다른 공정에 걸리면** warnings 로 짚는다
    — 공법도 접두사도 2자리라 unmatched 로도 안 떨어져 아무도 못 보는 자리다
  · 하나로 안 좁혀지면 ambiguous 로 알린다(임의로 고르지 않는다)
  · 아무것도 못 찾았을 때 "그 값을 그대로 다음 툴에 넣지 말라"고 말한다
    — 이게 없으면 LLM 이 빈 결과를 "데이터 없음"으로 읽고 원래 값을 밀어넣는다
  · 예외를 던지지 않는다(툴 예외는 Hermes 서킷브레이커를 건드린다)

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_procgroup_tool.py
"""

from __future__ import annotations

import asyncio
import json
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

from mcp_server.tools.common import procgroup_resolver as P  # noqa: E402

# 실제 기준표 모양 — 공정이 같으면 접두사도 같다.
TABLE = pd.DataFrame([
    {"process_group_name": "A", "process_id": "T1", "step_prefixes": "XX"},
    {"process_group_name": "A", "process_id": "T2", "step_prefixes": "XX"},
    {"process_group_name": "B", "process_id": "S1", "step_prefixes": "YY"},
    {"process_group_name": "C", "process_id": "U1", "step_prefixes": "ZZ"},
])


def _r(process_ids=None, step_seqs=None, table=None):
    return P.resolve_with_context(
        list(process_ids or []),
        list(step_seqs or []),
        TABLE if table is None else table,
    )


# ── 공법으로 (사용자 예: "KKKI 공법의 공정흐름도") ──────────────────────────

def test_process_id_resolves_and_says_how():
    out = _r(process_ids=["T1"])
    assert out["process_group_names"] == ["A"], out
    assert out["matched_as"]["T1"] == "process_id", out


def test_usage_points_at_the_next_tool():
    """찾았으면 '이 값을 prcgroup 에 넣어라' 까지 말해 줘야 체인이 이어진다."""
    out = _r(process_ids=["T1"])
    assert "prcgroup" in out["usage"], out["usage"]


def test_step_resolves_by_prefix():
    out = _r(step_seqs=["XX1234"])
    assert out["process_group_names"] == ["A"], out
    assert out["matched_as"]["XX1234"] == "step_prefix", out


# ── 이미 공정을 준 경우 ─────────────────────────────────────────────────────

def test_process_group_given_directly_is_not_reported_missing():
    """"LN0M 공정에서 …" 처럼 이미 공정을 준 값이 unmatched 로 떨어지면
    LLM 이 '그런 공정이 없다'로 읽어 오답을 낸다."""
    out = _r(process_ids=["A"])
    assert out["process_group_names"] == ["A"], out
    assert out["unmatched"] == [], out
    assert out["matched_as"]["A"] == "process_group", out
    assert out["already_process_group"] == {"A": "A"}, out


# ── 슬롯을 잘못 골랐을 때 ───────────────────────────────────────────────────

def test_process_id_in_step_slot_that_hits_by_accident_is_warned():
    """공법도 2자리, 접두사도 2자리다. 공법 'XX' 를 step_seqs 로 넣으면
    step_prefix() 를 그대로 통과해 **우연히** 공정에 걸린다 — unmatched 로도
    안 떨어지므로 여기서 짚지 않으면 조용히 틀린다."""
    table = pd.DataFrame([
        {"process_group_name": "A", "process_id": "XX", "step_prefixes": "XX"},
        {"process_group_name": "B", "process_id": "S1", "step_prefixes": "YY"},
    ])
    out = _r(step_seqs=["XX"], table=table)
    assert out["process_group_names"] == ["A"], out
    assert out.get("warnings"), "공법이기도 한 값을 스텝으로 받았는데 경고가 없다"
    assert "process_ids" in out["warnings"][0], out["warnings"]


def test_step_in_process_slot_is_unmatched_not_silently_wrong():
    out = _r(process_ids=["XX1234"])
    assert out["process_group_names"] == [], out
    assert out["unmatched"] == ["XX1234"], out


# ── 못 찾았을 때 ────────────────────────────────────────────────────────────

def test_nothing_found_tells_llm_not_to_pass_it_through():
    """빈 결과를 그냥 주면 LLM 이 '데이터 없음' 으로 읽고 원래 값을 다음 툴에
    밀어넣는다 — 이 툴이 막으려던 상황 그대로다."""
    out = _r(process_ids=["없는공법"])
    assert out["process_group_names"] == [], out
    assert out["unmatched"] == ["없는공법"], out
    assert "넣지 마세요" in out["usage"], out["usage"]


def test_unmatched_is_surfaced_alongside_found():
    out = _r(process_ids=["T1", "없는공법"])
    assert out["process_group_names"] == ["A"], out
    assert out["unmatched"] == ["없는공법"], out
    assert "없는공법" in out["usage"], out["usage"]


# ── 하나로 안 좁혀질 때 ─────────────────────────────────────────────────────

def test_ambiguous_prefix_is_flagged_not_picked():
    table = pd.concat([TABLE, pd.DataFrame([
        {"process_group_name": "D", "process_id": "V1", "step_prefixes": "XX"},
    ])], ignore_index=True)
    out = _r(step_seqs=["XX1234"], table=table)
    assert out["process_group_names"] == ["A", "D"], out
    assert out["ambiguous"]["XX1234"] == ["A", "D"], out
    assert "되물으세요" in out["usage"], out["usage"]


def test_multiple_groups_warn_about_single_value_arguments():
    """prcgroup 은 하나만 받는다 — 공정이 둘이면 LLM 이 임의로 고르면 안 된다."""
    out = _r(process_ids=["T1", "S1"])
    assert out["process_group_names"] == ["A", "B"], out
    assert "임의로" in out["usage"], out["usage"]


# ── 기준표가 없을 때 ────────────────────────────────────────────────────────

def test_empty_table_does_not_raise():
    out = _r(process_ids=["T1"], table=pd.DataFrame())
    assert out["process_group_names"] == [], out
    assert out["unmatched"] == ["T1"], out


def test_missing_columns_reason_is_passed_through():
    bad = pd.DataFrame([{"foo": 1}])
    out = _r(process_ids=["T1"], table=bad)
    assert out["process_group_names"] == [], out
    assert "reason" in out, out


# ── MCP 계약 ────────────────────────────────────────────────────────────────

def test_mcp_returns_json_string():
    args = P.ResolveProcessGroupArgs(process_ids=["T1"])
    saved = P.resolve_with_context
    # 원본을 부르되 기준표만 갈아 끼운다 — _r 를 부르면 패치된 자기 자신을 다시 부른다.
    P.resolve_with_context = lambda pids, steps, table=None: saved(pids, steps, TABLE)
    try:
        raw = asyncio.run(P.resolve_process_group_mcp(args))
    finally:
        P.resolve_with_context = saved
    assert isinstance(raw, str), type(raw)
    assert json.loads(raw)["process_group_names"] == ["A"], raw


def test_mcp_with_no_input_asks_for_retry_instead_of_raising():
    """빈 호출로 예외를 던지면 Hermes 가 MCP 서버 실패로 센다."""
    raw = asyncio.run(P.resolve_process_group_mcp(P.ResolveProcessGroupArgs()))
    payload = json.loads(raw)
    assert "error" in payload and "retry" in payload, payload


def test_both_slots_default_to_empty_lists():
    """필수 인자가 있으면 LLM 이 호출에 실패한다 — 둘 다 선택이어야 한다."""
    args = P.ResolveProcessGroupArgs()
    assert args.process_ids == [] and args.step_seqs == [], args


def test_espec_description_points_at_this_tool():
    """체인의 시작은 espec 툴 설명이다 — 거기서 이 툴 이름을 안 부르면 LLM 은
    예전처럼 공법을 그대로 prcgroup 에 넣는다. 이름이 갈리면 조용히 끊긴다.

    모듈을 import 하지 않고 소스를 읽는 이유: espec 은 사내 전용 _espec_utils 를
    import 하므로 이 저장소 체크아웃에서는 import 자체가 실패한다(그 파일 상단 참고).
    """
    source = (REPO_ROOT / "mcp_server" / "tools" / "espec"
              / "espec_process_flow_pro_id.py").read_text(encoding="utf-8")
    assert P.TOOL_NAME in source, "espec 툴 설명이 resolve_process_group 을 가리키지 않는다"


def test_register_uses_the_expected_tool_name():
    registered: dict = {}

    class FakeServer:
        def tool(self, fn=None, **kwargs):
            registered["name"] = kwargs.get("name")
            return fn

    P.register(FakeServer())
    assert registered["name"] == P.TOOL_NAME, registered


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
