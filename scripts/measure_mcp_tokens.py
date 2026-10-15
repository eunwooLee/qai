#!/usr/bin/env python3
"""MCP 툴 목록이 **매 질문마다** 몇 토큰을 먹는지 잰다 — 읽기만 한다.

    python scripts/measure_mcp_tokens.py            # 요약 + 큰 툴
    python scripts/measure_mcp_tokens.py --all      # 툴 전부
    python scripts/measure_mcp_tokens.py --json out.json

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
외부 MCP 클라이언트(OpenCode 등)는 연결할 때 받은 **툴 목록 전체**(이름·설명·인자
형식)를 매 질문의 프롬프트에 그대로 넣는다. 질문 내용과 상관없이 나가는 고정 비용이라
툴이 늘수록, 설명이 길수록 매번 비싸진다. 어디가 큰지 모르고 줄이면 엉뚱한 데를 깎는다.

무엇을 보나
  · 설명 vs 인자형식 — 둘 중 어디가 큰지. 보통 인자형식이 더 크다
  · 툴별 크기 — 상위 몇 개가 전체를 먹는지
  · 여러 툴에 반복되는 인자(reference_id·source_refs …) — 같은 문장 × 툴 수

⚠️ 토큰 수는 tiktoken(o200k_base, GPT-4o 계열) 기준이다. 모델마다 다르지만 **어디가
   큰지**를 보는 데는 충분하다. tiktoken 이 없으면 글자 수로 어림잡고 그렇다고 알린다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _counter():
    """(토큰 세는 함수, 정확한가). tiktoken 이 없으면 글자 수로 어림잡는다."""
    try:
        import tiktoken
        enc = tiktoken.get_encoding("o200k_base")
        return (lambda s: len(enc.encode(s))), True
    except Exception as e:                                        # noqa: BLE001
        print(f"⚠️ tiktoken 을 못 써서 글자 수로 어림잡는다({type(e).__name__}). "
              f"비율은 맞지만 절대값은 대략치다.\n", flush=True)
        # 이 저장소의 실제 툴 설명·스키마를 tiktoken 으로 센 값에 맞춘 계수다
        # (한글 1734자 + 나머지 4354자 = 2291 토큰). 한글은 글자당 ≈1,
        # 영문·기호는 JSON 구조라 ≈0.13 — 툴 설명이 한국어인 우리 쪽에 맞춘 값이다.
        def approx(s: str) -> int:
            han = sum(0xAC00 <= ord(c) <= 0xD7A3 for c in s)
            return round(han * 1.0 + (len(s) - han) * 0.13)
        return approx, False


def _dump(s) -> str:
    return s if isinstance(s, str) else json.dumps(s, ensure_ascii=False)


async def collect() -> dict[str, list[dict]]:
    """서버를 띄우지 않고 등록만 해서 툴 스키마를 읽는다."""
    import mcp_server
    out: dict[str, list[dict]] = {}
    for label, build in (("qai", mcp_server.build_server), ("sql", mcp_server.build_sql_server)):
        try:
            server = build()
        except Exception as e:                                    # noqa: BLE001
            print(f"[{label}] 서버를 못 만들었다: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if server is None:
            print(f"[{label}] fastmcp 가 없다 — 건너뛴다", file=sys.stderr)
            continue
        tools = await server.list_tools()
        items = tools.values() if isinstance(tools, dict) else tools
        out[label] = [{"name": t.name,
                       "description": getattr(t, "description", "") or "",
                       "parameters": getattr(t, "parameters", None) or {}}
                      for t in items]
    return out


def report(groups: dict[str, list[dict]], tok, exact: bool, show_all: bool) -> int:
    grand = 0
    for label, tools in groups.items():
        rows = []
        for t in tools:
            props = (t["parameters"] or {}).get("properties") or {}
            rows.append({
                "name": t["name"],
                "desc": tok(t["description"]),
                "schema": tok(_dump(t["parameters"])),
                "args": {k: tok(_dump(v)) for k, v in props.items()},
            })
        if not rows:
            continue
        total = sum(tok(r["name"]) + r["desc"] + r["schema"] for r in rows)
        grand += total
        print(f"\n═══ {label}: 툴 {len(rows)}개 · 합계 {total:,} 토큰 ═══")
        print(f"    설명 {sum(r['desc'] for r in rows):,}  /  "
              f"인자형식 {sum(r['schema'] for r in rows):,}")

        rows.sort(key=lambda r: -(r["desc"] + r["schema"]))
        shown = rows if show_all else rows[:10]
        print(f"\n  ── 툴별 ({'전부' if show_all else f'큰 것 {len(shown)}개'}) ──")
        for r in shown:
            print(f"  {r['desc'] + r['schema']:>6,}  {r['name']:<34} "
                  f"설명 {r['desc']:>5,} · 인자 {r['schema']:>5,}")

        # 같은 이름으로 여러 툴에 들어가는 인자 — 한 번만 적을 수 있는 후보다.
        per: dict[str, list[int]] = defaultdict(list)
        for r in rows:
            for k, v in r["args"].items():
                per[k].append(v)
        shared = sorted(((k, len(v), sum(v)) for k, v in per.items() if len(v) > 1),
                        key=lambda x: -x[2])
        if shared:
            print(f"\n  ── 여러 툴에 반복되는 인자 ──")
            for k, n, t in shared[:12]:
                print(f"  {t:>6,}  {k:<34} {n:>2}개 툴 × 평균 {round(t / n):,}")

    print(f"\n{'─' * 60}")
    print(f"총합 {grand:,} 토큰 — 질문 한 번마다 이만큼이 프롬프트에 들어간다"
          + ("" if exact else " (어림치)"))
    return grand


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true", help="큰 것 10개 말고 툴 전부")
    ap.add_argument("--json", metavar="FILE", help="측정값을 JSON 으로도 남긴다")
    a = ap.parse_args()

    groups = asyncio.run(collect())
    if not groups:
        print("측정할 툴이 없다 — 위의 등록 실패 메시지를 먼저 보라.", file=sys.stderr)
        return 1
    tok, exact = _counter()
    report(groups, tok, exact, a.all)
    if a.json:
        Path(a.json).write_text(json.dumps(groups, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n원본 스키마를 {a.json} 에 남겼다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
