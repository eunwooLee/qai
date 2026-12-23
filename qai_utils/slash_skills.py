"""입력창 `/` 명령 — `/스킬명` 으로 스킬을 **확실히** 쓰고, `/개인스킬생성` 으로 개인 스킬 초안을 만든다.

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
    /개인스킬생성 [힌트] personal_skill_propose 를 부르라는 지시
    /개인스킬수정 [이름] [고칠 내용]  그 스킬의 현재 본문·skill_id 를 붙여 수정 초안 지시.
                       이름을 빼면 **이 대화에서 마지막으로 쓴 스킬**, 고칠 내용을 빼면 **이 대화에서
                       사용자가 바로잡은 것**을 반영한다 — "쓰다 보니 이상해서 고치는" 흐름이 기본이다.
    /첨부메일발송 [힌트] qai-html-report 본문을 붙여 qai_prepare_mail 까지 가라는 지시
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
    {"name": "개인스킬생성", "aliases": [],
     "description": "지금 대화에서 한 절차로 내 스킬 초안을 만듭니다(카드에서 [저장])."},
    {"name": "개인스킬수정", "aliases": [],
     "description": "방금 쓴 내 스킬에 이 대화에서 바로잡은 내용을 반영합니다. 이름·고칠 내용은 "
                    "생략해도 됩니다(카드에서 [저장]하면 바로 반영)."},
    {"name": "첨부메일발송", "aliases": [],
     "description": "지금 대화의 결과를 요약 메일로 준비하고 표를 엑셀로 첨부합니다(카드에서 [보내기])."},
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


def expand(content: str, user_id: str, *, thread_id: str | None = None,
           site: str = "") -> tuple[str, dict[str, Any] | None]:
    """(Hermes 에 보낼 메시지, 무엇을 했나). `/` 로 시작하지 않으면 (원문, None).
    site 는 지금 위젯이 뜬 사이트 주소(웹이면 '') — 다른 사이트 전용 스킬은 풀지 않고 이유를 알린다.
    **예외를 밖으로 내지 않는다** — 풀기에 실패하면 원문 앞에 한 줄을 붙여 그대로 보낸다."""
    text = str(content or "")
    if not text.startswith("/"):
        return text, None
    rest = text[1:]
    try:
        cmd = _match(rest, sorted(command_names()))
        if cmd == "개인스킬수정":
            return (_edit_command(rest[len(cmd):].strip(), user_id, thread_id),
                    {"kind": "command", "name": "개인스킬수정"})
        if cmd:
            return _command(cmd, rest[len(cmd):].strip()), {"kind": "command", "name": cmd}

        from qai_store import get_personal_skill, list_personal_skills, skill_usable
        from qai_utils.embed import site_label, site_matches
        mine = {str(s["name"]): s for s in list_personal_skills(user_id)}
        shared = {str(s["name"]): s for s in _public_skills()}
        personal, public = list(mine), list(shared)
        # 이름은 **전부** 놓고 맞춘 뒤 쓸 수 있는지 본다 — 못 쓰는 것을 먼저 빼면 이름이 짧은
        # 다른 스킬("CD 산포")이 대신 맞아 엉뚱한 절차가 돈다.
        name = _match(rest, personal) or _match(rest, public)
        if name:
            where = ""
            if name in mine and not skill_usable(mine[name], site):
                where = mine[name]["site_name"]
            elif name not in mine and not site_matches(shared[name].get("sites") or [], site):
                where = ", ".join(site_label(s) for s in shared[name]["sites"])
            if where:
                return _other_site(name, where, text), {"kind": "other_site", "name": name}
            ask = rest[len(name):].strip()
            if name in personal:
                sk = get_personal_skill(user_id, name) or {}
                kind = "personal"
            else:
                from qai_utils.skillbook import get_public_skill
                sk = get_public_skill(name) or {}
                kind = "public"
            body = str(sk.get("body") or "")
            if body and "```" in body:
                # ```표 블록은 결과 파일로 저장하고 표식으로 바꾼다 — 에이전트는 data_ref 로
                # 툴에 넘긴다(qai_utils/pasted_table.py "스킬 표"). 실패하면 원문 그대로.
                try:
                    from qai_utils.pasted_table import expand_skill_tables
                    body, _tables = expand_skill_tables(body, user_id=user_id)
                except Exception as e:                            # noqa: BLE001
                    print(f"[slash] 스킬 표 풀기 생략: {e!r}", flush=True)
            if body:
                sid = str(sk.get("id") or "") if kind == "personal" else ""
                return _skill(name, kind, str(sk.get("description") or ""), body, ask, skill_id=sid), \
                    {"kind": kind, "name": name, **({"skill_id": sid} if sid else {})}
        token = rest.split(None, 1)[0] if rest.strip() else ""
        return _not_found(token, text), {"kind": "not_found", "name": token}
    except Exception as e:                                        # noqa: BLE001
        print(f"[slash] 풀기 실패(원문으로 보낸다): {type(e).__name__}: {e}", flush=True)
        return "[사용자 입력]\n" + text, {"kind": "error"}


def _skill(name: str, kind: str, description: str, body: str, ask: str, *, skill_id: str = "") -> str:
    where = "개인 스킬" if kind == "personal" else "공용 스킬"
    if len(body) > BODY_MAX:
        body = body[:BODY_MAX] + f"\n…(본문 {len(body):,}자 중 앞 {BODY_MAX:,}자)"
    return (
        f"{MARK_SKILL}\n"
        f"사용자가 `/{name}` 으로 아래 {where}을 직접 지정했다. 이 절차를 그대로 따른다 — "
        f"skill_view·personal_skill_view 로 다시 열 필요 없다. 절차에 필요한 값(LOT ID·기간 등)이 "
        f"요청에 없으면 지어내지 말고 되묻는다. 본문의 [스킬 표 이름 …] 줄은 서버에 저장된 표다 — "
        f"절차가 그 표를 쓰라고 하면 [QAI_PASTED_TABLES] 의 data_ref 를 source_refs 에 넣는다.\n"
        f"--- {where}: {name} ---\n"
        + (f"skill_id: {skill_id}\n" if skill_id else "")
        + f"설명: {description}\n\n{body}\n"
        f"--- 끝 ---\n\n"
        f"[사용자 요청]\n{ask or '(따로 적은 요청 없음 — 이 스킬의 절차를 시작한다)'}"
    )


def _command(name: str, hint: str) -> str:
    if name == "개인스킬생성":
        return (
            f"{MARK_COMMAND} 개인스킬생성\n"
            "사용자가 이 대화에서 한 절차를 개인 스킬로 만들어 달라고 했다. personal_skill_propose 를 "
            "**지금 호출해** 초안 카드를 띄운다(저장은 사용자가 카드에서 한다). 이름·설명·본문은 이 대화에서 "
            "실제로 한 단계를 바탕으로 쓰고, 이번 값(LOT ID·날짜 등)은 '<LOT ID>' 처럼 일반화한다. "
            "기준정보처럼 툴에 데이터로 넘길 표(붙여넣은 표·조회 결과)를 스킬에 넣으라고 하면 값을 옮겨 적지 말고 "
            "tables 에 그 표의 ref 와 이름을 넣는다(서버가 ```표 블록으로 넣는다). "
            "대화에 정리할 절차가 아직 없으면 툴을 부르지 말고 어떤 절차를 스킬로 만들지 되묻는다.\n\n"
            f"[사용자가 덧붙인 말]\n{hint or '(없음)'}"
        )
    if name == "첨부메일발송":
        return _mail_command(hint)
    return f"{MARK_COMMAND} {name}\n{hint}"


REFLECT_RULES = (
    "이 대화에서 **사용자가 바로잡거나 추가로 시킨 것**만 반영한다: '아니 ~로', '~도 같이 봐줘', "
    "결과 형식을 바꾸라는 말, 빠진 단계를 시킨 것. 넣지 않는 것: 이번에만 쓴 값(LOT ID·날짜·특정 "
    "설비 — 필요하면 '<LOT ID>' 처럼 일반화), 에이전트가 혼자 시도했다 실패한 것, 사용자가 '이번만' "
    "이라고 한 것. 요청하지 않은 단계는 빼거나 바꾸지 않고 그대로 둔다. ```표 블록(스킬 표)은 "
    "고치라는 말이 없으면 글자 하나 바꾸지 말고 그대로 둔다. "
    "personal_skill_propose 의 changes 에 바꾼 점을 한 줄씩(사용자가 한 말 기준으로), skipped 에 "
    "일부러 넣지 않은 것을 적는다 — 사용자는 카드에서 이 목록과 바뀐 줄을 보고 [저장] 한다. "
    "반영할 것이 대화에 없으면 툴을 부르지 말고 무엇을 고칠지 짧게 묻는다."
)


def _last_used_skill(user_id: str, thread_id: str | None,
                     personal: list[str], public: list[str]) -> tuple[str, str] | None:
    """이 대화에서 마지막으로 쓴 스킬 (이름, personal|public). 없으면 None.
    `/스킬명` 으로 부른 것과 에이전트가 스스로 연 것(personal_skill_view·skill_view)을 모두 본다."""
    if not thread_id:
        return None
    # ① 기록(thread_skill_use) — `/스킬명` 과 에이전트가 스스로 연 스킬이 모두 여기 적힌다.
    #    개인 스킬은 skill_id 로 현재 이름을 다시 찾는다(그 사이 이름을 바꿨어도 따라간다).
    try:
        from qai_store import get_last_skill_use, get_personal_skill
        last = get_last_skill_use(user_id, thread_id)
    except Exception:                                             # noqa: BLE001
        last = None
    if last:
        if last.get("kind") == "personal":
            sk = get_personal_skill(user_id, last.get("skill_id") or last.get("name") or "")
            if sk and sk.get("name"):
                return str(sk["name"]), "personal"
        elif last.get("kind") == "public" and last.get("name") in public:
            return str(last["name"]), "public"
    # ② 기록 이전 대화 — 사용자가 친 `/` 메시지에서 찾는다.
    try:
        from qai_store import recent_slash_messages
        msgs = recent_slash_messages(user_id, thread_id)
    except Exception:                                             # noqa: BLE001
        return None
    cmds = sorted(command_names())
    for m in msgs:
        rest = m[1:]
        if _match(rest, cmds):
            continue
        name = _match(rest, personal)
        if name:
            return name, "personal"
        name = _match(rest, public)
        if name:
            return name, "public"
    return None


def _edit_command(hint: str, user_id: str, thread_id: str | None = None) -> str:
    """`/개인스킬수정 [이름] [고칠 내용]` — 고칠 스킬의 **현재 본문과 skill_id** 를 붙인다.

    쓰는 흐름: 스킬을 불러 쓰다가 → 대화에서 "아니 이렇게" 하고 바로잡고 → `/개인스킬수정`.
    그래서 이름을 빼면 이 대화에서 마지막으로 쓴 스킬을, 고칠 내용을 빼면 대화에서 바로잡은 것을
    반영하게 한다. skill_id 를 서버가 정해 주므로 새 스킬이 생기지 않는다. 마지막에 쓴 것이 공용
    스킬이면 고칠 수 없으니 그 내용을 바탕으로 **내 스킬을 새로** 만들자고 제안한다.
    """
    from qai_store import get_personal_skill, list_personal_skills
    names = [str(x["name"]) for x in list_personal_skills(user_id)]
    public = [str(x["name"]) for x in _public_skills()]
    name = _match(hint, names) if hint else None
    ask = hint[len(name):].strip() if name else hint
    kind = "personal" if name else ""
    if not name:
        last = _last_used_skill(user_id, thread_id, names, public)
        if last:
            name, kind = last

    if not name:
        listed = "\n".join(f"- {n}" for n in names[:50]) or "(개인 스킬이 아직 없다)"
        return (
            f"{MARK_COMMAND} 개인스킬수정\n"
            "사용자가 개인 스킬을 고치려 한다. 이 대화에서 개인 스킬을 열어 썼다면(personal_skill_view 결과나 "
            "[QAI_SKILL_INVOKED] 블록이 대화에 있다) 그 스킬이 대상이다 — personal_skill_view 로 현재 본문을 "
            "열고 skill_id 를 넣어 personal_skill_propose 를 부른다. " + REFLECT_RULES + " "
            "어느 스킬인지 대화로 알 수 없으면 툴을 부르지 말고 아래 목록에서 고를 스킬을 묻는다"
            "(입력 예: `/개인스킬수정 스킬이름`). 개인 스킬이 없으면 `/개인스킬생성` 을 안내한다.\n"
            f"[내 개인 스킬]\n{listed}\n\n[사용자 요청]\n{hint or '(없음 — 이 대화에서 바로잡은 것을 반영)'}"
        )

    if kind == "public":
        from qai_utils.skillbook import get_public_skill
        sk = get_public_skill(name) or {}
        body = str(sk.get("body") or "")[:BODY_MAX]
        return (
            f"{MARK_COMMAND} 개인스킬수정\n"
            f"이 대화에서 쓴 스킬 `{name}` 은 **공용 스킬**이라 고칠 수 없다(관리자만 고친다). 대신 아래 본문에 "
            "이 대화의 바로잡은 내용을 넣어 **내 스킬로 새로** 만드는 초안을 띄운다 — personal_skill_propose 를 "
            f"skill_id 없이 부르고, 이름은 공용 스킬과 겹치지 않게(예: '{name} (내 버전)') 짓는다. 답변 첫 줄에 "
            "공용 스킬은 못 고쳐서 내 스킬로 만든다고 밝힌다. " + REFLECT_RULES + "\n"
            f"--- 공용 스킬(원본): {name} ---\n설명: {sk.get('description') or ''}\n\n{body}\n--- 끝 ---\n\n"
            f"[사용자 요청]\n{ask or '(없음 — 이 대화에서 바로잡은 것을 반영)'}"
        )

    sk = get_personal_skill(user_id, name) or {}
    sid = str(sk.get("id") or name)
    body = str(sk.get("body") or "")
    if len(body) > BODY_MAX:
        body = body[:BODY_MAX] + f"\n…(본문 {len(body):,}자 중 앞 {BODY_MAX:,}자)"
    todo = (
        "personal_skill_propose 를 **지금 호출해** 이 스킬의 수정 초안 카드를 띄운다. "
        f"skill_id 는 `{sid}` 를 그대로 넣는다(새 스킬을 만들지 않는다). body 는 아래 현재 본문 **전체**에 "
        "반영할 내용을 넣은 것이다. 이름·설명은 바꾸라는 말이 없으면 그대로 둔다. "
        "personal_skill_view 로 다시 열 필요 없다. 저장은 사용자가 카드에서 한다. "
        + ("사용자가 적은 요청을 반영하고, 이 대화에서 바로잡은 것도 함께 반영한다. " if ask else "")
        + REFLECT_RULES
    )
    return (
        f"{MARK_COMMAND} 개인스킬수정\n{todo}\n"
        f"--- 개인 스킬(현재): {name} ---\n"
        f"skill_id: {sid}\n설명: {sk.get('description') or ''}\n\n{body}\n"
        f"--- 끝 ---\n\n"
        f"[사용자 요청]\n{ask or '(없음 — 이 대화에서 바로잡은 것을 반영)'}"
    )


def _mail_command(hint: str) -> str:
    """메일 절차(AGENTS.md '메일 보내기' 0→3)를 지금 하라는 지시. 0번(skill_view) 대신
    qai-html-report 본문을 바로 붙인다 — 못 읽으면 skill_view 로 열라고 한다."""
    try:
        from qai_utils.skillbook import get_public_skill
        guide = str((get_public_skill("qai-html-report") or {}).get("body") or "")
    except Exception:                                             # noqa: BLE001
        guide = ""
    if len(guide) > BODY_MAX:
        guide = guide[:BODY_MAX] + f"\n…(본문 {len(guide):,}자 중 앞 {BODY_MAX:,}자)"
    step0 = (f"--- 공용 스킬: qai-html-report (메일 본문 규칙·템플릿 — skill_view 로 다시 열 필요 없다) ---\n"
             f"{guide}\n--- 끝 ---\n\n") if guide else \
        "먼저 skill_view(\"qai-html-report\") 로 메일 본문 규칙과 템플릿을 연다.\n\n"
    return (
        f"{MARK_COMMAND} 첨부메일발송\n"
        "사용자가 이 대화의 결과를 메일로 보내 달라고 했다. '메일 보내기' 절차를 **지금 끝까지** 한다 — "
        "중간에 멈춰 되묻지 않는다:\n"
        "1. execute_code 로 이 대화의 결과 요약을 메일용 HTML 파일로 만들어 QAI_OUTPUT_DIR 에 저장한다"
        "(아래 규칙대로) → body_id 를 받는다.\n"
        "2. qai_prepare_mail(subject, body_id, attachments) 를 부른다. attachments 에는 이 대화에서 받은 "
        "표의 result_id(QAI Tool 응답·execute_code 결과 모두)를 넣는다. 표가 없었으면 첨부 없이 진행하고 "
        "그 사실을 답변 한 줄로 밝힌다.\n"
        "3. 확인 카드가 뜨면 짧게 안내한다(무엇을 첨부했는지 한 줄 + [보내기] 를 눌러달라고).\n"
        "받는 사람은 로그인한 본인으로 자동 지정된다 — 묻지 않는다. 대화에 아직 보낼 결과가 없으면 "
        "툴을 부르지 말고 어떤 결과를 보낼지 되묻는다.\n\n"
        f"{step0}"
        f"[사용자가 덧붙인 말]\n{hint or '(없음)'}"
    )


def _other_site(name: str, where: str, original: str) -> str:
    return (
        f"{MARK_NOT_FOUND}\n"
        f"사용자가 `/{name}` 을 입력했지만 이 스킬은 '{where}' 위젯 전용이라 여기서는 쓸 수 없다. 절차를 "
        f"짐작해 대신 하지 말고, 그 사이트의 위젯에서 쓰라고 짧게 알린다(내 스킬이면 스킬북에서 적용 "
        f"범위를 '전체'로 변경할 수 있다).\n\n"
        f"[사용자 입력]\n{original}"
    )


def _not_found(token: str, original: str) -> str:
    return (
        f"{MARK_NOT_FOUND}\n"
        f"사용자가 `/{token}` 을 입력했지만 그런 명령·스킬이 없다. 없다고 짧게 알리고, 이름이 비슷한 "
        f"스킬이 있으면 안내한다(입력창에 `/` 를 치면 목록이 뜬다). 나머지 내용이 질문이면 그대로 답한다.\n\n"
        f"[사용자 입력]\n{original}"
    )
