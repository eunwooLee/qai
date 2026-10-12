#!/usr/bin/env python3
"""결과 파일(qai_result/{id}.json)이 **왜 큰지** 보여 준다.

행 수에 비해 파일이 비정상적으로 클 때(예: 1만 행에 1.4GB) 쓴다. 탭마다 행·열·크기,
가장 많이 차지하는 열, 가장 긴 셀 하나(앞부분 미리보기)를 찍는다. 셀 안에 표 통째·
긴 HTML·이미지(base64) 같은 것이 들어갔는지 여기서 보인다.

사용
    python scripts/inspect_result.py <result_id> [<result_id> ...]
    python scripts/inspect_result.py "id1,id2,id3"          # 브라우저 주소의 ids= 값을 그대로

⚠️ 파일을 통째로 읽는다 — 수백 MB 파일이면 메모리를 그 몇 배 쓴다. 하나씩 순서대로 본다.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULT_DIR = REPO_ROOT / "qai_result"


def _size(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))


def _mb(n: int) -> str:
    return f"{n / 1048576:,.1f}MB" if n >= 1048576 else f"{n / 1024:,.1f}KB"


def inspect(rid: str) -> None:
    path = RESULT_DIR / f"{rid}.json"
    print(f"\n━━ {rid}")
    if not path.exists():
        print("   파일 없음")
        return
    print(f"   파일 {_mb(path.stat().st_size)}")
    data = json.loads(path.read_text(encoding="utf-8"))
    extra = {k: v for k, v in data.items() if k != "tabs"}
    if extra:
        print(f"   tabs 밖의 키: " + ", ".join(f"{k}={_mb(_size(v))}" for k, v in extra.items()))
    for i, tab in enumerate(data.get("tabs") or []):
        rows = tab.get("rows") or []
        cols = [c.get("field") for c in (tab.get("columns") or [])]
        rows_bytes = _size(rows)
        print(f"   [탭 {i}] {tab.get('title')!r} · {len(rows):,}행 × {len(cols)}열 · rows {_mb(rows_bytes)}"
              f" · 행당 {rows_bytes // max(1, len(rows)):,}B")
        others = {k: v for k, v in tab.items() if k not in ("rows", "columns", "title")}
        if others:
            print("        rows 밖의 키: " + ", ".join(f"{k}={_mb(_size(v))}" for k, v in others.items()))
        if not rows:
            continue
        # 열별 크기 — 앞 2000행으로 추정(전부 재면 느리다)
        sample = rows[:2000]
        per_col: dict[str, int] = {}
        longest = (0, None, None)
        for r in sample:
            if not isinstance(r, dict):
                continue
            for k, v in r.items():
                n = _size(v)
                per_col[k] = per_col.get(k, 0) + n
                if n > longest[0]:
                    longest = (n, k, v)
        top = sorted(per_col.items(), key=lambda kv: -kv[1])[:3]
        scale = len(rows) / max(1, len(sample))
        print("        큰 열(추정): " + ", ".join(f"{k}≈{_mb(int(n * scale))}" for k, n in top))
        if longest[1] is not None:
            v = longest[2]
            kind = type(v).__name__
            preview = json.dumps(v, ensure_ascii=False, default=str)[:160]
            print(f"        가장 긴 셀: 열 {longest[1]!r} · {_mb(longest[0])} · 타입 {kind}")
            print(f"          앞부분: {preview}")
        missing = [k for k in (sample[0].keys() if isinstance(sample[0], dict) else []) if k not in cols]
        if missing:
            print(f"        columns 에 없는 키(화면에 안 보이는 열): {missing[:10]}")


def main(argv: list[str]) -> int:
    ids = [x.strip() for a in argv for x in a.split(",") if x.strip()]
    if not ids:
        print(__doc__)
        return 1
    for rid in ids:
        inspect(rid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
