"""개인 스킬 — 본인만 보이는 절차 플레이북(DB). 게이트웨이 플러그인 툴 셋 + 첫 턴 목록.

공용 스킬과 무엇이 다른가
───────────────────────────────────────────────────────────────────────────────
공용 스킬(qai-html-report 등)은 저장소의 SKILL.md 파일이고 모두에게 보인다. 개인 스킬은
DB(personal_skills)에 있고 **만든 사람에게만** 보인다. 그래서 Hermes 의 스킬 목록
(파일 기반, 사용자 구분 없음)에 섞을 수 없어 따로 간다:

    목록    대화 첫 턴에 이름·설명·id 만 싣는다(pre_llm_call). 본문은 싣지 않는다.
            → personal_skills_list 로 언제든 다시 볼 수 있다(압축으로 밀려났을 때).
    본문    personal_skill_view(skill) — 열 때만 가져온다.
    만들기  personal_skill_propose(...) — **초안 카드만** 띄운다. 사용자가 카드에서
            [저장] 을 눌러야 저장된다(app_server). 메일과 같은 이유다 — 저장 여부를
            LLM 이 정하지 않는다.

"누구의 스킬인가" 를 정하는 법 — LLM 이 넣은 값을 쓰지 않는다
───────────────────────────────────────────────────────────────────────────────
툴 핸들러가 받는 session_id 는 Hermes 가 넣는다(agent.session_id — 모델이 쓴 값이
아니다). app_server 는 대화 주인을 확인한 뒤 session_id = thread_id 로 Hermes 를
돌리므로 그 값이 곧 우리 대화다. 위임(subagent)·설정 변경(compression.in_place: false)
으로 ID 가 달라져도 state.db 의 부모 사슬로 처음 세션을 찾는다(qai_utils/hermes_lineage —
scripts/poc_session_lineage.py 와 실제 게이트웨이로 확인). 못 찾으면 **거부**한다.

툴에는 user_id·loginid 인자가 **없다.** 없는 인자는 LLM 이 틀리게 채울 수 없다.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

LIST_SCHEMA = {
    "name": "personal_skills_list",
    "description": (
        "현재 사용자의 개인 스킬(본인만 보이는 절차 플레이북) 목록을 본다 — 이름·설명·skill_id. "
        "대화 첫 턴의 [QAI_PERSONAL_SKILLS] 에 이미 목록이 있으면 다시 부르지 않는다. "
        "공용 스킬은 skills_list 로 본다."
    ),
    "parameters": {"type": "object", "properties": {}},
}

VIEW_SCHEMA = {
    "name": "personal_skill_view",
    "description": (
        "개인 스킬의 본문(절차)을 연다. 사용자의 요청이 개인 스킬 목록의 설명과 맞으면 "
        "먼저 열고 그 절차대로 진행한다. 공용 스킬은 skill_view 로 연다."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "skill": {"type": "string",
                      "description": "skill_id(sk_로 시작) 또는 스킬 이름. 목록에 나온 값을 그대로 쓴다."},
        },
        "required": ["skill"],
    },
}

PROPOSE_SCHEMA = {
    "name": "personal_skill_propose",
    "description": (
        "사용자가 방금 한 절차를 **내 스킬·스킬북·플레이북에 저장·등록·추가·만들기·고치기** "
        "해 달라는 뜻으로 말하면 부른다 — 표현은 달라도 된다. 예: '내 스킬로 저장해줘', "
        "'스킬로 만들어줘', '스킬북에 등록해줘', '스킬북에 추가해줘', '이 절차 저장해 둬', "
        "'다음에도 이렇게 하게 저장해줘', '플레이북으로 만들어줘', '내 스킬 고쳐줘'. "
        "사용자가 원하지 않았는데 먼저 제안하지는 않는다. "
        "이 도구는 저장하지 않는다 — 초안을 확인 카드로 띄우고, 사용자가 카드에서 [저장] 을 "
        "눌러야 저장된다. 다시 불러도 저장되지 않는다. "
        "본문은 이 대화에서 **실제로 한 단계**를 바탕으로 마크다운으로 쓴다: "
        "'## 언제 쓰나' / '## 절차'(번호 단계마다 쓰는 툴과 핵심 인자) / '## 주의'. "
        "특정 LOT ID·날짜 같은 이번 값은 '<LOT ID>' 처럼 일반화한다. "
        "기존 개인 스킬을 고치는 것이면 skill_id 를 넣는다(personal_skill_view 로 먼저 연다). "
        "스킬을 쓰던 대화에서 '반영해줘'·'스킬에 반영'·'스킬 고쳐줘' 처럼 **고칠 내용을 따로 말하지 않으면**, "
        "그 대화에서 쓴 개인 스킬(skill_id)에 사용자가 대화 중 바로잡거나 추가로 시킨 것만 반영한다 — "
        "이번에만 쓴 값·에이전트 혼자 시도한 것은 넣지 않는다. 고칠 때는 changes(바꾼 점)와 "
        "skipped(일부러 넣지 않은 것)를 채운다 — 사용자는 카드에서 이 목록과 바뀐 줄을 보고 저장한다."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "스킬 이름. 짧게(64자 이하). 예: 'CD 산포 이상 점검'"},
            "description": {"type": "string",
                            "description": "언제 쓰는 스킬인지 한 줄(300자 이하). 목록에 이 문장만 보이므로 "
                                           "어떤 요청에 이 스킬을 열지 판단할 수 있게 쓴다."},
            "body": {"type": "string", "description": "절차 본문(마크다운, 20,000자 이하)."},
            "skill_id": {"type": "string", "description": "기존 개인 스킬을 고칠 때만. 새로 만들면 비운다."},
            "changes": {"type": "array", "items": {"type": "string"},
                        "description": "고칠 때: 바꾼 점을 한 줄씩(사용자가 한 말 기준). "
                                       "예: '3번 뒤에 설비별 비교 단계 추가', '결과 표를 상위 5개로'"},
            "skipped": {"type": "array", "items": {"type": "string"},
                        "description": "고칠 때: 대화에 있었지만 일부러 넣지 않은 것과 이유. "
                                       "예: 'LOT ABC123 — 이번에만 쓴 값'"},
        },
        "required": ["name", "description", "body"],
    },
}

# 첫 턴 목록 — 너무 길면 매 대화가 무거워진다. 개수 상한(qai_store.PERSONAL_SKILL_LIMIT)과
# 설명 길이 상한이 있어 최악도 수천 토큰 안쪽이다.
_LIST_HEADER = "[QAI_PERSONAL_SKILLS]"


def _err(message: str, **extra: Any) -> str:
    """실패 결과. 예외로 던지지 않는다 — 모델에게 이유를 그대로 보여 준다."""
    return json.dumps({"error": message, **extra}, ensure_ascii=False)


def _owner(session_id: str) -> tuple[dict | None, str | None, str]:
    """(owner, root_thread_id, 실패 사유). owner 가 None 이면 거부."""
    from qai_utils import hermes_lineage as L
    try:
        root = L.root_session_id(session_id)
    except Exception as e:                                        # noqa: BLE001
        return None, None, f"대화 확인 실패(state.db): {type(e).__name__}: {e}"
    if root is None:
        return None, None, "이 대화를 확인하지 못했습니다(알 수 없는 세션)."
    from qai_store import get_thread_owner
    owner = get_thread_owner(root)
    if not owner or not owner.get("user_id"):
        return None, root, "이 대화의 사용자를 확인하지 못했습니다(WAVE 대화가 아님)."
    return owner, root, ""


def _str_list(v: Any, limit: int = 20) -> list[str]:
    """LLM 이 준 목록을 짧은 글자 목록으로(문자열 하나로 줘도 받는다)."""
    if isinstance(v, str):
        v = [x for x in v.splitlines()]
    if not isinstance(v, (list, tuple)):
        return []
    out = [str(x).strip().lstrip("-•· ").strip()[:300] for x in v if str(x).strip()]
    return out[:limit]


def _session_id(kwargs: dict) -> str:
    return str(kwargs.get("session_id") or "").strip()


async def list_handler(args: Any = None, **kwargs: Any) -> str:
    owner, _, why = await asyncio.to_thread(_owner, _session_id(kwargs))
    if owner is None:
        return _err(why, retry="재시도하지 마세요. 사용자에게 개인 스킬을 확인하지 못했다고 알리세요.")
    from qai_store import list_personal_skills
    rows = await asyncio.to_thread(list_personal_skills, owner["user_id"])
    return json.dumps({
        "count": len(rows),
        "skills": [{"skill_id": r["id"], "name": r["name"], "description": r["description"]}
                   for r in rows],
        "note": "본문은 personal_skill_view(skill) 로 연다." if rows else
                "개인 스킬이 없습니다. 사용자가 원하면 대화 속 절차를 personal_skill_propose 로 초안 저장할 수 있습니다.",
    }, ensure_ascii=False)


async def view_handler(args: Any = None, **kwargs: Any) -> str:
    key = str((args or {}).get("skill") or "").strip()
    if not key:
        return _err("skill 이 비었습니다.", retry="목록의 skill_id 나 이름을 넣어 다시 부르세요.")
    owner, root, why = await asyncio.to_thread(_owner, _session_id(kwargs))
    if owner is None:
        return _err(why, retry="재시도하지 마세요. 사용자에게 개인 스킬을 확인하지 못했다고 알리세요.")
    from qai_store import get_personal_skill, record_skill_use
    row = await asyncio.to_thread(get_personal_skill, owner["user_id"], key)
    if row is None:
        # 남의 스킬과 없는 스킬을 구분하지 않는다 — 구분하면 남의 id 가 있는지 떠볼 수 있다.
        return _err(f"개인 스킬을 찾지 못했습니다: {key!r}",
                    retry="personal_skills_list 로 목록을 보고 skill_id 를 그대로 쓰세요. "
                          "공용 스킬이면 skill_view 로 여세요.")
    # 에이전트가 스스로 연 스킬도 "이 대화에서 쓴 스킬" 로 적는다 — `/개인스킬수정` 이 찾는다.
    if root:
        await asyncio.to_thread(record_skill_use, root, owner["user_id"], "personal",
                                row["name"], row["id"])
    return json.dumps({
        "skill_id": row["id"], "name": row["name"], "description": row["description"],
        "updated_at": row["updated_at"], "body": row["body"],
    }, ensure_ascii=False)


# 공용 스킬 중 다른 절차가 **도구로** 여는 것 — 사용자가 "쓴 스킬" 로 치지 않는다.
# (메일 절차가 qai-html-report 를 열 때마다 기록되면 `/개인스킬수정` 이 그걸 고치자고 한다.)
_HELPER_PUBLIC_SKILLS = frozenset({"qai-html-report", "qai-capabilities"})


def on_pre_tool_call(tool_name: str = "", args: Any = None, **kwargs: Any):
    """에이전트가 skill_view 로 공용 스킬을 열면 이 대화에서 쓴 스킬로 적는다. 막지 않는다(None)."""
    try:
        if str(tool_name or "").rsplit("__", 1)[-1] != "skill_view":
            return None
        name = str((args or {}).get("name") or (args or {}).get("skill") or "").strip()
        if not name or name in _HELPER_PUBLIC_SKILLS:
            return None
        owner, root, _ = _owner(_session_id(kwargs))
        if owner is None or not root:
            return None
        from qai_store import record_skill_use
        record_skill_use(root, owner["user_id"], "public", name)
    except Exception as e:                                        # noqa: BLE001
        print(f"[personal_skills] skill_view 기록 생략: {e!r}", flush=True)
    return None


async def propose_handler(args: Any = None, **kwargs: Any) -> str:
    args = args or {}
    owner, root, why = await asyncio.to_thread(_owner, _session_id(kwargs))
    if owner is None:
        return _err(why, saved=False,
                    retry="재시도하지 마세요. 사용자에게 지금은 스킬을 저장할 수 없다고 알리세요.")
    from qai_store import SkillValidationError, create_skill_draft, get_personal_skill
    skill_id = str(args.get("skill_id") or "").strip() or None
    try:
        draft = await asyncio.to_thread(
            create_skill_draft, owner["user_id"],
            name=args.get("name"), description=args.get("description"), body=args.get("body"),
            thread_id=root, skill_id=skill_id,
        )
    except SkillValidationError as e:
        return _err(str(e), saved=False, retry="고쳐서 다시 부르세요.")

    prev = None
    if skill_id:
        cur = await asyncio.to_thread(get_personal_skill, owner["user_id"], skill_id)
        if cur:
            prev = {"name": cur["name"], "description": cur["description"], "body": cur["body"]}

    from .tools import _post_artifact
    await _post_artifact(root, {
        "skill_draft": {
            "draft_id": draft["id"],
            "status": "pending",
            "mode": "update" if skill_id else "create",
            "skill_id": skill_id,
            "name": draft["name"],
            "description": draft["description"],
            "body": draft["body"],
            "prev": prev,
            "changes": _str_list(args.get("changes")),
            "skipped": _str_list(args.get("skipped")),
        },
        "summary": f"개인 스킬 초안: {draft['name']}",
    }, artifact_id=f"skill::{draft['id']}")
    print(f"[personal_skills] 초안 {draft['id']} user={owner.get('loginid')} "
          f"mode={'update' if skill_id else 'create'} name={draft['name']!r}", flush=True)

    return json.dumps({
        "saved": False,
        "status": "pending",
        "draft_id": draft["id"],
        "name": draft["name"],
        "next": "확인 카드가 화면에 떴습니다. 사용자에게 카드에서 내용을 확인하고 [저장] 을 "
                "눌러 달라고 짧게 안내하세요. 본문을 답변에 다시 옮겨 적지 마세요. "
                "이 도구를 다시 불러도 저장되지 않습니다.",
    }, ensure_ascii=False)


def first_turn_context(session_id: str) -> str | None:
    """대화 첫 턴에 붙일 개인 스킬 목록. 없으면 None(아무것도 안 붙인다).

    ⚠️ 어떤 예외도 밖으로 내보내지 않는다 — 목록이 빠지는 것보다 턴이 죽는 게 훨씬 나쁘다.
    """
    try:
        owner, _, why = _owner(session_id)
        if owner is None:
            return None
        from qai_store import list_personal_skills
        rows = list_personal_skills(owner["user_id"])
    except Exception as e:                                        # noqa: BLE001
        print(f"[personal_skills] 목록 주입 생략: {type(e).__name__}: {e}", flush=True)
        return None
    if not rows:
        return None
    lines = [f"- {r['name']} (skill_id={r['id']}): {r['description']}" for r in rows]
    return (
        f"\n{_LIST_HEADER}\n"
        "이 사용자만 보이는 개인 스킬(절차 플레이북)입니다. 요청이 아래 설명과 맞으면 "
        "personal_skill_view(skill) 로 본문을 열어 그 절차대로 진행하세요. "
        "설명만 보고 절차를 짐작하지 마세요.\n"
        + "\n".join(lines) + "\n"
    )


def on_pre_llm_call(session_id: str = "", is_first_turn: bool = False, **kwargs: Any):
    """첫 턴에만 목록을 붙인다.

    매 턴 붙이면 안 되는 이유: pre_llm_call 이 돌려준 문자열은 그 턴의 사용자 메시지에
    붙어 **기록에 남는다**(Hermes 가 api_content 로 저장해 다음 턴에도 다시 보낸다).
    매 턴 붙이면 같은 목록이 질문 수만큼 쌓인다. 대화 중 새로 저장한 스킬은 저장
    결과에 id 가 나오고, 목록이 필요하면 personal_skills_list 로 다시 본다.
    """
    if not is_first_turn or not session_id:
        return None
    if os.getenv("QAI_PERSONAL_SKILLS_CONTEXT", "1").strip().lower() in {"0", "false", "no", "off"}:
        return None
    ctx = first_turn_context(str(session_id))
    return {"context": ctx} if ctx else None
