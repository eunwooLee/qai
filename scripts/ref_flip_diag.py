"""reference_id 가 번갈아 바뀌는 증상 진단 — qai-data-reference 플러그인 로그를 시간순으로 요약한다.

    python scripts/ref_flip_diag.py                       # 최근 80줄
    python scripts/ref_flip_diag.py --session <대화ID 앞부분> --n 200

보는 법
    · PRE_LLM_ENTER 가 한 질문에 두 번 이상 → 같은 대화에 턴이 겹쳐 들어온다(재전송·동시 실행)
    · pid / copy 값이 두 가지 이상 섞임  → 플러그인 사본(또는 프로세스)이 둘이다
    · PRE_TOOL 의 expected 가 줄마다 바뀜 → 위 둘 중 하나가 기대값을 덮어쓰고 있다
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _log_path() -> Path:
    for base in (os.getenv("HERMES_HOME"), str(ROOT / ".hermes")):
        if base and (Path(base) / "logs" / "qai-data-reference.log").exists():
            return Path(base) / "logs" / "qai-data-reference.log"
    return ROOT / ".hermes" / "logs" / "qai-data-reference.log"


def _tail(ref: str) -> str:
    return (ref or "-").rsplit("_", 1)[-1][-6:]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default="", help="대화 ID 앞부분(없으면 전체)")
    ap.add_argument("--n", type=int, default=80)
    ap.add_argument("--log", default="")
    a = ap.parse_args()
    path = Path(a.log) if a.log else _log_path()
    print(f"로그: {path}")
    if not path.exists():
        print("로그 파일이 없습니다. 게이트웨이를 띄운 터미널의 HERMES_HOME 아래 logs 를 보세요.")
        return
    rows = []
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("event") not in ("PRE_LLM_ENTER", "PRE_LLM_REENTER", "PRE_TOOL"):
                continue
            if a.session and not str(r.get("session_id", "")).startswith(a.session):
                continue
            rows.append(r)
    pids, copies = set(), set()
    for r in rows[-a.n:]:
        pids.add(r.get("pid")); copies.add(r.get("plugin_copy"))
        sid = str(r.get("session_id", ""))[:12]
        who = f"pid={r.get('pid', '?')} copy={str(r.get('plugin_copy', '?'))[-5:]}"
        # turn_id = "{session}:{task}:{8자리}" — 앞은 대화 ID 라 끝 8자리만 본다.
        if r["event"] == "PRE_LLM_REENTER":
            print(f"{r['time'][11:23]}  ↺ 같은 질문 재진입(같은 ref 유지)  {sid}  ref=…{_tail(r.get('reference_id'))}  {who}")
        elif r["event"] == "PRE_LLM_ENTER":
            print(f"{r['time'][11:23]}  ▶ 질문시작  {sid}  ref=…{_tail(r.get('reference_id'))}  "
                  f"turn=…{str(r.get('turn_id', '')).rsplit(':', 1)[-1][:8]}  {who}")
        else:
            sup, exp = r.get("supplied_reference_id", ""), r.get("expected_reference_id", "")
            mark = "" if not exp or not sup or sup == exp else "  ✗ 차단"
            print(f"{r['time'][11:23]}    툴 {str(r.get('tool_name'))[:34]:34s} {sid}  "
                  f"넣은=…{_tail(sup)}  기대=…{_tail(exp)}{mark}  {who}")
    print(f"\n프로세스 {len(pids - {None})}개, 플러그인 사본 {len(copies - {None})}개 "
          "(pid/copy 는 이번 수정 이후 줄에만 찍힌다)")


if __name__ == "__main__":
    main()
