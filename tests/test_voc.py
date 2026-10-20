"""VOC — 관리자에게 메일로 보내고, 아무것도 저장하지 않는다(qai_utils/voc.py · POST /api/voc).

    · 내 이름으로: 본인 계정이 발신자, 본문에 이름·아이디
    · 익명: 첫 번째 관리자 계정이 발신자, 본문 어디에도 보낸 사람이 없다
    · 붙여넣은 이미지는 첨부로 간다(형식·장수·크기 검사)
    · 유형·내용 검사, 같은 사람 연속 발송 막기, 받는 사람은 QAI_VOC_ADMINS 로 바꾼다

실행:  python3 tests/test_voc.py
"""

from __future__ import annotations

import base64
import os
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 100).decode()
_USERS = {"tok1": {"id": "u1", "username": "홍길동", "loginid": "gd.hong", "deptname": "품질팀"}}
_sent: list[dict] = []
_state: dict = {}


def _client():
    if "client" in _state:
        _sent.clear()
        _state["voc"]._last_sent.clear()
        return _state["client"]
    try:
        from fastapi import HTTPException
        from fastapi.testclient import TestClient
    except ImportError:                                           # pragma: no cover
        return None
    sys.modules.setdefault("bigdataquery", types.SimpleNamespace(getData=lambda *a, **k: None,
                                                                  login=lambda: None))
    import app_server
    from qai_utils import knox_mail_api, voc

    def fake_current_user(token):
        u = _USERS.get(token or "")
        if not u:
            raise HTTPException(status_code=401, detail="no")
        return dict(u)

    def fake_send(**kw):
        files = [(Path(p).name, Path(p).read_bytes()) for p in (kw.get("attachments") or [])]
        _sent.append({**kw, "files": files})
        return {"result": "success", "mailId": "m1"}

    app_server.current_user = fake_current_user
    knox_mail_api.send_mail = fake_send
    _state.update(client=TestClient(app_server.app), voc=voc)
    return _state["client"]


def _h():
    return {"X-Session-Token": "tok1"}


def test_내_이름으로_보내면_본인이_발신자():
    c = _client()
    if c is None:
        return
    r = c.post("/api/voc", headers=_h(), json={"type": "UI 오류", "title": "버튼이 안 눌려요", "text": "첫 줄\n두 번째 줄",
                                                "images": [{"name": "a.png", "data_url": _PNG}]})
    assert r.status_code == 200, r.text
    m = _sent[-1]
    assert m["user_id"] == "gd.hong" and m["sender_email"] == "gd.hong@samsung.com", m
    assert [x["emailAddress"] for x in m["recipients"]] == ["eunwooo.lee@samsung.com", "jihyunio.ryu@samsung.com"]
    assert m["subject"].startswith("[WAVE VOC][UI 오류] 버튼이 안 눌려요"), m["subject"]
    assert m["subject"] == "[WAVE VOC][UI 오류] 버튼이 안 눌려요", m["subject"]
    assert "홍길동" in m["contents"] and "gd.hong" in m["contents"] and "두 번째 줄" in m["contents"]
    assert m["files"] and m["files"][0][0] == "capture_1.png" and m["files"][0][1].startswith(b"\x89PNG")


def test_익명이면_보낸_사람이_어디에도_없다():
    c = _client()
    if c is None:
        return
    r = c.post("/api/voc", headers=_h(), json={"type": "데이터 추가", "title": "설비 데이터", "text": "설비 데이터 주세요", "anonymous": True})
    assert r.status_code == 200, r.text
    m = _sent[-1]
    assert m["user_id"] == "eunwooo.lee" and m["sender_email"] == "eunwooo.lee@samsung.com", m
    blob = m["subject"] + m["contents"]
    for leak in ("홍길동", "gd.hong", "품질팀", "u1"):
        assert leak not in blob, f"익명인데 '{leak}' 가 메일에 있다"
    assert "익명" in m["contents"]


def test_검사_그리고_연속_발송_막기():
    c = _client()
    if c is None:
        return
    bad = [{"type": "없는 유형", "title": "t", "text": "x"}, {"type": "기타 개선", "title": "t", "text": "   "},
           {"type": "기타 개선", "title": "  ", "text": "x"},
           {"type": "기타 개선", "title": "t", "text": "x", "images": [{"data_url": "data:text/html;base64,PGI+"}]},
           {"type": "기타 개선", "title": "t", "text": "x", "images": [{"data_url": _PNG}] * 6}]
    for body in bad:
        assert c.post("/api/voc", headers=_h(), json=body).status_code == 400, body
    assert not _sent, "잘못된 요청인데 보냈다"
    assert c.post("/api/voc", json={"type": "기타 개선", "title": "t", "text": "x"}).status_code == 401
    assert c.post("/api/voc", headers=_h(), json={"type": "기타 개선", "title": "t", "text": "x"}).status_code == 200
    again = c.post("/api/voc", headers=_h(), json={"type": "기타 개선", "title": "t", "text": "y"})
    assert again.status_code == 400 and "다시" in again.json()["detail"], again.text


def test_받는_사람은_환경변수로_바꾼다():
    from qai_utils import voc
    old = os.environ.get("QAI_VOC_ADMINS")
    try:
        os.environ["QAI_VOC_ADMINS"] = "a.kim, b.lee@samsung.com"
        assert voc.admins() == ["a.kim@samsung.com", "b.lee@samsung.com"]
    finally:
        if old is None:
            os.environ.pop("QAI_VOC_ADMINS", None)
        else:
            os.environ["QAI_VOC_ADMINS"] = old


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
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
