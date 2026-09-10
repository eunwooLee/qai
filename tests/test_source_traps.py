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


def _espec_args_model():
    """_espec_utils 없이 ProcessFlowArgs 만 떼어내 실행한다(그 모듈은 사내용이라 없다)."""
    tree = ast.parse(ESPEC.read_text(encoding="utf-8"), filename=str(ESPEC))
    cls = next(n for n in ast.walk(tree)
               if isinstance(n, ast.ClassDef) and n.name == "ProcessFlowArgs")
    namespace: dict = {}
    exec("from __future__ import annotations\n"
         "from pydantic import BaseModel, Field, field_validator\n"
         + ast.unparse(cls), namespace)
    return namespace["ProcessFlowArgs"]


def test_optional_args_do_not_advertise_null():
    """LLM 이 보는 스키마에 null 이 있으면 null 을 넣어 보기 시작한다.

    운영에서 실제로 그랬다: line_id 가 `anyOf: [string, null]` 이라 LLM 이 null 을
    넣었고, 실패하자 **"null 직렬화 문제" 라고 스스로 오진하며** 같은 호출을 형태만
    바꿔 반복했다(빈 문자열 → 생략 → 다른 라인값 …). 타입이 그냥 string 이면 그
    고민 자체가 없다.

    `default` 도 반드시 실려야 한다 — default_factory 를 쓰면 스키마에서 사라져
    LLM 이 "생략해도 되는 값" 임을 알 수 없다.
    """
    schema = _espec_args_model().model_json_schema()
    required = set(schema.get("required") or [])

    for name, spec in schema["properties"].items():
        if name in required:
            continue
        assert "anyOf" not in spec, (
            f"{name} 스키마에 anyOf 가 있다(대개 Optional[...] 탓) — "
            f"LLM 이 null 을 넣어 본다: {spec}")
        assert "default" in spec, (
            f"{name} 에 default 가 없다(대개 default_factory 탓) — "
            f"LLM 이 생략 가능한지 모른다: {spec}")


def test_optional_args_still_accept_null():
    """스키마에 광고하지 않을 뿐, 실제로 오면 받아야 한다 — 옛 대화 기록이나 다른
    클라이언트가 null 을 보낸다. 여기서 튕기면 그 호출만 통째로 죽는다."""
    model = _espec_args_model()
    cases = [
        ({"prcgroup": "LNPU"}, []),
        ({"prcgroup": "LNPU", "process_id": None}, []),
        # 공법 하나를 문자열로 보내는 실수 — 그대로 두면 글자 단위로 쪼개진다.
        ({"prcgroup": "LNPU", "process_id": "KU"}, ["KU"]),
        ({"prcgroup": "LNPU", "process_id": ["KJ", "KU"]}, ["KJ", "KU"]),
    ]
    for payload, process_id in cases:
        got = model(**payload)
        assert got.process_id == process_id, f"{payload} → process_id={got.process_id!r}"


def test_line_id_is_not_an_argument():
    """라인은 제품으로 정해지므로 **고를 값이 아니다.**

    고를 수 없는 것을 인자로 열어 두면 LLM 은 결국 지어낸다 — 실제로 그랬고, 틀린
    라인이 들어오면 조회가 통째로 빗나갔다. 그래서 인자에서 뺐고 항상 DB 에서 찾는다.

    옛 대화 기록이 line_id 를 보낼 수 있는데, 그때 **튕기지 않고 무시**해야 한다.
    튕기면 그 호출만 죽는다(위 테스트와 같은 원칙).
    """
    model = _espec_args_model()
    assert "line_id" not in model.model_fields, "line_id 가 다시 인자로 열렸다"
    assert "line_id" not in model.model_json_schema()["properties"]

    got = model(prcgroup="LN0PM", line_id="PIMS")      # 옛 인자 — 무시돼야 한다
    assert not hasattr(got, "line_id"), "line_id 를 받아 저장하고 있다"
    assert got.prcgroup == "LN0PM"


