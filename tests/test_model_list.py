"""모델 목록이 프론트·SQL 툴·게이트웨이에서 **서로 맞는가**.

왜 테스트가 필요한가
───────────────────────────────────────────────────────────────────────────────
모델 하나를 추가하려면 네 곳을 건드려야 한다:

    frontend/src/App.jsx        MODELS          ← 사용자가 고르는 이름
    sql_agent_graph.py          MODEL_ENV       ← SQL 툴이 띄우는 LLM
    hermes_bridge/…_agent.py    _MODEL_ALIAS    ← 게이트웨이 route alias 로 정규화
    .hermes/config.yaml         custom_providers + model_routes

그리고 **어긋나도 아무 에러가 안 난다.**

  · MODELS 이름이 MODEL_ENV 키와 다르면  → dict 조회가 빗나가 기본 모델로 SQL 을 돈다
  · alias 에 없으면                      → 게이트웨이가 route 를 못 찾아 기본 모델로 답한다
  · route 는 있는데 provider 가 없으면   → 그 모델을 고르는 순간 게이트웨이가 넘어진다
  · 기본 모델이 곳마다 다르면            → "안 골랐을 때" 웹 답변과 SQL 이 다른 모델로 돈다

앞의 셋은 **조용하다.** 사용자는 Gemma4 를 골랐다고 믿고 GaussO4.1 의 답을 읽는다.
그래서 여기서 네 곳을 묶는다.

⚠️ import 하지 않고 소스를 파싱한다 — sql_agent_graph 는 langgraph·bigdataquery 등
   무거운 사내 의존성을 끌고 와서 테스트 환경에서 import 되지 않는다.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REPO = Path(__file__).resolve().parent.parent
APP_JSX = REPO / "frontend" / "src" / "App.jsx"
SQL_GRAPH = REPO / "sql_agent_graph.py"
SESSION_AGENT = REPO / "hermes_bridge" / "hermes_session_agent.py"
APP_SERVER = REPO / "app_server.py"
HERMES_CFG = REPO / ".hermes" / "config.yaml"


# ── 각 곳에서 값 읽기 ─────────────────────────────────────────────────────────

def _ui_models() -> list[str]:
    """App.jsx 의 MODELS 배열."""
    src = APP_JSX.read_text(encoding="utf-8")
    m = re.search(r"const\s+MODELS\s*=\s*(\[[^\]]*\])", src)
    assert m, "App.jsx 에서 MODELS 배열을 못 찾았다"
    return json.loads(m.group(1))


def _py_literal(path: Path, name: str):
    """모듈을 import 하지 않고 최상위 `name = <리터럴>` 값을 읽는다."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return ast.literal_eval(node.value)
    raise AssertionError(f"{path.name} 에서 {name} 을 못 찾았다")


def _aliases() -> dict[str, str]:
    return _py_literal(SESSION_AGENT, "_MODEL_ALIAS")


def _alias_of(model: str) -> str:
    """hermes_session_agent._model_alias 와 같은 규칙."""
    key = model.strip().lower().replace(" ", "-")
    return _aliases().get(key, key)


def _hermes_cfg() -> dict:
    import yaml
    return yaml.safe_load(HERMES_CFG.read_text(encoding="utf-8"))


