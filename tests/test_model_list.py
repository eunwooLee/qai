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


def test_모든_모델이_env_변수_두_개를_가진다():
    """base_url 만 있고 모델명이 없으면 ChatOpenAI 가 엉뚱한 모델을 부른다."""
    for model, pair in _py_literal(SQL_GRAPH, "MODEL_ENV").items():
        assert isinstance(pair, tuple) and len(pair) == 2, f"{model}: (base_url, model) 두 개여야 한다"
        base, name = pair
        assert base.startswith("API_BASE_URL_"), f"{model}: {base!r} 은 base_url 변수 이름이 아니다"
        assert name.startswith("LLM_MODEL_"), f"{model}: {name!r} 은 모델명 변수 이름이 아니다"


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


def test_provider_마다_인증_헤더가_붙어_있다():
    """x-dep-ticket 이 빠지면 사내 GW 가 401 을 준다 — 새 provider 를 넣을 때 잊기 쉽다."""
    for p in _hermes_cfg().get("custom_providers") or []:
        headers = p.get("extra_headers") or {}
        assert "x-dep-ticket" in headers, f"{p['name']}: x-dep-ticket 이 없다"
        assert p.get("base_url", "").startswith("http"), f"{p['name']}: base_url 이 비었다"


def test_게이트웨이_route_가_없는_모델은_설정에_적혀_있다():
    """route 가 없는 모델은 웹 답변이 조용히 기본 모델로 나간다. 그 사실이 config.yaml
    안에 적혀 있어야 한다 — 채팅 기록에만 남으면 다음 사람은 모른다."""
    cfg = _hermes_cfg()
    routes = (cfg.get("platforms", {}).get("api_server", {})
                 .get("extra", {}).get("model_routes") or {})
    missing = [m for m in _ui_models() if _alias_of(m) not in routes]
    if not missing:
        return                                  # 다 설정됐다 — 적어 둘 것도 없다
    text = HERMES_CFG.read_text(encoding="utf-8")
    for model in missing:
        assert model in text, (
            f"{model!r} 는 게이트웨이 route 가 없는데 config.yaml 에 아무 설명이 없다"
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
