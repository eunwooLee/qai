"""모델 목록이 프론트·SQL 툴·게이트웨이에서 **서로 맞는가**.

왜 테스트가 필요한가
───────────────────────────────────────────────────────────────────────────────
모델 목록의 원본은 저장소 루트의 **models.yaml** 하나다. 화면(/api/config)·SQL 설정표
(llm_conn.MODEL_ENV)·별칭(_MODEL_ALIAS)·app_server 기본값은 거기서 만들어진다.
남는 한 곳이 Hermes 게이트웨이의 .hermes/config.yaml 이다 — 게이트웨이가 자기 파일만
읽어서 손으로 맞춰야 한다(scripts/check_models.py 가 다른 곳과 붙여 넣을 블록을 보여 준다).

그리고 **어긋나도 아무 에러가 안 난다.**

  · MODELS 이름이 MODEL_ENV 키와 다르면  → dict 조회가 빗나가 기본 모델로 SQL 을 돈다
  · alias 에 없으면                      → 게이트웨이가 route 를 못 찾아 기본 모델로 답한다
  · route 는 있는데 provider 가 없으면   → 그 모델을 고르는 순간 게이트웨이가 넘어진다
  · 기본 모델이 곳마다 다르면            → "안 골랐을 때" 웹 답변과 SQL 이 다른 모델로 돈다

앞의 셋은 **조용하다.** 사용자는 Gemma4 를 골랐다고 믿고 GaussO4.1 의 답을 읽는다.
그래서 여기서 네 곳을 묶는다.

무엇을 import 하고 무엇을 파싱하나
───────────────────────────────────────────────────────────────────────────────
qai_utils.llm_conn 과 hermes_bridge.hermes_session_agent 는 **실제로 import 한다**
(둘 다 stdlib + httpx 만 쓴다). 인증을 가르는 코드를 문자열로만 보면 "그렇게 적혀
있다"만 확인할 뿐 실제로 그렇게 도는지는 모른다.
App.jsx·app_server.py·sql_agent_graph.py 는 소스를 읽어 값만 꺼낸다 — 각각 JS 이거나
langgraph·bigdataquery 같은 사내 의존성을 끌고 와서 여기서 import 되지 않는다.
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
SQL_GRAPH = REPO / "sql_agent_graph.py"   # 기본 모델 인자가 여기 있다
SESSION_AGENT = REPO / "hermes_bridge" / "hermes_session_agent.py"
APP_SERVER = REPO / "app_server.py"
HERMES_CFG = REPO / ".hermes" / "config.yaml"


# ── 각 곳에서 값 읽기 ─────────────────────────────────────────────────────────

def _ui_models() -> list[str]:
    """화면이 보여 주는 목록 = models.yaml 의 모델들(/api/config 로 내려간다)."""
    from qai_utils import model_registry
    return model_registry.names()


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
    from hermes_bridge.hermes_session_agent import _MODEL_ALIAS
    return _MODEL_ALIAS


def _alias_of(model: str) -> str:
    """⚠️ 규칙을 여기서 다시 구현하지 않는다. 예전엔 베껴 뒀는데, 실제 함수가
    "모르는 이름은 소문자로 낮추지 않는다"로 바뀌었을 때 사본만 옛 규칙으로 남아
    테스트가 엉뚱한 값을 검사했다. 진짜 함수를 부른다."""
    from hermes_bridge.hermes_session_agent import _model_alias
    return _model_alias(model)


def _hermes_cfg() -> dict:
    import yaml
    return yaml.safe_load(HERMES_CFG.read_text(encoding="utf-8"))


def _conn():
    """모델 접속 설정 모듈. **실제로 import 해서 실행한다.**

    이 코드가 인증을 가른다(x-dep-ticket 이냐 JWT 냐, TLS 검증을 끄느냐). 소스
    문자열만 검사하면 "그렇게 적혀 있다"만 확인할 뿐 실제로 그렇게 동작하는지는
    모른다. qai_utils.llm_conn 은 os/uuid/httpx 만 쓰므로 사내 의존성 없이 import 된다
    (그래서 sql_agent_graph 에서 떼어냈다 — 그쪽은 langgraph·bigdataquery 를 끌고 온다).
    """
    import importlib
    import qai_utils.llm_conn as m
    # ⚠️ invalidate_caches 를 먼저 부른다. 파일을 고친 직후(같은 초 안에) reload 하면
    #    .pyc 의 mtime·크기가 그대로라 파이썬이 캐시를 유효하다고 보고 **옛 모듈을**
    #    돌려준다. 그러면 테스트가 방금 고친 코드가 아니라 이전 코드를 검사한다.
    importlib.invalidate_caches()
    return importlib.reload(m)     # env 를 바꿔 가며 부르므로 캐시된 상태를 지운다


# ── 이름이 서로 맞는가 ───────────────────────────────────────────────────────

def test_UI_목록과_SQL_설정표의_이름이_같다():
    """다르면 SQL 이 조용히 기본 모델로 돈다 — 사용자는 고른 모델의 답이라고 믿는다."""
    ui = set(_ui_models())
    env = set(_conn().MODEL_ENV)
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
    for model, cfg in _conn().MODEL_ENV.items():
        assert cfg.get("auth") in ("apigw", "codellm"), f"{model}: auth 가 없거나 모르는 값이다"
        base = cfg.get("base_url_env", "")
        assert cfg.get("base_url") or base, f"{model}: 주소가 없다(models.yaml 의 base_url 또는 base_url_env)"
        if base:
            # 운영 WAVE-LLM 은 LOCAL_LLM_BASE_URL 을 쓴다 — 앞붙이 API_BASE_URL_ 또는 끝 _BASE_URL.
            assert base.startswith("API_BASE_URL_") or base.endswith("_BASE_URL"), \
                f"{model}: {base!r} 은 base_url 변수 이름이 아니다"
        # 모델명은 .env 변수(model_env)이거나 여기 박아 둔 이름(model)이거나 — 둘 중 하나는 있어야 한다.
        assert cfg.get("model_env") or cfg.get("model"), (
            f"{model}: 모델명을 어디서 가져올지가 없다(model_env 또는 model)"
        )
        if cfg.get("model_env"):
            assert cfg["model_env"].startswith("LLM_MODEL_"), \
                f"{model}: {cfg['model_env']!r} 은 모델명 변수 이름이 아니다"


def test_표에_없는_모델_환경변수를_쓰는_곳이_없다():
    """직접 LLM 을 부르는 코드가 MODEL_ENV 바깥의 환경변수를 보면 안 된다.

    실제로 났던 일: 목록에서 GPT-OSS 를 뺐는데 리랭커만 API_BASE_URL_GPT_OSS 를
    계속 보고 있었다. 그 변수는 .env 에서 사라지므로 리랭킹이 **조용히 꺼진 채**
    1차 검색 순서가 그대로 나갔다. 에러도 로그도 없다.

    표에 적힌 이름만 쓰게 묶어 두면, 모델을 갈아끼울 때 남는 참조가 여기서 걸린다.
    """
    allowed = set()
    for cfg in _conn().MODEL_ENV.values():
        allowed.add(cfg["base_url_env"])
        if cfg.get("model_env"):
            allowed.add(cfg["model_env"])

    # 접속 설정을 만드는 곳들. 여기 밖에서 LLM 을 직접 만들면 이 테스트가 못 본다 —
    # 그래서 새로 만들지 말고 qai_utils.llm_conn 을 쓰라고 그 파일 첫머리에 적어 뒀다.
    targets = [
        REPO / "qai_utils" / "llm_conn.py",
        REPO / "mcp_server" / "tools" / "rag" / "rerank.py",
        SQL_GRAPH,
    ]
    pattern = re.compile(r'["\'](API_BASE_URL_[A-Za-z0-9_.]+|LLM_MODEL_[A-Za-z0-9_.]+)["\']')
    for path in targets:
        for name in set(pattern.findall(path.read_text(encoding="utf-8"))):
            assert name in allowed, (
                f"{path.name} 이 표에 없는 {name!r} 를 본다 — 그 모델을 빼면 조용히 멈춘다 "
                f"(표에 있는 것: {sorted(allowed)})"
            )


def test_인증_방식이_다르면_주소_변수도_다르다():
    """APIGW 와 CodeLLM 은 **다른 게이트웨이**다. 같은 주소 변수를 보고 있으면 둘 중
    하나는 반드시 틀렸다 — 새 모델을 넣을 때 옆 줄을 복사하다 잘 생기는 실수다."""
    # 주소를 어디서 읽는지로 묶는다 — .env 변수가 없으면(models.yaml 에 base_url 만 적은
    # 모델) 그 주소 자체로. 둘 다 비면 묶지 않는다("" 를 한 변수로 세면 안 된다).
    by_src: dict[str, set[str]] = {}
    for model, cfg in _conn().MODEL_ENV.items():
        src = cfg.get("base_url_env") or cfg.get("base_url") or ""
        if src:
            by_src.setdefault(src, set()).add(cfg["auth"])
    for src, kinds in by_src.items():
        assert len(kinds) == 1, (
            f"{src!r} 를 서로 다른 인증 방식({sorted(kinds)})이 같이 쓴다 — 한쪽은 틀렸다"
        )


def test_리랭킹_모델이_표에_있는_이름이다():
    """QAI_RAG_RERANK_LLM 이 오타면 리랭킹이 엉뚱한 모델로 돈다(기본값으로 조용히 폴백)."""
    import os
    conn = _conn()
    chosen = (os.getenv("QAI_RAG_RERANK_LLM") or "").strip() or conn.DEFAULT_MODEL_NAME
    assert chosen in conn.MODEL_ENV, (
        f"QAI_RAG_RERANK_LLM={chosen!r} 는 아는 모델이 아니다 — {sorted(conn.MODEL_ENV)} 중 하나여야 한다"
    )


def test_인증_방식이_게이트웨이_설정과_같다():
    """SQL 툴(MODEL_ENV.auth)과 게이트웨이(custom_providers)가 같은 모델을 서로 다른
    방식으로 인증하면 한쪽만 401 이 난다 — 게이트웨이는 되는데 SQL 만 안 되는 식이라
    원인을 찾기 어렵다."""
    from qai_utils import model_registry
    hcfg = _hermes_cfg()
    providers = {p["name"]: p for p in hcfg.get("custom_providers") or []}
    routes = (hcfg.get("platforms", {}).get("api_server", {})
                  .get("extra", {}).get("model_routes") or {})
    for model, cfg in _conn().MODEL_ENV.items():
        # route 가 가리키는 provider 를 본다 — 여러 모델이 provider 하나(CodeMate 등)를
        # 같이 쓰면 모델 이름으로는 못 찾는다.
        route = routes.get(str((model_registry.get(model) or {}).get("alias"))) or {}
        pname = str(route.get("provider") or "").removeprefix("custom:") or model
        p = providers.get(pname)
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
    from qai_utils import model_registry
    want = model_registry.default_model()
    assert _conn().DEFAULT_MODEL_NAME == want, "llm_conn 의 기본 모델이 models.yaml 과 다르다"

    cfg = _hermes_cfg()
    assert cfg["model"]["default"] == want, (
        f".hermes/config.yaml model.default={cfg['model']['default']!r} != models.yaml default {want!r}"
    )

    server = APP_SERVER.read_text(encoding="utf-8")
    assert "payload.model or _models.default_model()" in server, (
        "app_server 의 기본 모델이 models.yaml 을 읽지 않는다"
    )

    jsx = APP_JSX.read_text(encoding="utf-8")
    assert "cfg.default_model" in jsx and "setModelList(cfg.models)" in jsx, (
        "App.jsx 가 모델 목록·기본값을 /api/config 에서 받지 않는다"
    )
    assert "setSelectedModel(initialModel(cfg.models, def))" in jsx, (
        "App.jsx 가 받은 목록으로 처음 모델을 다시 고르지 않는다 — 브라우저에 남은 옛 "
        "기본값이 새 기본값으로 안 옮겨져 기존 사용자는 옛 모델에 남는다"
    )
    assert "const MODELS = [" not in jsx, "App.jsx 에 모델 목록이 다시 박혔다 — models.yaml 로 관리한다"


def test_config_yaml_이_models_yaml_과_맞다():
    """게이트웨이는 config.yaml 만 본다. models.yaml 만 고치고 여기를 안 맞추면
    화면에는 새 모델이 보이는데 고르면 조용히 기본 모델로 답한다.
    다른 곳과 붙여 넣을 블록: python scripts/check_models.py

    주소(base_url)를 .env 에서 읽는 모델은 .env 가 없는 환경에서 비교할 수 없어 뺀다
    (그 경우는 test_기본_모델_주소가_임시값이_아니다 가 따로 본다)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_models", REPO / "scripts" / "check_models.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    problems = [msg for _, msg, _ in mod.compare(_hermes_cfg()) if "비교 못 함" not in msg]
    assert not problems, "config.yaml 을 models.yaml 에 맞춰야 한다: " + " / ".join(problems)