def _sql_module_bits():
    """sql_agent_graph 의 모델 설정 부분만 떼어 실행한다.

    통째로 import 하면 langgraph·bigdataquery 같은 사내 의존성이 필요해 테스트가
    돌지 않는다. 그렇다고 인증을 가르는 코드를 소스 문자열로만 검사하면 "그렇게
    적혀 있다"만 확인할 뿐 **실제로 그렇게 동작하는지**는 모른다. 필요한 정의만
    골라 실제로 실행한다.
    """
    import uuid as _uuid

    want = {"MODEL_ENV", "DEFAULT_MODEL_NAME", "_INSECURE_HTTP",
            "_insecure_http_clients", "build_llm_kwargs"}
    def _name_of(node):
        if isinstance(node, ast.FunctionDef):
            return node.name
        # `X = ...` 과 `X: dict = ...`(AnnAssign) 을 모두 받는다 — 타입 주석 하나
        # 붙었다고 못 찾으면 테스트가 조용히 헛돈다.
        target = node.targets[0] if isinstance(node, ast.Assign) else getattr(node, "target", None)
        return target.id if isinstance(target, ast.Name) else None

    tree = ast.parse(SQL_GRAPH.read_text(encoding="utf-8"))
    picked = [n for n in tree.body
              if isinstance(n, (ast.FunctionDef, ast.Assign, ast.AnnAssign))
              and _name_of(n) in want]
    names = {_name_of(n) for n in picked}
    assert want <= names, f"sql_agent_graph 에서 못 찾은 정의: {sorted(want - names)}"

    import os as _os
    ns = {"os": _os, "uuid": _uuid, "llm_timing_handler": object()}
    exec(compile(ast.Module(body=picked, type_ignores=[]), "<sql_agent_graph>", "exec"), ns)
    return ns


# ── 이름이 서로 맞는가 ───────────────────────────────────────────────────────

def test_UI_목록과_SQL_설정표의_이름이_같다():
    """다르면 SQL 이 조용히 기본 모델로 돈다 — 사용자는 고른 모델의 답이라고 믿는다."""
    ui = set(_ui_models())
    env = set(_py_literal(SQL_GRAPH, "MODEL_ENV"))
    assert ui == env, (
        f"UI 에만 있음: {sorted(ui - env)} / SQL 설정표에만 있음: {sorted(env - ui)}"
    )


def test_UI_의_모든_모델이_alias_에_있다():
    """alias 에 없으면 게이트웨이가 route 를 못 찾아 기본 모델로 답한다."""
    aliases = _aliases()
    for model in _ui_models():
        key = model.strip().lower().replace(" ", "-")
        assert key in aliases, (
            f"{model!r} 가 _MODEL_ALIAS 에 없다 — 웹 답변이 기본 모델로 나간다"
        )


def test_모든_모델이_주소와_모델명을_가진다():
    """base_url 만 있고 모델명이 없으면 ChatOpenAI 가 엉뚱한 모델을 부른다."""
    for model, cfg in _py_literal(SQL_GRAPH, "MODEL_ENV").items():
        assert cfg.get("auth") in ("apigw", "codellm"), f"{model}: auth 가 없거나 모르는 값이다"
        base = cfg.get("base_url_env", "")
        assert base.startswith("API_BASE_URL_"), f"{model}: {base!r} 은 base_url 변수 이름이 아니다"
        # 모델명은 .env 변수(model_env)이거나 여기 박아 둔 이름(model)이거나 — 둘 중 하나는 있어야 한다.
        assert cfg.get("model_env") or cfg.get("model"), (
            f"{model}: 모델명을 어디서 가져올지가 없다(model_env 또는 model)"
        )
        if cfg.get("model_env"):
            assert cfg["model_env"].startswith("LLM_MODEL_"), \
                f"{model}: {cfg['model_env']!r} 은 모델명 변수 이름이 아니다"


def test_인증_방식이_게이트웨이_설정과_같다():
    """SQL 툴(MODEL_ENV.auth)과 게이트웨이(custom_providers)가 같은 모델을 서로 다른
    방식으로 인증하면 한쪽만 401 이 난다 — 게이트웨이는 되는데 SQL 만 안 되는 식이라
    원인을 찾기 어렵다."""
    providers = {p["name"]: p for p in _hermes_cfg().get("custom_providers") or []}
    for model, cfg in _py_literal(SQL_GRAPH, "MODEL_ENV").items():
        p = providers.get(model)
        if p is None:
            continue                             # 게이트웨이에 없는 모델은 여기서 볼 게 없다
        headers = p.get("extra_headers") or {}
        if cfg["auth"] == "apigw":
            assert "x-dep-ticket" in headers, (
                f"{model}: SQL 은 x-dep-ticket 으로 인증하는데 게이트웨이 설정엔 없다"
            )
        else:
            assert "Authorization" in headers or p.get("api_key_env"), (
                f"{model}: SQL 은 JWT 로 인증하는데 게이트웨이 설정엔 그 흔적이 없다"
            )


