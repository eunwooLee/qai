"""스킬북 API — 공용은 읽기만, 개인은 본인 것만, 초안 [저장] 이 스킬을 만드는 유일한 길.

  · 개인 스킬 조회·수정·삭제·AI 수정은 남의 id 면 404 (403 으로 구분하지 않는다)
  · 초안 저장은 본인 초안만, 두 번 눌러도 하나
  · 공용 스킬은 목록에 있는 이름만 연다(../ 로 파일을 못 고른다), 고치는 경로가 없다
  · AI 수정은 저장하지 않는다

앱 DB 는 SQLite, 로그인은 토큰→사용자 가짜 표로 바꿔 끼운다. SQLAlchemy·FastAPI 가
없으면 건너뛴다.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import sqlalchemy
    from sqlalchemy import create_engine, text
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
except ImportError:                                               # pragma: no cover
    sqlalchemy = None

_DDL = [
    """CREATE TABLE personal_skills (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL, loginid TEXT NOT NULL DEFAULT '',
        name TEXT NOT NULL, description TEXT NOT NULL, body TEXT NOT NULL,
        folder TEXT NOT NULL DEFAULT '', source_thread_id TEXT, source_shared_id TEXT,
        site_origin TEXT NOT NULL DEFAULT '', site_only INT NOT NULL DEFAULT 0,
        source_synced_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE (user_id, name))""",
    """CREATE TABLE personal_skill_folders (
        user_id TEXT NOT NULL, path TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY (user_id, path))""",
    """CREATE TABLE shared_skills (
        id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL, source_skill_id TEXT,
        name TEXT NOT NULL, description TEXT NOT NULL, body TEXT NOT NULL,
        author_name TEXT NOT NULL DEFAULT '', author_dept TEXT NOT NULL DEFAULT '',
        author_is_nickname INT NOT NULL DEFAULT 0, owner_loginid TEXT NOT NULL DEFAULT '',
        import_count INT NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE (owner_user_id, source_skill_id))""",
    """CREATE TABLE skill_nicknames (
        user_id TEXT PRIMARY KEY, nickname TEXT NOT NULL UNIQUE, updated_at TEXT NOT NULL)""",
    """CREATE TABLE shared_skill_imports (
        shared_id TEXT NOT NULL, user_id TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY (shared_id, user_id))""",
    """CREATE TABLE shared_skill_likes (
        shared_id TEXT NOT NULL, user_id TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY (shared_id, user_id))""",
    """CREATE TABLE personal_skill_drafts (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL, thread_id TEXT, skill_id TEXT,
        name TEXT NOT NULL, description TEXT NOT NULL, body TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', saved_skill_id TEXT,
        site_origin TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, decided_at TEXT)""",
]

_USERS = {"tok1": {"id": "u1", "loginid": "kim.a", "username": "김가", "deptname": "품질1"},
          "tok2": {"id": "u2", "loginid": "lee.b", "username": "이나", "deptname": "품질2"}}
_state: dict = {}


def _client():
    if "client" in _state:
        with _state["engine"].begin() as conn:
            conn.execute(text("DELETE FROM personal_skills"))
            conn.execute(text("DELETE FROM personal_skill_drafts"))
            conn.execute(text("DELETE FROM personal_skill_folders"))
            conn.execute(text("DELETE FROM shared_skills"))
            conn.execute(text("DELETE FROM shared_skill_likes"))
            conn.execute(text("DELETE FROM shared_skill_imports"))
            conn.execute(text("DELETE FROM skill_nicknames"))
        return _state["client"], _state["store"]
    engine = create_engine("sqlite://", future=True, connect_args={"check_same_thread": False},
                           poolclass=sqlalchemy.pool.StaticPool)
    with engine.begin() as conn:
        for stmt in _DDL:
            conn.execute(text(stmt))
    fake_db = types.ModuleType("db_connect")
    fake_db.get_engine_eve = lambda: engine
    fake_db.get_engine_adam = lambda: engine
    sys.modules["db_connect"] = fake_db
    sys.modules.setdefault("bigdataquery", types.ModuleType("bigdataquery"))
    for m in ("qai_store", "app_server"):
        sys.modules.pop(m, None)
    import app_server
    import qai_store

    def fake_current_user(token):
        u = _USERS.get(token or "")
        if not u:
            raise HTTPException(status_code=401, detail="no")
        return dict(u)
    app_server.current_user = fake_current_user
    # 공용 스킬은 임시 폴더로 — 실제 폴더 내용(PC 마다 다르다)에 테스트가 기대지 않게.
    # 두 곳을 흉내 낸다: HERMES_HOME/skills(우리 스킬 + Hermes 내장) · 플러그인 skills.
    import tempfile
    import qai_utils.skillbook as sb
    root = Path(tempfile.mkdtemp(prefix="pub_skills_"))
    home, plug = root / "home_skills", root / "plugin_skills"

    def _skill(base, name, desc, body="## Procedure\n1. a\n", folder=None):
        d = base / (folder or name)
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}",
                                    encoding="utf-8")
    _skill(home, "sample-skill", "시험용 공용 스킬")
    _skill(home, "hermes-agent", "Hermes 내장 스킬")              # .bundled_manifest 에 있다
    _skill(home, "hub-skill", "허브에서 깐 스킬")                  # .hub/lock.json 에 있다
    _skill(home, "old", "보관된 스킬", folder=".archive/old")
    _skill(home / "category", "nested-skill", "분류 폴더 아래 스킬")
    (home / ".bundled_manifest").write_text("hermes-agent:abc123\n", encoding="utf-8")
    (home / ".hub").mkdir()
    (home / ".hub" / "lock.json").write_text('{"installed": {"hub-skill": {}}}', encoding="utf-8")
    _skill(plug, "gen-skill", "플러그인 스킬 — 스킬북에는 안 나와야 한다")
    # 숨김 두 가지: 머리말 skillbook: hidden / config.yaml skills.disabled
    d = home / "hidden-one"
    d.mkdir()
    (d / "SKILL.md").write_text("---\nname: hidden-one\ndescription: 숨김\nskillbook: hidden\n---\n\nx",
                                encoding="utf-8")
    _skill(home, "off-one", "꺼진 스킬")
    sb.disabled_skill_names = lambda: {"off-one"}
    sb.public_skill_dirs = lambda: [home]   # 운영과 같게 HERMES_HOME/skills 하나
    client = TestClient(app_server.app)        # with 블록 없이 — 기동 훅(init_db 등)을 안 돌린다
    _state.update(client=client, store=qai_store, engine=engine, app=app_server)
    return client, qai_store


def _h(tok):
    return {"X-Session-Token": tok}


def _skip():
    if sqlalchemy is None:
        print("  skip  SQLAlchemy/FastAPI 없음")
        return True
    return False


def test_목록은_공용과_내_것만():
    if _skip():
        return
    c, s = _client()
    s.create_personal_skill("u1", name="내 것", description="d", body="b")
    s.create_personal_skill("u2", name="남의 것", description="d", body="b")
    r = c.get("/api/skills", headers=_h("tok1"))
    assert r.status_code == 200, r.text
    data = r.json()
    assert [x["name"] for x in data["personal"]] == ["내 것"], data["personal"]
    pub = {x["name"]: x["description"] for x in data["public"]}
    assert sorted(pub) == ["nested-skill", "sample-skill"], \
        f"내장·허브·보관·숨김·꺼진 스킬이 섞였거나 빠졌다: {sorted(pub)}"
    cats = {x["name"]: x["category"] for x in data["public"]}
    assert cats == {"nested-skill": "category", "sample-skill": ""}, \
        f"분류 폴더가 화면 폴더로 안 넘어온다: {cats}"
    assert "public_categories" in data
    assert c.get("/api/skills").status_code == 401, "로그인 없이 열린다"


def test_남의_개인_스킬은_404():
    if _skip():
        return
    c, s = _client()
    other = s.create_personal_skill("u2", name="남의 것", description="d", body="비밀")
    sid = other["id"]
    assert c.get(f"/api/skills/personal/{sid}", headers=_h("tok1")).status_code == 404
    r = c.put(f"/api/skills/personal/{sid}", headers=_h("tok1"),
              json={"name": "뺏기", "description": "d", "body": "x"})
    assert r.status_code == 404
    assert c.delete(f"/api/skills/personal/{sid}", headers=_h("tok1")).status_code == 404
    r = c.post(f"/api/skills/personal/{sid}/revise", headers=_h("tok1"), json={"instruction": "x"})
    assert r.status_code == 404
    assert s.get_personal_skill("u2", sid)["body"] == "비밀", "남의 스킬이 바뀌었다"


def test_내_스킬_수정_삭제():
    if _skip():
        return
    c, s = _client()
    mine = s.create_personal_skill("u1", name="A", description="d", body="v1")
    s.create_personal_skill("u1", name="B", description="d", body="b")
    r = c.put(f"/api/skills/personal/{mine['id']}", headers=_h("tok1"),
              json={"name": "A2", "description": "d2", "body": "v2"})
    assert r.status_code == 200 and r.json()["skill"]["body"] == "v2", r.text
    r = c.put(f"/api/skills/personal/{mine['id']}", headers=_h("tok1"),
              json={"name": "A2", "description": "d2", "body": "v2", "folder": "계측"})
    assert r.json()["skill"]["folder"] == "계측", r.text
    assert c.get("/api/skills", headers=_h("tok1")).json()["personal"][0]["folder"] in ("계측", ""), "목록에 폴더가 없다"
    r = c.put(f"/api/skills/personal/{mine['id']}", headers=_h("tok1"),
              json={"name": "A2", "description": "d2", "body": "v2", "folder": "a/b/c"})
    assert r.status_code == 400, "세 단계 폴더가 통과했다"
    r = c.put(f"/api/skills/personal/{mine['id']}", headers=_h("tok1"),
              json={"name": "B", "description": "d", "body": "v"})
    assert r.status_code == 400 and "이미" in r.json()["detail"], r.text
    assert c.delete(f"/api/skills/personal/{mine['id']}", headers=_h("tok1")).status_code == 200
    assert s.get_personal_skill("u1", mine["id"]) is None


def test_새_스킬을_직접_쓴다():
    if _skip():
        return
    c, s = _client()
    r = c.post("/api/skills/personal", headers=_h("tok1"),
               json={"name": "주간 정리", "description": "주간 부적합 정리", "body": "# 절차", "folder": "계측"})
    assert r.status_code == 200, r.text
    got = r.json()["skill"]
    assert got["folder"] == "계측" and s.get_personal_skill("u1", got["id"])["body"] == "# 절차"
    assert s.get_personal_skill("u2", got["id"]) is None, "남에게 보인다"
    dup = c.post("/api/skills/personal", headers=_h("tok1"),
                 json={"name": "주간 정리", "description": "d", "body": "b"})
    assert dup.status_code == 400 and "이미" in dup.json()["detail"], dup.text
    empty = c.post("/api/skills/personal", headers=_h("tok1"), json={"name": "x", "description": "", "body": "b"})
    assert empty.status_code in (400, 422), "빈 설명이 통과했다"
    assert c.post("/api/skills/personal", json={"name": "y", "description": "d", "body": "b"}).status_code == 401


def test_초안_저장은_본인만_한_번():
    if _skip():
        return
    c, s = _client()
    d = s.create_skill_draft("u1", name="새 절차", description="d", body="b", thread_id="t1")
    assert c.post(f"/api/skills/drafts/{d['id']}/save", headers=_h("tok2"), json={}).status_code == 404
    r = c.post(f"/api/skills/drafts/{d['id']}/save", headers=_h("tok1"), json={"name": "고친 이름"})
    assert r.status_code == 200 and r.json()["skill"]["name"] == "고친 이름", r.text
    r2 = c.post(f"/api/skills/drafts/{d['id']}/save", headers=_h("tok1"), json={})
    assert r2.status_code == 200 and len(s.list_personal_skills("u1")) == 1, "두 번 눌러 두 개가 생겼다"
    st = c.get(f"/api/skills/drafts/{d['id']}", headers=_h("tok1")).json()["draft"]
    assert st["status"] == "saved" and st["saved_skill_id"] == r.json()["skill"]["id"]

    d2 = s.create_skill_draft("u1", name="버릴 것", description="d", body="b")
    assert c.post(f"/api/skills/drafts/{d2['id']}/discard", headers=_h("tok1")).json()["status"] == "discarded"
    assert c.post(f"/api/skills/drafts/{d2['id']}/save", headers=_h("tok1"), json={}).status_code == 409


def test_폴더_API():
    if _skip():
        return
    c, s = _client()
    mine = s.create_personal_skill("u1", name="A", description="d", body="b")
    r = c.post("/api/skills/folders", headers=_h("tok1"), json={"path": "계측"})
    assert r.status_code == 200 and r.json()["folders"] == ["계측"], r.text
    assert c.post("/api/skills/folders", headers=_h("tok1"), json={"path": "계측"}).status_code == 400
    r = c.patch(f"/api/skills/personal/{mine['id']}/folder", headers=_h("tok1"), json={"path": "계측"})
    assert r.json()["skill"]["folder"] == "계측", r.text
    assert c.patch(f"/api/skills/personal/{mine['id']}/folder", headers=_h("tok2"),
                   json={"path": ""}).status_code == 404, "남의 스킬을 옮겼다"
    r = c.patch("/api/skills/folders", headers=_h("tok1"), json={"path": "계측", "new_path": "측정"})
    assert r.json()["personal"][0]["folder"] == "측정", r.text
    assert c.get("/api/skills", headers=_h("tok1")).json()["personal_folders"] == ["측정"]
    r = c.delete("/api/skills/folders", headers=_h("tok1"), params={"path": "측정"})
    assert r.json()["moved"] == 1 and r.json()["personal"][0]["folder"] == "", r.text
    assert c.get("/api/skills", headers=_h("tok2")).json()["personal_folders"] == []


def test_공유_API():
    if _skip():
        return
    c, s = _client()
    mine = s.create_personal_skill("u1", name="CD 점검", description="d", body="v1")
    # 닉네임으로 공유
    r = c.post("/api/skills/shared", headers=_h("tok1"), json={"skill_id": mine["id"], "nickname": "익명고수"})
    assert r.status_code == 200, r.text
    sid = r.json()["skill"]["id"]
    assert c.post("/api/skills/shared", headers=_h("tok2"), json={"skill_id": mine["id"]}).status_code == 400
    lst = c.get("/api/skills/shared", headers=_h("tok2")).json()
    item = lst["shared"][0]
    assert item["author_name"] == "익명고수" and item["author_is_nickname"] and not item["mine"]
    blob = r.text + c.get(f"/api/skills/shared/{sid}", headers=_h("tok2")).text + str(lst)
    for leak in ("kim.a", "김가", "품질1", "u1"):
        assert leak not in blob, f"닉네임 공유에서 {leak!r} 가 새어 나갔다"
    assert c.get("/api/skills/shared", headers=_h("tok1")).json()["my_nickname"] == "익명고수"
    assert c.get("/api/skills", headers=_h("tok1")).json()["my_shares"] == {mine["id"]: sid}

    # 좋아요 · 가져오기 · 다운로드
    assert c.post(f"/api/skills/shared/{sid}/like", headers=_h("tok2")).json() == {"liked": True, "likes": 1}
    assert c.post(f"/api/skills/shared/{sid}/like", headers=_h("tok1")).status_code == 400
    got = c.post(f"/api/skills/shared/{sid}/import", headers=_h("tok2")).json()["skill"]
    assert got["body"] == "v1" and s.get_personal_skill("u2", got["id"]) is not None
    assert c.post(f"/api/skills/shared/{sid}/import", headers=_h("tok2")).status_code == 400, "또 가져왔다"
    more = c.post(f"/api/skills/shared/{sid}/import", json={"as_copy": True}, headers=_h("tok2"))
    assert more.status_code == 200 and more.json()["skill"]["id"] != got["id"], more.text
    assert c.get(f"/api/skills/shared/{sid}", headers=_h("tok2")).json()["skill"]["my_copy"]
    assert c.post(f"/api/skills/shared/{sid}/sync", headers=_h("tok2")).status_code == 200
    assert c.post(f"/api/skills/shared/{sid}/sync", headers=_h("tok1")).status_code == 404
    d = c.get(f"/api/skills/shared/{sid}/download", headers=_h("tok2"))
    assert d.status_code == 200 and d.text.startswith("---\nname:") and "v1" in d.text
    assert "attachment" in d.headers["content-disposition"] and "kim.a" not in d.text

    # 업데이트·취소는 주인만
    s.update_personal_skill("u1", mine["id"], name="CD 점검", description="d", body="v2")
    assert c.put(f"/api/skills/shared/{sid}", headers=_h("tok2")).status_code == 404
    assert c.put(f"/api/skills/shared/{sid}", headers=_h("tok1")).json()["skill"]["body"] == "v2"
    assert c.put("/api/skills/nickname", headers=_h("tok2"), json={"nickname": "익명고수"}).status_code == 400
    assert c.delete(f"/api/skills/shared/{sid}", headers=_h("tok2")).status_code == 404
    assert c.delete(f"/api/skills/shared/{sid}", headers=_h("tok1")).status_code == 200
    assert c.get(f"/api/skills/shared/{sid}", headers=_h("tok2")).status_code == 404


def test_공용_스킬은_읽기만():
    if _skip():
        return
    c, _ = _client()
    r = c.get("/api/skills/public/sample-skill", headers=_h("tok1"))
    assert r.status_code == 200 and "## Procedure" in r.json()["skill"]["body"], r.text
    assert "---" not in r.json()["skill"]["body"][:5], "머리말이 본문에 섞였다"
    for bad in ("..%2F..%2FAGENTS.md", "../../AGENTS", "nope"):
        assert c.get(f"/api/skills/public/{bad}", headers=_h("tok1")).status_code == 404, bad
    app = _state["app"].app
    writes = [r for r in app.routes if str(getattr(r, "path", "")).startswith("/api/skills/public")
              and getattr(r, "methods", set()) - {"GET", "HEAD"}]
    assert not writes, f"공용 스킬을 고치는 경로가 있다: {[r.path for r in writes]}"


def test_AI_수정은_저장하지_않는다():
    if _skip():
        return
    c, s = _client()
    mine = s.create_personal_skill("u1", name="A", description="d", body="v1")
    import qai_utils.skillbook as sb
    seen = {}

    async def fake_revise(skill, instruction, model=None):
        seen.update(skill=skill, instruction=instruction, model=model)
        return {"name": skill["name"], "description": skill["description"],
                "body": skill["body"] + "\n## 주의\n- 추가", "summary": "주의 추가"}
    orig = sb.revise_skill
    sb.revise_skill = fake_revise
    try:
        r = c.post(f"/api/skills/personal/{mine['id']}/revise", headers=_h("tok1"),
                   json={"instruction": "주의 추가", "body": "편집 중인 본문", "model": "GaussO4.1"})
    finally:
        sb.revise_skill = orig
    assert r.status_code == 200, r.text
    assert seen["skill"]["body"] == "편집 중인 본문", "화면의 편집본이 아니라 저장본을 고쳤다"
    assert seen["model"] == "GaussO4.1", "화면에서 고른 모델로 고치지 않는다"
    assert "주의" in r.json()["draft"]["body"]
    assert s.get_personal_skill("u1", mine["id"])["body"] == "v1", "AI 수정이 바로 저장됐다"
    r = c.post(f"/api/skills/personal/{mine['id']}/revise", headers=_h("tok1"), json={"instruction": " "})
    assert r.status_code == 400


def test_AI_답_읽기():
    from qai_utils.skillbook import _extract_json
    assert _extract_json('```json\n{"name": "a", "body": "b"}\n```')["name"] == "a"
    assert _extract_json('고쳤습니다 {"name": "a"} 끝')["name"] == "a"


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
            for _frame in _tb.format_tb(e.__traceback__)[1:][-3:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
