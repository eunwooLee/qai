"""엑셀 변환 — 같은 파일을, 행 수에 비례하지 않는 메모리로 만드는가.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
tabs_to_xlsx_bytes 는 화면 다운로드·메일 첨부·외부 다운로드가 모두 쓰는 한 함수다.
일반 모드 openpyxl 은 셀마다 파이썬 객체를 쌓아서 10만 행에 +626MB 를 먹었다
(qai_utils/excel.py 머리말). 이 프로세스는 MCP 서버와 에이전트 턴을 같이 이고 있어서
다운로드 하나가 툴 호출까지 같이 죽일 수 있었다. write-only 로 바꿨다.

여기서 확인하는 것
    · write-only 로 만드는가                  ← 일반 모드로 되돌아가면 피크가 돌아온다
    · 메모리가 행 수에 비례해 늘지 않는가      ← 위가 지켜졌는지 결과로 한 번 더
    · 결과물이 예전과 같은가                   ← 화면에서 받은 것과 메일 첨부가 같아야 한다
        시트 순서·제목(금지문자·31자·중복), 헤더 서식, 값, 빈 탭
    · 깨진 입력에서 예전과 같은 오류를 내는가  ← 호출부가 그 오류로 사용자 메시지를 만든다

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_excel.py
"""

from __future__ import annotations

import datetime
import io
import sys
import time
import tracemalloc
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils.excel import tabs_to_xlsx_bytes  # noqa: E402


def _cols(*fields):
    return [{"field": f, "label": f.upper()} for f in fields]


def _load(data: bytes):
    import openpyxl
    return openpyxl.load_workbook(io.BytesIO(data))


def test_uses_write_only_mode():
    import openpyxl
    seen: list = []
    real = openpyxl.Workbook

    def spy(*args, **kwargs):
        seen.append(kwargs.get("write_only", False))
        return real(*args, **kwargs)

    openpyxl.Workbook = spy
    try:
        tabs_to_xlsx_bytes([{"title": "t", "columns": _cols("a"), "rows": [{"a": 1}]}])
    finally:
        openpyxl.Workbook = real
    assert seen == [True], f"write-only 가 아니다: {seen} — 행 수만큼 메모리를 먹는다"


def test_memory_does_not_scale_with_rows():
    cols = [{"field": f"c{i}", "label": f"c{i}"} for i in range(10)]
    rows = [{f"c{i}": (j if i % 2 else f"LOT{j:06d}") for i in range(10)} for j in range(10_000)]
    tabs = [{"title": "t", "columns": cols, "rows": rows}]
    tabs_to_xlsx_bytes(tabs[:0] or [{"title": "w", "columns": _cols("a"), "rows": []}])  # import 비용 제외
    tracemalloc.start()
    try:
        tabs_to_xlsx_bytes(tabs)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # 일반 모드는 이 크기에서 ≈ +28MB, write-only 는 ≈ +1MB 였다.
    assert peak < 10 * 1024 * 1024, f"1만 행 변환이 {peak / 2**20:.1f}MB 를 더 썼다 — 셀을 쌓고 있다"


def test_values_and_header_style():
    when = datetime.datetime(2026, 10, 2, 9, 30)
    data = tabs_to_xlsx_bytes([{
        "title": "결과",
        "columns": _cols("n", "f", "s", "b", "none", "dt"),
        "rows": [
            {"n": 1, "f": 2.5, "s": "LOT001", "b": True, "none": None, "dt": when},
            {"n": -3, "f": 0.0, "s": "한글 값", "b": False},
        ],
    }])
    ws = _load(data)["결과"]
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    assert rows[0] == ["N", "F", "S", "B", "NONE", "DT"], f"헤더가 라벨이 아니다: {rows[0]}"
    assert rows[1] == [1, 2.5, "LOT001", True, None, when], f"값이 바뀌었다: {rows[1]}"
    assert rows[2] == [-3, 0.0, "한글 값", False, None, None], f"빠진 키가 빈칸이 아니다: {rows[2]}"
    for cell in ws[1]:
        assert cell.font.b, "헤더가 굵지 않다"
        assert cell.font.color.rgb.endswith("FFFFFF"), "헤더 글자색이 바뀌었다"
        assert cell.fill.fill_type == "solid" and cell.fill.fgColor.rgb.endswith("2563EB"), \
            "헤더 배경이 바뀌었다 — 화면 다운로드와 메일 첨부의 모양이 달라진다"


