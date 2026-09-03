"""조용히 지나가는 소스 함정 — 레포 전체를 훑는다.

여기 모은 둘은 성질이 같다: **문법적으로 멀쩡해 보이는데 실행 결과가 딴판**이고,
증상이 원인에서 멀리 떨어진 곳에 나타난다. 리뷰로 잡기 어려워서 기계로 잡는다.

  ① f-string 안의 같은 따옴표    3.12 부터만 되는 문법(PEP 701)
                                 → 3.11 에서는 **import 시점 SyntaxError**
                                 → 모듈이 통째로 로드 실패 = 그 툴이 등록조차 안 됨
  ② `= Field(...)` 뒤의 쉼표      기본값이 FieldInfo 가 아니라 1-튜플이 된다
                                 → 클래스 정의는 통과(그래서 안 들킨다)
                                 → 생략했을 때 None 이 아니라 튜플이 들어와
                                    `if not x:` 가 False 로 뒤집힌다

둘 다 espec_process_flow_pro_id.py 에서 실제로 났다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_source_traps.py
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# 우리 코드만 본다 — 남의 코드(가상환경·빌드 산출물)까지 훑을 이유가 없다.
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist",
             "build", ".hermes/logs", "frontend"}


def _repo_sources() -> list[Path]:
    found: list[Path] = []
    for path in REPO_ROOT.rglob("*.py"):
        rel = path.relative_to(REPO_ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        found.append(path)
    return sorted(found)


def test_every_module_parses():
    """import 시점 SyntaxError 를 잡는다 — ①이 여기 걸린다.

    ⚠️ 이 검사는 **돌리는 파이썬의 문법**으로 판정한다. 운영·로컬이 3.11 인데
       테스트를 3.12+ 로 돌리면 PEP 701 문법이 그냥 통과해 버린다(ast.parse 의
       feature_version 도 소용없다 — 토크나이저 단계라서 3.11 에서만 걸린다).
       그래서 아래 test_runs_on_the_deployment_python 이 버전을 같이 확인한다.
    """
    broken: list[str] = []
    for path in _repo_sources():
        try:
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as e:
            broken.append(f"{path.relative_to(REPO_ROOT)}:{e.lineno} {e.msg}")
    assert not broken, "문법 오류 — 이 모듈은 import 자체가 안 된다:\n  " + "\n  ".join(broken)


def test_runs_on_the_deployment_python():
    """3.12+ 에서 돌리면 위 검사가 무력해진다는 사실을 **눈에 보이게** 남긴다."""
    if sys.version_info >= (3, 12):
        print(f"       ⚠️ 파이썬 {sys.version_info.major}.{sys.version_info.minor} 로 도는 중 — "
              f"운영은 3.11 이라 f-string 중첩 따옴표 검사가 여기서는 통과합니다.")
    else:
        print(f"       (파이썬 {sys.version_info.major}.{sys.version_info.minor} — "
              f"f-string 검사가 유효합니다)")


def _tuple_defaults(tree: ast.AST) -> list[tuple[int, str]]:
    """`이름: 타입 = Field(...),` 처럼 기본값이 **튜플**이 된 필드를 찾는다.

    쉼표 하나 차이라 눈으로는 안 보인다. AST 에서는 값이 ast.Tuple 이라 분명하다.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.value, ast.Tuple):
                continue
            for element in stmt.value.elts:
                call = element
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) \
                        and call.func.id in {"Field", "field"}:
                    name = getattr(stmt.target, "id", "?")
                    found.append((stmt.lineno, f"{node.name}.{name}"))
                    break
    return found


def test_no_field_is_accidentally_a_tuple():
    """②를 잡는다 — pydantic 은 이걸 오류로 보지 않아서 클래스 정의가 통과한다."""
    offenders: list[str] = []
    for path in _repo_sources():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError:
            continue                     # 위 테스트가 따로 잡는다
        for lineno, what in _tuple_defaults(tree):
            offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno} {what}")
    assert not offenders, (
        "`= Field(...)` 뒤에 쉼표가 붙어 기본값이 1-튜플이 됐습니다. 생략하면 None 이 "
        "아니라 튜플이 들어와 `if not x:` 가 뒤집힙니다:\n  " + "\n  ".join(offenders))


def test_the_trap_detector_actually_detects():
    """검사기 자체가 도는지 확인한다 — 안 그러면 '0건 발견' 이 무의미하다."""
    good = ast.parse("class M:\n    x: int = Field(None, description='a')\n")
    bad = ast.parse("class M:\n    x: int = Field(None, description='a'),\n")
    assert _tuple_defaults(good) == [], _tuple_defaults(good)
    assert [w for _, w in _tuple_defaults(bad)] == ["M.x"], _tuple_defaults(bad)


# ── espec 공정흐름도 — 삼킨 예외가 NameError 로 번지지 않는가 ────────────────
ESPEC = REPO_ROOT / "mcp_server" / "tools" / "espec" / "espec_process_flow_pro_id.py"


def test_optional_result_is_initialised_before_use():
    """③ — 공법단위 조회가 실패하면 except 가 삼키고 넘어가는데, 아래에서
    process_flow_data 를 읽는다. 초기화가 없으면 NameError 가 나고 **증상이 원인을
    가린다**(진짜 사유는 print 로 흘러가고 사용자는 이름 오류를 본다)."""
    tree = ast.parse(ESPEC.read_text(encoding="utf-8"), filename=str(ESPEC))
    func = next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "espec_process_flow_pro_id_service")

    # 함수 본문 최상위에서 None 으로 초기화하는가(조건문 안이 아니라).
    initialised = any(
        isinstance(s, ast.Assign)
        and any(getattr(t, "id", "") == "process_flow_data" for t in s.targets)
        and isinstance(s.value, ast.Constant) and s.value.value is None
        for s in func.body)
    assert initialised, ("process_flow_data 를 함수 본문에서 None 으로 초기화해야 한다 — "
                         "조건 블록 안에서만 대입하면 그 블록이 실패했을 때 NameError 다")

    # 그리고 쓰기 전에 None 인지 확인하는가.
    source = ast.unparse(func)
    assert "process_flow_data is not None" in source, \
        "process_flow_data 를 None 검사 없이 쓰고 있다"


def test_tool_description_mentions_every_argument():
    """LLM 은 **설명에 적힌 것만** 쓸 수 있다.

    실제로 겪은 일: process_id(공법단위) 인자를 붙였는데 설명에는 안 적어서,
    LLM 이 "공법은 공정으로 바꾸고 버려라" 라는 옛 지침만 보고 KU→LNPU 로 바꾼 뒤
    공법을 통째로 버렸다. 기능은 있는데 아무도 쓸 수 없었다.
    """
    tree = ast.parse(ESPEC.read_text(encoding="utf-8"), filename=str(ESPEC))
    desc = next(ast.literal_eval(n.value) for n in tree.body
                if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", "") == "TOOL_DESCRIPTION")
    model = next(n for n in ast.walk(tree)
                 if isinstance(n, ast.ClassDef) and n.name == "ProcessFlowArgs")
    fields = [s.target.id for s in model.body if isinstance(s, ast.AnnAssign)]

    missing = [f for f in fields if f not in desc]
    assert not missing, (
        f"TOOL_DESCRIPTION 에 안 적힌 인자: {missing} — LLM 이 존재를 모른다.\n"
        f"  설명: {desc[:120]}...")


def main() -> int:
    print(f"  파이썬: {sys.version.split()[0]}")
    print(f"  대상:   {len(_repo_sources())}개 파일")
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