def test_기본_모델이_UI_목록에_있다():
    """목록에 없는 모델이 기본이면 셀렉터가 빈 값을 보여준다."""
    want = _conn().DEFAULT_MODEL_NAME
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

# 지금 models.yaml 에서 주석으로 뺀 모델(2026-12 운영과 같게). 인증을 가르는 코드(JWT·TLS·
# extraData)는 남아 있으니, 다시 켤 때 그대로 도는지 이 항목을 표에 넣어 계속 검사한다.
_SPARE_MODELS = {
    "GaussO4.1": {"auth": "apigw", "base_url_env": "API_BASE_URL_GAUSSO4.1",
                  "model_env": "LLM_MODEL_GAUSSO4.1", "model": "GaussO4.1"},
    "CodeLLMMax": {"auth": "codellm", "base_url_env": "API_BASE_URL_CODELLM", "model": "CodeLLMMax"},
    "CodeLLMPro": {"auth": "codellm", "base_url_env": "API_BASE_URL_CODELLM", "model": "CodeLLMPro"},
    "CodeLLMFast": {"auth": "codellm", "base_url_env": "API_BASE_URL_CODELLM", "model": "CodeLLMFast",
                    "structured_output": False},
}


def _conn_with_spare():
    ns = _conn()
    for name, cfg in _SPARE_MODELS.items():
        ns.MODEL_ENV.setdefault(name, dict(cfg))
    return ns


