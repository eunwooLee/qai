"""질문 출처(웹/위젯·사이트) 저장과 사이트 전용 스킬.

    · 질문·답변마다 출처를 적는다. 출처를 안 보낸 화면은 웹으로 넘겨짚지 않고 비워 둔다
    · 전용 스킬은 그 사이트의 위젯에서만 — `/` 목록, `/이름`, 에이전트(목록·열기·첫 턴) 모두
    · 공용 스킬은 SKILL.md 의 sites 로 여러 사이트를 지정한다(embed_sites.yaml 의 id 또는 주소)
    · 어느 사이트인지는 초안에 적어 둔 값으로 정한다 — 저장 요청이 고르는 것은 전용 여부뿐이다

앱 DB 는 SQLite, 공용 스킬은 임시 폴더, state.db 는 임시 파일로 돈다.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import sys
import types
from pathlib import Path

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = ROOT / ".hermes" / "plugins" / "quality_plugin"
sys.path.insert(0, str(ROOT))

from qai_utils import embed  # noqa: E402

SPC = {"kind": "widget", "origin": "https://spc.example.net"}
SPC_DEV = {"kind": "widget", "origin": "http://spc-dev.example.net:8080"}      # 같은 id — 같은 사이트
FDC = {"kind": "widget", "origin": "https://fdc.example.net"}
SITES = """sites:
  - {origin: https://spc.example.net, id: spc, name: SPC 모니터링}
  - {origin: "http://spc-dev.example.net:8080", id: spc, name: SPC 모니터링}
"""


@pytest.fixture(autouse=True)
def _sites_file(monkeypatch, tmp_path):
    f = tmp_path / "embed_sites.yaml"
    f.write_text(SITES, encoding="utf-8")
    monkeypatch.setattr(embed, "SITES_FILE", f)
    monkeypatch.setattr(embed, "_sites_cache", {"mtime": None, "sites": []})
    return f
WEB = {"kind": "web"}
H = {"X-Session-Token": "tok"}

_SITE = "site_origin TEXT NOT NULL DEFAULT ''"
_DDL = [
    "CREATE TABLE app_users (id TEXT PRIMARY KEY, username TEXT, loginid TEXT, sabun TEXT, deptname TEXT)",
    "CREATE TABLE chat_threads (id TEXT PRIMARY KEY, user_id TEXT, username TEXT DEFAULT '', loginid TEXT DEFAULT '',"
    " sabun TEXT DEFAULT '', deptname TEXT DEFAULT '', title TEXT DEFAULT '', last_preview TEXT DEFAULT '',"
    " created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', favorite INT DEFAULT 0)",
    "CREATE TABLE chat_messages (id TEXT PRIMARY KEY, thread_id TEXT, user_id TEXT, username TEXT, loginid TEXT, sabun TEXT,"
    f" deptname TEXT, role TEXT, content TEXT, payload_json TEXT, model TEXT, source TEXT, {_SITE}, site_id TEXT, site_name TEXT, created_at TEXT)",
    "CREATE TABLE message_feedback (id TEXT PRIMARY KEY, message_id TEXT, thread_id TEXT, user_id TEXT, username TEXT,"
    " loginid TEXT, sabun TEXT, deptname TEXT, question_id TEXT, question_content TEXT, answer_content TEXT, reaction TEXT,"
    f" comment TEXT, source TEXT, {_SITE}, site_id TEXT, site_name TEXT, created_at TEXT, updated_at TEXT)",
    "CREATE TABLE mcp_tool_calls (id TEXT PRIMARY KEY, tool_name TEXT, server TEXT, caller_kind TEXT, caller_name TEXT,"
    " user_id TEXT, loginid TEXT, reference_id TEXT, thread_id TEXT, result_id TEXT, status TEXT, duration_ms INT,"
    f" result_chars INT, detail TEXT, question TEXT, source TEXT, {_SITE}, site_id TEXT, site_name TEXT, created_at TEXT)",
    "CREATE TABLE personal_skills (id TEXT PRIMARY KEY, user_id TEXT, loginid TEXT, name TEXT, description TEXT, body TEXT,"
    f" folder TEXT, source_thread_id TEXT, source_shared_id TEXT, {_SITE}, site_only INT DEFAULT 0, created_at TEXT, updated_at TEXT)",
    "CREATE TABLE personal_skill_drafts (id TEXT PRIMARY KEY, user_id TEXT, thread_id TEXT, skill_id TEXT, name TEXT,"
    f" description TEXT, body TEXT, status TEXT, saved_skill_id TEXT, {_SITE}, created_at TEXT, decided_at TEXT)",
    "CREATE TABLE personal_skill_folders (user_id TEXT, path TEXT, created_at TEXT)",
    "CREATE TABLE shared_skills (id TEXT, owner_user_id TEXT, source_skill_id TEXT)",
    "CREATE TABLE skill_use_log (id TEXT, kind TEXT, name TEXT, skill_id TEXT, opened_by TEXT, user_id TEXT, loginid TEXT,"
    " thread_id TEXT, source TEXT, site_origin TEXT, site_id TEXT, site_name TEXT, created_at TEXT)",
    "CREATE TABLE ext_sessions (session_id TEXT, caller_name TEXT, user_id TEXT)",
    "CREATE TABLE thread_skill_use (thread_id TEXT PRIMARY KEY, user_id TEXT, kind TEXT, name TEXT, skill_id TEXT, used_at TEXT)",
]


@pytest.fixture
def env(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.begin() as c:
        for d in _DDL:
            c.execute(text(d))
        c.execute(text("INSERT INTO app_users (id, loginid, username) VALUES ('u1','kim.a','김')"))
        c.execute(text("INSERT INTO chat_threads (id, user_id) VALUES ('t1','u1')"))
    db = types.ModuleType("db_connect")
    db.get_engine_eve = db.get_engine_adam = lambda: engine
    monkeypatch.setitem(sys.modules, "db_connect", db)
    if "bigdataquery" not in sys.modules:
        monkeypatch.setitem(sys.modules, "bigdataquery", types.ModuleType("bigdataquery"))
    for m in ("qai_store", "app_server"):
        monkeypatch.delitem(sys.modules, m, raising=False)
    import app_server
    import qai_store
    user = {"id": "u1", "loginid": "kim.a", "username": "김", "sabun": "", "deptname": ""}

    async def _user_async(_t):
        return dict(user)
    monkeypatch.setattr(app_server, "current_user", lambda _t: dict(user))
    monkeypatch.setattr(app_server, "current_user_async", _user_async)
    sent = []

    async def _agent(content, **_kw):
        sent.append(content)
        yield {"event": "done", "answer": "답", "payload": {}}
    monkeypatch.setattr(app_server, "stream_agent", _agent)

    home = tmp_path / "home"
    for name, head in (("everywhere", ""), ("two-sites", "sites: SPC, https://fdc.example.net/\n"),
                       ("yaml-list", "sites:\n  - spc\n"), ("hidden-spc", "sites: [spc]\nskillbook: hidden\n")):
        d = home / "skills" / "cat" / f"{name}-dir"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n{head}---\n\n{name} 본문", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    s = sqlite3.connect(home / "state.db")
    s.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)")
    s.executemany("INSERT INTO sessions VALUES (?,?)", [("t1", None), ("sub", "t1"), ("ext", None), ("ext-mcp-1", None)])
    s.commit()
    s.close()

    posted = []
    pkg = types.ModuleType("qp")
    pkg.__path__ = [str(PLUGIN_DIR)]
    tools = types.ModuleType("qp.tools")

    async def _post(thread_id, artifact, artifact_id=None):
        posted.append(artifact)
    tools._post_artifact = _post
    monkeypatch.setitem(sys.modules, "qp", pkg)
    monkeypatch.setitem(sys.modules, "qp.tools", tools)
    spec = importlib.util.spec_from_file_location("qp.personal_skills", PLUGIN_DIR / "personal_skills.py")
    ps = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "qp.personal_skills", ps)
    spec.loader.exec_module(ps)

    client = TestClient(app_server.app)

    def ask(content, source=None):
        r = client.post("/api/threads/t1/messages/stream", headers=H, json={"content": content, "source": source})
        assert r.status_code == 200, r.text
        return sent[-1]

    def rows():
        with engine.connect() as c:
            return [r._asdict() for r in c.execute(text(
                "SELECT role, source, site_origin, site_id, site_name FROM chat_messages ORDER BY rowid"))]
    return types.SimpleNamespace(client=client, store=qai_store, ps=ps, ask=ask, rows=rows, posted=posted)


def _call(handler, args, sid="t1"):
    return json.loads(asyncio.run(handler(args, session_id=sid)))


def _make_draft(env, name="채널 점검"):
    got = _call(env.ps.propose_handler, {"name": name, "description": "d", "body": "1. 조회"})
    assert got["status"] == "pending", got
    return got["draft_id"], env.posted[-1]["skill_draft"]


def _save(env, draft_id, **body):
    r = env.client.post(f"/api/skills/drafts/{draft_id}/save", headers=H, json=body)
    assert r.status_code == 200, r.text
    return r.json()["skill"]


def _slash(env, src=WEB):
    d = env.client.get("/api/skills", params={"site_origin": src.get("origin", "")}, headers=H).json()
    return {x["name"] for x in d["public"] + d["personal"] if x["usable"]}


def test_출처_모양():
    assert embed.clean_source(SPC | {"origin": "https://SPC.example.net/x"}) == {
        "source": "widget", "site_origin": "https://spc.example.net", "site_id": "spc", "site_name": "SPC 모니터링"}
    assert embed.clean_source(WEB | {"origin": "https://a.b"})["site_origin"] == "", "웹에는 사이트를 적지 않는다"
    for bad in (None, "widget", {}, {"kind": "x"}):
        assert not any(embed.clean_source(bad).values())
    assert embed.clean_source({"kind": "widget", "origin": "javascript:1"})["site_origin"] == ""


def test_질문과_답변마다_출처를_적는다(env):
    env.ask("하나", SPC)
    env.ask("둘", WEB)
    env.ask("셋")
    spc = {"source": "widget", "site_origin": "https://spc.example.net", "site_id": "spc", "site_name": "SPC 모니터링"}
    none = dict.fromkeys(spc, "")
    want = [spc, none | {"source": "web"}, none]
    assert env.rows() == [{"role": r, **w} for w in want for r in ("user", "assistant")]


def test_툴_호출에도_출처를_적는다(env):
    """웹·위젯 대화가 부른 툴, 위임된 하위 세션(sub → t1), 외부 MCP, hermes_ask 안의 툴, 다운로드."""
    from mcp_server import tools as T
    from qai_utils import mcp_caller

    async def my_tool(question: str, reference_id: str = "") -> str:
        return "{}"
    guarded = T._guard(my_tool, "my_tool", "qaisql")

    def call(ref, decision="trusted-host"):
        token = mcp_caller.set_caller(mcp_caller.from_decision(decision))
        try:
            asyncio.run(guarded(question="q", reference_id=ref))
        finally:
            mcp_caller.reset_caller(token)
        with env.store.get_conn() as c:
            return tuple(c.execute(text("SELECT source, site_origin, site_id, site_name FROM mcp_tool_calls "
                                        "ORDER BY rowid DESC LIMIT 1")).fetchone())
    spc = ("widget", "https://spc.example.net", "spc", "SPC 모니터링")
    env.ask("하나", SPC)
    assert call("t1+R1") == spc
    assert call("sub+R2") == spc, "위임된 하위 세션"
    env.ask("둘", WEB)
    assert call("t1+R3") == ("web", "", "", ""), "같은 대화라도 이번 질문의 출처를 따른다"
    assert call("ext-mcp-1+R4") == ("mcp", "", "", ""), "hermes_ask 안에서 게이트웨이가 부른 툴"
    assert call("t1+R5", "service-token:kim.a") == ("mcp", "", "", ""), "외부가 넘긴 대화 id 는 믿지 않는다"
    assert call("nope+R6") == ("", "", "", ""), "모르면 비운다"
    env.store.record_tool_call(tool_name="download.redeemed", caller_kind="hermes-mcp", thread_id="ext-mcp-1")
    assert env.store.list_tool_calls(tool_name="download.redeemed")[0]["source"] == "mcp"


def test_출처를_못_찾아도_툴_이력은_남는다(env, monkeypatch):
    def boom(_t):
        raise RuntimeError("db")
    monkeypatch.setattr(env.store, "_last_question_source", boom)
    cid = env.store.start_tool_call(tool_name="x", caller_kind="internal", thread_id="t1")
    env.store.record_tool_call(tool_name="x", call_id=cid, status="ok")
    row = env.store.list_tool_calls(tool_name="x")[0]
    assert cid and row["status"] == "ok" and row["source"] == ""


def test_스킬을_쓸_때마다_이력이_쌓인다(env):
    def log():
        with env.store.get_conn() as c:
            return [tuple(r) for r in c.execute(text(
                "SELECT kind, name, opened_by, loginid, source, site_id FROM skill_use_log ORDER BY rowid"))]

    def view(name, sid="t1", **args):
        assert env.ps.on_pre_tool_call("skill_view", {"name": name, **args}, session_id=sid) is None
    env.ask("/two-sites 점검", SPC)                                # 사람이 공용 스킬을
    env.ask("/two-sites 다시", SPC)
    view("everywhere-dir", "sub")                                  # 에이전트가 폴더 이름으로, 하위 세션에서
    view("everywhere", file_path="references/a.md")                # 딸린 파일 — 세지 않는다
    assert env.ps.on_pre_tool_call("skill_view", {"name": "two-sites"}, session_id="ext")["action"] == "block"
    with env.store.get_conn() as c:
        c.execute(text("INSERT INTO ext_sessions VALUES ('ext-mcp-1', 'kim.a', NULL)"))
    view("everywhere", "ext-mcp-1")                                # 외부 MCP
    assert log() == [
        ("public", "two-sites", "user", "kim.a", "widget", "spc"),
        ("public", "two-sites", "user", "kim.a", "widget", "spc"),
        ("public", "everywhere", "agent", "kim.a", "widget", "spc"),
        ("public", "everywhere", "agent", "kim.a", "mcp", ""),
    ]


def test_피드백에는_평가받은_질문의_출처를_적는다(env):
    env.ask("하나", SPC)
    with env.store.get_conn() as c:
        mid = c.execute(text("SELECT id FROM chat_messages WHERE role = 'assistant'")).scalar()
    env.ask("둘", WEB)
    r = env.client.post(f"/api/messages/{mid}/feedback", headers=H, json={"reaction": "like"})
    assert r.status_code == 200, r.text
    assert (r.json()["feedback"]["source"], r.json()["feedback"]["site_id"]) == ("widget", "spc")


def test_전용으로_저장하면_그_사이트_위젯에서만(env):
    env.ask("점검해줘", SPC)
    draft_id, card = _make_draft(env)
    assert card["site_name"] == "SPC 모니터링"
    sk = _save(env, draft_id, site_only=True)
    assert (sk["site_only"], sk["site_origin"]) == (1, SPC["origin"])
    assert env.client.get(f"/api/skills/drafts/{draft_id}", headers=H).json()["draft"]["site_only"] is True

    assert "채널 점검" in _slash(env, SPC)
    assert "채널 점검" not in _slash(env) | _slash(env, FDC)

    assert "1. 조회" in env.ask("/채널 점검 지금", SPC_DEV), "운영·개발 주소는 id 가 같으면 같은 사이트"
    assert "1. 조회" in env.ask("/채널 점검 지금", SPC)
    assert _call(env.ps.view_handler, {"skill": sk["id"]}, "sub")["body"] == "1. 조회"
    assert "채널 점검" in env.ps.on_pre_llm_call("t1", True)["context"]
    # 같은 대화를 다른 곳에서 이어가면 못 쓴다
    for src in (WEB, FDC, None):
        out = env.ask("/채널 점검 지금", src)
        assert "1. 조회" not in out and "SPC 모니터링" in out, out
        assert "전용" in _call(env.ps.view_handler, {"skill": sk["id"]})["error"]
        assert _call(env.ps.list_handler, {})["count"] == 0
        assert "채널 점검" not in env.ps.on_pre_llm_call("t1", True)["context"]


def test_위젯에서_만들면_기본이_전용이고_바꿀_수_있다(env):
    env.ask("점검해줘", SPC)
    assert _save(env, _make_draft(env, "기본값")[0])["site_only"], "위젯에서 만든 스킬의 기본은 그 사이트 전용"
    sk = _save(env, _make_draft(env)[0], site_only=False)
    assert not sk["site_only"] and "채널 점검" in _slash(env)
    r = env.client.patch(f"/api/skills/personal/{sk['id']}/scope", headers=H, json={"site_only": True})
    assert r.json()["skill"]["site_only"] and "채널 점검" not in _slash(env)
    env.client.patch(f"/api/skills/personal/{sk['id']}/scope", headers=H, json={"site_only": False})
    assert "채널 점검" in _slash(env)
    assert env.client.patch("/api/skills/personal/sk_none/scope", headers=H, json={"site_only": True}).status_code == 404


def test_목록에_이름을_나중에_넣어도_예전_스킬에_보인다(env, _sites_file):
    env.ask("점검해줘", FDC)
    draft_id, card = _make_draft(env)
    assert card["site_name"] == "fdc.example.net", "목록에 없으면 주소로 보인다"
    sk = _save(env, draft_id, site_only=True)
    _sites_file.write_text(SITES + "  - {origin: https://fdc.example.net, id: fdc, name: FDC}\n", encoding="utf-8")
    assert env.client.get(f"/api/skills/personal/{sk['id']}", headers=H).json()["skill"]["site_name"] == "FDC"


def test_웹에서_만든_스킬은_전용이_될_수_없다(env):
    env.ask("점검해줘", WEB)
    draft_id, card = _make_draft(env)
    assert card["site_name"] == ""
    sk = _save(env, draft_id, site_only=True)
    assert not sk["site_only"], "어디서도 못 쓰는 스킬이 됐다"
    assert env.client.patch(f"/api/skills/personal/{sk['id']}/scope", headers=H, json={"site_only": True}).status_code == 400


def test_못_쓰는_긴_이름_대신_짧은_이름이_돌지_않는다(env):
    env.ask("점검해줘", SPC)
    _save(env, _make_draft(env, "CD")[0], site_only=False)
    _save(env, _make_draft(env, "CD 산포")[0], site_only=True)
    out = env.ask("/CD 산포 봐줘", WEB)
    assert "1. 조회" not in out and "전용" in out, out


def test_공용_스킬은_여러_사이트를_지정한다(env):
    assert _slash(env, SPC) == {"everywhere", "two-sites", "yaml-list"}
    assert _slash(env, FDC) == {"everywhere", "two-sites"}
    assert _slash(env) == {"everywhere"}
    assert "two-sites 본문" in env.ask("/two-sites", FDC)
    assert "two-sites 본문" not in env.ask("/two-sites", WEB)


def test_에이전트도_다른_사이트_전용_공용_스킬은_못_연다(env):
    def view(name, sid="t1"):
        return env.ps.on_pre_tool_call("skill_view", {"name": name}, session_id=sid)
    env.ask("질문", FDC)
    assert view("two-sites") is None and view("everywhere") is None
    # 머리말 이름·폴더 이름·분류를 붙인 이름, 스킬북에서 숨긴 것까지
    for name in ("yaml-list", "yaml-list-dir", "cat/yaml-list-dir", "hidden-spc"):
        assert view(name)["action"] == "block", name
    note = env.ps.on_pre_llm_call("t1", True)["context"]
    assert "yaml-list" in note and "hidden-spc" in note and "two-sites" not in note
    assert view("two-sites", "ext")["action"] == "block", "WAVE 대화가 아니면 어느 사이트도 아니다"
    env.ask("질문", SPC)
    assert view("hidden-spc") is None and env.ps.on_pre_llm_call("t1", True) is None


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