def test_label_falls_back_to_field():
    ws = _load(tabs_to_xlsx_bytes([{"title": "t", "columns": [{"field": "x"}], "rows": [{"x": 1}]}]))["t"]
    assert ws["A1"].value == "x"


def test_sheet_titles_sanitized_truncated_and_unique():
    long = "아주아주아주아주아주아주아주아주긴제목입니다_정말로_길어요_31자넘음"
    wb = _load(tabs_to_xlsx_bytes([
        {"title": "FDC/알람:요약?*[1]", "columns": _cols("a"), "rows": [{"a": 1}]},
        {"title": long, "columns": _cols("a"), "rows": [{"a": 2}]},
        {"title": long, "columns": _cols("a"), "rows": [{"a": 3}]},
        {"title": "", "columns": _cols("a"), "rows": [{"a": 4}]},
    ]))
    names = wb.sheetnames
    assert names[0] == "FDC_알람_요약___1_", f"금지문자를 안 걸렀다: {names[0]}"
    assert len(names[1]) <= 31 and len(names[2]) <= 31, "31자를 넘겼다"
    assert names[1] != names[2] and names[2].endswith("_2"), f"중복 제목을 안 갈랐다: {names}"
    assert names[3] == "결과4", f"빈 제목의 기본값이 바뀌었다: {names[3]}"
    assert [wb[n]["A2"].value for n in names] == [1, 2, 3, 4], "시트 순서가 바뀌었다"


def test_tab_without_columns_is_empty_sheet_and_others_survive():
    wb = _load(tabs_to_xlsx_bytes([
        {"title": "빈탭", "columns": [], "rows": [{"a": 1}]},
        {"title": "헤더만", "columns": _cols("a", "b"), "rows": []},
    ]))
    assert wb.sheetnames == ["빈탭", "헤더만"]
    assert [[c.value for c in r] for r in wb["빈탭"].iter_rows()] == [], "컬럼 없는 탭에 뭔가 썼다"
    assert [[c.value for c in r] for r in wb["헤더만"].iter_rows()] == [["A", "B"]]


def test_same_errors_as_before_on_bad_input():
    """호출부(다운로드·메일)가 이 오류를 잡아 사용자 메시지를 만든다 — 종류가 바뀌면 안 된다."""
    try:
        tabs_to_xlsx_bytes([])
    except ValueError:
        pass
    else:
        raise AssertionError("표가 없는데 ValueError 가 안 났다")


def test_dirty_cells_are_cleaned_not_fatal():
    """예전엔 제어문자 셀(IllegalCharacterError)·dict 셀(ValueError)에서 엑셀 생성이 통째로
    죽었다 — 셀에 회의록·HTML 전문이 든 표에서 "종료코드 1" 로 실패했다. 이제 셀을 정리해 쓴다."""
    import io

    import openpyxl
    data = tabs_to_xlsx_bytes([{"title": "t", "columns": _cols("a", "b"),
                                "rows": [{"a": "bad\x01char", "b": {"k": 1}}]}])
    ws = openpyxl.load_workbook(io.BytesIO(data)).active
    assert ws.cell(row=2, column=1).value == "badchar"
    assert ws.cell(row=2, column=2).value == '{"k": 1}'


# ── 답변 하나의 표 전체 다운로드 ─────────────────────────────────────────────

def _tab(title, n):
    return {"title": title, "columns": [{"field": "lot", "label": "LOT"}],
            "rows": [{"lot": f"L{i}"} for i in range(n)]}


def test_combine_single_result_is_unchanged():
    from qai_utils.excel import combine_result_tabs
    tabs = [_tab("result", 2), _tab("rawdata", 3)]
    assert combine_result_tabs([("r1", tabs)]) == tabs, "결과가 하나면 개별 다운로드와 같아야 한다"


def test_combine_numbers_sheets_and_adds_index():
    import openpyxl
    from qai_utils.excel import combine_result_tabs
    combined = combine_result_tabs([
        ("r1", [_tab("result", 2), _tab("rawdata", 3)]),
        ("r2", None),                                   # 보관기간이 지나 지워진 결과
        ("r3", [_tab("result", 4)]),
    ])
    titles = [t["title"] for t in combined]
    assert titles == ["목록", "1_result", "1_rawdata", "3_result"], titles

    index = combined[0]["rows"]
    assert [(r["카드"], r["시트"], r["행 수"]) for r in index] == [
        (1, "1_result", 2), (1, "1_rawdata", 3), (2, "", None), (3, "3_result", 4)]
    assert "파일 없음" in index[2]["비고"], "지워진 결과를 목록에 안 알렸다"

    wb = openpyxl.load_workbook(io.BytesIO(tabs_to_xlsx_bytes(combined)), read_only=True)
    assert wb.sheetnames == titles
    rows = list(wb["3_result"].iter_rows(values_only=True))
    assert rows[0] == ("LOT",) and len(rows) == 5


