"""위젯(embed) — 허용 사이트, 작은 창 로그인 코드, 상대 사이트 SSO 토큰 로그인(qai_utils/embed.py · app_server).

    · QAI_EMBED_ORIGINS 에 있는 사이트만 /embed 를 iframe 으로 띄운다(frame-ancestors 헤더)
    · 작은 창 로그인: start → (작은 창이 로그인 후) complete → 위젯이 poll 로 한 번만 받는다
    · 상대 사이트 SSO 토큰: 허용 사이트에서만, SSO 검증 응답의 아이디가 다르면 막는다
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qai_utils import embed  # noqa: E402


@pytest.fixture(autouse=True)
def _sites_file(monkeypatch, tmp_path):
    """운영 목록(embed_sites.yaml)에 테스트가 기대지 않게 — 기본은 파일 없음."""
    monkeypatch.setattr(embed, "SITES_FILE", tmp_path / "embed_sites.yaml")
    monkeypatch.setattr(embed, "_sites_cache", {"mtime": None, "sites": []})
    return tmp_path / "embed_sites.yaml"


def test_사이트_목록_파일(monkeypatch, _sites_file):
    monkeypatch.setenv("QAI_EMBED_ORIGINS", "https://old.example.net,https://spc.example.net")
    _sites_file.write_text("sites:\n  - {origin: 'https://SPC.example.net/', id: spc, name: SPC 모니터링}\n"
                           "  - {origin: 'https://【주소】', id: x}\n  - 잘못된 항목\n", encoding="utf-8")
    assert embed.allowed_origins() == ["https://spc.example.net", "https://old.example.net"], "목록과 .env 를 합친다"
    embed.frame_ancestors().encode("latin-1")                    # 응답 헤더에 넣을 수 있어야 한다
    assert embed.site_label("https://spc.example.net") == embed.site_label("spc") == "SPC 모니터링"
    assert embed.site_label("https://old.example.net") == "old.example.net", "이름이 없으면 주소"
    # 깨진 파일로 바뀌어도 마지막 목록을 쓴다
    _sites_file.write_text("sites: [", encoding="utf-8")
    assert embed.is_allowed("https://spc.example.net")


def test_주소_모양을_맞춘다():
    assert embed.normalize_origin("https://Spc.Example.net/path?x=1") == "https://spc.example.net"
    assert embed.normalize_origin("https://spc.example.net:443") == "https://spc.example.net"
    assert embed.normalize_origin("http://10.0.0.5:8080/") == "http://10.0.0.5:8080"
    assert embed.normalize_origin("javascript:alert(1)") == ""
    assert embed.normalize_origin("") == ""


def test_허용_목록이_비면_어디에도_못_띄운다(monkeypatch):
    monkeypatch.delenv("QAI_EMBED_ORIGINS", raising=False)
    assert embed.allowed_origins() == []
    assert embed.frame_ancestors() == "frame-ancestors 'self'"
    assert not embed.is_allowed("https://spc.example.net")


def test_허용_목록(monkeypatch):
    monkeypatch.setenv("QAI_EMBED_ORIGINS", "https://spc.example.net, http://10.0.0.5:8080/,bad")
    assert embed.allowed_origins() == ["https://spc.example.net", "http://10.0.0.5:8080"]
    assert embed.frame_ancestors() == "frame-ancestors 'self' https://spc.example.net http://10.0.0.5:8080"
    assert embed.is_allowed("https://SPC.example.net/anything")
    assert not embed.is_allowed("https://evil.example.net")


def test_작은_창_로그인_코드는_한_번만():
    code = embed.start_login()
    assert embed.poll_login(code) == ("pending", None)
    assert embed.complete_login(code, "sess-1")
    assert not embed.complete_login(code, "sess-2"), "이미 묶인 코드에 다시 묶지 않는다"
    assert embed.poll_login(code) == ("done", "sess-1")
    assert embed.poll_login(code) == ("expired", None), "받아 간 뒤에는 지운다"
    assert embed.poll_login("없는코드") == ("expired", None)


def test_만료된_코드(monkeypatch):
    code = embed.start_login()
    embed._codes[code]["created"] -= embed.LOGIN_CODE_TTL + 1
    assert not embed.complete_login(code, "sess")
    assert embed.poll_login(code) == ("expired", None)


def test_SSO_응답에서_아이디_찾기():
    assert embed.sso_identity({"permission": "Y", "loginid": "gd.kim"}) == "gd.kim"
    assert embed.sso_identity({"data": {"userId": "gd.kim"}}) == "gd.kim"
    assert embed.sso_identity({"permission": "Y"}) == ""


# ── 서버 ─────────────────────────────────────────────────────────────────────

@pytest.fixture()
def client(monkeypatch):
    try:
        from fastapi import HTTPException
        from fastapi.testclient import TestClient
    except ImportError:                                           # pragma: no cover
        pytest.skip("fastapi 없음")
    sys.modules.setdefault("bigdataquery", types.SimpleNamespace(getData=lambda *a, **k: None, login=lambda: None))
    import app_server

    sessions = {"popup-tok": {"id": "u1", "loginid": "gd.kim", "sso_token": "sso-xyz"}}
    created = []

    def fake_current_user(token):
        u = sessions.get(token or "")
        if not u:
            raise HTTPException(status_code=401, detail="no")
        return dict(u)

    def fake_create_session(user_id, sso_token=None):
        t = f"embed-{len(created) + 1}"
        created.append((user_id, sso_token, t))
        return t

    monkeypatch.setattr(app_server, "current_user", fake_current_user)
    monkeypatch.setattr(app_server, "create_session", fake_create_session)
    monkeypatch.setattr(app_server, "delete_session", lambda t: None)
    monkeypatch.setattr(app_server, "upsert_sso_user", lambda **kw: {"id": "u-" + kw["loginid"], **kw})
    monkeypatch.setenv("QAI_EMBED_ORIGINS", "https://spc.example.net")
    c = TestClient(app_server.app)
    c.created = created
    c.app_server = app_server
    return c


def test_작은_창_로그인_흐름(client):
    start = client.post("/api/embed/login/start").json()
    assert start["url"] == f"/?embed_login={start['code']}"
    assert client.get(f"/api/embed/login/poll?code={start['code']}").json() == {"status": "pending"}
    r = client.post("/api/embed/login/complete", json={"code": start["code"], "origin": "https://spc.example.net"},
                    headers={"X-Session-Token": "popup-tok"})
    assert r.status_code == 200
    user_id, sso, tok = client.created[-1]
    assert user_id == "u1" and sso == "sso-xyz", "위젯용 세션을 새로 만들고 SSO 토큰도 이어 받는다"
    assert client.get(f"/api/embed/login/poll?code={start['code']}").json() == {"status": "done", "token": tok}
    assert client.get(f"/api/embed/login/poll?code={start['code']}").json() == {"status": "expired"}


def test_위젯이_연_창이_아니면_완료_못_한다(client):
    """남이 받은 코드를 링크로 보내 누르게 해도 — opener 확인을 못 받은 창(origin 없음·남의 사이트)은 거절."""
    for origin in ("", "https://evil.example.com", "null"):
        start = client.post("/api/embed/login/start").json()
        r = client.post("/api/embed/login/complete", json={"code": start["code"], "origin": origin},
                        headers={"X-Session-Token": "popup-tok"})
        assert r.status_code == 403, origin
        assert client.get(f"/api/embed/login/poll?code={start['code']}").json() == {"status": "pending"}
    assert client.created == [], "거절할 때는 위젯용 세션을 만들지 않는다"


def test_위젯이_직접_연_창은_self(client):
    start = client.post("/api/embed/login/start").json()
    r = client.post("/api/embed/login/complete", json={"code": start["code"], "origin": "self"},
                    headers={"X-Session-Token": "popup-tok"})
    assert r.status_code == 200


def test_코드_발급_상한(client, monkeypatch):
    monkeypatch.setattr(embed, "MAX_PENDING_CODES", 2)
    monkeypatch.setattr(embed, "_codes", {})
    assert client.post("/api/embed/login/start").status_code == 200
    assert client.post("/api/embed/login/start").status_code == 200
    assert client.post("/api/embed/login/start").status_code == 429


def test_로그인_안_된_창은_완료_못_한다(client):
    start = client.post("/api/embed/login/start").json()
    r = client.post("/api/embed/login/complete", json={"code": start["code"]})
    assert r.status_code == 401


def _sso(client, monkeypatch, result, **over):
    monkeypatch.setattr(client.app_server, "_sso_verify_result", lambda t: result)
    body = {"token": "t", "username": "김품질", "loginid": "gd.kim", "sabun": "1", "deptname": "품질",
            "origin": "https://spc.example.net", **over}
    return client.post("/api/embed/sso", json=body)


def test_상대_사이트_SSO_로그인(client, monkeypatch):
    r = _sso(client, monkeypatch, {"permission": "Y", "loginid": "gd.kim"})
    assert r.status_code == 200 and r.json()["token"].startswith("embed-")


def test_허용_안_된_사이트는_막는다(client, monkeypatch):
    r = _sso(client, monkeypatch, {"permission": "Y"}, origin="https://evil.example.net")
    assert r.status_code == 403


def test_권한_없으면_막는다(client, monkeypatch):
    assert _sso(client, monkeypatch, {"permission": "N"}).status_code == 403


def test_SSO_아이디와_다르면_막는다(client, monkeypatch):
    r = _sso(client, monkeypatch, {"permission": "Y", "loginid": "someone.else"})
    assert r.status_code == 403


def test_embed_화면은_허용_사이트_안에서만(client, monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text("<html></html>")
    monkeypatch.setattr(client.app_server, "FRONTEND_DIST_DIR", tmp_path)
    r = client.get("/embed")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == "frame-ancestors 'self' https://spc.example.net"
    assert client.get("/embed.js").status_code == 404, "빌드 파일이 없으면 404"
    (tmp_path / "embed.js").write_text("//")
    assert client.get("/embed.js").headers["content-type"].startswith("application/javascript")


def test_아이디가_없으면_SSO_응답의_아이디를_쓴다(client, monkeypatch):
    r = _sso(client, monkeypatch, {"permission": "Y", "loginid": "gd.kim"}, loginid="", username="", sabun="", deptname="")
    assert r.status_code == 200 and r.json()["user"]["loginid"] == "gd.kim"


def test_아이디를_어디서도_알_수_없으면_400(client, monkeypatch):
    assert _sso(client, monkeypatch, {"permission": "Y"}, loginid="").status_code == 400
