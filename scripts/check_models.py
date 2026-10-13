#!/usr/bin/env python3
"""models.yaml 과 .hermes/config.yaml 이 맞는지 본다 — **파일은 고치지 않는다.**

    python scripts/check_models.py

models.yaml 은 우리 코드(화면·SQL·별칭)가 직접 읽지만, Hermes 게이트웨이는 자기
config.yaml 만 본다. 그래서 모델을 바꾸면 config.yaml 의 세 곳을 손으로 맞춘다:

    custom_providers                         모델마다 접속 블록
    platforms.api_server.extra.model_routes  화면 이름 → 모델 별칭
    model (맨 위)                            기본 모델·주소

다른 곳이 있으면 무엇이 다른지와 **붙여 넣을 블록**을 보여 주고 종료코드 1 로 끝난다.
다 맞으면 종료코드 0. base_url 을 .env 에서 읽는 모델은 이 PC 의 .env 값으로 비교한다.

provider 를 여러 모델이 같이 써도 된다(예: CodeLLM 3종 → CodeMate 하나):

    custom_providers:
      - name: CodeMate
        base_url: https://llm-gateway.samsungds.net/v1
        ...인증 설정...
        models: [CodeLLMMax, CodeLLMPro, CodeLLMFast]   # 목록이든 {이름: {...}} 이든
    model_routes:
      CodeLLMMax: {model: CodeLLMMax, provider: custom:CodeMate}

route 가 `custom:<모델 이름>` 이 아닌 provider 를 가리키면 공유 provider 로 보고,
블록 전체 대신 **주소·인증·models 목록에 그 모델이 있는지**만 본다. 그 provider 에만
있는 칸(extra_body, 기본 model, 목록의 다른 모델)은 따지지 않는다.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

try:
    from dotenv import load_dotenv  # noqa: E402
    load_dotenv(ROOT / ".env")
except Exception:                                                 # noqa: BLE001
    pass

from qai_utils import model_registry as R  # noqa: E402

CFG = ROOT / ".hermes" / "config.yaml"


def _dump(obj, indent: int) -> str:
    text = yaml.safe_dump(obj, allow_unicode=True, sort_keys=False, default_flow_style=False)
    pad = " " * indent
    return "\n".join(pad + line if line else line for line in text.rstrip().splitlines())


# 공유 provider 에서 대조하는 칸 — 인증과 접속에 쓰이는 것만. name·model·models·base_url 은
# 따로 본다(공유 provider 의 model 은 "기본으로 쓸 하나"일 뿐이고 models 는 목록이다).
_SHARED_SKIP = {"name", "model", "models", "base_url"}


def _routes(cfg: dict) -> dict:
    return (((cfg.get("platforms") or {}).get("api_server") or {}).get("extra") or {}).get("model_routes") or {}


def _provider_of(route) -> str:
    p = route.get("provider") if isinstance(route, dict) else None
    return p[len("custom:"):] if isinstance(p, str) and p.startswith("custom:") else ""


def _model_names(models) -> list[str]:
    """custom_providers[].models — 목록([이름, …])이든 사전({이름: {...}})이든 이름만."""
    if isinstance(models, dict):
        return [str(k) for k in models]
    if isinstance(models, list):
        return [str(x.get("name") if isinstance(x, dict) else x) for x in models]
    return []


def _check_shared(name: str, cur: dict, members: list[dict]) -> list[str]:
    """여러 모델이 같이 쓰는 provider 한 개를 본다. 다른 점의 설명 목록."""
    diff: list[str] = []
    auths = sorted({m["auth"] for m in members})
    if len(auths) > 1:
        diff.append(f"인증 방식이 다른 모델이 같이 쓴다({', '.join(m['name'] for m in members)}: {auths})")
    tpl = R.provider_block(members[0])
    diff += [k for k in tpl if k not in _SHARED_SKIP and cur.get(k) != tpl[k]]
    urls = sorted({u for u in (R.resolve_base_url(m) for m in members) if u})
    if len(urls) > 1:
        diff.append(f"같이 쓰는 모델의 base_url 이 서로 다르다({urls}) — models.yaml 을 먼저 맞출 것")
    elif urls and cur.get("base_url") != urls[0]:
        diff.append(f"base_url(지금 {cur.get('base_url')!r} → {urls[0]!r})")
    have = _model_names(cur.get("models"))
    for m in members:
        mid = R.gateway_model_id(m)
        if mid not in have:
            diff.append(f"models 목록에 {mid} 없음")
        elif m.get("context_length") and isinstance(cur.get("models"), dict):
            got = (cur["models"].get(mid) or {}).get("context_length")
            if got != int(m["context_length"]):
                diff.append(f"models.{mid}.context_length(지금 {got!r} → {int(m['context_length'])})")
    return diff


def compare(cfg: dict) -> list[tuple[str, str, object]]:
    """[(구역, 설명, 붙여 넣을 값)] — 비어 있으면 다 맞는다."""
    exp = R.gateway_expected()
    problems: list[tuple[str, str, object]] = []
    routes = _routes(cfg)
    have = {p.get("name"): p for p in (cfg.get("custom_providers") or []) if isinstance(p, dict)}

    # 모델마다 어느 provider 를 쓰는가 — route 가 다른 이름의 provider 를 가리키고 그 provider 가
    # 실제로 있으면 공유로 본다. route 가 없거나 가리키는 곳이 없으면 모델별 provider 를 기대한다.
    shared: dict[str, list[dict]] = {}
    own: set[str] = set()
    for m in R.models():
        pname = _provider_of(routes.get(str(m["alias"])))
        if pname and pname != m["name"] and pname in have:
            shared.setdefault(pname, []).append(m)
        else:
            own.add(m["name"])

    for block in exp["providers"]:
        name = block["name"]
        if name not in own:
            continue
        cur = have.get(name)
        if cur is None:
            problems.append(("custom_providers", f"{name}: 없음 — 추가", block))
            continue
        diff = [k for k in block if k != "base_url" and cur.get(k) != block[k]]
        if not block["base_url"]:
            diff.append("base_url(models.yaml·.env 둘 다 비어 있어 비교 못 함)")
        elif cur.get("base_url") != block["base_url"]:
            diff.append(f"base_url(지금 {cur.get('base_url')!r} → {block['base_url']!r})")
        if diff:
            problems.append(("custom_providers", f"{name}: 다름 — {', '.join(diff)}", block))
    for name, members in shared.items():
        diff = _check_shared(name, have[name], members)
        if diff:
            who = ", ".join(m["name"] for m in members)
            problems.append(("custom_providers", f"{name}: 다름(공유: {who}) — {' / '.join(diff)}", None))
    for extra in sorted(set(have) - own - set(shared)):
        problems.append(("custom_providers", f"{extra}: models.yaml 에 없음 — 지울지 확인", None))

    by_alias = {str(m["alias"]): m for m in R.models()}
    for alias, want in exp["routes"].items():
        m = by_alias[alias]
        pname = next((n for n, ms in shared.items() if m in ms), m["name"])
        want = {**want, "provider": f"custom:{pname}"}
        if routes.get(alias) != want:
            problems.append(("model_routes", f"{alias}: {'없음' if alias not in routes else '다름'}", {alias: want}))
    for extra in sorted(set(routes) - set(exp["routes"])):
        problems.append(("model_routes", f"{extra}: models.yaml 에 없음 — 지울지 확인", None))

    top = cfg.get("model") or {}
    if top.get("default") != exp["default"]["default"]:
        problems.append(("model", f"default: 지금 {top.get('default')!r} → {exp['default']['default']!r}",
                         {"default": exp["default"]["default"]}))
    if exp["default"]["base_url"] and top.get("base_url") != exp["default"]["base_url"]:
        problems.append(("model", f"base_url: 지금 {top.get('base_url')!r} → {exp['default']['base_url']!r}",
                         {"base_url": exp["default"]["base_url"]}))
    return problems


def main() -> int:
    cfg = yaml.safe_load(CFG.read_text(encoding="utf-8")) or {}
    problems = compare(cfg)
    if not problems:
        print(f"✅ config.yaml 이 models.yaml 과 맞습니다 (모델 {len(R.names())}개, 기본 {R.default_model()})")
        return 0
    print(f"⚠️ config.yaml 에서 맞출 곳 {len(problems)}개 (파일은 고치지 않았습니다)\n")
    for where, msg, _ in problems:
        print(f"  [{where}] {msg}")
    print("\n── 붙여 넣을 블록 ───────────────────────────────────────────────")
    for where, msg, value in problems:
        if value is None:
            continue
        if where == "custom_providers":
            print(f"\n# custom_providers 아래 (같은 name 블록을 바꾸거나 추가) — {msg.split(':')[0]}")
            if not value.get("base_url"):
                value = {**value, "base_url": "<실제 주소 — models.yaml 의 base_url 또는 .env 에 채울 것>"}
            print(_dump([value], 2))
        elif where == "model_routes":
            print("\n# platforms.api_server.extra.model_routes 아래")
            print(_dump(value, 8))
        else:
            print("\n# 맨 위 model: 아래")
            print(_dump(value, 2))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
