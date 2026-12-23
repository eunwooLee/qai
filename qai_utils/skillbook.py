"""스킬북 화면의 서버 쪽 — 공용 스킬 읽기 + 개인 스킬 "AI 로 수정" 초안.

공용 스킬은 **읽기만** 한다
───────────────────────────────────────────────────────────────────────────────
공용 스킬은 HERMES_HOME/skills(= .hermes/skills) 아래의 SKILL.md 파일이다. 하위 폴더가
곧 분류다(<분류>/<하위분류>/<스킬>/SKILL.md). 플러그인 폴더(qai-capabilities 등 생성되는
내부 안내 스킬)는 스킬북에 보이지 않는다 — 에이전트는 그대로 쓴다.

HERMES_HOME/skills 에는 Hermes 가 자기 내장 스킬을 깔기도 한다(.bundled_manifest·
.hub/lock.json 에 이름이 적힌다). 그건 우리 업무 스킬이 아니라 목록에서 뺀다.

숨기기 — 두 가지
  · 스킬북에서만 숨김(에이전트는 계속 씀): SKILL.md 머리말에 `skillbook: hidden`
  · 아예 끔(에이전트도 못 씀): config.yaml 의 skills.disabled 에 이름 — Hermes 의 설정이다.
    스킬북도 같은 목록을 읽어 뺀다(에이전트가 못 쓰는 스킬을 화면에 두지 않는다).

특정 사이트 전용 — SKILL.md 머리말에 `sites:` (없으면 어디서나)
  · `sites: spc, https://fdc.example.net` — embed_sites.yaml 의 id 나 사이트 주소. 여러 개 된다.
  · 그 사이트들의 위젯에서만 `/` 목록에 뜨고 에이전트가 쓴다(웹 포함 다른 곳에서는 못 쓴다).
    스킬북에는 사이트 표시와 함께 보인다. 접근 권한이 아니다 — 내용은 누구나 읽을 수 있다.

관리자가 저장소에서 고치고 배포한다. 화면에서 고치는 길은 만들지 않는다 — 모두가 보는
절차를 한 사람이 화면에서 바꾸면 안 되고, 게이트웨이의 skill_manage 도 같은 이유로
막아 뒀다(skill_manage_block.py).

이름으로 파일을 찾을 때 경로를 만들지 않는다 — 목록에 있는 이름만 받는다(../ 같은 값이
들어와도 목록에 없으니 404 다).

AI 로 수정 — 저장하지 않는다
───────────────────────────────────────────────────────────────────────────────
지금 스킬과 사용자의 요청을 LLM 에 주고 고친 초안(name/description/body)을 돌려준다.
화면이 그걸 편집기에 채우고, 사용자가 보고 [저장] 을 눌러야 PUT 으로 저장된다.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

_REPO_HERMES = Path(__file__).resolve().parents[1] / ".hermes"


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or _REPO_HERMES)


def public_skill_dirs() -> list[Path]:
    """공용 스킬을 찾는 폴더 — HERMES_HOME/skills 하나. 테스트는 이 함수를 바꿔 끼운다."""
    return [_hermes_home() / "skills"]


def disabled_skill_names() -> set[str]:
    """config.yaml 의 skills.disabled — Hermes 가 끈 스킬. 못 읽으면 빈 집합(스킬북만의 일이다)."""
    try:
        import yaml
        cfg = yaml.safe_load((_hermes_home() / "config.yaml").read_text(encoding="utf-8")) or {}
        names = (cfg.get("skills") or {}).get("disabled") or []
        return {str(n).strip() for n in names if str(n).strip()}
    except Exception as e:                                        # noqa: BLE001
        print(f"[skillbook] skills.disabled 읽기 실패(무시): {e!r}", flush=True)
        return set()


_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.S)


def _parse(text: str) -> tuple[dict[str, str], str]:
    """SKILL.md → (머리말, 본문). 머리말은 `키: 값` 한 줄짜리만 읽는다(우리 스킬이 그 모양이다)."""
    m = _FRONT.match(text)
    if not m:
        return {}, text
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, text[m.end():]


def _sites(text: str) -> list[str]:
    """머리말 sites — `a, b` 한 줄도, YAML 목록([a, b] · 여러 줄 - a)도 읽는다."""
    m = _FRONT.match(text)
    if not m or "sites" not in m.group(1):
        return []
    try:
        import yaml
        v = (yaml.safe_load(m.group(1)) or {}).get("sites")
    except Exception:                                             # noqa: BLE001
        # 머리말의 다른 줄이 YAML 로 안 읽혀도(설명에 ': ' 등) sites 한 줄은 읽는다.
        v = _parse(text)[0].get("sites", "").strip("[]")
    items = v if isinstance(v, list) else str(v or "").split(",")
    return [s for s in (str(x).strip().strip("\"'") for x in items) if s]


def _hermes_owned(skills_dir: Path) -> set[str]:
    """Hermes 가 깐 내장·허브 스킬 이름(.bundled_manifest = "이름:해시" 줄, .hub/lock.json)."""
    names: set[str] = set()
    try:
        manifest = skills_dir / ".bundled_manifest"
        if manifest.is_file():
            for line in manifest.read_text(encoding="utf-8").splitlines():
                n = line.split(":", 1)[0].strip()
                if n:
                    names.add(n)
        lock = skills_dir / ".hub" / "lock.json"
        if lock.is_file():
            installed = (json.loads(lock.read_text(encoding="utf-8")) or {}).get("installed") or {}
            names.update(str(k) for k in installed)
    except Exception as e:                                        # noqa: BLE001
        print(f"[skillbook] 내장 스킬 목록 읽기 실패(무시) {skills_dir}: {e!r}", flush=True)
    return names


def _scan(*, hidden: bool = False) -> list[dict[str, Any]]:
    """[{name, description, category, sites, path}] — 이름 순. hidden=True 면 스킬북에서 숨긴 것도.

    category 는 스킬 폴더의 상위 폴더 경로다(Hermes 의 skills/<분류>/<이름>/ 구조 —
    두 단계까지 있다: productivity/ocr-and-documents/<이름>). 최상위에 바로 있으면 "".
    """
    found: dict[str, dict[str, Any]] = {}
    disabled = disabled_skill_names()
    for base in public_skill_dirs():
        if not base.is_dir():
            continue
        skip = _hermes_owned(base) | disabled
        for f in sorted(base.rglob("SKILL.md")):
            rel = f.relative_to(base).parts
            if any(part.startswith(".") for part in rel):     # .archive · .hub 등
                continue
            try:
                raw = f.read_text(encoding="utf-8")
                meta, _ = _parse(raw)
            except Exception as e:                                # noqa: BLE001
                print(f"[skillbook] 공용 스킬 읽기 실패 {f}: {e!r}", flush=True)
                continue
            name = meta.get("name") or f.parent.name
            if name in skip or f.parent.name in skip or name in found:
                continue
            if not hidden and meta.get("skillbook", "").strip().lower() == "hidden":
                continue
            found[name] = {"name": name, "description": meta.get("description", ""),
                           "category": "/".join(rel[:-2]), "sites": _sites(raw), "base": base, "path": f}
    return [found[k] for k in sorted(found)]


def list_public_skills() -> list[dict[str, Any]]:
    return [{"name": s["name"], "description": s["description"], "category": s["category"],
             "sites": s["sites"]}
            for s in _scan()]


def site_only_skills() -> list[dict[str, Any]]:
    """사이트 전용 공용 스킬 [{name, folder, sites}] — 스킬북에서 숨긴 것도(에이전트는 쓰므로)."""
    return [{"name": s["name"], "folder": s["path"].parent.name, "sites": s["sites"]}
            for s in _scan(hidden=True) if s["sites"]]


def public_skill_name(ref: str) -> str:
    """에이전트가 연 이름(머리말 이름·폴더 이름·'분류/이름')을 머리말 이름으로. 없으면 받은 값 그대로."""
    keys = {ref, ref.rsplit("/", 1)[-1]}
    return next((s["name"] for s in _scan(hidden=True) if keys & {s["name"], s["path"].parent.name}), ref)


def list_public_categories() -> dict[str, str]:
    """{분류 경로: 설명} — 분류 폴더의 DESCRIPTION.md(Hermes 형식, 머리말 description)."""
    out: dict[str, str] = {}
    for s in _scan():
        cat = s["category"]
        if not cat or cat in out:
            continue
        desc = ""
        f = s["base"].joinpath(*cat.split("/")) / "DESCRIPTION.md"
        try:
            if f.is_file():
                meta, body = _parse(f.read_text(encoding="utf-8"))
                desc = meta.get("description") or body.strip().split("\n", 1)[0]
        except Exception:                                         # noqa: BLE001
            pass
        out[cat] = desc
    return out


def get_public_skill(name: str) -> dict[str, Any] | None:
    for s in _scan():
        if s["name"] == name:
            _, body = _parse(s["path"].read_text(encoding="utf-8"))
            return {"name": s["name"], "description": s["description"], "body": body.strip(),
                    "sites": s["sites"]}
    return None


# ── AI 로 수정 ───────────────────────────────────────────────────────────────

_REVISE_SYSTEM = (
    "너는 반도체 품질팀의 업무 절차(스킬)를 다듬는 편집자다. 사용자의 개인 스킬과 수정 요청을 받아 "
    "고친 스킬을 돌려준다. 규칙:\n"
    "- 요청한 부분만 고친다. 요청이 없는 단계·툴 이름·인자는 그대로 둔다.\n"
    "- 툴 이름(query_quality_data 등)과 식별자는 원문 그대로 둔다. 없는 툴을 지어내지 않는다.\n"
    "- 본문은 마크다운이다. '## 언제 쓰나' / '## 절차' / '## 주의' 구성을 유지한다(있으면).\n"
    "- 설명(description)은 언제 쓰는 스킬인지 한 줄. 300자 이하.\n"
    "- 이름은 64자 이하. 요청이 이름을 바꾸라고 하지 않으면 그대로 둔다.\n"
    "- 답은 JSON 하나만: {\"name\": ..., \"description\": ..., \"body\": ..., \"summary\": \"무엇을 고쳤는지 한 줄\"}"
)


def _revise_model(requested: str | None = None) -> str:
    """화면에서 대화에 쓰던 모델을 그대로 쓴다 — 그 모델은 지금 동작하는 게 확인된 모델이다.

    예전엔 models.yaml 의 기본 모델로 고정했는데, 그 주소가 PC 와 달라 AI 수정만 실패했다.
    모르는 이름이면 QAI_SKILL_REVISE_LLM → 기본 모델 순으로 떨어진다.
    """
    from qai_utils.llm_conn import DEFAULT_MODEL_NAME, MODEL_ENV
    if requested and requested in MODEL_ENV:
        return requested
    return (os.getenv("QAI_SKILL_REVISE_LLM") or "").strip() or DEFAULT_MODEL_NAME


def _extract_json(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        i, j = text.find("{"), text.rfind("}")
        if i >= 0 and j > i:
            text = text[i:j + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("JSON 객체가 아닙니다")
    return data


async def revise_skill(skill: dict[str, Any], instruction: str, model: str | None = None) -> dict[str, Any]:
    """고친 초안을 돌려준다(저장하지 않는다). 실패하면 RuntimeError(한국어 메시지).

    ⚠️ 실패 원인을 **그대로** 올린다(예외 이름 + 메시지 앞부분). "AI 호출 실패" 만 보여서는
       주소가 틀렸는지·인증인지·시간 초과인지 가를 수 없었다. 로그에는 전부 남긴다.
    """
    from qai_utils.llm_conn import build_llm_kwargs

    name = _revise_model(model)
    kwargs = build_llm_kwargs(name)
    if not kwargs.get("base_url") or not kwargs.get("model"):
        raise RuntimeError(f"AI 수정에 쓸 모델({name}) 설정이 비어 있습니다(관리자 확인 필요).")
    kwargs["timeout"] = 120
    kwargs["max_retries"] = 1
    # APIGW 는 x-dep-ticket 헤더로 인증하고 api_key 는 보지 않는다. 그래도 openai SDK 는 키가
    # 없으면 클라이언트를 만들지 않는다 — PC 에서 "The api_key client option must be set" 로
    # 실패했다. SQL 그래프는 os.environ['OPENAI_API_KEY'] 에 가짜 값을 넣어 피해 가는데,
    # 여기서는 전역 환경을 건드리지 않고 이 호출에만 넣는다(CodeLLM 은 이미 JWT 가 들어 있다).
    kwargs.setdefault("api_key", os.getenv("OPENAI_API_KEY") or "unused-apigw")
    try:
        from langchain_openai import ChatOpenAI
        llm = ChatOpenAI(**kwargs)
    except Exception as e:                                        # noqa: BLE001
        # 키 누락 같은 설정 오류는 여기서 난다 — 밖으로 새면 화면엔 이유 없는 500 만 보인다.
        print(f"[skillbook] AI 수정 모델 준비 실패 model={name}: {e!r}", flush=True)
        raise RuntimeError(f"AI 모델 준비 실패({name} · {type(e).__name__}): {str(e)[:200]}") from e

    user = (
        f"[지금 스킬]\n이름: {skill['name']}\n설명: {skill['description']}\n본문:\n{skill['body']}\n\n"
        f"[수정 요청]\n{instruction.strip()}"
    )
    try:
        res = await llm.ainvoke([("system", _REVISE_SYSTEM), ("user", user)])
    except Exception as e:                                        # noqa: BLE001
        print(f"[skillbook] AI 수정 실패 model={name} base_url={kwargs.get('base_url')}: {e!r}", flush=True)
        raise RuntimeError(f"AI 호출 실패({name} · {type(e).__name__}): {str(e)[:200]}") from e
    content = getattr(res, "content", "") or ""
    try:
        data = _extract_json(content)
    except Exception as e:                                        # noqa: BLE001
        print(f"[skillbook] AI 수정 답을 못 읽음 model={name}: {content[:500]!r}", flush=True)
        raise RuntimeError("AI 답을 읽지 못했습니다(JSON 이 아님). 요청을 조금 바꿔 다시 시도해 주세요.") from e
    return {
        "name": str(data.get("name") or skill["name"]),
        "description": str(data.get("description") or skill["description"]),
        "body": str(data.get("body") or skill["body"]),
        "summary": str(data.get("summary") or ""),
    }
