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
def load_glossary() -> str:
    """docs/domain_glossary.md (사내 표현 → 실제 코드 매핑). 없거나 비면 빈 문자열."""
    p = _BASE / "docs" / "domain_glossary.md"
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
