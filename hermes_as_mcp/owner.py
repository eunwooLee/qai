"""세션 주인 — hermes_ask 를 부른 개인 토큰을 그 세션(ext-…)의 주인으로 적고, 다른 사람이
그 세션을 이어 쓰거나 읽지 못하게 한다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
hermes_ask 는 질문을 게이트웨이(8642)에 넘기고, 게이트웨이가 품질 툴(/mcp 등)을 다시
부른다. 그 호출은 127.0.0.1 내부 호출이라 호출자가 '게이트웨이' 로만 보여 **누가 물었는지**
모른다 → PRP 권한(공정흐름도·공정 설명 컬럼)이 항상 '없음' 으로 판정됐다.
그래서 hermes_ask 가 처음 받을 때 토큰 이름을 세션 주인으로 적어 두고(qai_store.ext_sessions),
툴 쪽 사번 찾기(qai_utils.common._caller_sabun)가 세션 ID 로 그 주인을 찾는다.

지키는 것
───────────────────────────────────────────────────────────────────────────────
    · session_id 는 ext- 로 시작하는 값만 — 웹 대화 ID 를 넘겨 남의 대화(=남의 권한)를
      이어 쓰지 못하게. 글자도 제한한다(context 가 파일 이름으로 쓴다).
    · 주인이 있는 세션은 그 토큰으로만 이어 쓰고 읽는다.
    · 토큰 없이(127.0.0.1) 붙으면 신원이 없다 — 주인 없는 세션만 쓰고, 권한은 '없음' 으로 돈다.
"""

from __future__ import annotations

import re

SESSION_PREFIX = "ext-"
_SESSION_ID_RE = re.compile(r"ext-[A-Za-z0-9_.:-]{1,120}")


def bad_session_id(session_id: str) -> str:
    """형식 문제면 안내문, 괜찮으면 ""."""
    if _SESSION_ID_RE.fullmatch(session_id or ""):
        return ""
    return ("session_id 는 hermes_ask 가 돌려준 'ext-' 로 시작하는 값만 쓸 수 있다"
            "(영문·숫자·_ . : - 만). 새로 시작하려면 session_id 를 비운다.")


def access_problem(session_id: str, *, claim: bool) -> str:
    """이 호출자가 이 세션을 써도 되는지. 괜찮으면 "", 아니면 거절 사유.

    claim=True(hermes_ask)  처음 보는 세션이면 호출자를 주인으로 적는다.
    claim=False(hermes_context) 읽기만 — 기록하지 않는다.
    DB 오류는 그대로 올린다(부르는 쪽이 '확인 실패' 로 돌려준다 — 모르면 막는다).
    """
    from qai_store import claim_ext_session, get_ext_session_owner
    from qai_utils import mcp_caller

    caller = mcp_caller.get_caller()
    me = caller.name if caller.kind == "external" else ""

    if me:
        if claim:
            owner = claim_ext_session(session_id, me)
        else:
            row = get_ext_session_owner(session_id)
            owner = row["caller_name"] if row else ""
            if not owner:
                return "이 토큰으로 시작한 세션이 아니다 — 세션 기록이 없다"
        if owner != me:
            return "다른 사용자의 세션이다 — 본인이 시작한 session_id 만 쓸 수 있다"
        return ""

    # 신원 없음(토큰 없이 127.0.0.1) — 주인 있는 세션은 못 쓴다.
    if get_ext_session_owner(session_id):
        return "개인 토큰으로 시작한 세션이다 — 같은 토큰으로 접속해야 이어 쓸 수 있다"
    return ""
