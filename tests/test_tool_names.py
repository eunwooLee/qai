"""툴 이름이 세 곳에서 갈리지 않는지 — 정적 검사.

한 툴의 이름이 세 군데 적힌다. 셋 다 같아야 하는데, 갈려도 **아무것도 안 터진다**:

    register(name=…)                 LLM 이 보는 이름. 훅 로그에 찍히는 이름.
    finish_tool_execution(tool_name=…)  meta 에 남는 이름.
    _TOOL_STAGE 의 키                진행 표시 라벨을 찾는 이름.

  · 1↔2 가 갈리면 qai_find_sources(tool_names=[…]) 가 그 툴의 이전 결과를 못 찾는다.
    find_source_refs 가 정확히 문자열 비교하기 때문이다. 데이터는 멀쩡히 있는데
    "이전 결과가 없네" 로만 보여서 추적이 어렵다(운영에서 product 툴이 그랬다).
  · 1↔3 이 갈리면 _TOOL_STAGE.get(tool, _DEFAULT_TOOL_STAGE) 가 조용히 기본값으로
    떨어져 라벨이 "Tool 실행 중" 으로만 뜬다(LOT 툴이 그랬다).

둘 다 예외가 안 나는 종류라 테스트로 잡는 수밖에 없다.

왜 import 가 아니라 정적 파싱인가
───────────────────────────────────────────────────────────────────────────────
툴 모듈을 실제로 등록시켜 이름을 걷으면 sqlalchemy·사내 모듈(_espec_utils 등)이
없는 환경에서 그냥 통째로 건너뛴다 — 검사가 조용히 0건이 되어 아무 의미가 없다.
ast 로 소스만 읽으면 의존성과 무관하게 항상 같은 결과가 나온다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_tool_names.py
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPO_ROOT / "mcp_server" / "tools"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _literal(node: ast.AST, consts: dict[str, str]) -> str | None:
    """문자열 리터럴이거나 이 모듈의 문자열 상수면 그 값을, 아니면 None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    return None


def _scan(path: Path) -> dict[str, object] | None:
    """한 툴 모듈에서 등록명과 meta 기록명을 뽑는다. 툴이 아니면 None."""
    tree = ast.parse(path.read_text(encoding="utf-8"))

    # 모듈 레벨 문자열 상수(TOOL_NAME 등)를 먼저 모은다.
    consts: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and isinstance(node.value, ast.Constant):
                if isinstance(node.value.value, str):
                    consts[target.id] = node.value.value

    registered: list[str] = []
    recorded: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        # server.tool(fn, name=…)
        if isinstance(func, ast.Attribute) and func.attr == "tool":
            for kw in node.keywords:
                if kw.arg == "name":
                    value = _literal(kw.value, consts)
                    if value:
                        registered.append(value)
        # finish_tool_execution(tool_name=…) / append_tool_execution(tool_name=…)
        name = getattr(func, "id", None) or getattr(func, "attr", None)
        if name in {"finish_tool_execution", "append_tool_execution"}:
            for kw in node.keywords:
                if kw.arg == "tool_name":
                    value = _literal(kw.value, consts)
                    if value:
                        recorded.append(value)

    if not registered:
        return None
    return {"path": path.relative_to(REPO_ROOT), "registered": registered,
            "recorded": recorded}


def _tools() -> list[dict[str, object]]:
    found = []
    for path in sorted(TOOLS_DIR.rglob("*.py")):
        scanned = _scan(path)
        if scanned:
            found.append(scanned)
    return found


def test_scan_finds_the_tools():
    """검사가 조용히 0건이 되면 아래 테스트가 전부 무의미해진다."""
    tools = _tools()
    assert len(tools) >= 4, f"툴을 너무 적게 찾았다 — 파싱이 깨졌을 수 있다: {tools}"


def test_registered_name_matches_recorded_name():
    """register(name=) 와 finish_tool_execution(tool_name=) 이 같아야 한다."""
    bad = []
    for tool in _tools():
        registered = set(tool["registered"])          # type: ignore[arg-type]
        for recorded in tool["recorded"]:             # type: ignore[union-attr]
            if recorded not in registered:
                bad.append(f"{tool['path']}: 기록명 {recorded!r} ∉ 등록명 {sorted(registered)}")
    assert not bad, "등록명과 기록명이 다르다 — qai_find_sources 가 못 찾는다:\n  " + "\n  ".join(bad)


def test_registered_tools_have_a_progress_label():
    """등록된 툴은 _TOOL_STAGE 에 라벨이 있어야 한다.

    없으면 안 터지고 "Tool 실행 중" 으로만 떠서, 사용자는 뭘 하는 중인지 모른다.
    """
    from hermes_bridge.hermes_session_agent import _TOOL_STAGE

    missing = []
    for tool in _tools():
        for name in tool["registered"]:               # type: ignore[union-attr]
            if name not in _TOOL_STAGE:
                missing.append(f"{tool['path']}: {name!r}")
    assert not missing, (
        "_TOOL_STAGE 에 라벨이 없는 툴 — 진행 표시가 'Tool 실행 중' 으로 뜬다:\n  "
        + "\n  ".join(missing))


def test_platform_tools_have_a_progress_label():
    """execute_code 는 우리 MCP 툴이 아니라 위 검사(_tools())가 못 본다.

    그래서 라벨이 빠진 채로 오래 갔다 — 전수 계산이 도는 내내 화면에 "Tool 실행 중"
    만 떴다. 사용자는 뭘 하는 중인지 모르고, SQL·LOT 조회는 라벨이 뜨니 더 이상해
    보인다. 자동 검사가 닿지 않는 자리라 여기서 이름을 박아 지킨다.
    """
    from hermes_bridge.hermes_session_agent import _DEFAULT_TOOL_STAGE, _TOOL_STAGE

    for name in ("execute_code", "code_execution"):
        assert name in _TOOL_STAGE, f"{name} 라벨 없음 — 'Tool 실행 중' 으로 뜬다"
        assert _TOOL_STAGE[name] != _DEFAULT_TOOL_STAGE, f"{name} 이 기본값과 같다"
        # 게이트웨이가 접두를 붙이는 배포도 있다.
        for prefix in ("mcp__qai__", "mcp__qaisql__"):
            assert f"{prefix}{name}" in _TOOL_STAGE, f"{prefix}{name} 매핑 없음"


def test_progress_labels_are_prefixed_for_both_servers():
    """MCP 서버가 qai/qaisql 둘이라 접두도 둘이다 — 양쪽 다 매핑돼야 한다."""
    from hermes_bridge.hermes_session_agent import _TOOL_STAGE

    for name in ("query_quality_data", "quality_lot_get_lot_info"):
        for prefix in ("mcp__qai__", "mcp__qaisql__"):
            assert f"{prefix}{name}" in _TOOL_STAGE, f"{prefix}{name} 매핑 없음"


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
            # ⚠️ 예상 못 한 예외는 **어디서** 났는지가 곧 원인이다. 종류와 메시지만
            #    찍으면 "AttributeError: module 'os' has no attribute 'geteuid'" 를
            #    보고도 어느 파일 몇 번째 줄인지 몰라 한참 헤맨다(실제로 그랬다).
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            # 첫 프레임은 항상 이 main() 의 fn() 호출이라 정보가 없다 — 뺀다.
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