def _kwargs_for(model: str, **env) -> dict:
    """env 를 임시로 세팅하고 build_llm_kwargs 를 실제로 돌린다."""
    import os
    ns = _conn_with_spare()
    old = {k: os.environ.get(k) for k in env}
    os.environ.update({k: v for k, v in env.items() if v is not None})
    try:
        return ns.build_llm_kwargs(model)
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


def test_GaussO3_7_도_dep_ticket_으로_인증한다():
    """4.1 과 같은 APIGW 다. 옆 줄(CodeLLM)을 복사해 넣으면 JWT 로 붙어 401 이 난다."""
    kw = _kwargs_for("GaussO3.7",
                     **{"API_BASE_URL_GAUSSO3.7": "http://apigw.example/v1",
                        "LLM_MODEL_GAUSSO3.7": "gausso3-7",
                        "CREDENTIAL_KEY": "티켓"})
    assert kw["default_headers"]["x-dep-ticket"] == "티켓"
    assert "api_key" not in kw and "http_client" not in kw
    assert kw["model"] == "gausso3-7"


def test_기본_모델_주소가_임시값이_아니다():
    """GaussO3.7 의 APIGW 주소는 처음에 임시값(model-XX)으로 넣었다 — 실제 주소를 모르는
    채로 기본 모델을 바꿨기 때문이다. 채우지 않고 배포하면 **모든 사용자가** 답을 못
    받는다. 실제 주소로 바꾸면 이 테스트가 통과한다.

    채울 곳: .hermes/config.yaml 의 model.base_url, custom_providers 의 GaussO3.7.
    (SQL 파이프라인은 .env 의 API_BASE_URL_GAUSSO3.7 / LLM_MODEL_GAUSSO3.7 을 읽는다.)
    """
    cfg = _hermes_cfg()
    urls = {"model.base_url": cfg["model"].get("base_url", "")}
    for p in cfg.get("custom_providers") or []:
        urls[f"custom_providers[{p['name']}]"] = p.get("base_url", "")
    left = [where for where, url in urls.items() if "model-XX" in url]
    assert not left, (
        "GaussO3.7 주소가 아직 임시값(model-XX)이다 — 실제 APIGW 주소로 채울 곳: "
        + ", ".join(left)
    )


