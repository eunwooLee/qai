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
    from openpyxl.utils.exceptions import IllegalCharacterError
    for tabs, err in (
        ([], ValueError),
        ([{"title": "t", "columns": _cols("a"), "rows": [{"a": "bad\x01char"}]}], IllegalCharacterError),
        ([{"title": "t", "columns": _cols("a"), "rows": [{"a": {"k": 1}}]}], ValueError),
    ):
        try:
            tabs_to_xlsx_bytes(tabs)
        except err:
            continue
        except Exception as e:                   # noqa: BLE001
            raise AssertionError(f"{err.__name__} 대신 {type(e).__name__}") from e
        raise AssertionError(f"{err.__name__} 가 안 났다: {tabs!r:.60}")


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
