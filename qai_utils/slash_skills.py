"""입력창 `/` 명령 — `/스킬명` 으로 스킬을 **확실히** 쓰고, `/스킬만들기` 로 개인 스킬 초안을 만든다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
에이전트는 질문이 스킬 설명과 맞는지 **스스로 판단해** skill_view·personal_skill_view 를
부른다. 설명과 조금만 어긋나도 안 부르고 그냥 답했다("가끔 안 불러진다"). 사용자가
`/스킬명` 으로 직접 지정하면 판단을 거치지 않고 본문을 붙여 보낸다.

어디서 푸나 — Hermes 로 보내기 **전**, app_server 에서
───────────────────────────────────────────────────────────────────────────────
`/` 로 시작하는 메시지는 Hermes 가 자기 명령(/new, /model 등)으로 가로챌 수 있다. 그래서
Hermes 에는 슬래시 없이 풀어 쓴 메시지를 보낸다. 화면·대화 기록(chat_messages)에는
사용자가 친 원문이 그대로 남는다(app_server 가 풀기 전에 저장한다).

    /스킬명 [질문]       스킬 본문 + "이 절차대로" 안내 + 질문      (개인 스킬 우선, 없으면 공용)
    /스킬만들기 [힌트]   personal_skill_propose 를 부르라는 지시    (별칭 /개인스킬생성)
    /그밖의것           "그런 스킬이 없다" 는 안내와 함께 원문       (에이전트가 사용자에게 알린다)
    `/` 로 시작 안 함    그대로

이름 정하기 — 띄어쓰기가 든 이름("CD 산포 이상 점검")이 있어서, `/` 뒤를 **실제 이름 중
가장 길게 맞는 것**으로 자른다. 같은 이름이 개인·공용에 둘 다 있으면 개인이 이긴다
(새로 만들 때는 겹치지 않게 막는다 — reserved_names, qai_store.check_reserved_name).
"""

from __future__ import annotations

from typing import Any

# 명령 — 이름(별칭 포함) → 설명. 화면의 `/` 목록 맨 위에 이 순서로 뜬다.
COMMANDS: list[dict[str, Any]] = [
    {"name": "스킬만들기", "aliases": ["개인스킬생성"],
     "description": "지금 대화에서 한 절차로 내 스킬 초안을 만듭니다(카드에서 [저장])."},
]

BODY_MAX = 30_000          # 붙여 보낼 본문 상한(개인 스킬은 2만 자까지라 공용 스킬만 걸린다)
MARK_SKILL = "[QAI_SKILL_INVOKED]"
MARK_COMMAND = "[QAI_COMMAND]"
MARK_NOT_FOUND = "[QAI_SKILL_NOT_FOUND]"


def command_names() -> set[str]:
    out: set[str] = set()
    for c in COMMANDS:
        out.add(c["name"])
        out.update(c.get("aliases") or [])
    return out


def _public_skills() -> list[dict[str, Any]]:
    try:
        from qai_utils.skillbook import list_public_skills
        return list_public_skills()
    except Exception:                                             # noqa: BLE001
        return []


def reserved_names() -> set[str]:
    """개인 스킬이 쓰면 안 되는 이름(소문자) — 공용 스킬 이름과 명령. 겹치면 `/이름` 이 무엇을
    가리키는지 모호해진다. 실패하면 명령만(공용 목록을 못 읽어도 저장은 막지 않는다)."""
    names = {n.casefold() for n in command_names()}
    names.update(str(s.get("name") or "").casefold() for s in _public_skills())
    names.discard("")
    return names


def _match(rest: str, names: list[str]) -> str | None:
    """`/` 뒤 글자에서 가장 길게 맞는 이름. 이름 뒤는 끝·공백·줄바꿈이어야 한다."""
    for name in sorted(names, key=len, reverse=True):
        if rest == name or rest.startswith(name + " ") or rest.startswith(name + "\n"):
            return name
    return None


