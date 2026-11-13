"""엑셀 붙여넣기 → 결과 파일 + ref — 질문 글에는 표식만, 데이터는 툴 결과처럼.

    · 엑셀 복사(탭 구분)를 머리글·행으로 읽는다(빈/겹친 머리글, 짧은 행, 셀 안 줄바꿈)
    · 숫자만 있는 컬럼은 숫자로, 섞이면 글자 그대로
    · 결과 파일·앞부분 파일에 올린 사람이 남는다
    · 표식 한 줄 ↔ result_id 가 왕복된다(화면 App.jsx 와 같은 모양)
    · 대화 주인이 올린 표만 이번 턴에 등록된다 — 남의 result_id 를 적어도 안 붙는다
    · 등록되면 data_ref 가 생기고 execute_code 스테이징에 전체 행이 들어간다
    · 안내문에 표 값이 실리지 않는다

실행:  python3 -m pytest tests/test_pasted_table.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qai_utils import common  # noqa: E402
from qai_utils import pasted_table as pt  # noqa: E402

EXCEL = "EQP_ID\tSTEP\tCNT\tRATE\tMEMO\r\n" + "".join(
    f"EQP-{i:02d}\tS{100 + i}\t{40 - i}\t{9.5 - i * 0.25}\t{'메모' if i % 2 else ''}\r\n"
    for i in range(1, 31)) + "\r\n"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import mcp_server.tools.artifact.exec_staging as st
    import mcp_server.tools.artifact.reference_store as rs
    import mcp_server.tools.artifact.service_result_adapter as adapter

    res, ref, stage = tmp_path / "res", tmp_path / "ref", tmp_path / "stage"
    for d in (res, ref, stage):
        d.mkdir()
    monkeypatch.setattr(common, "RESULT_DIR", res)
    monkeypatch.setattr(common, "RESULT_HEAD_DIR", res / "_head")
    monkeypatch.setattr(rs, "get_reference_root", lambda: ref)
    monkeypatch.setattr(st, "get_reference_root", lambda: ref)
    monkeypatch.setattr(st, "get_staging_root", lambda: stage)
    monkeypatch.setattr(adapter, "get_service_result_path", lambda rid: res / f"{rid}.json")
    return {"res": res, "ref": ref, "rs": rs, "st": st}


def _turn(env, session_id: str, n: int = 1) -> str:
    """플러그인 pre_llm_call 이 하는 것처럼 이번 턴 reference 를 세션에 등록한다."""
    reference_id = f"{session_id}+REF_20261105_00000{n}_x"
    env["rs"].register_reference_context_sync(reference_id=reference_id, session_id=session_id,
                                             user_message="q")
    return reference_id


# ── 읽기 ────────────────────────────────────────────────────────────────────────

def test_엑셀_복사를_머리글과_행으로():
    cols, rows = pt.parse_tsv(EXCEL)
    assert cols == ["EQP_ID", "STEP", "CNT", "RATE", "MEMO"]
    assert len(rows) == 30 and rows[0][:3] == ["EQP-01", "S101", "39"]


def test_빈_머리글_겹친_머리글_짧은_행():
    cols, rows = pt.parse_tsv("A\t\tA\tB\n1\t2\n3\t4\t5\t6\t7\n")
    assert cols == ["A", "열2", "A_2", "B", "열5"]
    assert rows[0] == ["1", "2", "", "", ""] and len(rows[1]) == 5


def test_셀_안_줄바꿈은_한_셀():
    cols, rows = pt.parse_tsv('NAME\tNOTE\nEQP-1\t"첫 줄\n둘째 줄"\nEQP-2\tok\n')
    assert len(rows) == 2 and rows[0][1] == "첫 줄\n둘째 줄"


def test_머리글만_있으면_거절():
    with pytest.raises(pt.PasteError):
        pt.parse_tsv("A\tB\n")


# ── 저장 ────────────────────────────────────────────────────────────────────────

def test_저장_숫자_변환_올린사람(env):
    saved = pt.save_pasted_table(EXCEL, user_id=7, loginid="gd.kim")
    assert saved["rows"] == 30 and saved["cols"] == 5
    assert pt.MARKER_RE.pattern  # 형식 확인은 아래 왕복 테스트
    tab = json.loads((env["res"] / f"{saved['result_id']}.json").read_text(encoding="utf-8"))["tabs"][0]
    r0 = tab["rows"][0]
    assert r0["CNT"] == 39 and isinstance(r0["CNT"], int)          # 정수 컬럼
    assert r0["RATE"] == 9.25                                      # 실수 컬럼
    assert r0["STEP"] == "S101"                                    # 글자 컬럼
    assert tab["rows"][1]["MEMO"] is None or tab["rows"][1]["MEMO"] == ""  # 빈칸
    head = common.load_result_head(saved["result_id"])
    assert head[0]["pasted_by_user_id"] == "7" and head[0]["source"] == pt.PASTE_TOOL_NAME
    assert head[0]["total_rows"] == 30


def test_표식_왕복():
    rid = "paste_20261105_101010_12345678-aaaa-bbbb-cccc-1234567890ab"
    line = pt.build_marker(1, rid, 2300, 5)
    assert line == f"[붙여넣은 표 1 · 2,300행 × 5열 · result_id={rid}]"
    found = pt.find_markers(f"이 표 봐줘\n\n{line}\n{line}")
    assert found == [{"n": 1, "label": "표 1", "result_id": rid, "rows": 2300, "cols": 5}]


def test_화면과_표식_모양이_같다():
    src = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert '`[붙여넣은 표 ${i + 1} · ${t.rows.toLocaleString("en-US")}행 × ${t.cols}열 · result_id=${t.result_id}]`' in src


# ── 턴 등록 ─────────────────────────────────────────────────────────────────────

def test_주인이_올린_표만_등록되고_스테이징된다(env, monkeypatch):
    saved = pt.save_pasted_table(EXCEL, user_id=7)
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "7")
    reference_id = _turn(env, "threadA")
    msg = "증가한 설비만 정리해줘\n\n" + pt.build_marker(1, saved["result_id"], 30, 5)
    reg = pt.register_for_turn(reference_id=reference_id, session_id="threadA", user_message=msg)
    assert not reg["rejected"], reg
    t = reg["tables"][0]
    assert t["rows"] == 30 and t["columns"][0] == "EQP_ID" and len(t["ref"]) == 8
    assert t["data_ref"] == f"DATA::{saved['result_id']}::0"

    # 조회 결과처럼 찾히고, execute_code 스테이징에 전체 행이 들어간다
    found = env["rs"].find_source_refs_sync(reference_id=reference_id, scope="session")
    assert any(f["data_ref"] == t["data_ref"] and f["tool_name"] == pt.PASTE_TOOL_NAME for f in found)
    manifest = env["st"].stage_current_turn(reference_id=reference_id)
    art = [a for a in manifest["artifacts"] if a["data_ref"] == t["data_ref"]][0]
    assert art["rows"] == 30 and not art["clipped"]

    # 툴 입력(source_refs)으로도 읽힌다
    frames = env["rs"].load_data_refs_sync(reference_id=reference_id, data_refs=[t["data_ref"]])
    assert len(frames[t["data_ref"]]) == 30

    # 소유권 판정도 '내 것'
    v = env["rs"].check_result_ownership_sync(reference_id=reference_id, result_id=saved["result_id"])
    assert v["verdict"] == "own"


def test_남의_표는_안_붙는다(env, monkeypatch):
    saved = pt.save_pasted_table(EXCEL, user_id=7)
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "99")     # 다른 사람 대화
    reference_id = _turn(env, "threadB")
    reg = pt.register_for_turn(reference_id=reference_id, session_id="threadB",
                               user_message=pt.build_marker(1, saved["result_id"], 30, 5))
    assert not reg["tables"] and "올린 표가 아닙니다" in reg["rejected"][0]["reason"]
    assert not env["rs"].find_source_refs_sync(reference_id=reference_id, scope="session")


def test_주인을_모르면_안_붙는다(env, monkeypatch):
    saved = pt.save_pasted_table(EXCEL, user_id=7)
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: None)
    reference_id = _turn(env, "threadC")
    reg = pt.register_for_turn(reference_id=reference_id, session_id="threadC",
                               user_message=pt.build_marker(1, saved["result_id"], 30, 5))
    assert not reg["tables"] and reg["rejected"]


def test_조회결과_result_id_를_표식에_적어도_안_붙는다(env, monkeypatch):
    """표식 정규식은 paste_ 만 받는다 — sql_ 결과를 붙여넣기로 둔갑시킬 수 없다."""
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "7")
    msg = "[붙여넣은 표 1 · 3행 × 2열 · result_id=sql_20261105_101010_12345678-aaaa-bbbb-cccc-1234567890ab]"
    assert pt.find_markers(msg) == []


def test_지워진_표는_사유와_함께(env, monkeypatch):
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "7")
    reference_id = _turn(env, "threadD")
    rid = "paste_20261105_101010_12345678-aaaa-bbbb-cccc-1234567890ab"
    reg = pt.register_for_turn(reference_id=reference_id, session_id="threadD",
                               user_message=pt.build_marker(1, rid, 3, 2))
    assert not reg["tables"] and "찾지 못했습니다" in reg["rejected"][0]["reason"]
    assert "다시 붙여넣어" in pt.context_block(reg)


def test_안내문에_표_값이_없다(env, monkeypatch):
    saved = pt.save_pasted_table(EXCEL, user_id=7)
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "7")
    reference_id = _turn(env, "threadE")
    reg = pt.register_for_turn(reference_id=reference_id, session_id="threadE",
                               user_message=pt.build_marker(1, saved["result_id"], 30, 5))
    block = pt.context_block(reg)
    assert "[QAI_PASTED_TABLES]" in block and reg["tables"][0]["data_ref"] in block
    assert "EQP-01" not in block and "S101" not in block               # 값은 싣지 않는다
    assert "30행 × 5열" in block


def test_표식이_없으면_아무것도_안_한다(env):
    reg = pt.register_for_turn(reference_id="x+REF", session_id="x", user_message="그냥 질문")
    assert reg == {"tables": [], "rejected": []} and pt.context_block(reg) == ""


# ── 스킬 표 ────────────────────────────────────────────────────────────────────

SKILL_BODY = """## 절차
1. 아래 기준정보로 CPK 를 계산한다(source_refs = 기준정보)

