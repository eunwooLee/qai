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


def compare(cfg: dict) -> list[tuple[str, str, object]]:
    """[(구역, 설명, 붙여 넣을 값)] — 비어 있으면 다 맞는다."""
    exp = R.gateway_expected()
    problems: list[tuple[str, str, object]] = []

    have = {p.get("name"): p for p in (cfg.get("custom_providers") or []) if isinstance(p, dict)}
    for block in exp["providers"]:
        name = block["name"]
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
    for extra in sorted(set(have) - {b["name"] for b in exp["providers"]}):
        problems.append(("custom_providers", f"{extra}: models.yaml 에 없음 — 지울지 확인", None))

    routes = (((cfg.get("platforms") or {}).get("api_server") or {}).get("extra") or {}).get("model_routes") or {}
    for alias, want in exp["routes"].items():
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