def test_combine_all_missing_is_empty():
    from qai_utils.excel import combine_result_tabs
    assert combine_result_tabs([("r1", None), ("r2", [])]) == []


def test_combined_endpoint_returns_one_workbook():
    """app_server 의 엔드포인트를 소스 그대로 떼어 실제 결과 파일로 돌린다."""
    import ast
    import json as _json
    import re as _re
    from typing import Optional

    import openpyxl
    try:
        from fastapi import Header, HTTPException
    except ImportError:
        print("        (fastapi 없음 — 건너뜀)")
        return
    from qai_utils.common import RESULT_DIR, RESULT_HEAD_DIR, save_result

    app = REPO_ROOT / "app_server.py"
    tree = ast.parse(app.read_text(encoding="utf-8"))
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef)
           and n.name in ("download_excel_combined", "_xlsx_response")]
    for fn in fns:
        fn.decorator_list = []
    from qai_utils.brand import BRAND
    ns = {"Optional": Optional, "Header": Header, "HTTPException": HTTPException, "Path": Path,
          "BRAND": BRAND,
          "current_user": lambda t: {"id": "u"}, "RESULT_DIR": RESULT_DIR,
          "_RESULT_ID_RE": _re.compile(r"^[a-zA-Z0-9_-]+$"),
          "print": lambda *a, **k: None}
    exec(compile(ast.Module(body=fns, type_ignores=[]), str(app), "exec"), ns)

    made = [save_result([_tab("result", 2)], node="test_xl"),
            save_result([_tab("result", 3), _tab("raw", 1)], node="test_xl")]
    try:
        res = ns["download_excel_combined"](",".join(made + [made[0], "tool_gone_1"]),
                                            x_session_token="tok")
        wb = openpyxl.load_workbook(io.BytesIO(res.body), read_only=True)
        assert wb.sheetnames == ["목록", "1_result", "2_result", "2_raw"], wb.sheetnames
        assert 'filename="WAVE_results_' in res.headers["content-disposition"]

        for bad in ("", "../x", ",".join(f"r{i}" for i in range(31))):
            try:
                ns["download_excel_combined"](bad, x_session_token="tok")
            except HTTPException as e:
                assert e.status_code == 400, (bad, e.status_code)
            else:
                raise AssertionError(f"막아야 할 입력을 받았다: {bad[:30]!r}")
        try:
            ns["download_excel_combined"]("tool_gone_1,tool_gone_2", x_session_token="tok")
        except HTTPException as e:
            assert e.status_code == 404
        else:
            raise AssertionError("받을 표가 없는데 빈 엑셀을 줬다")
    finally:
        for rid in made:
            for d in (RESULT_DIR, RESULT_HEAD_DIR):
                (d / f"{rid}.json").unlink(missing_ok=True)


def test_frontend_shows_combined_button_only_for_two_or_more_results():
    src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "action={<ResultsDownloadButton artifacts={artifacts} token={token} />}" in src, \
        "버튼이 답변에 배선되지 않았다"
    assert '{action ? <div className="feedback-bar-actions">{action}</div> : null}' in src, \
        "버튼 자리가 좋아요·싫어요 줄이 아니다"
    assert "if (ids.length < 2) return null;" in src, "카드 한 장일 때도 버튼이 뜬다"
    assert "/api/results/excel?" in src



# ── 엑셀은 별도 프로세스에서 만든다 ──────────────────────────────────────────

def _save_tmp(tabs):
    from qai_utils.common import save_result
    return save_result(tabs, node="test_xl")


def _drop(rids):
    from qai_utils.common import RESULT_DIR, RESULT_HEAD_DIR
    for rid in rids:
        for d in (RESULT_DIR, RESULT_HEAD_DIR):
            (d / f"{rid}.json").unlink(missing_ok=True)


