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


_DOMAIN_FILE = _BASE / ".prompts" / "domain.md"


@lru_cache(maxsize=1)
def glossary_map() -> dict:
    """domain.md의 '## 값 치환' 섹션 표에서 '표현 → 실제 값' 매핑만 파싱한다.
    (개념·배경지식 섹션의 표는 자동 치환 대상이 아니므로 제외 — 섹션 인식)
    오른쪽이 짧고 공백 없는 진짜 코드형(SNOW, NXT 등)만 대상으로 한다."""
    mapping: dict[str, str] = {}
    try:
        in_section = False
        for line in _DOMAIN_FILE.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("#"):
                in_section = "값 치환" in s or "값 매핑" in s
                continue
            if not in_section or not s.startswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 2:
                continue
            term, code = cells[0], cells[1]
            if not term or not code:
                continue
            if "표현" in term or "값" in code or "코드" in code:  # 헤더 행 제외
                continue
            # 구분선/설명형(공백·슬래시 포함) 제외 → 코드형만
            if set(code) <= set("-: "):
                continue
            if " " in code or "/" in code or len(code) > 24:
                continue
            mapping[term] = code
    except Exception as e:
        # 삼키되 조용하면 안 된다 — 여기서 깨지면 **부분 매핑**만 남고, LLM 이
        # 용어를 못 알아듣는데 아무도 이유를 모른다.
        print(f"[domain] 용어 매핑 파싱 실패(부분만 사용, {len(mapping)}건): {e!r}",
              flush=True)
    return mapping


@lru_cache(maxsize=1)
def column_alias_map() -> dict:
    """domain.md의 '개념 → 컬럼 매핑' 표에서 '개념 표현 → 실제 컬럼명'을 파싱한다.
    표 형식: | 개념(표현) | 의미 | 관련 컬럼/값 |  (표현은 쉼표로 여러 개 가능)
    3번째 셀에서 첫 코드형 토큰(PROC_ID 등)을 컬럼명으로 뽑는다. 반환 키는 소문자."""
    import re
    mapping: dict[str, str] = {}
    try:
        in_section = False
        for line in _DOMAIN_FILE.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("#"):
                in_section = ("개념" in s and "컬럼" in s) or "컬럼 매핑" in s
                continue
            if not in_section or not s.startswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 3:
                continue
            terms, colcell = cells[0], cells[2]
            if "개념" in terms or "표현" in terms:  # 헤더
                continue
            m = re.search(r"[A-Za-z][A-Za-z0-9_]{1,}", colcell)  # 첫 코드형 토큰
            if not m:
                continue
            col = m.group(0)
            for t in terms.split(","):
                t = t.strip().casefold()
                if t:
                    mapping[t] = col
    except Exception as e:
        print(f"[domain] 컬럼 매핑 파싱 실패(부분만 사용, {len(mapping)}건): {e!r}",
              flush=True)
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


_DOMAIN_CAVEAT = (
    "[도메인 배경지식 — 개념 이해용]\n"
    "아래 내용은 용어·개념을 '이해'시키기 위한 참고/예시일 뿐, 실제 값의 정답 목록이 아니다.\n"
    "- 특정 코드·값의 실제 매핑/의미가 필요하면, 아래 예시를 정답으로 단정하지 말고 "
    "반드시 조회(SQL/tool)로 확인하라.\n"
    "- 예시에 없는 값도 실제로는 존재할 수 있다. 모르면 지어내지 말고 조회하거나 되물어라.\n"
)


@lru_cache(maxsize=1)
def domain_overview() -> str:
    """.prompts/domain.md — 대화 레이어용 도메인 배경지식(값 치환 표 + 개념·컬럼 매핑).
    SQL 경로의 working_guide.md와 별개로, 앞단(라우팅/툴/해석/대화)이 도메인을 이해하게 한다.
    단, 이건 '이해용 예시'이지 정답 소스가 아니므로, 실제 값은 조회로 확인하라는 caveat를 앞에 붙인다.
    없거나 비면 빈 문자열."""
    try:
        t = _DOMAIN_FILE.read_text(encoding="utf-8").strip()
        return f"{_DOMAIN_CAVEAT}\n{t}" if t else ""
    except Exception as e:
        # 도메인 배경지식이 통째로 빠지면 답변 품질이 눈에 띄게 떨어지는데
        # 화면에는 아무 표시가 없다 — 로그가 유일한 단서다.
        print(f"[domain] domain.md 읽기 실패(배경지식 없이 진행): {e!r}", flush=True)
        return ""


@lru_cache(maxsize=1)
def load_capabilities() -> str:
    """사용 가이드/데이터 안내(frontend/src/docs)를 합쳐 안내용 컨텍스트로.
    UI 문서가 정본이므로 그것을 그대로 읽어 답변과 화면을 일치시킨다.

    ⚠️ 파일은 **HTML** 이다(예전엔 마크다운이었다). data.html 은 화면에도 그대로
       렌더되고, guide.html 은 화면에 안 뜨고 여기에만 쓰인다. 태그째 프롬프트에
       싣는다 — 표 구조가 남아야 컬럼 관계가 읽히기 때문이다.

    ⚠️ 이름을 바꾸거나 옮기면 **조용히 빈다.** 아래 except 가 예외를 먹고 넘어가므로
       화면에도 로그에도 티가 안 난다(실제로 한 번 그렇게 비었다). 같은 파일을
       capabilities_skill.py 도 읽으니 한쪽만 고치지 말 것.
    """
    parts = []
    for name in ("guide.html", "data.html"):
        p = _BASE / "frontend" / "src" / "docs" / name
        try:
            body = p.read_text(encoding="utf-8").strip()
            if body:
                parts.append(body)
        except Exception as e:
            print(f"[domain] {name} 읽기 실패(안내 문서 일부 누락): {e!r}", flush=True)
    if not parts:
        return ""
    return "[Q:AI 기능·사용법·가능한 데이터 안내]\n" + "\n\n".join(parts)


@lru_cache(maxsize=1)
def common_context() -> str:
    """그라운딩 규칙(값 해석 주의). 도메인 용어/개념은 domain_overview()가 별도로 주입하므로
    여기서는 중복 없이 규칙만 담는다."""
    return GROUNDING_RULE


@lru_cache(maxsize=1)
def capabilities() -> str:
    """사용법 + 가능한 데이터 안내. 용량이 있어 normal(대화/안내) 경로에만 주입 권장."""
    return load_capabilities()
