"""공통 도메인 컨텍스트 — 모든 에이전트가 공유하는 값 그라운딩 규칙 / 용어집 / 기능·데이터 안내.

- common_context(): 값 해석 규칙 + 도메인 용어집 (가벼움 → tool/sql/rag/normal 공통 주입)
- capabilities(): Q:AI 사용법 + 가능한 데이터(docs) → "뭘 할 수 있어/어떤 데이터 있어" 류 답변용(normal)
파일 내용은 프로세스 시작 시 1회 로드해 캐시한다(운영 중 파일 바꾸면 재기동 필요).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_BASE = Path(__file__).resolve().parent.parent


# 모델과 무관한 "절차/규칙" — 값 해석·그라운딩 공통 지침
GROUNDING_RULE = """[값 해석·그라운딩 공통 규칙]
- 사용자가 한글 발음으로 쓴 제품/설비/코드명은 실제 DB 값이 아닐 수 있다.
  (예: "스노우" → 'SNOW'/'SNW', "넥스트" → 'NXT'. 실제 값은 영문 대문자 코드인 경우가 많다.)
- 하나로 단정하지 말고 가능한 영문 코드 후보를 떠올려라. 아래 [도메인 용어집]에 매핑이 있으면 우선 적용한다.
- 확정 전이라면 어떤 값으로 해석했는지 가정을 짧게 밝혀라. (예: "'스노우'는 SNOW로 보고 진행할게요.")
- 값을 지어내지 마라. 실제 존재 여부가 불확실하면 그 점을 밝히거나 되물어라.
- 기간·범위 등 꼭 필요한 조건이 빠졌으면 임의로 넓게 잡지 말고 가정을 명시하거나 되물어라."""


@lru_cache(maxsize=1)
def glossary_map() -> dict:
    """'## 값 매핑' 표에서 '표현 → 실제 값' 매핑을 파싱한다.
    코드가 짧고 공백 없는 진짜 값형(SNOW, NXT 등)만 대상으로 한다.
    (컬럼 별칭 표는 여기서 제외 — column_alias_map()이 담당)"""
    p = _BASE / ".prompts" / "domain_glossary.md"
    mapping: dict[str, str] = {}
    try:
        in_section = False
        for line in p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("#"):
                in_section = "값 매핑" in s
                continue
            if not in_section or not s.startswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 2:
                continue
            term, code = cells[0], cells[1]
            if not term or not code:
                continue
            # 표 헤더 행 제외
            if "표현" in term or "값" in code or "코드" in code:
                continue
            # 구분선/설명형(공백·슬래시 포함) 제외 → 값형만
            if set(code) <= set("-: "):
                continue
            if " " in code or "/" in code or len(code) > 24:
                continue
            mapping[term] = code
    except Exception:
        pass
    return mapping


@lru_cache(maxsize=1)
def column_alias_map() -> dict:
    """'## 컬럼 별칭' 표를 파싱해 '표현 → 실제 컬럼명' 매핑을 만든다.
    표현 셀은 쉼표로 여러 개 나열 가능. 반환 키는 소문자."""
    p = _BASE / ".prompts" / "domain_glossary.md"
    mapping: dict[str, str] = {}
    try:
        in_section = False
        for line in p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("#"):
                in_section = "컬럼 별칭" in s
                continue
            if not in_section or not s.startswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 2 or not cells[0] or not cells[1]:
                continue
            exprs, col = cells[0], cells[1]
            if set(col) <= set("-: ") or "컬럼" in col or "표현" in exprs:
                continue
            for e in exprs.split(","):
                e = e.strip().casefold()
                if e:
                    mapping[e] = col
    except Exception:
        pass
    return mapping


def apply_grounding(text: str) -> str:
    """질문에 용어집 매핑을 주석 형태로 반영한다.
    예: "스노우 제품" → "SNOW(스노우) 제품". 매핑이 없거나 이미 코드가 있으면 그대로.
    (LLM 없이 코드로 확정 처리 → 정확·무비용, 앞단 1곳에서 그라운딩 소유)"""
    if not text:
        return text
    out = text
    for term, code in glossary_map().items():
        if term and term in out and code not in out:
            out = out.replace(term, f"{code}({term})")
    return out


@lru_cache(maxsize=1)
def load_glossary() -> str:
    """.prompts/domain_glossary.md (사내 표현 → 실제 코드 매핑). 없거나 비면 빈 문자열."""
    p = _BASE / ".prompts" / "domain_glossary.md"
    try:
        t = p.read_text(encoding="utf-8").strip()
        return f"[도메인 용어집]\n{t}" if t else ""
    except Exception:
        return ""


@lru_cache(maxsize=1)
def load_capabilities() -> str:
    """UI에 표시되는 사용 가이드/데이터 안내(frontend/src/docs)를 합쳐 안내용 컨텍스트로.
    UI 문서가 정본이므로 그것을 그대로 읽어 답변과 화면을 일치시킨다."""
    parts = []
    for name in ("guide.md", "data.md"):
        p = _BASE / "frontend" / "src" / "docs" / name
        try:
            body = p.read_text(encoding="utf-8").strip()
            if body:
                parts.append(body)
        except Exception:
            pass
    if not parts:
        return ""
    return "[Q:AI 기능·사용법·가능한 데이터 안내]\n" + "\n\n".join(parts)


@lru_cache(maxsize=1)
def common_context() -> str:
    """그라운딩 규칙 + 용어집. 가벼워서 모든 에이전트 시스템 프롬프트에 붙이기 적합."""
    g = load_glossary()
    return GROUNDING_RULE + (("\n\n" + g) if g else "")


@lru_cache(maxsize=1)
def capabilities() -> str:
    """사용법 + 가능한 데이터 안내. 용량이 있어 normal(대화/안내) 경로에만 주입 권장."""
    return load_capabilities()