# ── 기본 모델이 곳마다 같은가 ────────────────────────────────────────────────

def test_기본_모델이_네_곳에서_같다():
    """다르면 '안 골랐을 때' 웹 답변과 SQL 이 서로 다른 모델로 돈다."""
    want = _py_literal(SQL_GRAPH, "DEFAULT_MODEL_NAME")

    cfg = _hermes_cfg()
    assert cfg["model"]["default"] == want, (
        f".hermes/config.yaml model.default={cfg['model']['default']!r} != {want!r}"
    )

    server = APP_SERVER.read_text(encoding="utf-8")
    assert f'payload.model or "{want}"' in server, (
        f"app_server 의 기본 모델이 {want!r} 가 아니다"
    )

    jsx = APP_JSX.read_text(encoding="utf-8")
    assert f'localStorage.getItem("qai_model") || "{want}"' in jsx, (
        f"App.jsx 의 기본 모델이 {want!r} 가 아니다"
    )


def test_기본_모델이_UI_목록에_있다():
    """목록에 없는 모델이 기본이면 셀렉터가 빈 값을 보여준다."""
    want = _py_literal(SQL_GRAPH, "DEFAULT_MODEL_NAME")
    assert want in _ui_models(), f"기본 모델 {want!r} 가 UI 목록에 없다"


# ── 게이트웨이 설정이 자기모순이 아닌가 ──────────────────────────────────────

def test_route_가_가리키는_provider_가_실재한다():
    """route 만 넣고 custom_providers 를 안 넣으면 그 모델을 고르는 순간 게이트웨이가
    넘어진다. 위의 '조용한' 실패들과 달리 이건 시끄럽게 죽는다."""
    cfg = _hermes_cfg()
    names = {p["name"] for p in cfg.get("custom_providers") or []}
    routes = (cfg.get("platforms", {}).get("api_server", {})
                 .get("extra", {}).get("model_routes") or {})
    for alias, route in routes.items():
        provider = str(route.get("provider", ""))
        if provider.startswith("custom:"):
            assert provider[len("custom:"):] in names, (
                f"route {alias!r} 가 없는 provider {provider!r} 를 가리킨다 "
                f"(있는 것: {sorted(names)})"
            )


def test_provider_마다_인증_수단이_있다():
    """인증이 빠지면 401 이다. 방식은 두 가지 — APIGW 는 x-dep-ticket, CodeLLM 은 JWT."""
    for p in _hermes_cfg().get("custom_providers") or []:
        headers = p.get("extra_headers") or {}
        has_auth = "x-dep-ticket" in headers or "Authorization" in headers or p.get("api_key_env")
        assert has_auth, f"{p['name']}: 인증 수단이 하나도 없다"
        assert p.get("base_url", "").startswith("http"), f"{p['name']}: base_url 이 비었다"


def test_UI_의_모든_모델이_게이트웨이_route_를_가진다():
    """route 가 없으면 그 모델을 골라도 웹 답변은 **조용히 기본 모델**로 나간다.

    alias 는 대소문자를 가린다 — CodeLLM 계열 route 키가 대문자라, 예전처럼 소문자로
    낮춰 보내면 영영 안 맞는다. 그 사고를 여기서 잡는다.
    """
    cfg = _hermes_cfg()
    routes = (cfg.get("platforms", {}).get("api_server", {})
                 .get("extra", {}).get("model_routes") or {})
    for model in _ui_models():
        alias = _alias_of(model)
        assert alias in routes, (
            f"{model!r} → alias {alias!r} 인데 model_routes 에 없다 "
            f"(있는 route: {sorted(routes)}) — 골라도 기본 모델로 답한다"
        )


# ── 접속 설정이 실제로 갈리는가 ──────────────────────────────────────────────