def expand(content: str, user_id: str) -> tuple[str, dict[str, Any] | None]:
    """(Hermes 에 보낼 메시지, 무엇을 했나). `/` 로 시작하지 않으면 (원문, None).
    **예외를 밖으로 내지 않는다** — 풀기에 실패하면 원문 앞에 한 줄을 붙여 그대로 보낸다."""
    text = str(content or "")
    if not text.startswith("/"):
        return text, None
    rest = text[1:]
    try:
        cmd = _match(rest, sorted(command_names()))
        if cmd:
            return _command(cmd, rest[len(cmd):].strip()), {"kind": "command", "name": cmd}

        from qai_store import get_personal_skill, list_personal_skills
        personal = [str(s["name"]) for s in list_personal_skills(user_id)]
        public = [str(s["name"]) for s in _public_skills()]
        name = _match(rest, personal) or _match(rest, public)
        if name:
            ask = rest[len(name):].strip()
            if name in personal:
                sk = get_personal_skill(user_id, name) or {}
                kind = "personal"
            else:
                from qai_utils.skillbook import get_public_skill
                sk = get_public_skill(name) or {}
                kind = "public"
            body = str(sk.get("body") or "")
            if body:
                return _skill(name, kind, str(sk.get("description") or ""), body, ask), \
                    {"kind": kind, "name": name}
        token = rest.split(None, 1)[0] if rest.strip() else ""
        return _not_found(token, text), {"kind": "not_found", "name": token}
    except Exception as e:                                        # noqa: BLE001
        print(f"[slash] 풀기 실패(원문으로 보낸다): {type(e).__name__}: {e}", flush=True)
        return "[사용자 입력]\n" + text, {"kind": "error"}


def _skill(name: str, kind: str, description: str, body: str, ask: str) -> str:
    where = "개인 스킬" if kind == "personal" else "공용 스킬"
    if len(body) > BODY_MAX:
        body = body[:BODY_MAX] + f"\n…(본문 {len(body):,}자 중 앞 {BODY_MAX:,}자)"
    return (
        f"{MARK_SKILL}\n"
        f"사용자가 `/{name}` 으로 아래 {where}을 직접 지정했다. 이 절차를 그대로 따른다 — "
        f"skill_view·personal_skill_view 로 다시 열 필요 없다. 절차에 필요한 값(LOT ID·기간 등)이 "
        f"요청에 없으면 지어내지 말고 되묻는다.\n"
        f"--- {where}: {name} ---\n"
        f"설명: {description}\n\n{body}\n"
        f"--- 끝 ---\n\n"
        f"[사용자 요청]\n{ask or '(따로 적은 요청 없음 — 이 스킬의 절차를 시작한다)'}"
    )


def _command(name: str, hint: str) -> str:
    if name in ("스킬만들기", "개인스킬생성"):
        return (
            f"{MARK_COMMAND} 스킬만들기\n"
            "사용자가 이 대화에서 한 절차를 개인 스킬로 만들어 달라고 했다. personal_skill_propose 를 "
            "**지금 호출해** 초안 카드를 띄운다(저장은 사용자가 카드에서 한다). 이름·설명·본문은 이 대화에서 "
            "실제로 한 단계를 바탕으로 쓰고, 이번 값(LOT ID·날짜 등)은 '<LOT ID>' 처럼 일반화한다. "
            "대화에 정리할 절차가 아직 없으면 툴을 부르지 말고 어떤 절차를 스킬로 만들지 되묻는다.\n\n"
            f"[사용자가 덧붙인 말]\n{hint or '(없음)'}"
        )
    return f"{MARK_COMMAND} {name}\n{hint}"


def _not_found(token: str, original: str) -> str:
    return (
        f"{MARK_NOT_FOUND}\n"
        f"사용자가 `/{token}` 을 입력했지만 그런 명령·스킬이 없다. 없다고 짧게 알리고, 이름이 비슷한 "
        f"스킬이 있으면 안내한다(입력창에 `/` 를 치면 목록이 뜬다). 나머지 내용이 질문이면 그대로 답한다.\n\n"
        f"[사용자 입력]\n{original}"
    )
