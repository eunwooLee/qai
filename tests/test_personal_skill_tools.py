"""개인 스킬 게이트웨이 툴 — 누구 것인지는 Hermes 가 넣은 session_id 로만 정한다.

  · 내 대화(= thread_id)와 거기서 띄운 위임 세션은 내 스킬만 본다
  · 남의 스킬 id 를 넣어도 "없음" 이다(있는지조차 안 알려 준다)
  · 모르는 세션·WAVE 대화가 아닌 세션은 거부한다
  · 초안 제안은 저장하지 않는다 — 대기 초안 + 원래 대화로 카드 한 장
  · 첫 턴에만 이름·설명 목록을 붙이고, 본문은 싣지 않는다

state.db 는 임시 파일(sessions.parent_session_id 만 있으면 된다), 앱 DB 는 SQLite 로 돈다.
SQLAlchemy 가 없으면 건너뛴다.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = ROOT / ".hermes" / "plugins" / "quality_plugin"
sys.path.insert(0, str(ROOT))

try:
    import sqlalchemy
    from sqlalchemy import create_engine, text
except ImportError:                                               # pragma: no cover
    sqlalchemy = None

_APP_DDL = [
    "CREATE TABLE app_users (id TEXT PRIMARY KEY, username TEXT, password TEXT, loginid TEXT,"
    " sabun TEXT, deptname TEXT, created_at TEXT)",
    "CREATE TABLE chat_threads (id TEXT PRIMARY KEY, user_id TEXT, username TEXT DEFAULT '',"
    " loginid TEXT DEFAULT '', sabun TEXT DEFAULT '', deptname TEXT DEFAULT '')",
    """CREATE TABLE personal_skills (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL, loginid TEXT NOT NULL DEFAULT '',
        name TEXT NOT NULL, description TEXT NOT NULL, body TEXT NOT NULL,
        folder TEXT NOT NULL DEFAULT '', source_thread_id TEXT, source_shared_id TEXT,
        site_origin TEXT NOT NULL DEFAULT '', site_only INT NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE (user_id, name))""",
    """CREATE TABLE personal_skill_drafts (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL, thread_id TEXT, skill_id TEXT,
        name TEXT NOT NULL, description TEXT NOT NULL, body TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', saved_skill_id TEXT,
        site_origin TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, decided_at TEXT)""",
    """CREATE TABLE thread_skill_use (
        thread_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, kind TEXT NOT NULL,
        name TEXT NOT NULL, skill_id TEXT, used_at TEXT NOT NULL)""",
]

_posted: list[dict] = []


def _setup():
    """앱 DB(SQLite) · state.db(임시) · 플러그인 모듈을 준비한다."""
    engine = create_engine("sqlite://", future=True, connect_args={"check_same_thread": False},
                           poolclass=sqlalchemy.pool.StaticPool)
    with engine.begin() as conn:
        for stmt in _APP_DDL:
            conn.execute(text(stmt))
        conn.execute(text("INSERT INTO app_users (id, loginid, username) VALUES "
                          "('u1','kim.a','김'), ('u2','lee.b','이')"))
        conn.execute(text("INSERT INTO chat_threads (id, user_id) VALUES ('t1','u1'), ('t2','u2')"))
    fake_db = types.ModuleType("db_connect")
    fake_db.get_engine_eve = lambda: engine
    sys.modules["db_connect"] = fake_db
    sys.modules.pop("qai_store", None)
    import qai_store

    home = Path(tempfile.mkdtemp(prefix="ps_tools_"))
    os.environ["HERMES_HOME"] = str(home)
    db = sqlite3.connect(home / "state.db")
    db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)")
    db.executemany("INSERT INTO sessions VALUES (?, ?)", [
        ("t1", None), ("t2", None),
        ("sub_1", "t1"),                 # t1 에서 띄운 위임 세션
        ("20261014_101010_abcdef", "t1"),  # in_place: false 로 압축된 자식
        ("cli_x", None),                 # WAVE 대화가 아닌 Hermes 세션
    ])
    db.commit()
    db.close()

    pkg = types.ModuleType("qp")
    pkg.__path__ = [str(PLUGIN_DIR)]
    sys.modules["qp"] = pkg
    tools = types.ModuleType("qp.tools")

    async def _post_artifact(thread_id, artifact, artifact_id=None):
        _posted.append({"thread_id": thread_id, "artifact": artifact, "artifact_id": artifact_id})
    tools._post_artifact = _post_artifact
    sys.modules["qp.tools"] = tools
    spec = importlib.util.spec_from_file_location("qp.personal_skills", PLUGIN_DIR / "personal_skills.py")
    ps = importlib.util.module_from_spec(spec)
    sys.modules["qp.personal_skills"] = ps
    spec.loader.exec_module(ps)
    _posted.clear()
    return qai_store, ps


def _call(handler, args, session_id):
    return json.loads(asyncio.run(handler(args, session_id=session_id, task_id="x")))


def _skip():
    if sqlalchemy is None:
        print("  skip  SQLAlchemy 없음")
        return True
    return False


def test_내_대화와_위임_세션은_내_스킬만():
    if _skip():
        return
    s, ps = _setup()
    mine = s.create_personal_skill("u1", name="CD 점검", description="CD 산포 볼 때", body="1. 조회")
    s.create_personal_skill("u2", name="남의 것", description="d", body="비밀 절차")
    for sid in ("t1", "sub_1", "20261014_101010_abcdef"):
        got = _call(ps.list_handler, {}, sid)
        assert [x["skill_id"] for x in got["skills"]] == [mine["id"]], f"{sid}: {got}"
        assert "비밀" not in json.dumps(got, ensure_ascii=False), "남의 스킬이 목록에 섞였다"
        body = _call(ps.view_handler, {"skill": "CD 점검"}, sid)
        assert body.get("body") == "1. 조회", f"{sid}: {body}"


def test_남의_스킬은_없는_것과_같다():
    if _skip():
        return
    s, ps = _setup()
    other = s.create_personal_skill("u2", name="남의 것", description="d", body="비밀 절차")
    got = _call(ps.view_handler, {"skill": other["id"]}, "t1")
    assert "error" in got and "비밀" not in json.dumps(got, ensure_ascii=False), got
    nope = _call(ps.view_handler, {"skill": "sk_0000000000"}, "t1")
    assert got["error"].split(":")[0] == nope["error"].split(":")[0], "남의 것과 없는 것이 구분된다"


def test_모르는_세션은_거부():
    if _skip():
        return
    s, ps = _setup()
    s.create_personal_skill("u1", name="A", description="d", body="b")
    for sid in ("", "no_such", "cli_x"):
        got = _call(ps.list_handler, {}, sid)
        assert "error" in got and "skills" not in got, f"{sid!r}: {got}"
        got = _call(ps.propose_handler, {"name": "x", "description": "d", "body": "b"}, sid)
        assert "error" in got and got.get("saved") is False, f"{sid!r}: {got}"
    assert ps.first_turn_context("cli_x") is None


def test_초안은_저장하지_않고_원래_대화로_카드():
    if _skip():
        return
    s, ps = _setup()
    got = _call(ps.propose_handler,
                {"name": "새 절차", "description": "언제 쓰나", "body": "## 절차\n1. a"}, "sub_1")
    assert got["saved"] is False and got["status"] == "pending", got
    assert s.list_personal_skills("u1") == [], "제안만 했는데 저장됐다"
    draft = s.get_skill_draft("u1", got["draft_id"])
    assert draft and draft["thread_id"] == "t1", "초안이 원래 대화에 안 묶였다"
    assert len(_posted) == 1, _posted
    card = _posted[0]
    assert card["thread_id"] == "t1", "카드가 위임 세션으로 갔다 — 화면에 안 뜬다"
    assert card["artifact_id"] == f"skill::{got['draft_id']}"
    assert card["artifact"]["skill_draft"]["mode"] == "create"


def test_수정_제안은_본인_스킬만():
    if _skip():
        return
    s, ps = _setup()
    mine = s.create_personal_skill("u1", name="내 것", description="d", body="v1")
    other = s.create_personal_skill("u2", name="남의 것", description="d", body="비밀")
    got = _call(ps.propose_handler, {"name": "뺏기", "description": "d", "body": "x",
                                     "skill_id": other["id"]}, "t1")
    assert "error" in got and not _posted, got
    got = _call(ps.propose_handler, {"name": "내 것", "description": "d", "body": "v2",
                                     "skill_id": mine["id"]}, "t1")
    card = _posted[-1]["artifact"]["skill_draft"]
    assert card["mode"] == "update" and card["prev"]["body"] == "v1", card
    assert card["changes"] == [] and card["skipped"] == []


def test_수정_제안에_바뀐점과_넣지않은것이_카드로():
    """/스킬반영 — 사용자가 직접 적지 않은 수정이라 카드에서 목록으로 확인해야 한다."""
    if _skip():
        return
    s, ps = _setup()
    mine = s.create_personal_skill("u1", name="내 것", description="d", body="1. 조회")
    _call(ps.propose_handler, {
        "name": "내 것", "description": "d", "body": "1. 조회\n2. 설비별 비교",
        "skill_id": mine["id"],
        "changes": ["- 1번 뒤에 설비별 비교 추가", "", "결과 표 상위 5개"],
        "skipped": "LOT ABC123 — 이번에만 쓴 값",
    }, "t1")
    card = _posted[-1]["artifact"]["skill_draft"]
    assert card["changes"] == ["1번 뒤에 설비별 비교 추가", "결과 표 상위 5개"], card["changes"]
    assert card["skipped"] == ["LOT ABC123 — 이번에만 쓴 값"], card["skipped"]


def test_첫_턴에만_목록_본문은_없이():
    if _skip():
        return
    s, ps = _setup()
    assert ps.on_pre_llm_call(session_id="t1", is_first_turn=True) is None, "스킬이 없으면 붙이지 않는다"
    s.create_personal_skill("u1", name="CD 점검", description="CD 산포 볼 때", body="본문은 비밀")
    assert ps.on_pre_llm_call(session_id="t1", is_first_turn=False) is None, "둘째 턴에도 붙였다"
    got = ps.on_pre_llm_call(session_id="t1", is_first_turn=True)
    ctx = got["context"]
    assert "CD 점검" in ctx and "CD 산포 볼 때" in ctx and "본문은 비밀" not in ctx, ctx
    assert ps.on_pre_llm_call(session_id="t2", is_first_turn=True) is None, "남의 대화에 내 목록이 붙었다"


def test_인자에_사용자를_받지_않는다():
    """없는 인자는 LLM 이 틀리게 채울 수 없다."""
    src = (PLUGIN_DIR / "personal_skills.py").read_text(encoding="utf-8")
    spec = importlib.util.spec_from_file_location("ps_schema_only", PLUGIN_DIR / "personal_skills.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for schema in (mod.LIST_SCHEMA, mod.VIEW_SCHEMA, mod.PROPOSE_SCHEMA):
        props = schema["parameters"].get("properties", {})
        for bad in ("user_id", "loginid", "owner", "thread_id", "session_id"):
            assert bad not in props, f"{schema['name']} 가 {bad} 를 인자로 받는다"
    assert "kwargs.get(\"session_id\")" in src


def test_초안_카드가_답변_저장에서_살아남는다():
    """저장할 카드 칸 목록에 없으면 새로고침 뒤 초안 카드가 사라진다(저장 버튼도 함께)."""
    if _skip():
        return
    s, _ = _setup()
    slim = s.slim_payload_for_storage({"artifacts": [
        {"id": "skill::skd_1", "skill_draft": {"draft_id": "skd_1", "status": "pending"}}]})
    assert slim["artifacts"][0].get("skill_draft", {}).get("draft_id") == "skd_1", slim


def test_플러그인이_등록한다():
    src = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")
    for name in ("personal_skills_list", "personal_skill_view", "personal_skill_propose"):
        assert f'name="{name}"' in src, f"{name} 를 등록하지 않는다"
    assert 'register_hook("pre_llm_call", PS.on_pre_llm_call)' in src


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


def test_스스로_연_스킬도_이_대화에서_쓴_스킬로_적힌다():
    """/개인스킬수정 이 이름 없이 고칠 스킬을 찾으려면 에이전트가 연 스킬도 기록돼야 한다."""
    if _skip():
        return
    s, ps = _setup()
    sk = s.create_personal_skill("u1", name="CD 점검", description="d", body="1. 조회")
    _call(ps.view_handler, {"skill": "CD 점검"}, "20261014_101010_abcdef")   # 압축된 자식 세션
    last = s.get_last_skill_use("u1", "t1")
    assert last and last["kind"] == "personal" and last["skill_id"] == sk["id"], last
    assert s.get_last_skill_use("u2", "t1") is None, "남의 대화 기록이 보인다"

    # 공용 스킬을 skill_view 로 열면 public 으로 덮어쓴다 — 단, 메일 템플릿 같은 도우미 스킬은 빼고
    assert ps.on_pre_tool_call("skill_view", {"name": "qai-html-report"}, session_id="t1") is None
    assert s.get_last_skill_use("u1", "t1")["kind"] == "personal", "도우미 스킬이 기록됐다"
    ps.on_pre_tool_call("skill_view", {"name": "주간 점검 가이드"}, session_id="t1")
    last = s.get_last_skill_use("u1", "t1")
    assert last["kind"] == "public" and last["name"] == "주간 점검 가이드", last
    # 다른 툴·모르는 세션은 아무 일 없음
    assert ps.on_pre_tool_call("mcp__qai__x", {"name": "y"}, session_id="t1") is None
    assert ps.on_pre_tool_call("skill_view", {"name": "z"}, session_id="cli_x") is None


def _tmp_result_dirs():
    """결과 파일·reference 저장소를 임시 폴더로(레포의 qai_result/qai_reference 를 건드리지 않게)."""
    from qai_utils import common
    import mcp_server.tools.artifact.reference_store as rs
    import mcp_server.tools.artifact.service_result_adapter as adapter
    tmp = Path(tempfile.mkdtemp(prefix="ps_tbl_"))
    (tmp / "res").mkdir()
    (tmp / "ref").mkdir()
    saved = (common.RESULT_DIR, common.RESULT_HEAD_DIR, rs.get_reference_root, adapter.get_service_result_path)
    common.RESULT_DIR, common.RESULT_HEAD_DIR = tmp / "res", tmp / "res" / "_head"
    rs.get_reference_root = lambda: tmp / "ref"
    adapter.get_service_result_path = lambda rid: tmp / "res" / f"{rid}.json"

    def restore():
        common.RESULT_DIR, common.RESULT_HEAD_DIR, rs.get_reference_root, adapter.get_service_result_path = saved
    return tmp, rs, restore


def test_스킬을_열면_표가_data_ref_로_바뀌고_이번_턴에_등록된다():
    if _skip():
        return
    s, ps = _setup()
    tmp, rs, restore = _tmp_result_dirs()
    try:
        s.create_personal_skill("u1", name="CPK 기준", description="d", body=(
            "1. 기준정보로 CPK\n\n```표 기준정보\nstep_seq\titem_id\n0101\tCD_MAIN\nS202\tOVL\n```\n"))
        state = sys.modules.setdefault("_qai_data_reference_state", types.ModuleType("_qai_data_reference_state"))
        if not hasattr(state, "active"):
            state.active = {}
        state.active["t1"] = "t1+REF_20261113_000001_x"
        got = _call(ps.view_handler, {"skill": "CPK 기준"}, "t1")
        assert "[스킬 표 기준정보 · 2행 × 2열" in got["body"] and "0101" not in got["body"], got["body"]
        t = got["skill_tables"][0]
        assert t["name"] == "기준정보" and t["data_ref"].startswith("DATA::paste_"), t
        found = rs.find_source_refs_sync(reference_id="t1+REF_20261113_000001_x", scope="current")
        assert any(f["data_ref"] == t["data_ref"] for f in found), "이번 턴에 등록되지 않았다"
    finally:
        restore()


def test_스킬_만들때_표를_ref_로_넣으면_서버가_블록으로_넣는다():
    if _skip():
        return
    s, ps = _setup()
    tmp, rs, restore = _tmp_result_dirs()
    try:
        from qai_utils import pasted_table as pt
        saved = pt.save_pasted_table("step_seq\titem_id\n0101\tCD|MAIN\nS202\tOVL\n", user_id="u1")
        got = _call(ps.propose_handler, {
            "name": "CPK 기준", "description": "d",
            "body": "## 절차\n1. 기준정보로 CPK\n\n[[표:기준정보]]\n\n## 주의\n- 끝",
            "tables": [{"ref": saved["result_id"], "name": "기준정보"}]}, "t1")
        assert got.get("status") == "pending", got
        body = _posted[-1]["artifact"]["skill_draft"]["body"]
        assert "```표 기준정보\n| step_seq | item_id |" in body and "| 0101 | CD\\|MAIN |" in body, body
        assert body.index("```표") < body.index("## 주의"), "자리 표시([[표:…]]) 위치에 안 들어갔다"
        # 다시 풀면 같은 값으로 돌아온다(왕복)
        _, tables = pt.expand_skill_tables(body, user_id="u1")
        assert tables and tables[0]["rows"] == 2
        # 남이 올린 표는 못 넣는다
        other = pt.save_pasted_table("a\tb\n1\t2\n", user_id="u2")
        got = _call(ps.propose_handler, {"name": "x", "description": "d", "body": "b",
                                         "tables": [{"ref": other["result_id"], "name": "t"}]}, "t1")
        assert "error" in got and "올린 표가 아닙니다" in got["error"], got
    finally:
        restore()
