"""qai_prepare_mail — 메일을 **준비**한다. 보내지는 않는다.

이 툴이 발송하지 않는 이유
───────────────────────────────────────────────────────────────────────────────
메일 발송은 되돌릴 수 없다. 그런데 툴에 confirm=true 같은 인자를 두면 그 값을
채우는 것은 **LLM 이다.** 사용자가 아니다. LLM 이 스스로 두 번째 호출을 하면
확인 단계는 없는 것과 같다 — 이 저장소에서 이미 espec 툴이 인자를 바꿔가며
재시도하는 것이 관측됐고, 그게 메일에서 나면 회수할 방법이 없다.

그래서 역할을 나눈다:

    qai_prepare_mail (여기)   검증 + 발송 대기 등록 + 화면에 카드
    사용자가 [보내기] 클릭     app_server /api/mail/{id}/send 가 실제 발송

LLM 은 Knox API 를 부를 수 있는 경로가 아예 없다. 발송은 세션 토큰이 실린
브라우저 요청으로만 일어나므로 "누가 보냈는가" 가 확실하다.

발신자를 인자로 받지 않는 이유
───────────────────────────────────────────────────────────────────────────────
발신자는 reference_id → thread_id → chat_threads.loginid 로 **우리가 정한다.**
LLM 이 넣게 하면 남의 이름으로 보낼 수 있다. 여기서 정한 값조차 최종은 아니고,
발송 시점에 app_server 가 세션 사용자로 다시 확인한다(믿는 값을 한 겹 더 줄인다).

본문을 인자로 받지 않는 이유
───────────────────────────────────────────────────────────────────────────────
본문은 execute_code 가 /output 에 쓴 HTML 이고, 수거될 때 body_id 가 붙는다.
LLM 은 그 id 만 넘긴다 — 최대 1MB 짜리 본문이 컨텍스트를 두 번 지나가지 않고,
**화면에서 미리 본 그 바이트**가 그대로 나간다(다시 적게 하면 달라질 수 있다).

첨부를 경로로 받지 않는 이유
───────────────────────────────────────────────────────────────────────────────
AGENTS.md 가 파일시스템 접근을 금지한다. 첨부는 조회 결과 손잡이(result_id)로만
지정하고, 엑셀 변환은 우리가 한다 — 화면의 "Export Excel" 과 같은 함수를 쓰므로
사용자가 받는 파일과 메일에 붙는 파일이 같다.

지금은 **본인에게만** 보낸다 (SELF_ONLY)
───────────────────────────────────────────────────────────────────────────────
수신자는 이 체계에서 가장 약한 고리였다. 사내 주소록을 조회할 방법이 없어서 우리가
확인할 수 있는 건 `뭔가@뭔가.뭔가` 라는 **형식뿐**이고, 그 주소가 실제로 있는지도
맞는 사람인지도 모른다. LLM 이 "김책임님께" 를 그럴듯한 주소로 지어내면 걸러낼
수단이 없다 — 그리고 잘못 나간 메일은 되돌릴 수 없다.

그래서 당분간 수신자를 **로그인 계정 본인으로 고정**한다. 인자를 검증해서 막는
대신 인자 자체를 없앴다 — 없는 인자는 LLM 이 틀리게 채울 수 없다.

되살릴 때 할 일(순서대로):
  1. 사내 주소록 조회를 붙인다(이름 → 주소). 이게 없으면 되살리지 말 것.
  2. 여기에 to/cc/bcc 를 다시 넣고, 주소록으로 검증한다.
  3. app_server 의 발송 경로에도 같은 제한(_assert_self_only)이 있다 — 함께 푼다.
     한쪽만 풀면 준비는 되는데 발송에서 막힌다.
"""

from __future__ import annotations

import asyncio
import json
import re
import traceback
from typing import Annotated, Any

from pydantic import BaseModel, Field

from ... import _cancel
from ..._shared import post_artifact

