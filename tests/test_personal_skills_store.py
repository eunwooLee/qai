"""개인 스킬 저장소 — 남의 스킬은 없는 것과 같다.

  · 목록·조회·수정·삭제가 전부 user_id 로 걸러진다(남의 id 로 불러도 0행)
  · 초안은 사람이 [저장] 을 눌러야 스킬이 된다. 두 번 눌러도 하나만 생긴다
  · 수정 제안 초안은 본인 스킬에만 만들 수 있다
  · 이름 중복·길이·개수 제한

운영 DB 는 MySQL 이다. 여기서는 SQLAlchemy + SQLite 로 **같은 SQL 문**을 돌린다
(DDL 만 SQLite 문법으로 따로 적는다). SQLAlchemy 가 없으면 건너뛴다.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import sqlalchemy  # noqa: F401
    from sqlalchemy import create_engine, text
except ImportError:                                               # pragma: no cover
    sqlalchemy = None

_DDL = [
    "CREATE TABLE app_users (id TEXT PRIMARY KEY, username TEXT, password TEXT, loginid TEXT, created_at TEXT)",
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


def _store():
    """qai_store 를 SQLite 엔진으로 읽는다(운영 DB 접속 코드를 가짜로 끼운다)."""
    engine = create_engine("sqlite://", future=True,
                           connect_args={"check_same_thread": False},
                           poolclass=sqlalchemy.pool.StaticPool)
    with engine.begin() as conn:
        for stmt in _DDL:
            conn.execute(text(stmt))
    fake = types.ModuleType("db_connect")
    fake.get_engine_eve = lambda: engine
    sys.modules["db_connect"] = fake
    sys.modules.pop("qai_store", None)
    import qai_store
    return qai_store


def _skip():
    if sqlalchemy is None:
        print("  skip  SQLAlchemy 없음")
        return True
    return False


def test_남의_스킬은_안_보인다():
    if _skip():
        return
    s = _store()
    a = s.create_personal_skill("u1", name="LOT 점검", description="LOT 이상 볼 때", body="1. 조회")
    s.create_personal_skill("u2", name="LOT 점검", description="같은 이름이어도 된다", body="x")
    assert [x["id"] for x in s.list_personal_skills("u1")] == [a["id"]]
    assert "body" not in s.list_personal_skills("u1")[0], "목록에 본문을 싣지 않는다"
    assert s.get_personal_skill("u2", a["id"]) is None, "남의 id 로 본문이 열린다"
    assert s.get_personal_skill("u1", "LOT 점검")["id"] == a["id"], "이름으로도 찾는다"
    assert s.update_personal_skill("u2", a["id"], name="뺏기", description="d", body="b") is None
    assert s.delete_personal_skill("u2", a["id"]) is False, "남의 스킬이 지워진다"
    assert s.get_personal_skill("u1", a["id"])["name"] == "LOT 점검"
    assert s.delete_personal_skill("u1", a["id"]) is True


def test_검증():
    if _skip():
        return
    s = _store()
    s.create_personal_skill("u1", name="A", description="d", body="b")
    for kw, why in [
        (dict(name="A", description="d", body="b"), "이름 중복"),
        (dict(name="", description="d", body="b"), "빈 이름"),
        (dict(name="B", description="", body="b"), "빈 설명"),
        (dict(name="B", description="d", body="  "), "빈 본문"),
        (dict(name="x" * 65, description="d", body="b"), "긴 이름"),
        (dict(name="C", description="d", body="b" * (s.PERSONAL_SKILL_BODY_MAX + 1)), "긴 본문"),
    ]:
        try:
            s.create_personal_skill("u1", **kw)
        except s.SkillValidationError:
            pass
        else:
            raise AssertionError(f"{why} 가 통과했다")
    assert s.PERSONAL_SKILL_BODY_MAX == 40000
    long_ok = s.create_personal_skill("u1", name="코드 든 스킬", description="d", body="가" * 21903)
    assert len(long_ok["body"]) == 21903, "2만 자를 넘는 스킬(FB-MTS 실측 21,903자)이 저장돼야 한다"
    got = s.create_personal_skill("u1", name="  여러   칸  ", description="d\n둘째줄", body="b\r\n")
    assert got["name"] == "여러 칸" and got["description"] == "d 둘째줄" and got["body"] == "b"


def test_개수_제한():
    if _skip():
        return
    s = _store()
    for i in range(s.PERSONAL_SKILL_LIMIT):
        s.create_personal_skill("u1", name=f"s{i}", description="d", body="b")
    try:
        s.create_personal_skill("u1", name="넘침", description="d", body="b")
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("개수 제한이 안 걸린다")


def test_초안은_저장을_눌러야_스킬이_된다():
    if _skip():
        return
    s = _store()
    d = s.create_skill_draft("u1", name="새 절차", description="d", body="b", thread_id="t1")
    assert d["status"] == "pending" and s.list_personal_skills("u1") == []
    assert s.decide_skill_draft("u2", d["id"], save=True) is None, "남의 초안을 저장할 수 있다"

    got = s.decide_skill_draft("u1", d["id"], save=True, name="고친 이름")
    assert got["skill"]["name"] == "고친 이름", "카드에서 고친 값으로 저장해야 한다"
    assert got["draft"]["status"] == "saved" and got["skill"]["source_thread_id"] == "t1"

    again = s.decide_skill_draft("u1", d["id"], save=True)
    assert again["already"] and len(s.list_personal_skills("u1")) == 1, "두 번 눌러 두 개가 생겼다"


def test_취소와_실패_뒤_재시도():
    if _skip():
        return
    s = _store()
    d = s.create_skill_draft("u1", name="x", description="d", body="b")
    s.decide_skill_draft("u1", d["id"], save=False)
    assert s.get_skill_draft("u1", d["id"])["status"] == "discarded" and not s.list_personal_skills("u1")

    s.create_personal_skill("u1", name="겹침", description="d", body="b")
    d2 = s.create_skill_draft("u1", name="겹침", description="d", body="b2")
    try:
        s.decide_skill_draft("u1", d2["id"], save=True)
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("이름 중복이 통과했다")
    assert s.get_skill_draft("u1", d2["id"])["status"] == "pending", "실패한 초안이 대기로 안 돌아왔다"
    ok = s.decide_skill_draft("u1", d2["id"], save=True, name="안 겹침")
    assert ok["skill"]["body"] == "b2"


def test_수정_제안은_본인_스킬에만():
    if _skip():
        return
    s = _store()
    mine = s.create_personal_skill("u1", name="내 것", description="d", body="v1")
    try:
        s.create_skill_draft("u2", name="내 것", description="d", body="뺏기", skill_id=mine["id"])
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("남의 스킬에 수정 초안을 만들 수 있다")
    d = s.create_skill_draft("u1", name="내 것", description="d", body="v2", skill_id=mine["id"])
    got = s.decide_skill_draft("u1", d["id"], save=True)
    assert got["skill"]["id"] == mine["id"] and got["skill"]["body"] == "v2"
    assert len(s.list_personal_skills("u1")) == 1, "수정인데 새 스킬이 생겼다"


def test_폴더():
    if _skip():
        return
    s = _store()
    a = s.create_personal_skill("u1", name="A", description="d", body="b", folder=" 계측 / 공정능력 ")
    assert a["folder"] == "계측/공정능력", a["folder"]
    assert s.list_personal_skills("u1")[0]["folder"] == "계측/공정능력"
    kept = s.update_personal_skill("u1", a["id"], name="A", description="d", body="b2")
    assert kept["folder"] == "계측/공정능력", "폴더를 안 보냈는데 지워졌다"
    moved = s.update_personal_skill("u1", a["id"], name="A", description="d", body="b2", folder="")
    assert moved["folder"] == "", "폴더 빼기가 안 된다"
    for bad in ("a/b/c", "x" * 31):
        try:
            s.validate_folder(bad)
        except s.SkillValidationError:
            pass
        else:
            raise AssertionError(f"{bad!r} 가 통과했다")


def test_폴더_만들기_이름바꾸기_지우기():
    if _skip():
        return
    s = _store()
    s.create_skill_folder("u1", "계측")
    s.create_skill_folder("u1", "빈 폴더")
    a = s.create_personal_skill("u1", name="A", description="d", body="b", folder="계측/포토")
    b = s.create_personal_skill("u1", name="B", description="d", body="b", folder="계측")
    assert s.list_skill_folders("u1") == ["계측", "계측/포토", "빈 폴더"], s.list_skill_folders("u1")
    assert s.list_skill_folders("u2") == [], "남의 폴더가 보인다"
    try:
        s.create_skill_folder("u1", "계측")
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("같은 폴더를 두 번 만들었다")

    # 이름 바꾸기 — 하위 폴더와 안의 스킬이 함께 간다
    s.rename_skill_folder("u1", "계측", "측정")
    assert s.list_skill_folders("u1") == ["빈 폴더", "측정", "측정/포토"], s.list_skill_folders("u1")
    assert s.get_personal_skill("u1", a["id"])["folder"] == "측정/포토"
    assert s.get_personal_skill("u1", b["id"])["folder"] == "측정"
    for old, new, why in [("측정", "측정/안", "자기 안으로"), ("측정", "빈 폴더/측정", "세 단계가 된다"),
                          ("측정", "빈 폴더", "이미 있는 이름"), ("없음", "x", "없는 폴더")]:
        try:
            s.rename_skill_folder("u1", old, new)
        except s.SkillValidationError:
            pass
        else:
            raise AssertionError(f"{why} 가 통과했다")

    # 끌어다 놓기
    assert s.move_personal_skill("u1", b["id"], "빈 폴더")["folder"] == "빈 폴더"
    assert s.move_personal_skill("u2", b["id"], "") is None, "남의 스킬을 옮겼다"

    # 지우기 — 스킬은 지우지 않고 위로 올린다
    moved = s.delete_skill_folder("u1", "측정")
    assert moved == 1 and s.get_personal_skill("u1", a["id"])["folder"] == "", "스킬이 위로 안 올라왔다"
    assert s.list_skill_folders("u1") == ["빈 폴더"]
    assert s.get_personal_skill("u1", a["id"]) is not None, "폴더를 지우다 스킬이 지워졌다"


def test_오래된_초안은_지운다():
    if _skip():
        return
    s = _store()
    old = s.create_skill_draft("u1", name="옛", description="d", body="b")
    new = s.create_skill_draft("u1", name="새", description="d", body="b")
    saved = s.create_skill_draft("u1", name="저장", description="d", body="b")
    s.decide_skill_draft("u1", saved["id"], save=True)
    from sqlalchemy import text as _t
    with s.get_conn() as conn:          # 8일 전에 만든 것으로
        conn.execute(_t("UPDATE personal_skill_drafts SET created_at = :c WHERE id IN (:a, :b)"),
                     {"c": "2000-01-01T00:00:00+09:00", "a": old["id"], "b": saved["id"]})
    assert s.purge_old_skill_drafts(days=7) == 2
    assert s.get_skill_draft("u1", old["id"]) is None and s.get_skill_draft("u1", new["id"]) is not None
    assert [x["name"] for x in s.list_personal_skills("u1")] == ["저장"], "초안을 지우다 저장된 스킬까지 지웠다"


def test_공유_가져오기_좋아요():
    if _skip():
        return
    s = _store()
    mine = s.create_personal_skill("u1", name="CD 점검", description="d", body="v1")
    sh = s.share_personal_skill("u1", mine["id"], author_name="김", author_dept="품질")
    assert sh["mine"] and sh["author_name"] == "김" and sh["body"] == "v1"
    try:
        s.share_personal_skill("u1", mine["id"])
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("같은 스킬을 두 번 공유했다")
    assert s.share_personal_skill.__name__ and s.my_shares("u1") == {mine["id"]: sh["id"]}
    try:
        s.share_personal_skill("u2", mine["id"])
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("남의 스킬을 공유했다")

    # 남이 보면 내 개인 스킬 id 는 안 보인다
    seen = s.get_shared_skill("u2", sh["id"])
    assert not seen["mine"] and "source_skill_id" not in seen

    # 공유본은 사본 — 내 스킬을 고쳐도 그대로, 업데이트를 눌러야 바뀐다
    s.update_personal_skill("u1", mine["id"], name="CD 점검", description="d", body="v2")
    assert s.get_shared_skill("u2", sh["id"])["body"] == "v1"
    assert s.refresh_shared_skill("u2", sh["id"]) is None, "남의 공유본을 업데이트했다"
    assert s.refresh_shared_skill("u1", sh["id"])["body"] == "v2"

    # 가져오기 — 사본, 이름 겹치면 작성자를 붙인다
    s.create_personal_skill("u2", name="CD 점검", description="d", body="내 것")
    got = s.import_shared_skill("u2", sh["id"])
    assert got["name"] == "CD 점검 (김)" and got["body"] == "v2" and got["source_shared_id"] == sh["id"]
    # 이미 가져왔으면 막는다 — 이름을 바꾸거나 고쳐도 원본 공유 id 로 알아본다
    s.update_personal_skill("u2", got["id"], name="내가 바꾼 이름", description="d", body="내가 고침")
    view = s.get_shared_skill("u2", sh["id"])
    assert view["my_copy"] == {"id": got["id"], "name": "내가 바꾼 이름", "outdated": False}, view["my_copy"]
    try:
        s.import_shared_skill("u2", sh["id"])
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("이미 가져온 스킬을 또 가져왔다")
    # 사본을 하나 더 받는 건 된다 — 다운로드 수는 사람당 한 번만
    got2 = s.import_shared_skill("u2", sh["id"], as_copy=True)
    assert got2["name"] == "CD 점검 (김)" and got2["body"] == "v2", got2
    assert s.get_shared_skill("u1", sh["id"])["import_count"] == 1, "같은 사람이 두 번 셌다"
    # 공유자가 업데이트하면 outdated → 업데이트하면 본문만 최신, 내가 바꾼 이름은 그대로
    import time as _t
    _t.sleep(0.01)
    s.update_personal_skill("u1", mine["id"], name="CD 점검", description="d3", body="v3")
    s.refresh_shared_skill("u1", sh["id"])
    s.update_personal_skill("u2", got2["id"], name="CD 점검 (김)", description="d", body="고친 사본2")
    assert s.get_shared_skill("u2", sh["id"])["my_copy"]["outdated"] is True
    synced = s.sync_imported_skill("u2", sh["id"])
    assert synced["body"] == "v3" and synced["description"] == "d3", synced
    assert s.get_shared_skill("u2", sh["id"])["my_copy"]["outdated"] is False
    assert s.sync_imported_skill("u3", sh["id"]) is None, "가져온 적 없는데 업데이트했다"
    # 사본을 다 지우면 다시 가져올 수 있다 — 그래도 숫자는 안 오른다
    for x in s.list_personal_skills("u2"):
        if x.get("source_shared_id") == sh["id"]:
            s.delete_personal_skill("u2", x["id"])
    got = s.import_shared_skill("u2", sh["id"])
    assert s.get_shared_skill("u1", sh["id"])["import_count"] == 1
    try:
        s.share_personal_skill("u2", got["id"])
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("가져온 사본을 내 이름으로 다시 공유했다")
    try:
        s.import_shared_skill("u1", sh["id"])
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("내 공유본을 내가 가져왔다")

    # 좋아요 — 계정당 한 번, 다시 누르면 취소, 내 것엔 못 누름
    assert s.toggle_shared_like("u2", sh["id"]) == {"liked": True, "likes": 1}
    s.create_personal_skill("u3", name="x", description="d", body="b")
    assert s.toggle_shared_like("u3", sh["id"]) == {"liked": True, "likes": 2}
    assert s.toggle_shared_like("u2", sh["id"]) == {"liked": False, "likes": 1}
    try:
        s.toggle_shared_like("u1", sh["id"])
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("내 공유본에 좋아요를 눌렀다")
    rows = s.list_shared_skills("u3")
    assert rows[0]["likes"] == 1 and rows[0]["liked"] and "body" not in rows[0]

    # 공유 취소 — 내 것만, 가져간 사본은 남는다
    assert s.unshare_skill("u2", sh["id"]) is False
    assert s.unshare_skill("u1", sh["id"]) is True
    assert s.list_shared_skills("u2") == [] and s.get_personal_skill("u2", got["id"]) is not None
    md = s.shared_skill_markdown({**sh, "body": "## 절차", "likes": 3})
    assert md.startswith("---\nname: \"CD 점검\"") and "## 절차" in md


def test_닉네임_공유는_추적된다():
    if _skip():
        return
    s = _store()
    a = s.create_personal_skill("u1", name="A", description="d", body="b")
    b = s.create_personal_skill("u1", name="B", description="d", body="b")
    sh = s.share_personal_skill("u1", a["id"], author_name="김실명", author_dept="품질",
                                loginid="kim.real", nickname="  품질 고수 ")
    assert sh["author_name"] == "품질 고수" and sh["author_dept"] == "" and sh["author_is_nickname"]
    assert "owner_loginid" not in sh and "owner_user_id" not in sh, "추적값이 밖으로 나갔다"
    from sqlalchemy import text as _t
    with s.get_conn() as conn:
        row = conn.execute(_t("SELECT owner_user_id, owner_loginid FROM shared_skills WHERE id = :i"),
                           {"i": sh["id"]}).fetchone()
    assert (row.owner_user_id, row.owner_loginid) == ("u1", "kim.real"), "누가 올렸는지 DB 에 안 남았다"
    assert s.get_skill_nickname("u1") == "품질 고수"

    s.create_personal_skill("u2", name="x", description="d", body="b")
    try:
        s.set_skill_nickname("u2", "품질 고수")
    except s.SkillValidationError:
        pass
    else:
        raise AssertionError("남의 닉네임을 쓸 수 있다")
    for bad in ("a", "x" * 21, "   "):
        try:
            s.set_skill_nickname("u2", bad)
        except s.SkillValidationError:
            pass
        else:
            raise AssertionError(f"{bad!r} 닉네임이 통과했다")

    # 실명 공유는 이름·부서 그대로, 닉네임을 바꾸면 닉네임 공유본만 따라 바뀐다
    real = s.share_personal_skill("u1", b["id"], author_name="김실명", author_dept="품질", loginid="kim.real")
    assert real["author_name"] == "김실명" and not real["author_is_nickname"]
    s.set_skill_nickname("u1", "새 닉")
    assert s.get_shared_skill("u2", sh["id"])["author_name"] == "새 닉"
    assert s.get_shared_skill("u2", real["id"])["author_name"] == "김실명"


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