def test_names_used_in_except_are_bound_before_try():
    """except 절이 쓰는 이름은 try **밖에서** 초기화돼야 한다.

    실측 사고: line_id 를 try 안에서 만들면서 except 의 _failure(...) 에 넘겼다.
    로그인이 실패하면 그 이름이 없어 UnboundLocalError 가 나고, **진짜 원인이 그
    예외에 덮인다.** 로컬은 로그인이 되니 안 보였고 개발서버에서만 터졌다.
    """
    src = ESPEC.read_text(encoding="utf-8")
    fn = src[src.index("async def espec_process_flow_pro_id_service"):]
    body = fn[:fn.index("    except Exception as e:")]
    head = body[:body.index("    try:")]

    for name in ("line_id", "doc_id"):
        assert f"{name} = " in head, (
            f"{name} 이 try 앞에서 초기화되지 않았다 — 실패 시 UnboundLocalError 가 "
            f"나면서 진짜 원인을 덮는다")


def test_mutable_default_is_not_shared():
    """Field([]) 는 가변 기본값이지만 pydantic 이 인스턴스마다 복사한다 —
    그 전제가 깨지면 한 호출의 공법이 다음 호출로 샌다."""
    model = _espec_args_model()
    first, second = model(prcgroup="A"), model(prcgroup="B")
    first.process_id.append("오염")
    assert second.process_id == [], second.process_id


def _espec_func(name: str):
    """_espec_utils 없이 순수 함수 하나만 떼어내 실행한다."""
    tree = ast.parse(ESPEC.read_text(encoding="utf-8"), filename=str(ESPEC))
    func = next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == name)
    namespace: dict = {}
    exec("from __future__ import annotations\n" + ast.unparse(func), namespace)
    return namespace[name]


def test_auto_detected_line_id_is_always_a_string():
    """실측으로 잡은 사고 — get_espec_line_id 는 ('PIMS', 'KPC07688') 2-튜플을 준다.

    언팩하지 않고 그대로 보내면 JSON **배열**로 직렬화돼 서버가 거절한다:
        Cannot deserialize value of type `java.lang.String` from Array value
        (through reference chain: DocumentRequestDto["line_id"])
    그리고 그 실패가 LLM 에게는 "내가 보낸 인자가 틀렸다" 로 보여, 인자 모양을
    바꿔가며 몇 번이고 다시 부르는 루프가 된다.
    """
    scalar = _espec_func("_scalar_line_id")
    cases = [
        (("PIMS", "KPC07688"), ("PIMS", "KPC07688")),   # 실제 반환 형태
        (["PIMS", "KPC07688"], ("PIMS", "KPC07688")),   # 리스트로 바뀌어도
        ("PIMS", ("PIMS", "")),                          # 단일 문자열로 바뀌어도
        (None, ("", "")),                                # 못 찾은 경우
        ((), ("", "")),
        (("PIMS",), ("PIMS", "")),
    ]
    for found, expected in cases:
        got = scalar(found)
        assert got == expected, f"{found!r} → {got!r} (기대 {expected!r})"
        assert isinstance(got[0], str), f"{found!r} → line_id 가 문자열이 아니다: {got[0]!r}"


def test_service_does_not_use_the_raw_return():
    """정규화 함수를 만들어 놓고 안 쓰면 아무 의미가 없다."""
    tree = ast.parse(ESPEC.read_text(encoding="utf-8"), filename=str(ESPEC))
    func = next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "espec_process_flow_pro_id_service")
    body = ast.unparse(func)
    assert "_scalar_line_id(" in body, "자동탐색 결과를 정규화하지 않고 그대로 쓴다"
    assert "line_id = await asyncio.to_thread(get_espec_line_id" not in body, \
        "반환값을 line_id 에 직접 대입하고 있다 — 튜플이 그대로 API 로 나간다"