def test_worker_builds_the_same_workbook_as_in_process():
    import openpyxl
    import tempfile
    from qai_utils.common import RESULT_DIR
    from qai_utils.excel import build_xlsx_file, combine_result_tabs

    rids = [_save_tmp([_tab("result", 3), _tab("raw", 2)]), _save_tmp([_tab("result", 4)])]
    try:
        for chosen in (rids[:1], rids):
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "o.xlsx"
                info = build_xlsx_file([(r, RESULT_DIR / f"{r}.json") for r in chosen], out)
                # 경로로 열면(read_only) close() 전까지 파일을 잡고 있어 Windows 에서 임시 폴더를
                # 못 지운다(WinError 32). 바이트로 읽어 연다.
                got = openpyxl.load_workbook(io.BytesIO(out.read_bytes()), read_only=True)
                import json as _json
                tabs = combine_result_tabs([(r, _json.loads((RESULT_DIR / f"{r}.json")
                                            .read_text(encoding="utf-8"))["tabs"]) for r in chosen])
                want = openpyxl.load_workbook(io.BytesIO(tabs_to_xlsx_bytes(tabs)), read_only=True)
                assert got.sheetnames == want.sheetnames
                for name in got.sheetnames:
                    assert list(got[name].iter_rows(values_only=True)) == \
                        list(want[name].iter_rows(values_only=True)), name
                assert info["rows"] == sum(len(t["rows"]) for t in tabs) and info["bytes"] > 0
    finally:
        _drop(rids)


def test_worker_reports_no_tables():
    import tempfile
    from qai_utils.excel import NoTablesError, build_xlsx_file
    with tempfile.TemporaryDirectory() as tmp:
        try:
            build_xlsx_file([("gone", None)], Path(tmp) / "o.xlsx")
        except NoTablesError:
            return
    raise AssertionError("표가 없는데 실패로 알리지 않았다")


def test_server_stays_responsive_while_building():
    """서버 안(스레드)에서 만들면 그동안 이벤트 루프가 버벅였다 — 별도 프로세스면 안 막힌다."""
    import asyncio
    import tempfile
    from qai_utils.common import RESULT_DIR
    from qai_utils.excel import build_xlsx_file

    rows = [{"lot": f"LOT_{r:07d}", "step": f"S{r % 500}", "val": r * 0.1, "desc": f"설명 {r}"}
            for r in range(150_000)]
    rid = _save_tmp([{"title": "big", "columns": [{"field": k, "label": k} for k in rows[0]],
                      "rows": rows}])
    del rows

    async def go(tmp):
        gaps, stop = [], asyncio.Event()

        async def tick():
            last = time.perf_counter()
            while not stop.is_set():
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now
        t = asyncio.create_task(tick())
        await asyncio.to_thread(build_xlsx_file, [(rid, RESULT_DIR / f"{rid}.json")],
                                Path(tmp) / "o.xlsx")
        stop.set()
        await t
        return max(gaps)

    import time
    try:
        with tempfile.TemporaryDirectory() as tmp:
            worst = asyncio.run(go(tmp))
        assert worst < 0.2, f"엑셀을 만드는 동안 이벤트 루프가 {worst:.2f}s 멈췄다"
    finally:
        _drop([rid])


def test_server_paths_use_the_worker():
    src = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    for fn in ("def download_excel(", "def download_excel_combined(", "def send_pending_mail("):
        body = src[src.index(fn):]
        body = body[:body.index("\n@app.")] if "\n@app." in body else body
        assert "tabs_to_xlsx_bytes" not in body, f"{fn} 이 서버 안에서 엑셀을 만든다"
    assert "build_xlsx_file(" in src



# ── 전체 다운로드: 탭마다 CSV, zip 하나 ──────────────────────────────────────

def test_csv_zip_has_one_csv_per_tab_and_an_index():
    import csv
    import tempfile
    import zipfile
    from qai_utils.excel import combine_result_tabs, write_tabs_csv_zip

    combined = combine_result_tabs([
        ("r1", [_tab("result", 2), {"title": "raw:data", "columns": [{"field": "v", "label": "값"}],
                                    "rows": [{"v": 1.5}, {"v": None}, {"v": {"a": 1}}]}]),
        ("r2", None),
        ("r3", [_tab("result", 3)]),
    ])
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "o.zip"
        write_tabs_csv_zip(combined, out)
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            assert names == ["00_목록.csv", "1_result.csv", "1_raw_data.csv", "3_result.csv"], names
            raw = z.read("1_raw_data.csv")
            assert raw.startswith(b"\xef\xbb\xbf"), "BOM 이 없으면 엑셀에서 한글이 깨진다"
            rows = list(csv.reader(raw.decode("utf-8-sig").splitlines()))
            assert rows == [["값"], ["1.5"], [""], ['{"a": 1}']], rows
            index = list(csv.reader(z.read("00_목록.csv").decode("utf-8-sig").splitlines()))
            assert index[0] == ["카드", "시트", "표 제목", "행 수", "result_id", "비고"]
            assert any("파일 없음" in r[-1] for r in index[1:]), "지워진 결과를 목록에 안 알렸다"
            res = list(csv.reader(z.read("3_result.csv").decode("utf-8-sig").splitlines()))
            assert res[0] == ["LOT"] and len(res) == 4


