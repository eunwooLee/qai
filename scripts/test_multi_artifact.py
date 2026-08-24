"""멀티 아티팩트 리팩터 검증 — 서버·게이트웨이 없이 순수 로직만 돌린다.

    python scripts/test_multi_artifact.py

검증 항목
  1. 취소 신호가 '턴' 수명인가 — 정지 후 호출된 **두 번째 툴도** 중지되는가
     (예전 버그: 툴마다 신호를 만들고 지워서 뒤따르는 툴이 끝까지 실행됨)
  2. ref(8자리 핸들) 생성·역추적 — result_id ↔ ref 왕복
  3. 아티팩트 슬롯 — 한 턴에 결과 2개가 서로 덮어쓰지 않는가
  4. analyze_result — 저장된 결과를 열어 프로파일을 돌려주는가 / 오타 시 목록 안내
  5. 버려진 조회 정리 — 실패한 조회는 카드를 안 만들고, 재조회(supersedes)는 앞 카드를 걷는가
  6. get_lot_info(MCP 이관) — thread_id 가드 / 표 있을 때 카드+ref / 없을 때 생략
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FAILED: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}{(' — ' + extra) if extra else ''}")
    if not cond:
        FAILED.append(name)


# ── 1. 취소 신호의 수명 = 턴 ────────────────────────────────────────────────
async def test_cancel_turn_scope() -> None:
    print("\n[1] 취소 신호가 턴 전체에 적용되는가")
    from mcp_server import _cancel

    tid = "t_cancel"
    log: list[str] = []

    @_cancel.cancellable
    async def slow_tool(tag: str, thread_id: str | None = None) -> str:
        await asyncio.sleep(5)
        log.append(f"{tag}:완료")
        return json.dumps({"ok": True, "tag": tag})

    _cancel.begin_turn(tid)
    try:
        # 툴 A 실행 중 정지
        task = asyncio.create_task(slow_tool("A", thread_id=tid))
        await asyncio.sleep(0.3)
        check("정지 신호 수용", _cancel.signal(tid))
        a = json.loads(await task)
        check("툴 A 중지됨", a.get("cancelled") is True, str(a.get("termination_reason")))

        # 에이전트가 이어서 툴 B 를 부른 상황 — 신호가 살아 있어야 한다
        b = json.loads(await slow_tool("B", thread_id=tid))
        check("툴 B 도 중지됨(과거 버그 지점)", b.get("cancelled") is True)
        check("어떤 툴도 본체를 끝내지 않음", log == [], f"log={log}")
    finally:
        _cancel.end_turn(tid)

    check("턴 종료 후 신호 폐기", _cancel.peek_event(tid) is None)

    # 새 턴은 깨끗하게 시작
    _cancel.begin_turn(tid)
    check("새 턴은 취소 상태가 아님", not _cancel.is_cancelled(tid))
    c = json.loads(await asyncio.wait_for(slow_tool("C", thread_id=tid), timeout=7))
    check("새 턴의 툴은 정상 완료", c.get("ok") is True)
    _cancel.end_turn(tid)


# ── 2. ref 생성 / 역추적 ────────────────────────────────────────────────────
def test_ref_roundtrip() -> None:
    print("\n[2] ref(8자리) 생성·역추적")
    from mcp_server._shared import make_ref, resolve_ref
    from qai_utils.common import RESULT_DIR, save_result

    rid = save_result([{"title": "테스트", "columns": [{"field": "a", "label": "a"}],
                        "rows": [{"a": 1}, {"a": 2}, {"a": 3}]}], node="test")
    ref = make_ref(rid)
    check("ref 는 8자리 hex", len(ref) == 8 and all(c in "0123456789abcdef" for c in ref), ref)
    check("ref → result_id 역추적", resolve_ref(ref) == rid, f"{ref} → {resolve_ref(ref)}")
    check("전체 result_id 도 받는다", resolve_ref(rid) == rid)
    check("모르는 ref 는 None", resolve_ref("deadbeef") is None)
    check("경로 탈출 차단", resolve_ref("../../etc/passwd") is None)
    check("result_id 없으면 새로 뽑음", len(make_ref(None)) == 8)
    check("두 번 뽑으면 다름", make_ref(None) != make_ref(None))
    return rid, ref, RESULT_DIR


# ── 3. 아티팩트 슬롯 ────────────────────────────────────────────────────────
async def test_artifact_slots() -> None:
    print("\n[3] 한 턴에 결과 2개가 서로 안 덮어쓰는가")
    from hermes_bridge.fine_progress import drop_fine_queue, get_fine_queue, pop_artifacts
    from mcp_server._shared import post_artifact

    tid = "t_art"
    get_fine_queue(tid)   # stream_agent 가 만드는 큐를 흉내
    await post_artifact(tid, "aaaa1111", {"sql": "SELECT 1", "result_id": "sql_x_aaaa1111-0-0-0-0",
                                          "title": "불량률"})
    await post_artifact(tid, "bbbb2222", {"sql": "SELECT 2", "result_id": "sql_y_bbbb2222-0-0-0-0",
                                          "title": "설비이력"})
    await post_artifact(tid, "aaaa1111", {"rows": 1284})      # 부분 갱신

    arts = pop_artifacts(tid)
    check("아티팩트 2개", len(arts) == 2, f"{len(arts)}개")
    check("호출 순서 보존", [a["id"] for a in arts] == ["aaaa1111", "bbbb2222"])
    check("첫 결과가 안 덮어써짐", arts[0]["sql"] == "SELECT 1" and arts[0]["title"] == "불량률")
    check("부분 갱신이 병합됨", arts[0].get("rows") == 1284)
    check("pop 후 비어 있음", pop_artifacts(tid) == [])
    drop_fine_queue(tid)


# ── 4. analyze_result ──────────────────────────────────────────────────────
async def test_analyze_result(rid: str, ref: str) -> None:
    print("\n[4] analyze_result")

    # 툴 함수가 모듈 레벨이라 그냥 import 해서 부른다(서버를 흉내 낼 필요가 없다).
    from mcp_server.tools.common.analyze_result import analyze_result as analyze

    # thread_id 는 이제 reference_id 앞부분에서 유도한다(`{session_id}+REF_...`).
    ref_id = "t_an+REF_test"

    out = json.loads(await analyze(ref=ref, reference_id=ref_id))
    check("결과를 찾음", out.get("result_id") == rid, str(out.get("error")))
    check("행 수", out.get("row_count") == 3, str(out.get("row_count")))
    check("컬럼", out.get("columns") == ["a"], str(out.get("columns")))
    check("샘플 행 포함", len(out.get("sample_rows") or []) == 3)
    check("기초통계", (out.get("numeric_summary") or {}).get("a", {}).get("max") == 3.0,
          json.dumps(out.get("numeric_summary"), ensure_ascii=False)[:80])

    bad = json.loads(await analyze(ref="0badbad0", reference_id=ref_id))
    check("모르는 ref 는 에러 + 안내", bool(bad.get("error")) and "available" in bad)

    # reference_id 가 없으면 조회 전에 안내부터 돌려준다(재시도 유도).
    noref = json.loads(await analyze(ref=ref))
    check("reference_id 누락은 안내", bool(noref.get("error")) and "retry" in noref)

    # 상한 — 요청이 커도 잘린다
    capped = json.loads(await analyze(ref=ref, reference_id=ref_id, max_rows=99999))
    check("max_rows 상한 적용", len(capped.get("sample_rows") or []) <= 100)


# ── 5. 버려진 조회 정리 ─────────────────────────────────────────────────────
async def test_discard_superseded() -> None:
    print("\n[5] 버려진 조회가 카드로 남지 않는가")
    from hermes_bridge.fine_progress import (drop_fine_queue, get_fine_queue,
                                             list_artifacts, pop_artifacts)
    from mcp_server._shared import post_artifact, to_ref
    from mcp_server.tools.sql._helpers import _discard, _is_failed
    from qai_utils.common import RESULT_DIR, save_result

    # (a) 실패 판정 — 카드를 만들면 안 되는 경우들
    # 판정은 **저장된 파일의 tabs** 로 한다(화면 렌더를 결정하는 바로 그 값).
    # 그래서 실제 파일을 만들어 검증한다 — 가짜 dict 로는 의미가 없다.
    full_rid = save_result([{"title": "정상", "columns": [{"field": "a", "label": "a"}],
                             "rows": [{"a": 1}]}], node="sql")
    empty_rid = save_result([], node="sql")        # 0행 조회 → _to_tabs 가 빈 df 를 걸러 tabs=[]

    ok = {"result_id": full_rid, "termination_reason": ""}
    check("정상 조회는 실패 아님", not _is_failed(ok))
    check("error 있으면 실패", _is_failed({**ok, "error": "boom"}))
    check("timeout 이면 실패", _is_failed({**ok, "termination_reason": "timeout"}))
    check("max_trial 이면 실패", _is_failed({**ok, "termination_reason": "max_trial_limit_reached"}))
    check("result_id 없으면 실패", _is_failed({"result_id": None}))
    # 실제로 제일 자주 보이는 케이스 — 그래프는 정상인데 0행이라 표가 없다.
    check("0행(tabs=[])이면 실패 — 표 없는 쿼리 카드 방지",
          _is_failed({**ok, "result_id": empty_rid}))
    check("파일이 없으면 실패", _is_failed({**ok, "result_id": "sql_x_deadbeef-0-0-0-0"}))
    # 과거 회귀: data_profile 로 판정하다 정상 결과까지 전부 걸러진 적이 있다.
    check("data_profile 이 exists=False 여도 파일에 표가 있으면 띄운다",
          not _is_failed({**ok, "data_profile": {"exists": False}}))
    for _rid in (full_rid, empty_rid):
        (RESULT_DIR / f"{_rid}.json").unlink(missing_ok=True)

    # (b) 재조회 — 앞 카드와 그 결과 파일이 사라져야 한다
    tid = "t_sup"
    get_fine_queue(tid)
    bad_rid = save_result([{"title": "잘못된 조회", "columns": [{"field": "a", "label": "a"}],
                            "rows": [{"a": 1}]}], node="sql")
    bad_ref = to_ref(bad_rid)
    await post_artifact(tid, bad_ref, {"sql": "SELECT 잘못", "result_id": bad_rid})
    await post_artifact(tid, "cafe0001", {"sql": "SELECT 맞음", "result_id": "sql_2_cafe0001-0-0-0-0"})
    check("재조회 전 카드 2장", len(list_artifacts(tid)) == 2)

    _discard(tid, bad_ref)
    left = list_artifacts(tid)
    check("잘못된 카드가 사라짐", [a["id"] for a in left] == ["cafe0001"], str([a["id"] for a in left]))
    check("버려진 결과 파일도 삭제됨", not (RESULT_DIR / f"{bad_rid}.json").exists())

    # 프론트가 카드를 걷을 수 있게 removed 표식이 스트림에 실렸는가
    q = get_fine_queue(tid)
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    check("removed 이벤트 전송", any(e.get("artifact", {}).get("removed") for e in events))

    # 현재 턴에 없는 슬롯은 건드리지 않는다(저장된 답변의 카드 보호)
    keep_rid = save_result([{"title": "지난 턴", "columns": [{"field": "a", "label": "a"}],
                             "rows": [{"a": 1}]}], node="sql")
    _discard(tid, to_ref(keep_rid))
    check("현재 턴에 없는 결과 파일은 보존", (RESULT_DIR / f"{keep_rid}.json").exists())
    (RESULT_DIR / f"{keep_rid}.json").unlink(missing_ok=True)

    pop_artifacts(tid)
    drop_fine_queue(tid)


# ── 6. get_lot_info (MCP 이관) ──────────────────────────────────────────────
async def test_get_lot_info() -> None:
    print("\n[6] get_lot_info (MCP 이관)")
    import sys as _sys
    import types

    from hermes_bridge.fine_progress import drop_fine_queue, get_fine_queue, pop_artifacts
    from mcp_server.tools.lot.get_lot_info import get_lot_info
    from qai_utils.common import RESULT_DIR, save_result

    # thread_id 가드 — 조회를 시작하기도 전에 되돌려야 한다.
    out = json.loads(await get_lot_info(input_root_lot_id="LOT-001"))
    check("thread_id 없으면 조회 전에 되돌림", bool(out.get("error")) and "retry" in out)

    # qai_tools.get_lot_info 는 실제 DB 를 타므로 가짜 모듈로 대체해 계약만 검증한다.
    rid = save_result([{"title": "LOT 이력", "columns": [{"field": "a", "label": "a"}],
                        "rows": [{"a": 1}, {"a": 2}]}], node="tool")

    def _make_fake(result_id):
        def _func(input_root_lot_id, call_table_list):
            return json.dumps({"content": f"ROOT {input_root_lot_id}", "result_id": result_id,
                               "summary": [{"title": "LOT 이력", "row_count": 2}]},
                              ensure_ascii=False)
        mod = types.ModuleType("qai_tools.get_lot_info")
        mod.get_lot_info = types.SimpleNamespace(func=_func)
        return mod

    tid = "t_lot"
    get_fine_queue(tid)
    _sys.modules["qai_tools.get_lot_info"] = _make_fake(rid)
    try:
        out = json.loads(await get_lot_info(input_root_lot_id="LOT-001", thread_id=tid))
        check("ref 발급", len(out.get("ref") or "") == 8, str(out.get("ref")))
        check("행 수 합산", out.get("rows") == 2, str(out.get("rows")))
        check("title 에 LOT ID", out.get("title") == "LOT LOT-001", str(out.get("title")))
        arts = pop_artifacts(tid)
        check("카드 1장 등록", len(arts) == 1 and arts[0].get("result_id") == rid)

        # 표가 없으면(파일 없음) 카드를 만들지 않는다
        _sys.modules["qai_tools.get_lot_info"] = _make_fake(None)
        out = json.loads(await get_lot_info(input_root_lot_id="LOT-002", thread_id=tid))
        check("표 없으면 ref 없음", "ref" not in out, str(list(out)))
        check("표 없으면 카드도 없음", pop_artifacts(tid) == [])
    finally:
        _sys.modules.pop("qai_tools.get_lot_info", None)
        drop_fine_queue(tid)
        (RESULT_DIR / f"{rid}.json").unlink(missing_ok=True)


async def main() -> int:
    await test_cancel_turn_scope()
    rid, ref, result_dir = test_ref_roundtrip()
    await test_artifact_slots()
    await test_analyze_result(rid, ref)
    await test_discard_superseded()
    await test_get_lot_info()

    (result_dir / f"{rid}.json").unlink(missing_ok=True)   # 테스트 산출물 정리

    print("\n" + ("❌ 실패: " + ", ".join(FAILED) if FAILED else "✅ 전부 통과"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
