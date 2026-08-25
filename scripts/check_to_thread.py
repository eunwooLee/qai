#!/usr/bin/env python3
"""asyncio.to_thread 에 **코루틴 함수**를 넘기는 자리를 찾는다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
    all_data, count_data = await asyncio.to_thread(get_lot_info_from_DB, ...)

여기서 get_lot_info_from_DB 가 `async def` 면 파이썬은 아무 불평도 하지 않는다.
to_thread 는 워커 스레드에서 그 함수를 부르고, 코루틴 함수는 호출 즉시 **본문을
한 줄도 실행하지 않고** 코루틴 객체를 돌려준다. 그 객체가 await 결과로 나오고,
언패킹이 원인과 한참 떨어진 자리에서 터진다:

    TypeError: cannot unpack non-iterable coroutine object

증상만 보면 "조회 결과가 이상하다" 로 보여서(DB 는 아예 안 갔다) 에이전트가
입력값을 의심하며 헤맨다 — 실제로 LOT ID 형식 탓이라는 오답이 사용자에게 나갔다.
반대 실수(동기 함수를 await 하기)는 파이썬이 바로 잡아주는데 이건 안 잡아준다.

한계
───────────────────────────────────────────────────────────────────────────────
AST 만 본다 — **같은 파일 안에서** 정의된 함수를 to_thread 로 넘기는 경우만 잡는다.
import 해 온 함수나 변수에 담아 넘긴 경우는 못 잡는다(그건 실행해 봐야 안다).
대신 오탐이 없어서 CI 에 그대로 걸 수 있다.

사용
    python scripts/check_to_thread.py            # 레포 전체
    python scripts/check_to_thread.py mcp_server # 경로 지정
종료코드 1 = 문제 발견.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "site-packages"}


def _is_to_thread(node: ast.Call) -> bool:
    """asyncio.to_thread(...) / to_thread(...) 호출인가."""
    f = node.func
    if isinstance(f, ast.Attribute):
        return f.attr == "to_thread"
    return isinstance(f, ast.Name) and f.id == "to_thread"


def scan(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError) as e:
        return [f"{path}: 파싱 실패 — {e}"]

    # 이 파일에서 `async def` 로 정의된 이름들.
    coros = {
        n.name for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
    }

    hits: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _is_to_thread(node)):
            continue
        # 첫 번째 위치인자가 to_thread 가 스레드에서 부를 대상이다.
        if not node.args:
            continue
        target = node.args[0]
        name = (target.id if isinstance(target, ast.Name)
                else target.attr if isinstance(target, ast.Attribute)
                else None)
        if name and name in coros:
            hits.append(
                f"{path}:{node.lineno}: asyncio.to_thread({name}, ...) — "
                f"{name} 은 `async def` 다. 본문이 실행되지 않고 코루틴 객체가 "
                f"반환된다(`def` 로 바꾸거나 to_thread 를 빼고 직접 await 할 것)."
            )
    return hits


def main(argv: list[str]) -> int:
    roots = [Path(a) for a in argv[1:]] or [Path(".")]
    hits: list[str] = []
    for root in roots:
        files = [root] if root.is_file() else sorted(root.rglob("*.py"))
        for f in files:
            if _SKIP_DIRS & set(f.parts):
                continue
            hits.extend(scan(f))

    if not hits:
        print("[check_to_thread] 문제 없음")
        return 0
    print(f"[check_to_thread] {len(hits)}건 발견\n")
    for h in hits:
        print("  " + h)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