def test_csv_zip_is_much_faster_than_xlsx_for_big_tables():
    import tempfile
    from qai_utils.excel import write_tabs_csv_zip
    tabs = [{"title": "big", "columns": [{"field": f"c{i}", "label": f"c{i}"} for i in range(8)],
             "rows": [{f"c{i}": f"v{r}_{i}" for i in range(8)} for r in range(60_000)]}]
    with tempfile.TemporaryDirectory() as tmp:
        t = time.perf_counter()
        write_tabs_csv_zip(tabs, Path(tmp) / "o.zip")
        t_zip = time.perf_counter() - t
    t = time.perf_counter()
    tabs_to_xlsx_bytes(tabs)
    t_xlsx = time.perf_counter() - t
    assert t_zip * 3 < t_xlsx, f"CSV zip {t_zip:.2f}s 가 엑셀 {t_xlsx:.2f}s 보다 충분히 빠르지 않다"


def test_combined_endpoint_serves_csv_zip_through_the_worker():
    import ast
    import re as _re
    import zipfile
    from typing import Optional
    try:
        from fastapi import Header, HTTPException
    except ImportError:
        print("        (fastapi 없음 — 건너뜀)")
        return
    from qai_utils.common import RESULT_DIR

    app = REPO_ROOT / "app_server.py"
    tree = ast.parse(app.read_text(encoding="utf-8"))
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef)
           and n.name in ("download_excel_combined", "_xlsx_response")]
    for fn in fns:
        fn.decorator_list = []
    from qai_utils.brand import BRAND
    ns = {"Optional": Optional, "Header": Header, "HTTPException": HTTPException, "Path": Path,
          "BRAND": BRAND,
          "current_user": lambda t: {"id": "u"}, "RESULT_DIR": RESULT_DIR,
          "_RESULT_ID_RE": _re.compile(r"^[a-zA-Z0-9_-]+$"), "print": lambda *a, **k: None}
    exec(compile(ast.Module(body=fns, type_ignores=[]), str(app), "exec"), ns)

    rids = [_save_tmp([_tab("result", 2)]), _save_tmp([_tab("result", 3), _tab("raw", 1)])]
    try:
        res = ns["download_excel_combined"](",".join(rids), "csvzip", "tok")
        assert res.media_type == "application/zip"
        assert 'filename="WAVE_results_' in res.headers["content-disposition"]
        assert res.headers["content-disposition"].rstrip('"').endswith(".zip")
        with zipfile.ZipFile(io.BytesIO(res.body)) as z:
            assert z.namelist() == ["00_목록.csv", "1_result.csv", "2_result.csv", "2_raw.csv"]
        try:
            ns["download_excel_combined"](",".join(rids), "pdf", "tok")
        except HTTPException as e:
            assert e.status_code == 400
        else:
            raise AssertionError("모르는 형식을 받았다")
    finally:
        _drop(rids)


def test_frontend_downloads_use_auto_format():
    src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert 'fmt: "auto"' in src, "전체 다운로드가 자동 형식(xlsx 또는 xlsx+CSV zip)을 요청하지 않는다"
    assert '"전체 다운로드"' in src
    # 두 버튼 모두 응답 형식으로 확장자를 정한다 — xlsx 로 박아 두면 zip 이 .xlsx 로 저장된다.
    assert src.count("ext: downloadExt(res)") == 2, "카드별·전체 다운로드가 응답 형식을 안 읽는다"
    assert "link.download = `${resultId}.${ext}`;" in src


# ── 자동 형식: 작으면 xlsx 하나, 5만 행 넘는 탭은 CSV 로 빼서 zip ─────────────────

def _with_max_rows(n):
    import qai_utils.excel as xl

    class _Ctx:
        def __enter__(self):
            self.saved = xl.XLSX_MAX_ROWS
            xl.XLSX_MAX_ROWS = n
        def __exit__(self, *exc):
            xl.XLSX_MAX_ROWS = self.saved
    return _Ctx()