def _kwargs_for(model: str, **env) -> dict:
    """env 를 임시로 세팅하고 build_llm_kwargs 를 실제로 돌린다."""
    import os
    ns = _sql_module_bits()
    old = {k: os.environ.get(k) for k in env}
    os.environ.update({k: v for k, v in env.items() if v is not None})
    try:
        return ns["build_llm_kwargs"](model)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_CodeLLM_은_JWT_로_인증하고_dep_ticket_을_안_보낸다():
    """CodeLLM 게이트웨이는 x-dep-ticket 을 모른다. 그대로 들고 가면 401 이다."""
    kw = _kwargs_for("CodeLLMMax",
                     API_BASE_URL_CODELLM="https://llm-gateway.example/v1",
                     JWT="jwt-값", XKey="xkey-값")
    assert kw["api_key"] == "jwt-값", "JWT 가 api_key 로 안 들어갔다"
    assert kw["default_headers"].get("X-Client-API-Key") == "xkey-값"
    assert "x-dep-ticket" not in kw["default_headers"], "CodeLLM 에 dep-ticket 을 보내고 있다"
    assert "Authorization" not in kw["default_headers"], (
        "Authorization 을 직접 넣으면 SDK 가 만드는 것과 겹친다 — api_key 로만 넘겨야 한다"
    )
    assert kw["model"] == "CodeLLMMax"


def test_GaussO4_는_dep_ticket_으로_인증한다():
    kw = _kwargs_for("GaussO4.1",
                     **{"API_BASE_URL_GAUSSO4.1": "http://apigw.example/v1",
                        "LLM_MODEL_GAUSSO4.1": "gausso4-1",
                        "CREDENTIAL_KEY": "티켓"})
    assert kw["default_headers"]["x-dep-ticket"] == "티켓"
    assert "api_key" not in kw, "APIGW 쪽은 헤더로 인증한다 — api_key 를 넣으면 안 된다"
    assert "http_client" not in kw, "APIGW 는 TLS 검증을 끄지 않는다"
    assert kw["model"] == "gausso4-1"


def test_TLS_검증을_끌_때_async_클라이언트도_준다():
    """SQL 그래프는 async 로 돈다. sync 만 주면 async 호출은 langchain 이 기본
    클라이언트를 새로 만들어 **검증을 켠 채로** 나가 인증서 오류로 죽는다."""
    kw = _kwargs_for("CodeLLMPro",
                     API_BASE_URL_CODELLM="https://llm-gateway.example/v1", JWT="j", XKey="x")
    assert kw.get("http_client") is not None, "sync 클라이언트가 없다"
    assert kw.get("http_async_client") is not None, "async 클라이언트가 없다 — 비동기 호출이 죽는다"


def test_TLS_클라이언트를_매번_새로_만들지_않는다():
    """initialize_sql_agent_graph 는 질의마다 불린다. 매번 새로 만들면 아무도 닫지
    않는 커넥션 풀이 쌓여 소켓이 샌다."""
    import os
    ns = _sql_module_bits()
    os.environ.update({"API_BASE_URL_CODELLM": "https://llm-gateway.example/v1",
                       "JWT": "j", "XKey": "x"})
    try:
        a = ns["build_llm_kwargs"]("CodeLLMMax")
        b = ns["build_llm_kwargs"]("CodeLLMFast")
        assert a["http_client"] is b["http_client"], "sync 클라이언트가 매번 새로 만들어진다"
        assert a["http_async_client"] is b["http_async_client"], \
            "async 클라이언트가 매번 새로 만들어진다"
    finally:
        for k in ("API_BASE_URL_CODELLM", "JWT", "XKey"):
            os.environ.pop(k, None)


def test_모르는_모델은_기본_모델로_돈다():
    """조용히 엉뚱한 설정으로 도는 것보다 기본 모델로 도는 편이 낫다."""
    kw = _kwargs_for("없는모델",
                     **{"API_BASE_URL_GAUSSO4.1": "http://apigw.example/v1",
                        "LLM_MODEL_GAUSSO4.1": "gausso4-1"})
    assert kw["model"] == "gausso4-1", "모르는 이름인데 기본 모델 설정을 안 썼다"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:                                    # noqa: BLE001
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
