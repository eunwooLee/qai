"""[기능 안내 스킬 생성] frontend/src/docs/*.html → qai-capabilities SKILL.md.

왜 이렇게 하나
───────────────────────────────────────────────────────────────────────────────
"Q:AI 로 뭘 할 수 있어?", "무슨 데이터 있어?" 같은 **기능/데이터 메타 질문**에 답하려면
사용가이드(frontend/src/docs/guide.html, data.html)의 내용이 프롬프트에 있어야 한다.

기존 LangGraph 경로는 이걸 capabilities() 로 **매 턴 시스템프롬프트에 주입**했는데,
- 크기가 ≈6KB(HTML 태그 포함, 1,500토큰+)이고
- 정작 필요한 건 메타 질문일 때뿐이라 실무 질문(SQL/CPK/LOT)엔 순수 낭비였다.
  (원 코드도 "normal(대화/안내) 경로에만 주입 권장"이라 명시)

Hermes 스킬은 **progressive disclosure** — 세션 시작 시엔 name/description 한 줄만 보이고,
에이전트가 필요하다고 판단할 때만 본문을 읽는다. → 메타 질문일 때만 6KB 를 쓰고
평소엔 토큰을 안 먹는다. 세션 경로엔 LangGraph 같은 라우터가 없으므로 이 방식이 맞다.

정본(single source of truth) 유지
───────────────────────────────────────────────────────────────────────────────
data.html 은 **UI 화면에도 그대로 렌더되는 정본**이다(App.jsx 가 ?raw 로 import).
guide.html 은 화면에 안 뜨고 프롬프트에만 쓰인다.
SKILL.md 에 내용을 복붙해두면 UI 문서를 고칠 때 답변과 화면이 어긋난다.
→ 게이트웨이 기동 시(register) 정본에서 SKILL.md 를 **생성**한다. 내용이 같으면 쓰지 않아
   (멱등) 불필요한 디스크 쓰기가 없고, 읽기전용 FS 등으로 실패해도 조용히 넘어가
   이미 커밋된 SKILL.md 가 그대로 쓰인다(기능 저하 없음).
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# 이 파일: <qai_root>/.hermes/plugins/quality_plugin/capabilities_skill.py
#   parents[0]=quality_plugin, [1]=plugins, [2]=.hermes, [3]=<qai_root>
_QAI_ROOT = Path(__file__).resolve().parents[3]
_DOCS_DIR = _QAI_ROOT / "frontend" / "src" / "docs"
_SKILL_DIR = Path(__file__).resolve().parent / "skills" / "qai-capabilities"
_SKILL_FILE = _SKILL_DIR / "SKILL.md"

_FRONTMATTER = """---
name: qai-capabilities
description: Q:AI 자체의 기능·사용법·연결된 데이터(DB/테이블/갱신주기)를 묻는 메타 질문에 답할 때 참고하는 안내. "뭘 할 수 있어?", "무슨 데이터 있어?", "어떻게 써?" 류 질문에 사용.
---

## When to Use
사용자가 **데이터 자체가 아니라 Q:AI 라는 도구**에 대해 물을 때:
- "너 뭐 할 수 있어?", "어떤 기능이 있어?"
- "무슨 데이터 있어?", "어떤 테이블 조회돼?", "DB 뭐 써?"
- "어떻게 쓰는 거야?", 사용법·예시 요청

(특정 LOT/공정 데이터 조회 요청은 이 스킬이 아니라 해당 Tool 을 쓴다.)

## Rules
- 아래 내용은 **UI 화면(문서 탭)에 표시되는 것과 동일한 정본**이다. 답변이 화면과
  어긋나지 않도록 아래 범위 안에서 답한다.
- 여기 없는 기능·데이터를 **지어내지 않는다**. 모르면 모른다고 하고, 실제 데이터
  존재 여부는 조회(query_quality_data 등)로 확인하라고 안내한다.
- 전문을 그대로 붙여넣지 말고 **질문에 해당하는 부분만** 간결히 답한다.

"""


def _build_body() -> str:
    """guide.html + data.html 을 읽어 스킬 본문을 만든다. 없으면 빈 문자열.

    태그째 싣는다 — 표 구조가 남아야 컬럼 관계가 읽힌다. 파일명을 바꾸면 여기와
    qai_utils/domain_context.py 를 **같이** 고칠 것(둘이 같은 정본을 읽는다).
    """
    parts = []
    for name, title in (("guide.html", "사용 가이드"), ("data.html", "사용 가능한 데이터")):
        try:
            text = (_DOCS_DIR / name).read_text(encoding="utf-8").strip()
        except Exception:
            text = ""
        if text:
            parts.append(f"## [{title}] (정본: frontend/src/docs/{name})\n\n{text}")
    return "\n\n---\n\n".join(parts)


def generate() -> bool:
    """정본 문서에서 qai-capabilities SKILL.md 를 생성(멱등). 성공 True.

    실패해도 예외를 던지지 않지만(플러그인 로딩을 깨면 안 됨), 게이트웨이 기동 로그에
    이유를 남긴다 — 조용히 스킵되면 "왜 스킬이 안 생기지?"를 진단할 수 없기 때문.
    """
    body = _build_body()
    if not body:
        print(f"[quality_plugin] qai-capabilities 스킵 — 문서를 못 찾음. "
              f"찾은 경로={_DOCS_DIR} (guide.html/data.html 존재 여부 확인)", flush=True)
        return False
    content = _FRONTMATTER + body + "\n"
    try:
        # 내용이 이미 같으면 쓰지 않는다(멱등 — 불필요한 쓰기/파일변경 방지).
        if _SKILL_FILE.is_file() and _SKILL_FILE.read_text(encoding="utf-8") == content:
            print(f"[quality_plugin] qai-capabilities 최신 상태 — 변경 없음 ({_SKILL_FILE})",
                  flush=True)
            return True
        _SKILL_DIR.mkdir(parents=True, exist_ok=True)
        _SKILL_FILE.write_text(content, encoding="utf-8")
        print(f"[quality_plugin] qai-capabilities SKILL.md 생성/갱신 "
              f"({len(content)}자) → {_SKILL_FILE}", flush=True)
        return True
    except Exception as e:
        # 읽기전용 FS 등 — 이미 커밋된 SKILL.md 가 그대로 쓰이므로 기능 저하 없음.
        print(f"[quality_plugin] qai-capabilities 생성 실패(무시): {e!r} "
              f"— 기존 SKILL.md 사용", flush=True)
        return False