def test_auto_small_tabs_make_one_xlsx():
    import tempfile
    import openpyxl
    from qai_utils.excel import combine_result_tabs, write_download
    tabs = combine_result_tabs([("r1", [_tab("result", 3)]), ("r2", [_tab("raw", 4)])])
    with _with_max_rows(10), tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "o"
        assert write_download(tabs, out) == "xlsx"
        wb = openpyxl.load_workbook(io.BytesIO(out.read_bytes()), read_only=True)
        assert wb.sheetnames == ["목록", "1_result", "2_raw"]


def test_auto_big_tab_goes_to_csv_in_a_zip():
    import csv
    import tempfile
    import zipfile
    import openpyxl
    from qai_utils.excel import SPLIT_XLSX_NAME, combine_result_tabs, write_download
    tabs = combine_result_tabs([("r1", [_tab("result", 3), _tab("rawdata", 12)]),
                                ("r2", [_tab("result", 2)])])
    with _with_max_rows(10), tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "o"
        assert write_download(tabs, out) == "zip"
        with zipfile.ZipFile(out) as z:
            assert z.namelist() == [SPLIT_XLSX_NAME, "1_rawdata.csv"], z.namelist()
            wb = openpyxl.load_workbook(io.BytesIO(z.read(SPLIT_XLSX_NAME)), read_only=True)
            assert wb.sheetnames == ["목록", "1_result", "2_result"], "큰 탭이 엑셀에 남았거나 작은 탭이 빠졌다"
            index = list(wb["목록"].iter_rows(values_only=True))
            big_row = next(r for r in index if r[1] == "1_rawdata")
            assert "1_rawdata.csv" in (big_row[-1] or ""), f"목록에 CSV 로 빠졌다고 안 적었다: {big_row}"
            rows = list(csv.reader(z.read("1_rawdata.csv").decode("utf-8-sig").splitlines()))
            assert rows[0] == ["LOT"] and len(rows) == 13, "CSV 에 행이 다 안 들어갔다"


def test_auto_single_result_all_big_is_csv_only():
    import tempfile
    import zipfile
    from qai_utils.excel import write_download
    with _with_max_rows(10), tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "o"
        assert write_download([_tab("rawdata", 20)], out) == "zip"
        with zipfile.ZipFile(out) as z:
            assert z.namelist() == ["rawdata.csv"]


def test_card_excel_endpoint_switches_to_zip_for_big_tabs():
    """카드별 Excel 도 같은 규칙 — 워커(별도 프로세스)를 거쳐 형식·파일 이름이 정해진다."""
    import ast
    import os as _os
    import re as _re
    import zipfile
    from typing import Optional
    try:
        from fastapi import Header, HTTPException
    except ImportError:
        print("        (fastapi 없음 — 건너뜀)")
        return
    from qai_utils.common import RESULT_DIR

    app = REPO_ROOT / "app_server.py"
    tree = ast.parse(app.read_text(encoding="utf-8"))
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef)
           and n.name in ("download_excel", "_xlsx_response")]
    for fn in fns:
        fn.decorator_list = []
    from qai_utils.brand import BRAND
    ns = {"Optional": Optional, "Header": Header, "HTTPException": HTTPException, "Path": Path,
          "BRAND": BRAND,
          "current_user": lambda t: {"id": "u"}, "print": lambda *a, **k: None,
          "_result_path": lambda rid: RESULT_DIR / f"{rid}.json"}
    exec(compile(ast.Module(body=fns, type_ignores=[]), str(app), "exec"), ns)

    small = _save_tmp([_tab("result", 3)])
    big = _save_tmp([_tab("result", 3), _tab("rawdata", 30)])
    saved = _os.environ.get("QAI_XLSX_MAX_ROWS")
    _os.environ["QAI_XLSX_MAX_ROWS"] = "10"                     # 워커(자식 프로세스)가 읽는다
    try:
        r1 = ns["download_excel"](small, "tok")
        assert r1.headers["content-disposition"].endswith(f'{small}.xlsx"')
        r2 = ns["download_excel"](big, "tok")
        assert r2.media_type == "application/zip"
        assert r2.headers["content-disposition"].endswith(f'{big}.zip"')
        with zipfile.ZipFile(io.BytesIO(r2.body)) as z:
            assert z.namelist() == ["결과_엑셀.xlsx", "rawdata.csv"], z.namelist()
    finally:
        if saved is None:
            _os.environ.pop("QAI_XLSX_MAX_ROWS", None)
        else:
            _os.environ["QAI_XLSX_MAX_ROWS"] = saved
        _drop([small, big])


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:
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