def test_espec_is_called_first_not_after_a_lookup():
    """"LN0PM 공정흐름도좀" 이 예전엔 바로 나왔는데 표 조회부터 하게 됐다.

    원인은 툴 설명이었다. resolve_process_group 이 생기면서 espec 설명에 "공법이나
    스텝만 말했다면 먼저 공정을 찾아라" 가 붙었는데, **LLM 은 'LN0PM' 이 공정인지
    공법인지 값만 봐서는 알 수 없다.** 게다가 "공법을 넣으면 실패한다" 는 경고까지
    있으니 안전하게 매번 조회부터 했다 — 합리적인 행동이다.

    그래서 판단 규칙을 실행 가능한 것으로 바꿨다: **일단 넣어 보고, 틀리면 그때 찾는다.**
    이 검사는 그 방향이 뒤집히지 않게 지킨다.
    """
    tree = ast.parse(ESPEC.read_text(encoding="utf-8"), filename=str(ESPEC))
    desc = next(ast.literal_eval(n.value) for n in tree.body
                if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", "") == "TOOL_DESCRIPTION")

    assert "그대로 prcgroup 에 넣어 바로 호출" in desc, \
        "먼저 호출하라는 지시가 없다 — LLM 이 조회부터 한다"
    assert "먼저 부르지 마세요" in desc or "먼저 알아내려고 다른 도구를 먼저 부르지 마세요" in desc \
        or "미리 알아내려고" in desc, "선행 조회를 말리는 문구가 없다"


def test_espec_failure_points_at_the_resolver():
    """"일단 넣어 보라" 고 시켰으면 틀렸을 때 **다음 수**를 알려줘야 한다.
    안내가 없으면 LLM 은 막다른 길에서 인자만 바꿔 재시도한다."""
    tree = ast.parse(ESPEC.read_text(encoding="utf-8"), filename=str(ESPEC))
    func = next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "espec_process_flow_pro_id_service")
    body = ast.unparse(func)

    assert "라인 정보를 찾을 수 없습니다" in body, "실패 문구가 바뀌었다 — 이 검사를 갱신할 것"
    # 그 실패 경로에 resolver 안내가 함께 실려야 한다.
    line_fail = body[body.index("라인 정보를 찾을 수 없습니다"):][:900]
    assert "resolve_process_group" in line_fail, \
        "라인 못 찾음 응답이 다음 수(resolve_process_group)를 안 알려준다"


def test_resolver_does_not_demand_to_go_first():
    """양쪽 설명이 서로 먼저 부르라고 하면 LLM 은 매번 두 번 왕복한다."""
    resolver = REPO_ROOT / "mcp_server" / "tools" / "common" / "procgroup_resolver.py"
    tree = ast.parse(resolver.read_text(encoding="utf-8"), filename=str(resolver))
    desc = next(ast.literal_eval(n.value) for n in tree.body
                if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", "") == "TOOL_DESCRIPTION")

    assert "그 도구를 부르기 전에 이 도구를 먼저 부른다" not in desc, \
        "resolver 가 무조건 선행하라고 시킨다 — espec 설명과 충돌한다"
    assert "부르지 마세요" in desc, "언제 부르지 말아야 하는지가 없다"


def test_failures_are_not_silent():
    """예외를 스스로 잡아 dict 로 돌려주면 **중앙 가드가 못 본다.**

    tools/__init__.py 의 _guard 는 밖으로 나온 예외만 잡아 traceback 을 찍는다.
    여기처럼 함수가 직접 잡아 `return {"error": ...}` 하면 터미널에 아무것도 안 남고,
    LLM 은 str(e) 한 줄만 본다. 실측: LLM 이 원인을 지어내며 인자 모양을 바꿔 같은
    호출을 반복했다(null → 빈 문자열 → 생략 → 배열 → 단일 문자열 …).
    """
    tree = ast.parse(ESPEC.read_text(encoding="utf-8"), filename=str(ESPEC))
    func = next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "espec_process_flow_pro_id_service")

    for handler in [n for n in ast.walk(func) if isinstance(n, ast.ExceptHandler)]:
        body = ast.unparse(handler)
        assert "traceback" in body or "_failure" in body, (
            f"except 절이 traceback 을 안 남긴다 — 터미널에 단서가 없다:\n{body[:200]}")


def test_failure_tells_the_llm_not_to_permute_arguments():
    """사유 없이 실패만 돌려주면 LLM 은 자기 호출이 틀렸다고 보고 인자를 바꿔 본다.
    중앙 가드(_bug_result)와 같은 규약으로 '재시도 말라' 를 실어야 한다."""
    tree = ast.parse(ESPEC.read_text(encoding="utf-8"), filename=str(ESPEC))
    func = next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "_failure")
    body = ast.unparse(func)
    assert '"retry"' in body or "'retry'" in body, "재시도 지침이 없다"
    assert "재시도하지 마세요" in body, "재시도를 말리는 문구가 없다"
    # 예외 **종류**가 있어야 한다 — str(e) 만으로는 KeyError 인지 TypeError 인지 모른다.
    assert "type(exc).__name__" in body, "예외 종류를 안 알려준다"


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
