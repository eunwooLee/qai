"""셀이 거대한 표(실측: "공정 사고 LIST" — 20행 표본이 26MB)가 시스템을 터뜨리지 않는지.

같은 표 하나가 세 군데를 동시에 망가뜨렸다:
  · LLM 컨텍스트 — 툴 응답의 표본(summary)에 셀이 통째로 실렸다(input 76만 토큰)
  · 답변 저장 — 카드의 summary 가 payload 에 들어가 한 줄이 53MB
  · 엑셀 — 워커가 "종료코드 1" 로 죽고 원인도 안 남았다

  · 표본은 긴 셀을 잘라 싣고, 잘렸다고 알린다(숫자는 그대로)
  · 저장은 화면이 쓰는 카드 칸만 남긴다(summary·content 는 버린다)
  · 엑셀은 32,767자 초과·제어문자·타임존 날짜·NaN·모르는 형을 받아 넘긴다
  · 워커가 실패하면 이유가 남는다
"""

from __future__ import annotations

import datetime as dt
import io
import json
import subprocess
import sys
import tempfile
import types
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

for _name, _attrs in (("sqlalchemy", {"text": lambda s: s}),
                      ("db_connect", {"get_engine_eve": lambda: None})):
    if _name not in sys.modules:
        try:
            __import__(_name)
        except Exception:                                         # noqa: BLE001
            _m = types.ModuleType(_name)
            for _k, _v in _attrs.items():
                setattr(_m, _k, _v)
            sys.modules[_name] = _m

import qai_store  # noqa: E402
from qai_utils import common, excel  # noqa: E402

HUGE = "<html><body>" + "<p>사고 경위 상세</p>" * 3000 + "</body></html>"     # ≈ 5만 자


def _big_tab(n=20):
    return {"title": "공정 사고 LIST",
            "columns": [{"field": f, "label": f} for f in ("사고 no.", "link", "현재 copq (매)", "보고일")],
            "rows": [{"사고 no.": f"A{i}", "link": HUGE + "\x0b\x01",
                      "현재 copq (매)": 1.5 if i else float("nan"),
                      "보고일": dt.datetime(2026, 10, 1, tzinfo=dt.timezone.utc)} for i in range(n)]}


def test_sample_clips_long_cells_but_keeps_numbers():
    s = common._tabs_sample([_big_tab()], 20)[0]
    assert len(json.dumps(s, ensure_ascii=False, default=str)) < 100_000, "표본이 여전히 크다"
    assert s["cells_truncated"] == 20 and "analyze_result" in s["cell_warning"]
    assert s["rows"][1]["현재 copq (매)"] == 1.5, "숫자를 건드렸다"
    assert "셀 " in s["rows"][0]["link"] and "자 중 앞" in s["rows"][0]["link"]


def test_storage_drops_summary_and_content():
    payload = {"artifacts": [{"id": "f3507512", "result_id": "r1", "summary": common._tabs_sample([_big_tab()], 20),
                              "content": HUGE, "tabs": [_big_tab()]}]}
    slim = qai_store.slim_payload_for_storage(payload)
    a = slim["artifacts"][0]
    assert set(a) == {"id", "result_id"}, f"화면이 안 쓰는 칸이 남았다: {set(a)}"


def test_xlsx_accepts_hostile_cells():
    import openpyxl
    data = excel.tabs_to_xlsx_bytes([_big_tab(3)])
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws = wb.active
    link = ws.cell(row=2, column=2).value
    assert len(link) <= excel.XLSX_CELL_MAX and link.endswith(excel._XLSX_CUT_NOTE)
    assert "\x0b" not in link and "\x01" not in link
    assert ws.cell(row=2, column=3).value is None, "NaN 이 그대로 들어갔다"
    assert ws.cell(row=2, column=4).value == dt.datetime(2026, 10, 1)


def test_xlsx_cell_odd_types():
    assert excel._xlsx_cell(Decimal("1.25")) == Decimal("1.25")
    assert excel._xlsx_cell({"a": 1}) == '{"a": 1}'
    assert excel._xlsx_cell(object()).startswith("<object")
    assert excel._xlsx_cell(float("inf")) is None


def test_worker_builds_file_from_huge_cells():
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "r.json"
        src.write_text(json.dumps({"tabs": [_big_tab(5)]}, ensure_ascii=False, default=str), encoding="utf-8")
        out = Path(d) / "o.xlsx"
        info = excel.build_xlsx_file([("r", src)], out, fmt="auto")
        assert out.exists() and info["kind"] == "xlsx", info


def test_worker_failure_leaves_reason():
    req = json.dumps({"out": "/nonexistent-dir/x.xlsx", "fmt": "xlsx", "results": []})
    p = subprocess.run([sys.executable, "-m", "qai_utils.excel_worker"], input=req, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", cwd=str(ROOT))
    # 표가 없으면 3, 그 밖의 실패면 1 — 어느 쪽이든 1 이면 이유가 있어야 한다
    if p.returncode == 1:
        assert p.stderr.strip(), "실패했는데 이유가 안 남았다"
    req = json.dumps({"out": "/nonexistent-dir/x.xlsx", "fmt": "xlsx", "results": [["r", None]]})
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "r.json"
        src.write_text(json.dumps({"tabs": [_big_tab(1)]}, default=str), encoding="utf-8")
        req = json.dumps({"out": "/nonexistent-dir/x.xlsx", "fmt": "xlsx", "results": [["r", str(src)]]})
        p = subprocess.run([sys.executable, "-m", "qai_utils.excel_worker"], input=req, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", cwd=str(ROOT))
    assert p.returncode == 1 and ("Error" in p.stderr), f"이유가 안 남았다: rc={p.returncode} {p.stderr[-200:]!r}"


def test_preview_clip_keeps_original_rows():
    """화면 미리보기(/api/result·/rows)는 긴 셀을 잘라 보내되 원본 행은 건드리지 않는다."""
    rows = [{"회의 내용": "가" * 50_000, "n": 3}]
    clipped, cut = common._clip_rows(rows, 20_000)
    assert cut == 1 and len(clipped[0]["회의 내용"]) < 20_100 and clipped[0]["n"] == 3
    assert len(rows[0]["회의 내용"]) == 50_000, "원본 행을 고쳤다"
    src = (ROOT / "app_server.py").read_text(encoding="utf-8")
    assert src.count("_preview_rows(") >= 4, "미리보기 응답에 셀 자르기가 빠졌다"


def test_screen_folds_long_cells():
    src = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "const CELL_FOLD_CHARS" in src and "function CellTextModal" in src
    body = src.split("function CellValue(", 1)[1].split("\nfunction ", 1)[0]
    assert "useState" in body.split("if (", 1)[0], "훅이 조기 반환 뒤에 있다"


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
