"""qai_prepare_mail 이 **보내지 않는지**, 그리고 나쁜 입력을 어떻게 막는지.

이 테스트가 지키는 것
───────────────────────────────────────────────────────────────────────────────
메일 발송은 되돌릴 수 없다. 그래서 이 툴의 계약은 "잘 보낸다" 가 아니라
**"절대 보내지 않는다"** 이다. 발송은 사용자가 화면에서 눌렀을 때 app_server 만
할 수 있다. 여기서 확인하는 것:

  · 성공 경로에서도 sent=False 이고, Knox API 를 부르지 않는다
  · 발신자를 LLM 인자로 못 정한다 — 로그인 계정(loginid)에서만 온다
  · 실패를 **예외로 던지지 않는다**(던지면 Hermes 가 서버 장애로 세어
    서킷브레이커가 열린다 — tools/__init__.py 상단 참고)
  · 지어낸 result_id / 없는 body_id / 형식이 틀린 주소를 준비 단계에서 막는다
    (발송 버튼을 누른 **뒤에** 실패하면 사용자는 이미 보냈다고 생각한다)
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp_server.tools.common import prepare_mail as pm
from qai_utils.common import RESULT_DIR
from qai_utils.mail_store import load_pending, save_body

REFERENCE_ID = "thread-abc+REF_20260908_000000_TESTTEST"

# 이 테스트 동안 Knox API 가 불리면 곧바로 실패시킨다. "안 보낸다" 는 계약이
# 말뿐이 아니라는 것을 기계가 확인해야 한다.
_SENT: list = []


def _boom(*a, **k):
    _SENT.append((a, k))
    raise AssertionError("prepare 단계에서 Knox API 가 불렸다 — 보내면 안 된다")


def _setup(monkey_owner=None):
    """DB(get_thread_owner)와 카드 전송(post_artifact)을 대신한다.

    ⚠️ qai_store 를 **진짜로 임포트하지 않는다.** 그 모듈은 SQLAlchemy 를 끌어오는데,
       이 저장소의 테스트 스위트는 DB 드라이버 없이 도는 것이 규약이다(다른 테스트
       22개 중 qai_store 를 쓰는 것이 하나도 없다). sys.modules 에 스텁을 꽂아
       `from qai_store import get_thread_owner` 가 이것을 집게 한다.
    """
    import types

    owner = monkey_owner if monkey_owner is not None else {
        "user_id": "u-1", "username": "이은우", "loginid": "eunwooo.lee",
        "sabun": "12345678", "deptname": "품질팀",
    }
    stub = types.ModuleType("qai_store")
    stub.get_thread_owner = lambda tid: owner
    sys.modules["qai_store"] = stub

    posted: list = []

    async def fake_post(thread_id, artifact_id, artifact):
        posted.append((thread_id, artifact_id, artifact))

    pm.post_artifact = fake_post

    import qai_utils.knox_mail_api as knox
    knox.send_mail = _boom
    knox.send_simple_mail = _boom
    return posted


def _make_result(tabs) -> str:
    """qai_result 에 진짜 결과 파일을 하나 만들고 result_id 를 돌려준다."""
    from qai_utils.common import save_result
    return save_result(tabs, node="test_mail")


def _call(**kwargs) -> dict:
    """툴을 부르고 JSON 을 파싱한다. **예외가 나오면 그 자체가 실패다.**"""
    args_fields = {
        "subject": "8월 부적합 현황",
        "body_id": kwargs.pop("body_id", ""),
        "attachments": [], "doc_secu_type": "PERSONAL",
    }
    args_fields.update({k: v for k, v in kwargs.items() if k != "reference_id"})
    args = pm.PrepareMailArgs(**args_fields)
    out = asyncio.run(pm.prepare_mail_mcp(
        args, kwargs.get("reference_id", REFERENCE_ID)))
    assert isinstance(out, str), f"반환은 str 이어야 한다(fastmcp 스키마): {type(out)}"
    return json.loads(out)


# ── 성공 경로 ────────────────────────────────────────────────────────────────

def test_준비만_하고_보내지_않는다():
    _setup()
    body = save_body("<h1>8월 부적합</h1>", title="메일 본문")
    rid = _make_result([{"title": "부적합", "columns": [{"field": "lot", "label": "LOT"}],
                         "rows": [{"lot": "A1"}, {"lot": "A2"}]}])

    res = _call(body_id=body["body_id"],
                attachments=[pm.Attachment(result_id=rid, filename="8월_부적합")])

    assert res["sent"] is False, "prepare 는 절대 보내지 않는다"
    assert res["status"] == "pending"
    assert not _SENT, "Knox API 가 불렸다"
    assert res["pending_id"], "pending_id 가 없다"

    rec = load_pending(res["pending_id"])
    assert rec["status"] == "pending"
    assert rec["user_id"] == "u-1", "발송 권한 검사의 기준이 빠졌다"
    assert rec["sender_email"] == "eunwooo.lee@samsung.com"
    assert rec["attachments"][0]["filename"] == "8월_부적합.xlsx"
    assert rec["attachments"][0]["rows"] == 2


def test_발신자는_로그인계정에서만_온다():
    """LLM 은 발신자를 지정할 수단이 없어야 한다."""
    _setup()
    assert "sender" not in pm.PrepareMailArgs.model_fields, "발신자가 인자로 열려 있다"
    assert "sender_email" not in pm.PrepareMailArgs.model_fields
    assert "from" not in pm.PrepareMailArgs.model_fields

    body = save_body("<p>x</p>")
    res = _call(body_id=body["body_id"])
    assert res["sender"] == "eunwooo.lee@samsung.com"


def test_카드에_본문과_수신자가_실린다():
    posted = _setup()
    body = save_body("<h1>확인용</h1>")
    res = _call(body_id=body["body_id"])

    assert posted, "확인 카드를 안 띄웠다 — 사용자가 볼 방법이 없다"
    mail = posted[-1][2]["mail"]
    assert mail["pending_id"] == res["pending_id"]
    assert mail["body_html"] == "<h1>확인용</h1>", "미리보기 본문이 원문과 다르다"
    assert mail["to"] == ["eunwooo.lee@samsung.com"], "수신자가 본인이 아니다"
    assert not mail["cc"] and not mail["bcc"]
    assert mail["sender"] == "eunwooo.lee@samsung.com"



# ── 지금은 본인에게만 보낸다 ─────────────────────────────────────────────────

def test_수신자_인자가_아예_없다():
    """검증으로 막는 대신 **인자를 없앴다** — 없는 인자는 틀리게 채울 수 없다.

    사내 주소록이 없어서 우리가 볼 수 있는 건 형식뿐이고, LLM 이 그럴듯한 주소를
    지어내면 걸러낼 수단이 없다. 잘못 나간 메일은 되돌릴 수 없으므로 당분간 막는다.
    """
    for field in ("to", "cc", "bcc", "recipients", "recipient"):
        assert field not in pm.PrepareMailArgs.model_fields, \
            f"수신자 인자({field})가 열려 있다 — LLM 이 주소를 지어낼 수 있다"


def test_수신자는_항상_로그인계정_본인이다():
    _setup()
    body = save_body("<p>x</p>")
    res = _call(body_id=body["body_id"])

    assert res["to"] == ["eunwooo.lee@samsung.com"]
    assert res["cc"] == [] and res["bcc"] == []
    rec = load_pending(res["pending_id"])
    assert rec["recipients"] == [
        {"emailAddress": "eunwooo.lee@samsung.com", "recipientType": "TO"}
    ], rec["recipients"]


def test_계정이_다르면_수신자도_따라간다():
    """수신자가 하드코딩이 아니라 로그인 계정에서 나오는지."""
    _setup(monkey_owner={"user_id": "u-9", "loginid": "hong.gildong",
                         "username": "홍길동"})
    body = save_body("<p>x</p>")
    res = _call(body_id=body["body_id"])
    assert res["to"] == ["hong.gildong@samsung.com"]
    assert res["sender"] == "hong.gildong@samsung.com"


def test_발송경로도_본인만_허용한다():
    """준비 쪽만 막으면 부족하다 — 디스크의 대기 파일은 나중에 바뀔 수 있다.

    제한을 풀 때 준비 쪽만 풀고 여기를 잊으면 "준비는 되는데 발송에서 막히는"
    상태가 된다. 두 곳이 함께 있다는 사실 자체를 테스트로 남긴다.
    """
    src = (Path(__file__).resolve().parent.parent / "app_server.py").read_text(
        encoding="utf-8")
    start = src.index("def send_pending_mail")
    body = src[start:src.index("def download_excel", start)]

    assert "본인에게만" in body, "발송 경로에 본인 전용 제한이 없다"
    # 권리를 잡기(claim) **전에** 걸러야 한다. 뒤에 두면 거절된 건이 락만 잡고
    # 남아서, 제한을 푼 뒤에도 그 건은 영영 못 보낸다.
    assert body.index("본인에게만") < body.index("claim_pending("), \
        "본인 검사가 claim_pending 뒤에 있다 — 거절된 건이 락을 잡은 채 남는다"


# ── 막아야 하는 입력 ─────────────────────────────────────────────────────────

def test_없는_body_id_를_막는다():
    _setup()
    res = _call(body_id="mailbody_20200101_000000_deadbeefcafe")
    assert "error" in res and res["sent"] is False
    assert "retry" in res, "LLM 에게 어떻게 고칠지 알려줘야 한다"


def test_경로조작_body_id_를_막는다():
    _setup()
    res = _call(body_id="../../etc/passwd")
    assert "error" in res and res["sent"] is False


def test_지어낸_result_id_를_막는다():
    """발송 버튼을 누른 뒤에 첨부가 없는 걸 알면 이미 늦다."""
    _setup()
    body = save_body("<p>x</p>")
    res = _call(body_id=body["body_id"],
                attachments=[pm.Attachment(result_id="lot_20200101_000000_fake")])
    assert "error" in res and res["sent"] is False




def test_제목_300바이트_초과를_막는다():
    _setup()
    body = save_body("<p>x</p>")
    res = _call(body_id=body["body_id"], subject="가" * 101)   # 303 bytes
    assert "error" in res and res["sent"] is False


def test_본문_1MB_초과를_막는다():
    """API 가 거절할 것을 우리가 먼저 잡는다 — 눌러 봐야 실패하면 늦다."""
    _setup()
    body = save_body("<p>" + "가" * 400_000 + "</p>")     # 1.2MB
    res = _call(body_id=body["body_id"])
    assert "error" in res and res["sent"] is False
    assert "제한" in res["error"]


def test_reference_id_가_없으면_막는다():
    _setup()
    body = save_body("<p>x</p>")
    res = _call(body_id=body["body_id"], reference_id="")
    assert "error" in res and res["sent"] is False


def test_실패는_예외가_아니라_값으로_돌아온다():
    """raise 하면 Hermes 가 서버 장애로 세어 3회에 서킷브레이커가 열린다."""
    _setup()
    for bad in [{"body_id": "없음"}, {"body_id": "../x"},
                {"body_id": "mailbody_1"}]:
        try:
            res = _call(**bad)
        except Exception as e:                                    # noqa: BLE001
            raise AssertionError(f"예외를 던졌다({bad}): {type(e).__name__}: {e}")
        assert res["sent"] is False


def test_발신자를_못_찾으면_막는다():
    """loginid 가 없는 계정이면 준비 자체를 거절한다(엉뚱한 사람으로 나가지 않게)."""
    _setup(monkey_owner={"user_id": "u-2", "loginid": "", "username": "무명"})
    os.environ.pop("KNOX_USER_ID", None)
    body = save_body("<p>x</p>")
    res = _call(body_id=body["body_id"])
    assert "error" in res and res["sent"] is False
    assert "발신자" in res["error"]


# ── env 의 고정 계정이 끼어들지 못하게 ───────────────────────────────────────

def test_KNOX_USER_ID_로_폴백하지_않는다():
    """발신자는 **실제 로그인 사용자**여야 한다. env 의 고정 계정이면 안 된다.

    폴백을 두면 두 경로가 갈린다:
        prepare : chat_threads.loginid 가 비면 → KNOX_USER_ID
        send    : app_users.loginid (폴백 없음)
    둘이 다르면 준비는 되는데 누르면 "본인이 아니다" 로 거절돼 **영영 못 보내는**
    메일이 생긴다. 보낼 사람을 모르면 준비 자체를 거절하는 쪽이 맞다.
    """
    _setup(monkey_owner={"user_id": "u-3", "loginid": "", "username": "무명"})
    os.environ["KNOX_USER_ID"] = "service.account"
    try:
        body = save_body("<p>x</p>")
        res = _call(body_id=body["body_id"])
        assert "error" in res and res["sent"] is False, \
            "env 의 고정 계정으로 발신자를 채웠다"
        assert "service.account" not in json.dumps(res, ensure_ascii=False)
    finally:
        os.environ.pop("KNOX_USER_ID", None)

    # 소스에도 남아 있으면 안 된다 — 나중에 되살아나기 쉬운 종류의 폴백이다.
    src = Path(pm.__file__).read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    assert "KNOX_USER_ID" not in code, "KNOX_USER_ID 폴백이 코드에 남아 있다"


def test_발송할_때_발신자를_명시로_넘긴다():
    """knox_mail_api 의 env 기본값(DEFAULT_USER_ID/DEFAULT_SENDER_EMAIL)에 기대지 않는다.

    send_mail 은 인자가 비면 env 로 떨어진다:
        uid = (user_id or DEFAULT_USER_ID)
        sender_addr = (sender_email or DEFAULT_SENDER_EMAIL or f"{uid}@samsung.com")
    호출부에서 두 인자를 빠뜨리면 **모두 같은 고정 계정으로** 나가는데, 조용히
    그렇게 되므로 눈으로는 안 보인다. 호출부가 항상 명시하는지 여기서 지킨다.
    """
    src = (Path(__file__).resolve().parent.parent / "app_server.py").read_text(
        encoding="utf-8")
    start = src.index("result = send_mail(")
    call = src[start:src.index(")", src.index("attachments=", start))]

    assert "user_id=loginid" in call, "user_id 를 안 넘겨 env 계정으로 나간다"
    assert "sender_email=f\"{loginid}@samsung.com\"" in call, \
        "sender_email 을 안 넘겨 env 계정으로 나간다"


# ── 두 번 나가지 않는가 ──────────────────────────────────────────────────────

def test_동시에_눌러도_한_번만_나간다():
    """탭 두 개에서 거의 동시에 누르는 상황.

    status 검사만으로는 못 막는다 — 검사와 발송 사이에 틈이 있어서 둘 다 "아직
    pending" 을 보고 둘 다 보낸다. 같은 메일이 두 번 나가면 되돌릴 수 없다.
    """
    import threading

    from qai_utils.mail_store import claim_pending, save_pending

    pid = save_pending({"thread_id": "t", "user_id": "u", "subject": "s",
                        "recipients": [], "body_id": "b", "attachments": []})

    won: list = []
    barrier = threading.Barrier(8)

    def race():
        barrier.wait()          # 8개가 같은 순간에 출발하게 맞춘다
        if claim_pending(pid):
            won.append(1)

    threads = [threading.Thread(target=race) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(won) == 1, f"발송 권리를 {len(won)}개가 가져갔다 — 두 번 나간다"


def test_서버가_거절하면_다시_시도할_수_있다():
    """나가지 않은 것이 확실한 실패는 재시도를 막지 않는다."""
    from qai_utils.mail_store import claim_pending, release_pending, save_pending

    pid = save_pending({"thread_id": "t", "user_id": "u", "subject": "s",
                        "recipients": [], "body_id": "b", "attachments": []})
    assert claim_pending(pid)
    assert not claim_pending(pid), "두 번째가 통과했다"

    release_pending(pid)
    assert claim_pending(pid), "돌려준 뒤에도 재시도가 막혔다"

    release_pending(pid)
    release_pending(pid)        # 두 번 돌려줘도 터지지 않는다


def test_전송여부가_불명하면_권리를_안_돌려준다():
    """연결이 끊긴 뒤에는 풀어 주면 안 된다 — 코드가 그렇게 돼 있는지 본다.

    실제 네트워크 실패를 테스트에서 만들 수 없으므로, 발송 경로의 예외 처리에서
    '전송 여부 불명' 분기가 release 를 부르지 않는 것을 소스로 확인한다.
    """
    src = (Path(__file__).resolve().parent.parent / "app_server.py").read_text(
        encoding="utf-8")
    start = src.index("def send_pending_mail")
    end = src.index("def download_excel", start)
    body = src[start:end]

    # `except Exception as e:` **블록 안**만 떼어 낸다. 뒤 구간을 통째로 보면
    # 다음 블록(서버가 거절한 경로)의 release 까지 딸려 들어와 판정이 뒤집힌다.
    lines = body.splitlines()
    i = max(n for n, ln in enumerate(lines)
            if ln.strip() == "except Exception as e:")
    block = []
    for ln in lines[i + 1:]:
        # 들여쓰기가 블록 밖으로 나오면 끝이다(빈 줄은 건너뛴다).
        if ln.strip() and not ln.startswith(" " * 8):
            break
        block.append(ln)
    block_src = "\n".join(block)

    assert block_src.strip(), "except Exception 블록을 못 찾았다 — 테스트를 고칠 것"
    assert "release_pending" not in block_src, \
        "전송 여부가 불명한 실패에서 발송 권리를 돌려주고 있다 — 두 번 나갈 수 있다"
    # 반대로, 서버가 응답으로 거절한 경로에는 있어야 한다.
    assert "release_pending" in body, "거절 시 재시도를 아예 못 하게 막고 있다"



# ── 본문 HTML 은 항상 첨부로도 붙는다 ────────────────────────────────────────

def test_카드와_대기건에_본문_첨부가_실린다():
    """사용자가 [보내기] 를 누르기 전에 무엇이 붙는지 카드에서 보여야 한다."""
    posted = _setup()
    body = save_body("<h1>8월</h1>")
    rid = _make_result([{"title": "부적합", "columns": [{"field": "lot", "label": "LOT"}],
                         "rows": [{"lot": "A1"}]}])
    res = _call(subject="8월 부적합: 현황/요약", body_id=body["body_id"],
                attachments=[pm.Attachment(result_id=rid, filename="8월_부적합")])

    card = posted[-1][2]["mail"]["attachments"]
    assert card[0] == {"filename": "8월 부적합_ 현황_요약.html", "kind": "body"}, card[0]
    assert card[1]["filename"] == "8월_부적합.xlsx", "표 첨부가 밀려났다"
    assert res["attachments"] == ["8월 부적합_ 현황_요약.html", "8월_부적합.xlsx"]

    rec = load_pending(res["pending_id"])
    assert rec["body_attachment"]["filename"] == "8월 부적합_ 현황_요약.html"
    assert [a["filename"] for a in rec["attachments"]] == ["8월_부적합.xlsx"], \
        "대기 건의 attachments 는 result_id 만 담아야 한다 — 발송 경로가 result_id 로 읽는다"


def test_첨부할_표가_없어도_본문은_붙는다():
    posted = _setup()
    body = save_body("<p>x</p>")
    res = _call(body_id=body["body_id"])
    assert [a.get("kind") for a in posted[-1][2]["mail"]["attachments"]] == ["body"]
    assert res["attachments"] == ["8월 부적합 현황.html"]


def test_본문_첨부는_혼자_열어도_한글이_안_깨진다():
    from qai_utils.mail_store import body_as_attachment

    frag = body_as_attachment("<div>불량률 3.2%</div>", title="8월 <요약>").decode("utf-8")
    assert frag.lower().startswith("<!doctype html>") and '<meta charset="utf-8">' in frag
    assert "<title>8월 &lt;요약&gt;</title>" in frag and "<div>불량률 3.2%</div>" in frag

    no_meta = body_as_attachment("<html><head><title>t</title></head><body>가</body></html>")
    assert no_meta.decode("utf-8").startswith('<html><head><meta charset="utf-8"><title>')

    no_head = body_as_attachment("<html><body>가</body></html>").decode("utf-8")
    assert no_head.startswith('<html><head><meta charset="utf-8"></head><body>')

    kept = '<html><head><meta charset="euc-kr"></head><body>가</body></html>'
    assert body_as_attachment(kept).decode("utf-8") == kept, "작성자가 정한 문서를 바꿨다"


def test_본문_첨부_파일명이_안전하다():
    from qai_utils.mail_store import body_attachment_name

    assert body_attachment_name('a/b\\c:d*e?"f<g>h|i') == "a_b_c_d_e__f_g_h_i.html"
    assert body_attachment_name("") == "메일본문.html"
    assert body_attachment_name("...") == "메일본문.html"
    assert len(body_attachment_name("가" * 300)) == 80 + len(".html")


def _run_send(record: dict) -> list:
    """app_server 의 send_pending_mail 을 **소스 그대로** 떼어 돌린다.

    app_server 는 SQLAlchemy 등을 끌어와 이 환경에서 import 할 수 없다. 발송은
    가짜 send_mail 이 받아, 그 순간 첨부 파일의 (이름, 바이트) 를 기록한다 —
    임시 폴더는 발송이 끝나면 지워지므로 호출 안에서 읽어야 한다.
    """
    import ast
    from typing import Optional

    from fastapi import Header, HTTPException
    from fastapi.responses import JSONResponse

    import qai_utils.knox_mail_api as knox
    from qai_utils.common import RESULT_DIR
    from qai_utils.mail_store import save_pending

    app = Path(__file__).resolve().parent.parent / "app_server.py"
    tree = ast.parse(app.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body
              if isinstance(n, ast.FunctionDef) and n.name == "send_pending_mail")
    fn.decorator_list = []

    sent: list = []

    def fake_send(**kw):
        sent.append([(Path(p).name, Path(p).read_bytes()) for p in kw["attachments"]])
        return {"result": "success", "mailId": "m-1"}

    def read_tabs(path):
        return json.loads(Path(path).read_text(encoding="utf-8")).get("tabs") or []

    ns = {
        "Optional": Optional, "Header": Header, "HTTPException": HTTPException,
        "JSONResponse": JSONResponse, "json": json, "print": lambda *a, **k: None,
        "current_user": lambda t: {"id": "u-1", "loginid": "eunwooo.lee"},
        "utc_now": lambda: "2026-10-06T00:00:00Z",
        "_result_path": lambda rid: RESULT_DIR / f"{rid}.json",
        "_read_tabs": read_tabs,
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(app), "exec"), ns)

    saved = knox.send_mail
    knox.send_mail = fake_send
    try:
        pid = save_pending({"status": "pending", "user_id": "u-1",
                            "recipients": [{"emailAddress": "eunwooo.lee@samsung.com",
                                            "recipientType": "TO"}],
                            **record})
        ns["send_pending_mail"](pid, "session-token")
    finally:
        knox.send_mail = saved
    assert len(sent) == 1, "한 번 나가야 한다"
    return sent[0]


def test_발송할_때_본문이_첫_첨부로_붙는다():
    try:
        import fastapi  # noqa: F401
    except ImportError:
        print("        (fastapi 없음 — 건너뜀)")
        return
    body = save_body("<div>8월 불량률</div>")
    rid = _make_result([{"title": "부적합", "columns": [{"field": "lot", "label": "LOT"}],
                         "rows": [{"lot": "A1"}]}])
    files = _run_send({
        "subject": "8월 현황", "body_id": body["body_id"],
        "body_attachment": {"filename": "8월 현황.html", "kind": "body"},
        "attachments": [{"result_id": rid, "filename": "부적합.xlsx"}],
    })
    assert [n for n, _ in files] == ["8월 현황.html", "부적합.xlsx"], files
    html = files[0][1].decode("utf-8")
    assert "<div>8월 불량률</div>" in html and 'charset="utf-8"' in html


def test_예전에_준비된_건도_본문이_붙는다():
    """이 기능 전에 준비된 대기 건(body_attachment 없음)도 제목에서 이름을 만들어 붙인다."""
    try:
        import fastapi  # noqa: F401
    except ImportError:
        print("        (fastapi 없음 — 건너뜀)")
        return
    body = save_body("<p>예전 건</p>")
    files = _run_send({"subject": "예전/건", "body_id": body["body_id"], "attachments": []})
    assert [n for n, _ in files] == ["예전_건.html"], files


# ── HTML 파일 첨부(대시보드 등) ───────────────────────────────────────────────

THREAD = REFERENCE_ID.split("+")[0]


def test_대시보드_HTML_을_본문과_따로_첨부한다():
    """본문은 짧은 요약, 대시보드는 HTML 파일 그대로 — 카드·대기건·응답에 다 실린다."""
    posted = _setup()
    body = save_body("<p>요약</p>", title="요약", thread_id=THREAD)
    dash = save_body("<html><body><div class=grid>대시보드</div></body></html>",
                     title="FB_MTS_Scoring_대시보드_20261116", thread_id=THREAD)
    res = _call(subject="FB-MTS 주간", body_id=body["body_id"],
                html_attachments=[pm.HtmlAttachment(body_id=dash["body_id"])])
    assert res.get("status") == "pending", res
    assert res["attachments"] == ["FB-MTS 주간.html", "FB_MTS_Scoring_대시보드_20261116.html"], res
    card = posted[-1][2]["mail"]["attachments"]
    assert [c.get("kind") for c in card] == ["body", "html"], card
    rec = load_pending(res["pending_id"])
    assert rec["html_attachments"][0]["body_id"] == dash["body_id"]
    assert rec["attachments"] == [], "표 첨부 목록에 HTML 이 섞이면 발송 경로가 result_id 로 읽다 터진다"


def test_다른_대화의_HTML_은_첨부하지_않는다():
    _setup()
    body = save_body("<p>요약</p>", thread_id=THREAD)
    other = save_body("<p>남의 것</p>", title="남의", thread_id="thread-other")
    res = _call(body_id=body["body_id"],
                html_attachments=[pm.HtmlAttachment(body_id=other["body_id"])])
    assert res.get("error") and "찾지 못했습니다" in res["error"], res


def test_본문을_HTML_첨부에_또_넣으면_한_번만_붙는다():
    _setup()
    body = save_body("<p>요약</p>", title="요약", thread_id=THREAD)
    res = _call(subject="주간", body_id=body["body_id"],
                html_attachments=[pm.HtmlAttachment(body_id=body["body_id"])])
    assert res["attachments"] == ["주간.html"], res


def test_HTML_첨부_이름이_본문과_겹치면_피한다():
    _setup()
    body = save_body("<p>요약</p>", thread_id=THREAD)
    dash = save_body("<div>d</div>", title="주간", thread_id=THREAD)
    res = _call(subject="주간", body_id=body["body_id"],
                html_attachments=[pm.HtmlAttachment(body_id=dash["body_id"])])
    assert res["attachments"] == ["주간.html", "주간_2.html"], res


def test_본문_첨부_이름을_따로_정할_수_있다():
    _setup()
    body = save_body("<p>요약</p>", thread_id=THREAD)
    dash = save_body("<div>d</div>", title="x", thread_id=THREAD)
    res = _call(subject="FB-MTS Scoring 대시보드 (금주 11/16~11/22)", body_id=body["body_id"],
                body_filename="FB-MTS_메일본문_20261116.html",
                html_attachments=[pm.HtmlAttachment(body_id=dash["body_id"],
                                                    filename="FB-MTS_대시보드_20261116")])
    assert res["attachments"] == ["FB-MTS_메일본문_20261116.html", "FB-MTS_대시보드_20261116.html"], res
    rec = load_pending(res["pending_id"])
    assert rec["body_attachment"]["filename"] == "FB-MTS_메일본문_20261116.html"


def test_발송할_때_HTML_첨부가_그대로_붙는다():
    try:
        import fastapi  # noqa: F401
    except ImportError:
        print("        (fastapi 없음 — 건너뜀)")
        return
    body = save_body("<p>요약</p>")
    dash = save_body("<html><head><style>.g{display:grid}</style></head><body>대시</body></html>")
    files = _run_send({
        "subject": "주간", "body_id": body["body_id"],
        "body_attachment": {"filename": "주간.html", "kind": "body"},
        "html_attachments": [{"body_id": dash["body_id"], "filename": "대시보드.html", "kind": "html"}],
        "attachments": [],
    })
    assert [n for n, _ in files] == ["주간.html", "대시보드.html"], files
    out = files[1][1].decode("utf-8")
    assert ".g{display:grid}" in out and "대시" in out and 'charset="utf-8"' in out


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:                                    # noqa: BLE001
            failed += 1
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
