"""SQL 그래프 라우터가 None 상태에서 죽지 않는가.

무엇이 문제였나
───────────────────────────────────────────────────────────────────────────────
초기 state 는 많은 키를 **None 으로** 깔아둔다(selector_output, result_eval,
table_validator_output, ...). 그래서 `state.get("selector_output", {})` 의 기본값은
절대 먹지 않는다 — 키가 있으니 None 이 그대로 나온다. 이 None 에 `.get()` 을 걸면
AttributeError 가 나고, **라우터는 try 가 없어** 그래프 전체가 끝난다:

    {"final_sql": "", "termination_reason": "error brokes. see result.get(`error`)",
     "error": "Graph execution error: 'NoneType' object has no attribute 'get'"}

실제로 겪은 경로다. selector 가 실패하면 selector_output=None 이 되고,
column_selector·generator 는 각자 가드로 error 만 남긴 채 state 를 흘려보내
should_execute_one_table_sql 까지 None 이 도달했다. SQL 생성 전이라 final_sql 도
비어 있어, 사용자에게는 원인 없는 한 줄짜리 오류만 남았다.

여기서 지키는 것
───────────────────────────────────────────────────────────────────────────────
  · 라우터는 selector_output 이 None 이어도 문자열 분기를 돌려준다(executor)
  · 정상 입력의 분기 결과는 그대로다(1테이블→executor, 여러 테이블→validator)
  · 그래프가 중단될 때 traceback 을 남긴다  ← 다음 사고의 추적 가능성

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_graph_routers.py
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE = REPO_ROOT / "sql_agent_graph.py"


def _load_function(name: str):
    """sql_agent_graph 를 import 하지 않고 함수 하나만 떼어 실행한다.

    모듈 전체 import 는 LLM·DB 의존성을 끌고 오므로 테스트에서 쓸 수 없다.
    """
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    wanted = (ast.FunctionDef, ast.AsyncFunctionDef)
    node = next(
        (n for n in tree.body if isinstance(n, wanted) and n.name == name),
        None,
    )
    assert node is not None, f"{name} 을 sql_agent_graph.py 에서 못 찾았다"
    namespace = {"SQLAgentGraphState": dict}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace[name]


def test_one_table_router_survives_none_selector_output():
    """selector 실패로 selector_output=None 이어도 라우터가 분기를 돌려준다."""
    route = _load_function("should_execute_one_table_sql")

    for state in ({"selector_output": None}, {}):
        got = route(state)
        assert got in ("executor", "validator"), (
            f"selector_output={state.get('selector_output')!r} 에서 분기를 못 냈다: {got!r}"
        )
        assert got == "executor", (
            f"SQL 이 없는 상태는 executor 로 보내야 한다(빈 SQL 을 걸러 concluder 까지 "
            f"흘러간다). 받은 값: {got!r}"
        )


def test_one_table_router_keeps_normal_branching():
    """정상 입력의 분기는 예전과 같다 — 방어를 넣느라 로직을 바꾸지 않았다."""
    route = _load_function("should_execute_one_table_sql")

    one = {"selector_output": {"selected_tables": [{"table_name": "A"}]}}
    many = {"selector_output": {"selected_tables": [{"table_name": "A"}, {"table_name": "B"}]}}
    empty = {"selector_output": {"selected_tables": None}}

    assert route(one) == "executor", "1테이블 SQL 은 검증을 건너뛰고 바로 실행한다"
    assert route(many) == "validator", "여러 테이블이면 validator 를 거친다"
    assert route(empty) == "validator", f"selected_tables=None 에서 죽었다: {route(empty)!r}"


def test_nullable_state_reads_do_not_rely_on_get_default():
    """None 으로 초기화된 키를 `state.get(k, {})` 로 읽고 곧바로 .get 하지 않는가.

    이 패턴이 버그의 뿌리다 — 기본값 {} 는 키가 없을 때만 먹는데, 이 키들은
    **있으면서 None** 이다. `or {}` 로 받아야 한다.
    """
    source = SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(source)

    # 초기 state 에서 None 으로 깔리는, 그리고 dict 로 취급되는 키들
    nullable = {
        "selector_output",
        "result_eval",
        "table_validator_output",
        "patcher_output",
    }

    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "get"):
            continue
        # state.get("key", {}) 모양만 본다
        if not (isinstance(func.value, ast.Name) and func.value.id == "state"):
            continue
        if len(node.args) != 2:
            continue
        key, default = node.args
        if not (isinstance(key, ast.Constant) and key.value in nullable):
            continue
        if isinstance(default, ast.Dict) and not default.keys:
            offenders.append(f"{key.value} (line {node.lineno})")

    assert not offenders, (
        "None 으로 초기화된 키를 get 기본값 {} 로 읽고 있다 — 기본값이 먹지 않는다. "
        "`state.get(k) or {}` 로 바꿀 것: " + ", ".join(offenders)
    )


def test_executor_keeps_upstream_error():
    """빈 SQL 로 들어온 executor 가 앞 노드의 진짜 원인을 덮지 않는다.

    SQL 이 없다는 것은 증상이다. selector 가 400 을 받아 실패한 경우 그 원인이
    state["error"] 에 있는데, executor 가 "No SQL query available" 로 덮으면
    사용자에게 도달하는 것은 증상뿐이고 원인은 답변·로그 양쪽에서 사라진다.
    """
    import asyncio

    node = _load_function("executor_node")

    upstream = "Selector error: 400 grammar Tier 1 subset"
    out = asyncio.run(node({"sql_query": "", "error": upstream}))
    assert out["error"] == upstream, (
        f"앞 노드의 원인이 덮였다: {out['error']!r}"
    )
    assert upstream in (out["execution_error"] or ""), (
        f"execution_error 에도 원인이 남아야 한다: {out['execution_error']!r}"
    )

    # 앞 노드가 아무 말도 남기지 않았으면 예전 문구를 그대로 쓴다
    bare = asyncio.run(node({"sql_query": ""}))
    assert bare["error"] == "No SQL query available", bare["error"]
    assert bare["execution_success"] is False


def test_response_text_handles_non_string_content():
    """평문 응답의 content 가 블록 배열로 와도 텍스트를 뽑는다.

    generator 는 유일하게 구조화 출력이 아니라 평문을 받는다. content 가 리스트로
    오는 게이트웨이에서 `.strip()` 을 바로 부르면 AttributeError 가 나고, 로그에는
    "'list' object has no attribute 'strip'" 만 남아 SQL 이 왜 없는지 알 수 없다.
    """
    extract = _load_function("_response_text")

    class Response:
        def __init__(self, content):
            self.content = content

    assert extract(Response("SELECT 1")) == "SELECT 1"
    assert extract(Response([{"type": "text", "text": "SELECT "},
                             {"type": "text", "text": "1"}])) == "SELECT 1"
    assert extract(Response(["SELECT ", "1"])) == "SELECT 1"
    # 텍스트가 없는 블록만 오면 빈 문자열 — 아래 빈 SQL 가드가 받는다
    assert extract(Response([{"type": "thinking", "thinking": "..."}])) == ""
    assert extract(Response(None)) == ""


def test_generator_rejects_empty_sql():
    """generator 가 빈 SQL 을 조용히 통과시키지 않는다.

    예전엔 sql="" 이 그대로 state 에 들어갔고 로그에도 success 로 찍혔다. 그러면
    뒤의 executor 가 "No SQL query available" 로 실패하는데, 정작 LLM 이 빈 답을
    줬다는 사실은 답변에도 로그에도 남지 않는다.
    """
    source = SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(
        n for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "generator_node"
    )
    body = ast.get_source_segment(source, node) or ""

    assert "_response_text(" in body, (
        "generator 가 response.content 를 직접 만지고 있다 — _response_text 를 쓸 것"
    )
    assert "empty_response" in body, (
        "빈 SQL 을 로그에 남기지 않는다 — 원인 없이 executor 에서 증상만 보게 된다"
    )

    # 빈 SQL 이면 error 를 세팅하고 되돌아가는 분기가 있어야 한다
    empty_guard = [
        n for n in ast.walk(node)
        if isinstance(n, ast.If)
        and isinstance(n.test, ast.UnaryOp)
        and isinstance(n.test.op, ast.Not)
        and isinstance(n.test.operand, ast.Name)
        and n.test.operand.id == "sql"
    ]
    assert empty_guard, "`if not sql:` 가드가 없다 — 빈 SQL 이 그대로 흘러간다"


def test_empty_llm_config_stops_the_pipeline():
    """접속 설정이 비면 SQL 파이프라인이 즉시 원인을 말하고 멈춘다.

    base_url 이 비면 ChatOpenAI 는 사내 게이트웨이가 아니라 api.openai.com 으로
    나간다. 그러면 모든 노드가 인증 오류로 실패하고, 사용자에게 도달하는 것은
    "SQL 이 없다" 는 증상뿐이다 — 원인은 프로세스당 한 번 찍히는 경고에만 있어서
    서버를 띄운 뒤 한참 지나 조회하면 아무 흔적도 없다.

    9/10 리팩터링(0ede998)이 GaussO4.1 의 환경변수 폴백 체인
    (API_BASE_URL_GAUSSO4.1 → API_BASE_URL_GPT_OSS → API_BASE_URL)을 없애서,
    옛 변수명으로 된 .env 는 이 상태에 빠진다.
    """
    import os
    import sys

    sys.path.insert(0, str(REPO_ROOT))
    # 주소를 .env 에서만 읽는 모델(models.yaml 에 base_url 이 없는 것)을 잠깐 끼워 넣는다.
    # 실제 models.yaml 에서 고르면 안 된다 — 모든 모델에 base_url 을 채운 PC 에서는
    # 그런 모델이 없어 테스트가 StopIteration 으로 죽는다(실측).
    from qai_utils.llm_conn import MODEL_ENV, build_llm_kwargs
    name = "__test_env_only__"
    cfg = {"auth": "apigw", "base_url_env": "QAI_TEST_EMPTY_BASE_URL",
           "model_env": "QAI_TEST_EMPTY_MODEL", "model": name}
    keys = [cfg["base_url_env"], cfg["model_env"]]
    saved = {k: os.environ.get(k) for k in keys}
    MODEL_ENV[name] = cfg
    try:
        for k in saved:
            os.environ.pop(k, None)
        kwargs = build_llm_kwargs(name)
        # 설정이 비면 정말 이 상태가 된다 — 가드가 잡아야 하는 값
        assert not kwargs.get("base_url"), f"base_url={kwargs.get('base_url')!r}"
    finally:
        MODEL_ENV.pop(name, None)
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v

    # initialize_sql_agent_graph 가 그 상태로 그래프를 만들지 않는다
    source = SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(
        n for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.name == "initialize_sql_agent_graph"
    )
    body = ast.get_source_segment(source, node) or ""

    assert "base_url" in body and "RuntimeError" in body, (
        "접속 설정이 비어도 그래프를 만든다 — api.openai.com 으로 나가 모든 노드가 "
        "실패하고, 사용자는 원인 없이 증상만 본다"
    )
    guard_at = body.index("RuntimeError")
    build_at = body.index("ChatOpenAI(**llm_kwargs)")
    assert guard_at < build_at, "가드가 ChatOpenAI 생성보다 뒤에 있다"


def test_graph_failure_logs_traceback():
    """그래프가 중단될 때 traceback 을 남긴다.

    예외 메시지 한 줄("'NoneType' object has no attribute 'get'")만으로는 어느
    노드에서 터졌는지 알 수 없다. 이번 사고에서 실제로 그 추적에 시간이 들었다.
    """
    source = SOURCE.read_text(encoding="utf-8")
    marker = 'logger.log("graph", "error"'
    assert marker in source, "그래프 에러 로깅 지점을 못 찾았다"

    start = source.index(marker)
    block = source[start:start + 400]
    assert "traceback" in block, (
        "그래프 중단 로그에 traceback 이 없다 — 다음 사고도 메시지 한 줄로 끝난다"
    )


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
