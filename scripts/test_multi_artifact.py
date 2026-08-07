"""멀티 아티팩트 리팩터 검증 — 서버·게이트웨이 없이 순수 로직만 돌린다.

    python scripts/test_multi_artifact.py

검증 항목
  1. 취소 신호가 '턴' 수명인가 — 정지 후 호출된 **두 번째 툴도** 중지되는가
     (예전 버그: 툴마다 신호를 만들고 지워서 뒤따르는 툴이 끝까지 실행됨)
  2. ref(8자리 핸들) 생성·역추적 — result_id ↔ ref 왕복
  3. 아티팩트 슬롯 — 한 턴에 결과 2개가 서로 덮어쓰지 않는가
  4. analyze_result — 저장된 결과를 열어 프로파일을 돌려주는가 / 오타 시 목록 안내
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

    captured = {}

    class _FakeServer:
        def tool(self, **kw):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

    from mcp_server.tools import result as result_mod
    result_mod.register(_FakeServer())
    analyze = captured["analyze_result"]

    out = json.loads(await analyze(ref=ref, thread_id="t_an"))
    check("결과를 찾음", out.get("result_id") == rid, str(out.get("error")))
    check("행 수", out.get("row_count") == 3, str(out.get("row_count")))
    check("컬럼", out.get("columns") == ["a"], str(out.get("columns")))
    check("샘플 행 포함", len(out.get("sample_rows") or []) == 3)
    check("기초통계", (out.get("numeric_summary") or {}).get("a", {}).get("max") == 3.0,
          json.dumps(out.get("numeric_summary"), ensure_ascii=False)[:80])

    bad = json.loads(await analyze(ref="0badbad0", thread_id="t_an"))
    check("모르는 ref 는 에러 + 안내", bool(bad.get("error")) and "available" in bad)

    # 상한 — 요청이 커도 잘린다
    capped = json.loads(await analyze(ref=ref, max_rows=99999))
    check("max_rows 상한 적용", len(capped.get("sample_rows") or []) <= 100)


async def main() -> int:
    await test_cancel_turn_scope()
    rid, ref, result_dir = test_ref_roundtrip()
    await test_artifact_slots()
    await test_analyze_result(rid, ref)

    (result_dir / f"{rid}.json").unlink(missing_ok=True)   # 테스트 산출물 정리

    print("\n" + ("❌ 실패: " + ", ".join(FAILED) if FAILED else "✅ 전부 통과"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