def test_GaussO4_는_dep_ticket_으로_인증한다():
    kw = _kwargs_for("GaussO4.1",
                     **{"API_BASE_URL_GAUSSO4.1": "http://apigw.example/v1",
                        "LLM_MODEL_GAUSSO4.1": "gausso4-1",
                        "CREDENTIAL_KEY": "티켓"})
    assert kw["default_headers"]["x-dep-ticket"] == "티켓"
    assert "api_key" not in kw, "APIGW 쪽은 헤더로 인증한다 — api_key 를 넣으면 안 된다"
    assert "http_client" not in kw, "APIGW 는 TLS 검증을 끄지 않는다"
    assert kw["model"] == "gausso4-1"


def test_CodeLLM_은_extraData_를_본문에_싣는다():
    """CodeLLM 게이트웨이는 본문 extraData 로 클라이언트를 확인한다. 없으면 403
    ("Client identifies as 'opencode' but is missing required client_version/session_id").
    Hermes 는 config.yaml 의 extra_body 로 보내지만 직접 호출(SQL·스킬북 AI 수정)은 빠져 있었다."""
    kw = _kwargs_for("CodeLLMPro",
                     API_BASE_URL_CODELLM="https://llm-gateway.example/v1", JWT="j", XKey="x")
    extra = (kw.get("extra_body") or {}).get("extraData") or {}
    assert extra.get("clientName") and extra.get("clientVersion") and extra.get("sessionId"), kw.get("extra_body")
    kw2 = _kwargs_for("CodeLLMPro",
                      API_BASE_URL_CODELLM="https://llm-gateway.example/v1", JWT="j", XKey="x")
    assert kw["extra_body"] is not kw2["extra_body"], "호출마다 새로 복사해야 한다(공유하면 값이 샌다)"
    apigw = _kwargs_for("GaussO4.1", **{"API_BASE_URL_GAUSSO4.1": "http://apigw.example/v1",
                                        "CREDENTIAL_KEY": "t"})
    assert "extra_body" not in apigw, "APIGW 에는 extraData 를 보내지 않는다"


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
    ns = _conn_with_spare()
    os.environ.update({"API_BASE_URL_CODELLM": "https://llm-gateway.example/v1",
                       "JWT": "j", "XKey": "x"})
    try:
        a = ns.build_llm_kwargs("CodeLLMMax")
        b = ns.build_llm_kwargs("CodeLLMFast")
        assert a["http_client"] is b["http_client"], "sync 클라이언트가 매번 새로 만들어진다"
        assert a["http_async_client"] is b["http_async_client"], \
            "async 클라이언트가 매번 새로 만들어진다"
    finally:
        for k in ("API_BASE_URL_CODELLM", "JWT", "XKey"):
            os.environ.pop(k, None)


def test_모르는_모델은_기본_모델로_돈다():
    """조용히 엉뚱한 설정으로 도는 것보다 기본 모델로 도는 편이 낫다.

    기본 모델 이름을 여기 박지 않는다 — 기본값을 바꿀 때마다 이 테스트가 깨졌다
    (4.1 → 3.7). 표에서 기본 모델의 변수 이름을 읽어 쓴다.
    """
    conn = _conn()
    cfg = conn.MODEL_ENV[conn.DEFAULT_MODEL_NAME]
    # 변수 이름이 없는 칸은 건너뛴다 — base_url 만 적은 모델은 base_url_env 가 "" 다.
    env = {}
    if cfg.get("base_url_env"):
        env[cfg["base_url_env"]] = "http://apigw.example/v1"
    if cfg.get("model_env"):
        env[cfg["model_env"]] = "기본-모델-이름"
    want = "기본-모델-이름" if cfg.get("model_env") else cfg.get("model")
    kw = _kwargs_for("없는모델", **env)
    assert kw["model"] == want, "모르는 이름인데 기본 모델 설정을 안 썼다"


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