TOOL_NAME = "qai_prepare_mail"
TOOL_DISPLAY_NAME = "메일 발송 준비"
# ⚠️ 이 툴은 **WAVE 웹에서만 동작한다.** 발송이 화면의 확인 카드에 달려 있고
#    본문 HTML 은 게이트웨이의 execute_code 로 만든다 — 외부 MCP 클라이언트
#    (OpenCode·Roo 등)에는 둘 다 없다. 그 사실을 설명 첫 줄에 적어, 화면이 없는
#    에이전트가 이 툴을 고르고 나서 헤매지 않게 한다.
TOOL_DESCRIPTION = (
    "작성한 HTML 본문과 조회 결과를 붙여 **본인에게 보낼 메일을 준비**한다. "
    "⚠️ WAVE 웹 화면에서만 동작한다 — 화면이 없는 클라이언트(외부 MCP 연결)에서는 "
    "확인 카드를 띄울 수 없으므로 이 도구를 쓰지 말고, 사용자에게 WAVE 웹에서 "
    "요청하라고 안내한다. "
    "이 도구는 메일을 보내지 않는다 — 제목·본문·첨부를 확인 카드로 띄우고, "
    "사용자가 화면에서 [보내기] 를 눌러야 실제로 발송된다. "
    "본문은 execute_code 로 /output 에 HTML 을 저장하면 받는 body_id 를 넘긴다"
    "(본문 HTML 을 인자로 다시 적지 말 것). "
    "첨부는 조회 결과의 result_id 로 지정하면 엑셀로 변환해 붙는다. "
    "본문 HTML 은 따로 지정하지 않아도 **항상 .html 파일로도 첨부된다.** "
    "본문과 **다른 HTML**(예: 대시보드 — 메일 본문으로 넣으면 깨진다)을 파일로 붙이려면 "
    "html_attachments 에 그 HTML 의 body_id 를 넣는다(execute_code 로 저장할 때 나온 값). "
    "변환 없이 .html 그대로 붙는다. "
    "⚠️ 지금은 **로그인한 본인에게만** 보낼 수 있다. 발신자도 수신자도 로그인 계정으로 "
    "자동 지정되므로 받는 사람을 묻거나 지정하지 않는다. 사용자가 다른 사람에게 "
    "보내달라고 하면, 지금은 본인에게만 보낼 수 있다고 알리고 받은 메일을 "
    "전달(forward)하시라고 안내한다."
)

# loginid 로 만든 주소가 멀쩡한지 보는 최소 검사. 계정에 이상한 값이 들어 있으면
# From 이 깨진 채로 나가거나 API 가 통째로 거절한다 — 준비 단계에서 잡는다.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_INTERNAL_DOMAIN = "samsung.com"

MAX_SUBJECT_BYTES = 300
MAX_ATTACHMENTS = 10
# HTML 파일 첨부 하나의 상한. 본문(MAIL_BODY_LIMIT 1MB)은 메일 화면에 그대로 실리지만
# 첨부는 파일이라 그 제한을 받지 않는다. 미리보기 수거 상한(exec_output.MAX_HTML_BYTES)과 같게.
HTML_ATTACHMENT_LIMIT = 2 * 1024 * 1024


class Attachment(BaseModel):
    result_id: str = Field(
        ...,
        description="첨부할 조회 결과의 result_id. QAI Tool 응답이나 "
                    "execute_code 결과에 나온 값을 그대로 쓴다.",
    )
    filename: str = Field(
        default="",
        description="첨부 파일명(확장자 제외). 비우면 표 제목에서 자동 생성한다. "
                    "예: '8월_부적합_현황'",
    )


class HtmlAttachment(BaseModel):
    body_id: str = Field(
        ...,
        description="파일로 붙일 HTML 의 body_id. execute_code 로 /output 에 .html 을 "
                    "저장했을 때 결과에 나온 값을 그대로 쓴다(이 대화에서 만든 것만).",
    )
    filename: str = Field(
        default="",
        description="첨부 파일명(확장자 제외). 비우면 저장할 때의 파일 이름을 쓴다.",
    )


class PrepareMailArgs(BaseModel):
    subject: str = Field(..., description=f"메일 제목. 최대 {MAX_SUBJECT_BYTES} bytes.")
    body_id: str = Field(
        ...,
        description="본문 HTML 의 손잡이. execute_code 로 /output 에 .html 을 저장하면 "
                    "결과에 body_id=... 로 나온다. 본문 HTML 자체를 넣지 말 것.",
    )
    # ⚠️ 수신자 인자는 **일부러 없다.** 아래 "지금은 본인에게만 보낸다" 참고.
    #    되살릴 때는 사내 주소록 조회를 먼저 붙이고, app_server 쪽 검사도 함께 푼다.
    attachments: list[Attachment] = Field(
        default_factory=list,
        description=f"첨부할 조회 결과 목록. 최대 {MAX_ATTACHMENTS}개. "
                    "각 result_id 는 엑셀 파일 하나가 된다.",
    )
    html_attachments: list[HtmlAttachment] = Field(
        default_factory=list,
        description="본문과 별도로 **HTML 파일 그대로** 붙일 것(예: 대시보드). 메일 본문으로 "
                    "넣으면 레이아웃이 깨지는 HTML 은 본문 대신 여기에 넣고, 본문은 짧은 요약으로 "
                    "따로 만든다. 본문 HTML 은 자동으로 첨부되므로 여기에 넣지 않는다.",
    )
    body_filename: str = Field(
        default="",
        description="본문 HTML 첨부 파일명(확장자 제외). 비우면 제목으로 만든다. html_attachments 를 "
                    "함께 붙일 때는 구분되게 지정한다 — 예: 'FB-MTS_메일본문_20261116'.",
    )
    doc_secu_type: str = Field(
        default="PERSONAL",
        description="문서 등급 — 'PERSONAL'(개인) 또는 'OFFICIAL'(공문). "
                    "사용자가 공문이라고 명시하지 않으면 PERSONAL.",
    )