```표 기준정보
| step_seq | item_id | grade |
|----------|---------|-------|
| 0101     | CD_MAIN | A     |
| S202     | OVL\\|X  | B     |
```

```sql
SELECT step_seq\tFROM t
```

```
step_seq\tcpk
S101\t1.2
```
"""


def test_표_블록만_저장하고_표식으로_바꾼다(env):
    body, tables = pt.expand_skill_tables(SKILL_BODY, user_id=7)
    assert len(tables) == 1 and tables[0]["name"] == "기준정보", tables
    t = tables[0]
    assert t["rows"] == 2 and t["columns"] == ["step_seq", "item_id", "grade"]
    assert f"[스킬 표 기준정보 · 2행 × 3열 · result_id={t['result_id']}]" in body, body
    assert "```sql" in body and "S101\t1.2" in body, "표시 없는 블록·코드 블록을 건드렸다"
    assert "| 0101" not in body, "표 값이 본문에 남았다"
    rows = json.loads((env["res"] / f"{t['result_id']}.json").read_text(encoding="utf-8"))["tabs"][0]["rows"]
    assert rows[0]["step_seq"] == "0101", "코드값이 숫자로 바뀌었다(0 이 사라짐)"
    assert rows[1]["item_id"] == "OVL|X", "\\| 가 칸 안 글자로 안 읽혔다"


def test_같은_표는_같은_파일을_다시_쓴다(env):
    _, a = pt.expand_skill_tables(SKILL_BODY, user_id=7)
    _, b = pt.expand_skill_tables(SKILL_BODY, user_id=7)
    _, c = pt.expand_skill_tables(SKILL_BODY, user_id=8)
    assert a[0]["result_id"] == b[0]["result_id"], "같은 표인데 새 파일을 만들었다"
    assert a[0]["result_id"] != c[0]["result_id"], "다른 사용자와 파일을 나눠 쓴다(주인이 갈린다)"
    assert len(list(env["res"].glob("paste_*.json"))) == 2


def test_탭_구분_표도_되고_이름은_선택(env):
    body, tables = pt.expand_skill_tables("```표\nstep_seq\titem_id\nS1\tA\n```", user_id=7)
    assert tables[0]["name"] == "표1" and "[스킬 표 표1 · 1행 × 2열" in body


def test_못_읽는_표는_그대로_두고_알린다(env):
    body, tables = pt.expand_skill_tables("```표 빈표\nstep_seq\n```", user_id=7)
    assert not tables and "읽지 못했다" in body and "```표 빈표" in body


def test_스킬_표식도_턴에_등록된다(env, monkeypatch):
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "7")
    body, tables = pt.expand_skill_tables(SKILL_BODY, user_id=7)
    reference_id = _turn(env, "threadS")
    reg = pt.register_for_turn(reference_id=reference_id, session_id="threadS", user_message=body)
    assert not reg["rejected"] and reg["tables"][0]["label"] == "스킬 표 '기준정보'", reg
    block = pt.context_block(reg)
    assert "스킬 표 '기준정보': data_ref=" in block and "0101" not in block
    frames = env["rs"].load_data_refs_sync(reference_id=reference_id, data_refs=[reg["tables"][0]["data_ref"]])
    df = list(frames.values())[0]
    assert list(df["step_seq"]) == ["0101", "S202"]


def test_register_tables_는_바로_등록(env):
    _, tables = pt.expand_skill_tables(SKILL_BODY, user_id=7)
    reference_id = _turn(env, "threadV")
    out = pt.register_tables(reference_id=reference_id, tables=tables)
    assert out[0]["data_ref"] == f"DATA::{tables[0]['result_id']}::0" and len(out[0]["ref"]) == 8
    found = env["rs"].find_source_refs_sync(reference_id=reference_id, scope="current")
    assert any(f["data_ref"] == out[0]["data_ref"] for f in found)


def _plugin():
    import importlib.util
    path = ROOT / ".hermes" / "plugins" / "qai-data-reference" / "__init__.py"
    spec = importlib.util.spec_from_file_location("qdr_for_paste_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._ping = lambda *a, **k: None
    return mod


def test_플러그인_턴시작에서_스킬_표식도_등록한다(env, monkeypatch):
    """회귀: 플러그인 입구가 '[붙여넣은 표 ' 만 보고 '[스킬 표 ' 를 건너뛰어 /스킬명 의 표가 등록되지 않았다
    (운영: source_refs 가 '같은 session 에서 찾지 못함' 으로 실패)."""
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "7")
    body, tables = pt.expand_skill_tables(SKILL_BODY, user_id=7)
    plugin = _plugin()
    out = plugin.on_pre_llm_call(session_id="threadP", user_message="스킬 실행\n" + body, turn_id="T-p1")
    ctx = out["context"]
    data_ref = f"DATA::{tables[0]['result_id']}::0"
    assert "[QAI_PASTED_TABLES]" in ctx and data_ref in ctx, ctx[:400]
    ref_id = plugin._active_reference_by_session["threadP"]
    frames = env["rs"].load_data_refs_sync(reference_id=ref_id, data_refs=[data_ref])
    assert len(frames[data_ref]) == 2


def test_data_ref_대신_result_id_나_ref_를_넣어도_찾는다(env, monkeypatch):
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "7")
    body, tables = pt.expand_skill_tables(SKILL_BODY, user_id=7)
    rid = tables[0]["result_id"]
    reference_id = _turn(env, "threadR")
    pt.register_for_turn(reference_id=reference_id, session_id="threadR", user_message=body)
    ref8 = rid.rsplit("_", 1)[-1].split("-", 1)[0]
    for key in (rid, ref8):
        frames = env["rs"].load_data_refs_sync(reference_id=reference_id, data_refs=[key])
        assert len(frames[key]) == 2, key
    # 등록되지 않은 결과는 여전히 못 찾는다
    other = pt.save_pasted_table("a\tb\n1\t2\n", user_id=7)["result_id"]
    with pytest.raises(ValueError):
        env["rs"].load_data_refs_sync(reference_id=reference_id, data_refs=[other])


def test_load_data_refs_는_호출부가_더_넘기는_인자도_받는다(env, monkeypatch):
    """운영 실측: _common.prepare_source_data 가 consumer_tool_name 을 넘겨 TypeError 로 툴이 죽었다."""
    import asyncio
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "7")
    body, tables = pt.expand_skill_tables(SKILL_BODY, user_id=7)
    reference_id = _turn(env, "threadK")
    pt.register_for_turn(reference_id=reference_id, session_id="threadK", user_message=body)
    ref = f"DATA::{tables[0]['result_id']}::0"
    frames = asyncio.run(env["rs"].load_data_refs(reference_id=reference_id, data_refs=[ref],
                                                  consumer_tool_name="quality_metro_extract_cpk_ppk",
                                                  something_new=1))
    assert len(frames[ref]) == 2
    with pytest.raises(ValueError, match="받는 툴: quality_metro_extract_cpk_ppk"):
        asyncio.run(env["rs"].load_data_refs(reference_id=reference_id, data_refs=["DATA::nope::0"],
                                             consumer_tool_name="quality_metro_extract_cpk_ppk"))


def test_D16_소비자_툴이면_로드_상한을_넘긴다(env, monkeypatch):
    """운영 쪽 D16: consumer_tool_name 이 있으면 row_cap_policy.get_load_limit(소비자, 소스툴) 로
    로드 상한을 정해 load_service_tabs_sync(max_rows=) 로 넘긴다. 없으면 max_rows 를 안 넘긴다."""
    import qai_utils.row_cap_policy as rcp
    monkeypatch.setattr(pt, "_thread_owner_id", lambda sid: "7")
    body, tables = pt.expand_skill_tables(SKILL_BODY, user_id=7)
    reference_id = _turn(env, "threadD16")
    pt.register_for_turn(reference_id=reference_id, session_id="threadD16", user_message=body)
    ref = f"DATA::{tables[0]['result_id']}::0"

    seen = []
    real = env["rs"].load_service_tabs_sync

    def fake_load(rid, **kw):
        seen.append(kw)
        return real(rid)
    monkeypatch.setattr(env["rs"], "load_service_tabs_sync", fake_load)
    monkeypatch.setattr(rcp, "get_load_limit",
                        lambda consumer, source: 7_000_000 if consumer == "quality_metro_extract_cpk_ppk"
                        and source == pt.PASTE_TOOL_NAME else None, raising=False)

    env["rs"].load_data_refs_sync(reference_id=reference_id, data_refs=[ref],
                                  consumer_tool_name="quality_metro_extract_cpk_ppk")
    env["rs"].load_data_refs_sync(reference_id=reference_id, data_refs=[ref])
    env["rs"].load_data_refs_sync(reference_id=reference_id, data_refs=[ref], consumer_tool_name="other_tool")
    assert seen == [{"max_rows": 7_000_000}, {}, {}], seen
