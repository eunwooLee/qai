"""models.yaml(모델 목록)을 읽어 각 사용처가 쓰는 모양으로 내준다.

모델을 바꿀 때 고치는 곳은 저장소 루트의 models.yaml **한 곳**이다. 예전엔 다섯 곳
(App.jsx MODELS, llm_conn MODEL_ENV, _MODEL_ALIAS, app_server 기본값, config.yaml)을
글자 그대로 맞춰야 했고, 어긋나도 에러 없이 조용히 기본 모델로 답했다.

  names() / default_model()   화면 목록·기본값(/api/config), app_server 기본값
  llm_env()                   llm_conn.MODEL_ENV 와 같은 모양(SQL·리랭킹 직접 호출)
  alias_map()                 화면 이름(정규화) → 게이트웨이 route 별칭
  gateway_expected()          .hermes/config.yaml 에 있어야 할 블록(검사·붙여넣기용)

.hermes/config.yaml 은 Hermes 가 읽는 파일이라 여기서 쓰지 않는다 —
scripts/check_models.py 가 다른 곳을 짚고 붙여 넣을 내용을 보여 준다.

⚠️ 이 모듈은 stdlib + PyYAML 만 쓴다(llm_conn 이 무거운 의존성 없이 import 되어야 한다).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

MODELS_FILE = Path(__file__).resolve().parent.parent / "models.yaml"

_AUTH = ("apigw", "codellm")
_cache: dict[str, Any] = {}


def _load() -> dict:
    """models.yaml 을 읽고 검사한다. 파일이 바뀌면 다시 읽는다(mtime)."""
    mtime = MODELS_FILE.stat().st_mtime
    if _cache.get("mtime") == mtime:
        return _cache["data"]
    import yaml
    data = yaml.safe_load(MODELS_FILE.read_text(encoding="utf-8")) or {}
    models = data.get("models") or []
    if not isinstance(models, list) or not models:
        raise ValueError(f"{MODELS_FILE.name}: models 가 비어 있다")
    seen: set[str] = set()
    for m in models:
        name = str(m.get("name") or "").strip()
        if not name:
            raise ValueError(f"{MODELS_FILE.name}: name 이 없는 모델이 있다: {m!r}")
        if name in seen:
            raise ValueError(f"{MODELS_FILE.name}: 모델 이름이 겹친다: {name}")
        seen.add(name)
        if m.get("auth") not in _AUTH:
            raise ValueError(f"{MODELS_FILE.name}: {name} 의 auth 는 {_AUTH} 중 하나여야 한다")
        if not m.get("alias"):
            raise ValueError(f"{MODELS_FILE.name}: {name} 에 alias 가 없다")
        if not (m.get("base_url") or m.get("base_url_env")):
            raise ValueError(f"{MODELS_FILE.name}: {name} 에 base_url 도 base_url_env 도 없다")
    default = data.get("default")
    if default not in seen:
        raise ValueError(f"{MODELS_FILE.name}: default({default!r}) 가 models 에 없다")
    _cache.update(mtime=mtime, data=data)
    return data


def models() -> list[dict]:
    return [dict(m) for m in _load()["models"]]


def names() -> list[str]:
    return [m["name"] for m in _load()["models"]]


def default_model() -> str:
    return _load()["default"]


def get(name: str) -> dict | None:
    return next((dict(m) for m in _load()["models"] if m["name"] == name), None)


def gateway_model_id(m: dict) -> str:
    """게이트웨이에 보내는 모델 id."""
    return str(m.get("model") or m["name"])


def resolve_base_url(m: dict) -> str:
    """models.yaml 의 base_url → 없으면 .env(base_url_env). 둘 다 있고 다르면 models.yaml."""
    return str(m.get("base_url") or os.getenv(m.get("base_url_env") or "") or "").strip()


def llm_env() -> dict[str, dict]:
    """llm_conn.MODEL_ENV 모양: {name: {auth, base_url, base_url_env, model_env|model, structured_output}}."""
    out: dict[str, dict] = {}
    for m in _load()["models"]:
        cfg: dict[str, Any] = {"auth": m["auth"], "base_url_env": m.get("base_url_env") or ""}
        if m.get("base_url"):
            cfg["base_url"] = m["base_url"]
        if m.get("model_env"):
            cfg["model_env"] = m["model_env"]
        cfg["model"] = gateway_model_id(m)
        if m.get("structured_output") is False:
            cfg["structured_output"] = False
        if isinstance(m.get("extra_body"), dict):
            cfg["extra_body"] = m["extra_body"]     # 직접 호출 요청 본문에 덧붙일 값(codellm)
        out[m["name"]] = cfg
    return out


def _variants(name: str) -> set[str]:
    k = name.strip().lower().replace(" ", "-")
    return {k, k.replace(".", "-"), k.replace(".", ""), k.replace("-", "")}


def alias_map() -> dict[str, str]:
    """화면에서 오는 표기(소문자로 정규화한 것) → 게이트웨이 route 별칭.

    이름의 변형(GaussO3.7 → gausso3.7 / gausso3-7 / gausso37)과 별칭 자체를 모두 받는다.
    route 키는 대소문자를 가리므로 **값은 models.yaml 의 alias 그대로** 둔다."""
    out: dict[str, str] = {}
    for m in _load()["models"]:
        alias = str(m["alias"])
        for v in _variants(m["name"]) | _variants(alias):
            out.setdefault(v, alias)
    return out


# ── .hermes/config.yaml 에 있어야 할 모양 ────────────────────────────────────

_APIGW_HEADERS = {
    "x-dep-ticket": "${CREDENTIAL_KEY}",
    "Send-System-Name": "${SEND_SYSTEM_NAME}",
    "User-Id": "${USER_ID}",
    "User-Type": "${USER_ID}",
}


def provider_block(m: dict) -> dict:
    """custom_providers 의 한 항목. 지금 config.yaml 에 있는 모양과 같다."""
    base = resolve_base_url(m)
    if m["auth"] == "apigw":
        block: dict[str, Any] = {
            "name": m["name"], "base_url": base, "key_env": "OPENAI_API_KEY",
            "extra_headers": dict(_APIGW_HEADERS), "model": gateway_model_id(m),
        }
    else:
        block = {
            "name": m["name"], "base_url": base, "model": gateway_model_id(m),
            "api_key_env": "${JWT}",
            "extra_headers": {"X-Client-API-Key": "${XKey}", "Authorization": "Bearer ${JWT}"},
            "ssl_verify": False, "models_discovered": True, "key_env": "${JWT}",
        }
    if m.get("context_length"):
        block["models"] = {gateway_model_id(m): {"context_length": int(m["context_length"])}}
    return block


def gateway_expected() -> dict:
    """{"providers": [...], "routes": {alias: {...}}, "default": {...}} — config.yaml 대조용."""
    ms = _load()["models"]
    d = next(m for m in ms if m["name"] == default_model())
    return {
        "providers": [provider_block(m) for m in ms],
        "routes": {str(m["alias"]): {"model": gateway_model_id(m), "provider": f"custom:{m['name']}"}
                   for m in ms},
        "default": {"default": d["name"], "base_url": resolve_base_url(d)},
    }
