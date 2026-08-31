"""[진단] 실데이터로 analyze_result 소유권 판정을 확인한다.

왜 진단 엔드포인트로는 안 보이나
───────────────────────────────────────────────────────────────────────────────
`ownership` 은 analyze_result 가 **LLM 에게 돌려주는 응답**에 실리는 필드다.
/api/diag/reference 는 플러그인 로그와 저장소만 읽으므로 툴 응답을 볼 수 없다 —
경로가 아예 다르다. 그래서 여기서 저장소를 직접 보고 같은 판정을 재현한다.

무엇을 알려주나
───────────────────────────────────────────────────────────────────────────────
판정 자체(own/foreign/unknown)보다 **커버리지**가 중요하다. 소유권 검증은 meta 에
등록된 결과에만 걸리는데, meta 는 finish_tool_execution 을 쓰는 툴만 남긴다.
그래서 "결과 파일 중 몇 %가 meta 에 잡혀 있나" 가 곧 검증이 실제로 작동하는
범위다. 이 값이 낮으면 analyze_result 가 대부분 unknown 으로 통과시킨다는 뜻이고,
그건 고장이 아니라 전환이 덜 됐다는 신호다(모듈 docstring 의 "모르면 막지 않는다").

실행
───────────────────────────────────────────────────────────────────────────────
    python scripts/check_ownership.py
    python scripts/check_ownership.py --limit 50
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server.tools.artifact.reference_store import (  # noqa: E402
    check_result_ownership_sync,
    get_reference_root,
)


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


def _row_count(path: Path) -> int | None:
    """결과 파일의 총 행수. 못 읽으면 None.

    unknown 을 두 가지로 가르기 위해 필요하다. 0행/실패 결과는 카드도 meta 도
    **일부러** 안 만든다(_is_failed 참고) — 파일만 남으므로 meta 에 없는 게 정상이다.
    반대로 행이 있는데 meta 에 없으면 그 툴이 아직 finish_tool_execution 을 안
    쓴다는 뜻이라, 이건 전환 대상이다. 둘을 섞어 보면 판단이 안 선다.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return sum(len(tab.get("rows") or []) for tab in (payload.get("tabs") or []))


def main() -> int:
    ap = argparse.ArgumentParser(description="실데이터 소유권 판정 확인")
    ap.add_argument("--limit", type=int, default=20,
                    help="최근 결과 몇 개를 볼지(기본 20)")
    args = ap.parse_args()

    from qai_utils.common import RESULT_DIR

    ref_root = get_reference_root()
    print(f"qai_reference : {ref_root}")
    print(f"qai_result    : {RESULT_DIR}\n")

    # ── meta 가 아는 result_id 를 모은다 ─────────────────────────────────────
    meta_paths = sorted(ref_root.glob("*_meta.json"))
    owner_of: dict[str, str] = {}     # result_id → reference_id
    for path in meta_paths:
        reference_id = path.name[: -len("_meta.json")]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  (읽기 실패 {path.name}: {e})")
            continue
        for execution in payload.get("executions", []):
            for candidate in [execution.get("result_id")] + [
                    o.get("result_id") for o in execution.get("outputs", [])]:
                if candidate:
                    owner_of.setdefault(str(candidate), reference_id)

    result_paths = sorted(RESULT_DIR.glob("*.json"),
                          key=lambda p: p.stat().st_mtime, reverse=True)

    print(f"meta 파일 {len(meta_paths)}개가 아는 result_id : {len(owner_of)}개")
    print(f"실제 결과 파일                              : {len(result_paths)}개")
    if result_paths:
        covered = sum(1 for p in result_paths if p.stem in owner_of)
        pct = 100.0 * covered / len(result_paths)
        print(f"→ 소유권 검증이 걸리는 비율                  : {covered}/{len(result_paths)} ({pct:.0f}%)")
        print("   (나머지는 unknown 으로 통과한다 — 막지 않는 게 의도된 동작이다)\n")

    # ── 최근 결과들을 실제 판정 함수에 통과시켜 본다 ─────────────────────────
    print(f"최근 결과 {min(args.limit, len(result_paths))}개 판정")
    print(f"  {'결과 파일':44} {'시각':12} {'판정':9} 소유 reference")
    print("  " + "─" * 96)

    verdicts: Counter[str] = Counter()
    orphans_with_rows: list[str] = []
    for path in result_paths[: args.limit]:
        result_id = path.stem
        reference_id = owner_of.get(result_id)
        if reference_id:
            # 소유자 본인이 열었을 때의 판정 — 'own' 이 나와야 정상이다.
            got = check_result_ownership_sync(
                reference_id=reference_id, result_id=result_id)
            verdict = str(got.get("verdict"))
            who = reference_id[:28]
        else:
            verdict = "unknown"
            rows = _row_count(path)
            if rows == 0:
                who = "(빈 결과 — 등록 대상 아님)"
            elif rows is None:
                who = "(meta 없음, 파일 못 읽음)"
            else:
                who = f"(meta 없음 — {rows}행 있음!)"
                orphans_with_rows.append(result_id)
        verdicts[verdict] += 1
        mark = {"own": "OK ", "foreign": "!! ", "unknown": "-  "}.get(verdict, "?  ")
        print(f"  {mark}{result_id[:42]:42} {_when(path.stat().st_mtime):12} "
              f"{verdict:9} {who}")

    print("\n판정 요약:", dict(verdicts))

    if orphans_with_rows:
        print(f"\n⚠️ 행이 있는데 meta 에 없는 결과 {len(orphans_with_rows)}건 — 그 툴이 아직")
        print("   finish_tool_execution 을 안 쓴다는 뜻이다(qai_find_sources 로 못 찾는다).")
        for result_id in orphans_with_rows[:5]:
            print(f"     {result_id}")
        print("   파일명 앞의 도메인이 전환 대상 툴이다.")

    # ── 남의 것을 정말 막는지 — 실데이터로 교차 확인 ─────────────────────────
    owned = [(rid, ref) for rid, ref in owner_of.items()]
    pairs = [(a, b) for a in owned for b in owned
             if a[1].split("+")[0] != b[1].split("+")[0]]
    print()
    if pairs:
        (result_id, _own_ref), (_other_id, other_ref) = pairs[0]
        got = check_result_ownership_sync(
            reference_id=other_ref, result_id=result_id)
        ok = got.get("verdict") == "foreign"
        print(f"교차 확인: 다른 세션의 reference 로 열면 → {got.get('verdict')} "
              f"{'✅ 차단됨' if ok else '⚠️ 차단 안 됨'}")
    else:
        print("교차 확인: 세션이 하나뿐이라 건너뜀(서로 다른 세션 결과가 2개 이상 필요).")

    if verdicts.get("foreign"):
        print("\n⚠️ 소유자 본인이 열었는데 foreign 이 나왔다 — 판정 로직을 봐야 한다.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