def _err(message: str, **extra: Any) -> str:
    """LLM 에게 돌려줄 실패 결과. **예외로 던지지 않는다.**

    툴이 던진 예외는 Hermes 가 MCP 서버 장애로 세어 3회면 서킷브레이커가 열린다
    (tools/__init__.py 상단 참고). 인자를 고쳐 다시 부르라는 정상 안내조차 raise 로
    하면 LLM 이 안내대로 재시도하다 3회를 채운다.
    """
    return json.dumps({"error": message, "sent": False, **extra}, ensure_ascii=False)




async def prepare_mail_mcp(
    args: PrepareMailArgs,
    reference_id: Annotated[
        str,
        Field(
            description=(
                "현재 사용자 질문 단위의 QAI reference_id입니다. "
                "QAI_REFERENCE_CONTEXT에서 제공된 값을 그대로 사용하고, "
                "현재 질문의 모든 QAI Tool에 동일하게 전달합니다."
            )
        ),
    ],
) -> str:
    """발송 대기 등록 + 확인 카드. 실제 발송은 app_server 가 한다.

    ⚠️ 반환 타입은 str 이다 — fastmcp 가 애노테이션으로 output schema 를 만들기
       때문에 dict 로 적으면 문자열에 .get() 을 시도하다 터진다.
    """
    if not reference_id:
        return _err(
            "reference_id 가 필요합니다.",
            retry="QAI_REFERENCE_CONTEXT 의 reference_id 값을 그대로 넣어 다시 호출하세요. "
                  "메일은 아직 준비되지 않았습니다.",
        )

    thread_id = reference_id.split("+")[0]

    # ── 발신자: 로그인 계정에서 가져온다(LLM 이 못 정한다) ──────────────────
    from qai_store import get_thread_owner

    owner = get_thread_owner(thread_id)
    loginid = str((owner or {}).get("loginid") or "").strip()
    # ⚠️ KNOX_USER_ID 로 폴백하지 않는다. 발송 경로는 **세션 사용자**로 발신자를
    #    정하고 수신자가 그 사람인지 대조하는데, 여기서 env 의 고정 계정으로
    #    채우면 두 값이 갈려 준비는 되고 누르면 403 이 나는 메일이 생긴다.
    #    보낼 사람을 모르면 준비 자체를 거절하는 쪽이 맞다.
    if not loginid:
        return _err(
            "발신자를 확인하지 못했습니다 — 로그인 계정에 Knox 아이디가 없습니다.",
            retry="인자 문제가 아닙니다. 재시도하지 말고 사용자에게 "
                  "관리자 확인이 필요하다고 알리세요.",
        )
    sender_email = f"{loginid}@{_INTERNAL_DOMAIN}"
    if not _EMAIL_RE.fullmatch(sender_email):
        return _err(
            f"로그인 계정으로 만든 주소가 이메일 형식이 아닙니다: {sender_email}",
            retry="인자 문제가 아닙니다. 재시도하지 말고 사용자에게 계정 정보 확인이 "
                  "필요하다고 알리세요.",
        )

    # ── 본문 ──────────────────────────────────────────────────────────────
    from qai_utils.mail_store import (
        MAIL_BODY_LIMIT, body_attachment_name, body_title, load_body,
        resolve_body_id, save_pending,
    )

    # body_id 를 잘못 넘겨도(옮겨 적다 틀림·파일명을 넘김) 이 대화에서 만든 본문이면
    # 잇는다 — 예전엔 "다시 만들라" 고만 해서, 있는 본문을 두고 한 바퀴를 더 돌았다
    # (mail_store 의 "body_id 를 잘못 넘겼을 때 되찾기" 참고).
    #
    # ⚠️ 이어 붙였거나 못 찾았으면 **로그를 남긴다.** 드물게 일어나서 재현이 안 되는
    #    문제라, 일어난 그 순간의 한 줄이 원인을 가리는 유일한 단서다.
    body_id, how, candidates = resolve_body_id(args.body_id, thread_id)
    body_note = ""
    if body_id is None:
        print(f"[qai-mail] body_id 를 못 찾음 given={args.body_id!r} thread={thread_id} "
              f"후보={len(candidates)}개 ({how})", flush=True)
        if candidates:
            listing = "\n".join(
                f"- body_id={c['body_id']}  ({c['title'] or '제목 없음'}, {c['age_min']}분 전)"
                for c in candidates
            )
            return _err(
                f"본문을 찾지 못했습니다: {args.body_id!r}",
                retry="이 대화에서 만든 본문들입니다(최신순). 보내려는 본문의 body_id 를 "
                      "그대로 복사해 다시 호출하세요. **본문을 다시 만들 필요는 없습니다.**\n"
                      + listing,
                candidates=[c["body_id"] for c in candidates],
            )
        return _err(
            f"본문을 찾지 못했습니다: {args.body_id!r}",
            retry="이 대화에서 만든 본문이 없습니다. qai-html-report 절차대로 execute_code "
                  "로 QAI_OUTPUT_DIR 에 .html 을 저장하면 결과에 body_id 가 나옵니다. "
                  "그 값을 넘기세요. 본문 HTML 을 인자로 적지 마세요.",
        )
    if how != "exact":
        title = body_title(body_id) or "제목 없음"
        print(f"[qai-mail] body_id 보정 given={args.body_id!r} → {body_id} ({how}) "
              f"thread={thread_id}", flush=True)
        body_note = (f"넘긴 body_id({args.body_id!r})가 없어 이 대화에서 만든 본문 "
                     f"'{title}'({body_id})로 이었습니다. 다음부터는 결과에 나온 "
                     f"body_id 를 그대로 복사해 넘기세요.")
    args.body_id = body_id     # 아래(대기 건·카드)는 실제 본문 id 를 써야 한다

    try:
        body_html = load_body(body_id)
    except (FileNotFoundError, ValueError) as e:
        # resolve 와 load 사이에 보관기간 청소가 지웠을 때뿐이다.
        return _err(
            f"본문을 찾지 못했습니다: {e}",
            retry="execute_code 로 /output 에 .html 을 저장하면 결과에 body_id 가 "
                  "나옵니다. 그 값을 넘기세요. 본문 HTML 을 인자로 적지 마세요.",
        )

    body_bytes = len(body_html.encode("utf-8"))
    if body_bytes > MAIL_BODY_LIMIT:
        return _err(
            f"본문이 사내 메일 제한을 넘었습니다 "
            f"({body_bytes:,}바이트 > {MAIL_BODY_LIMIT:,}바이트).",
            retry="본문을 줄여 다시 만들고, 새로 받은 body_id 로 호출하세요.",
        )

    # ── 제목 ──────────────────────────────────────────────────────────────
    subject = str(args.subject or "").strip()
    if not subject:
        return _err("제목이 비어 있습니다.", retry="subject 를 채워 다시 호출하세요.")
    if len(subject.encode("utf-8")) > MAX_SUBJECT_BYTES:
        return _err(
            f"제목이 {MAX_SUBJECT_BYTES} bytes 를 넘었습니다.",
            retry="제목을 줄여 다시 호출하세요.",
        )

    # ── 수신자: 본인 고정 ─────────────────────────────────────────────────
    # LLM 에게 묻지 않는다. 모듈 상단 "지금은 본인에게만 보낸다" 참고.
    to = [sender_email]
    cc: list[str] = []
    bcc: list[str] = []

    if args.doc_secu_type not in ("PERSONAL", "OFFICIAL"):
        return _err("doc_secu_type 은 'PERSONAL' 또는 'OFFICIAL' 이어야 합니다.")

    # 본인 고정이라 지금은 항상 빈 목록이다. 수신자를 되살리면 다시 살아난다 —
    # 사외 주소는 잘못 나가면 가장 크게 다치므로 그때 경고가 필요하다.
    external = [a for a in to + cc + bcc
                if not a.lower().endswith("@" + _INTERNAL_DOMAIN)]

    # ── 첨부: result_id 가 실제로 있는지 지금 확인한다 ──────────────────────
    # 발송 시점에 없는 걸 알면 사용자는 [보내기] 를 누른 뒤에야 실패를 본다.
    if len(args.attachments) + len(args.html_attachments) > MAX_ATTACHMENTS:
        return _err(f"첨부는 표·HTML 합쳐 {MAX_ATTACHMENTS}개까지입니다.")

    from qai_utils.common import RESULT_DIR, load_result_head

    attachments: list[dict[str, Any]] = []
    for att in args.attachments:
        rid = str(att.result_id or "").strip()
        path = RESULT_DIR / f"{rid}.json"
        if not rid or ".." in rid or not path.is_file():
            return _err(
                f"첨부할 결과를 찾지 못했습니다: {rid}",
                retry="result_id 는 QAI Tool 응답에 나온 값을 그대로 써야 합니다. "
                      "지어내지 마세요.",
            )
        # 표 개수·행 수·제목만 필요하다 — 앞부분 파일을 읽는다. 원본 전체를 여기서
        # 파싱하면(async 함수 안, 이벤트 루프 위) 큰 결과에서 그동안 서버 전체가 멈춘다.
        # 앞부분 파일이 없는 예전 결과만 원본을 스레드에서 읽는다.
        try:
            tabs = load_result_head(rid)
            if tabs is None:
                tabs = await asyncio.to_thread(
                    lambda: json.loads(path.read_text(encoding="utf-8")).get("tabs") or [])
        except Exception as e:                                    # noqa: BLE001
            return _err(f"첨부 결과를 읽지 못했습니다({rid}): {type(e).__name__}: {e}")
        if not tabs:
            return _err(f"첨부할 표가 비어 있습니다: {rid}")

        name = str(att.filename or "").strip() or str(tabs[0].get("title") or rid)
        # 파일명에 쓸 수 없는 문자를 걸러 낸다(첨부 단계에서 터지지 않게).
        name = re.sub(r'[\\/:*?"<>|]', "_", name)[:80]
        attachments.append({
            "result_id": rid,
            "filename": f"{name}.xlsx",
            "tables": len(tabs),
            "rows": sum(int(t.get("total_rows") or len(t.get("rows") or [])) for t in tabs),
        })

    # ── 본문도 첨부로 ────────────────────────────────────────────────────
    # 사용자 요청과 무관하게 **항상** 붙인다(mail_store "본문을 첨부로도 붙이기").
    # 실제 파일은 발송할 때 app_server 가 같은 본문으로 만든다. 여기서는 이름만
    # 정해 카드에 보여 준다 — 무엇이 붙는지 사용자가 누르기 전에 알아야 한다.
    # 파일명을 직접 주면 그것을, 아니면 제목으로 만든다. 같은 함수를 지나게 해서
    # 금지 문자·길이 처리를 한곳에서 한다(body_attachment_name 이 .html 을 붙인다).
    custom = str(args.body_filename or "").strip()
    if custom.lower().endswith((".html", ".htm")):
        custom = custom.rsplit(".", 1)[0]
    body_attachment = {"filename": body_attachment_name(custom or subject), "kind": "body"}

    # ── HTML 파일 첨부(대시보드 등) ──────────────────────────────────────
    # 본문과 달리 **되찾기(resolve_body_id)를 하지 않는다** — 본문 후보 중 하나로 잘못
    # 이으면 요약 본문이 "대시보드" 라는 이름으로 붙어 나간다. 정확한 id 만 받는다.
    # 이 대화에서 만든 것만 붙인다(남의 대화 HTML 을 id 로 끌어오지 못하게).
    from qai_utils.mail_store import body_thread, recent_bodies
    html_attachments: list[dict[str, Any]] = []
    used_names = {body_attachment["filename"].lower()}
    for att in args.html_attachments:
        bid = str(att.body_id or "").strip()
        if bid == args.body_id:
            continue                      # 본문은 이미 첨부된다 — 두 번 붙이지 않는다
        try:
            html = load_body(bid)
            owner_thread = body_thread(bid)
        except (FileNotFoundError, ValueError):
            html, owner_thread = None, ""
        if html is None or owner_thread != thread_id:
            listing = "\n".join(
                f"- body_id={c['body_id']}  ({c['title'] or '제목 없음'}, {c['age_min']}분 전)"
                for c in recent_bodies(thread_id))
            return _err(
                f"첨부할 HTML 을 찾지 못했습니다: {bid!r}",
                retry=("이 대화에서 저장한 HTML 들입니다(최신순). 붙이려는 것의 body_id 를 그대로 "
                       "복사해 다시 호출하세요. HTML 을 다시 만들 필요는 없습니다.\n" + listing)
                if listing else
                "이 대화에서 저장한 HTML 이 없습니다. execute_code 로 QAI_OUTPUT_DIR 에 저장하면 "
                "결과에 body_id 가 나옵니다.",
            )
        size = len(html.encode("utf-8"))
        if size > HTML_ATTACHMENT_LIMIT:
            return _err(f"첨부 HTML 이 너무 큽니다({size:,}바이트 > {HTML_ATTACHMENT_LIMIT:,}바이트): {bid}")
        name = str(att.filename or "").strip() or body_title(bid) or "첨부"
        if name.lower().endswith((".html", ".htm")):
            name = name.rsplit(".", 1)[0]
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .")[:80] or "첨부"
        filename, n = f"{name}.html", 2
        while filename.lower() in used_names:
            filename, n = f"{name}_{n}.html", n + 1
        used_names.add(filename.lower())
        html_attachments.append({"body_id": bid, "filename": filename, "bytes": size,
                                 "kind": "html"})

    # ── 발송 대기 등록 ────────────────────────────────────────────────────
    recipients = (
        [{"emailAddress": a, "recipientType": "TO"} for a in to]
        + [{"emailAddress": a, "recipientType": "CC"} for a in cc]
        + [{"emailAddress": a, "recipientType": "BCC"} for a in bcc]
    )
    pending_id = save_pending({
        "thread_id": thread_id,
        "reference_id": reference_id,
        # 발송 권한 검사의 기준. app_server 가 세션 사용자와 대조한다.
        "user_id": str((owner or {}).get("user_id") or ""),
        "loginid": loginid,
        "sender_email": sender_email,
        "subject": subject,
        "recipients": recipients,
        "body_id": args.body_id,
        "body_bytes": body_bytes,
        "attachments": attachments,
        "html_attachments": html_attachments,
        "body_attachment": body_attachment,
        "doc_secu_type": args.doc_secu_type,
    })

    # ── 확인 카드 ─────────────────────────────────────────────────────────
    await post_artifact(thread_id, f"mail::{pending_id}", {
        "mail": {
            "pending_id": pending_id,
            # 어느 본문을 쓴 메일인지 화면이 알아야 한다 — execute_code 가 띄운
            # "메일 본문 미리보기" 카드와 **같은 본문**이면 그쪽을 접는다.
            # 안 그러면 사용자가 같은 HTML 을 두 번 본다.
            "body_id": args.body_id,
            "status": "pending",
            "sender": sender_email,
            "subject": subject,
            "to": to,
            "cc": cc,
            "bcc": bcc,
            "external": external,
            "attachments": [body_attachment, *html_attachments, *attachments],
            "body_html": body_html,
            "body_bytes": body_bytes,
            "doc_secu_type": args.doc_secu_type,
        },
        "summary": f"메일 발송 준비: {subject}",
    })

    return json.dumps({
        "sent": False,
        "status": "pending",
        "pending_id": pending_id,
        "sender": sender_email,
        "subject": subject,
        "to": to, "cc": cc, "bcc": bcc,
        "external_recipients": external,
        "attachments": ([body_attachment["filename"]] + [a["filename"] for a in html_attachments]
                        + [a["filename"] for a in attachments]),
        "body_attached_as_file": True,
        "body_bytes": body_bytes,
        **({"body_note": body_note} if body_note else {}),
        "notice": "메일은 아직 발송되지 않았습니다. 확인 카드를 화면에 띄웠고, "
                  "사용자가 [보내기] 를 눌러야 발송됩니다.",
        "tell_user": "발신자·수신자·제목·첨부를 확인하고 보내달라고 안내하세요. "
                     "이 도구를 다시 호출해도 발송되지 않습니다.",
    }, ensure_ascii=False)


def register(server) -> None:
    server.tool(
        _cancel.cancellable(prepare_mail_mcp),
        name=TOOL_NAME,
        description=TOOL_DESCRIPTION,
        tags={"common", "mail"},
        annotations={
            "title": TOOL_DISPLAY_NAME,
            # 메일을 보내지 않으므로 읽기전용은 아니지만 파괴적이지도 않다 —
            # 발송 대기 한 건을 만들 뿐이고, 그것은 사용자가 눌러야 나간다.
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    )
