"""tabs → 엑셀(xlsx) 바이트.

왜 함수로 빼는가
───────────────────────────────────────────────────────────────────────────────
이 변환은 원래 app_server 의 /api/result/{id}/excel 안에만 있었다. 그런데 메일
첨부도 **같은 파일**이어야 한다 — 사용자가 화면에서 "Export Excel" 로 받는 것과
메일에 붙는 것이 다르면, 둘을 나란히 놓고 보는 순간 신뢰를 잃는다.

두 곳에 같은 로직을 적으면 한쪽만 고쳐지는 사고가 난다(이 저장소에서 이미
all_data/summary 목록이 그렇게 어긋난 적이 있다). 한 곳에 두고 양쪽이 부른다.

시트 제목을 다듬는 이유
───────────────────────────────────────────────────────────────────────────────
openpyxl 은 시트 제목에 : \\ / ? * [ ] 를 허용하지 않고 31자를 넘기면 거절한다.
탭 제목은 조회 결과에서 그대로 오므로 'FDC/알람' 같은 값이 들어올 수 있다 —
원래 코드는 자르기만 하고 금지문자를 안 걸러서 그런 제목 하나에 엑셀 생성이
통째로 터졌다. 첨부 경로에서 터지면 메일 발송이 실패하므로 여기서 막는다.

write-only 로 만드는 이유 (메모리)
───────────────────────────────────────────────────────────────────────────────
일반 모드(`Workbook()`)는 셀 하나하나를 파이썬 객체로 들고 있다가 저장할 때 한꺼번에
쓴다. 10만 행 × 20열이면 셀 객체가 200만 개다. 실측(openpyxl 3.1.5, 별도 프로세스
최대 RSS):

    행 수      일반 모드     write-only
    2만       +154MB        +33MB
    10만      +626MB        +33MB   (시간 25.8s → 14.5s)

write-only 는 행을 받는 대로 임시 파일에 흘려 쓰므로 행 수와 상관없이 거의 일정하다.
이 프로세스는 MCP 서버 3개와 에이전트 턴을 같이 이고 있어서, 다운로드 하나가
수백 MB 를 순간적으로 먹으면 그 위에 얹힌 툴 호출까지 같이 죽는다.

결과물은 일반 모드와 같다(시트 순서·제목·헤더 서식·값). 다만 write-only 에는
"기본 시트(wb.active)" 가 없어서 첫 시트도 create_sheet 로 만든다.
"""
from __future__ import annotations

import io
import json
import os
import re
import time
from pathlib import Path
from typing import Any

# openpyxl 이 시트 제목에 금지하는 문자들.
_SHEET_BAD = re.compile(r"[:\\/?*\[\]]")
_SHEET_MAX = 31


def _sheet_title(raw: str, fallback: str) -> str:
    title = _SHEET_BAD.sub("_", str(raw or "").strip()) or fallback
    return title[:_SHEET_MAX]


def tabs_to_xlsx_bytes(tabs: list[dict[str, Any]]) -> bytes:
    """tabs(제목/컬럼/행) → xlsx 바이트. 표가 없으면 ValueError.

    헤더 서식(굵게·파란 배경)은 화면 다운로드와 첨부가 같아야 하므로 여기 둔다.
    """
    if not tabs:
        raise ValueError("엑셀로 만들 표가 없습니다.")

    import openpyxl
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill

    # 머리말 "write-only 로 만드는 이유" 참고 — 셀 객체를 쌓지 않는다.
    wb = openpyxl.Workbook(write_only=True)
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="2563EB")
    used: set[str] = set()
    for i, tab in enumerate(tabs):
        title = _sheet_title(tab.get("title"), "결과" if i == 0 else f"결과{i + 1}")
        # 같은 제목이 둘이면 openpyxl 이 거절한다. 잘라낸 뒤 겹치는 경우도 있다.
        base, n = title, 2
        while title in used:
            title = f"{base[:_SHEET_MAX - 3]}_{n}"
            n += 1
        used.add(title)

        ws = wb.create_sheet(title=title)

        columns = tab.get("columns") or []
        headers = [c["field"] for c in columns]
        if not headers:
            continue          # 일반 모드에서도 컬럼이 없으면 빈 시트였다

        header_row = []
        for c in columns:
            cell = WriteOnlyCell(ws, value=_xlsx_cell(c.get("label", c["field"])))
            cell.font = header_font
            cell.fill = header_fill
            header_row.append(cell)
        ws.append(header_row)

        for row in tab.get("rows") or []:
            ws.append([_xlsx_cell(row.get(field)) for field in headers])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── 답변 하나의 표 전부를 엑셀 하나로 ─────────────────────────────────────────
#
# 연계 질문을 하면 한 답변에 카드(결과)가 여러 장 뜨고, 카드마다 탭이 여럿일 수도
# 있다. 카드마다 따로 받으면 파일이 여러 개라, 한 파일에 시트로 모은다.
#
#   · 시트 이름 앞에 카드 순서를 붙인다("1_결과", "2_rawdata"). 툴마다 탭 제목이
#     "result"·"rawdata" 처럼 겹치는 일이 흔해서, 붙이지 않으면 "_2" 가 붙어 어느
#     카드의 것인지 알 수 없다.
#   · 맨 앞에 "목록" 시트를 둔다 — 시트마다 어느 카드의 어떤 표인지, 몇 행인지.
#   · 보관기간이 지나 지워진 결과는 목록에 "파일 없음" 으로 남기고 건너뛴다.
#     하나가 없다고 전체 다운로드를 실패시키지 않는다.

MAX_COMBINED_RESULTS = 30


def combine_result_tabs(results: list[tuple[str, list[dict[str, Any]] | None]]) -> list[dict[str, Any]]:
    """[(result_id, tabs 또는 None=파일 없음), ...] → 목록 시트 + 번호 붙은 시트들.

    결과가 하나뿐이면 목록 없이 그 결과의 tabs 를 그대로 돌려준다(개별 다운로드와 같다).
    """
    found = [(rid, tabs) for rid, tabs in results if tabs]
    if len(results) == 1 and found:
        return list(found[0][1])

    index_rows: list[dict[str, Any]] = []
    sheets: list[dict[str, Any]] = []
    for n, (rid, tabs) in enumerate(results, start=1):
        if not tabs:
            index_rows.append({"카드": n, "시트": "", "표 제목": "",
                               "행 수": None, "result_id": rid,
                               "비고": "파일 없음(보관기간이 지났거나 삭제됨)"})
            continue
        for i, tab in enumerate(tabs):
            title = str(tab.get("title") or f"표{i + 1}")
            sheet = _sheet_title(f"{n}_{title}", f"{n}_표{i + 1}")
            sheets.append({**tab, "title": sheet})
            index_rows.append({"카드": n, "시트": sheet, "표 제목": title,
                               "행 수": len(tab.get("rows") or []), "result_id": rid,
                               "비고": ""})
    if not sheets:
        return []
    columns = [{"field": f, "label": f} for f in ("카드", "시트", "표 제목", "행 수", "result_id", "비고")]
    return [{"title": "목록", "columns": columns, "rows": index_rows}, *sheets]


# ── 별도 프로세스에서 만들기 ─────────────────────────────────────────────────
#
# qai_utils/excel_worker.py 머리말 참고 — 서버 안(스레드)에서 만들면 그동안 화면 전체가
# 버벅인다. 동시에 몇 개까지 돌릴지 묶어 둔다: 한 건이 수백 MB 를 쓸 수 있어, 여러 명이
# 동시에 누르면 프로세스가 그만큼 늘어 메모리를 같이 올린다. 넘는 요청은 줄을 선다.

import os as _os
import subprocess as _subprocess
import sys as _sys
import threading as _threading

XLSX_WORKERS = max(1, int(_os.environ.get("QAI_XLSX_WORKERS", "2") or "2"))
XLSX_TIMEOUT_SEC = float(_os.environ.get("QAI_XLSX_TIMEOUT_SEC", "600") or "600")
_xlsx_slots = _threading.BoundedSemaphore(XLSX_WORKERS)
_REPO_ROOT = Path(__file__).resolve().parent.parent


# ── CSV 묶음(zip) ──────────────────────────────────────────────────────────
#
# 엑셀은 시트 하나에 1,048,576행까지이고, 쓰는 속도가 초당 약 17만 셀이라 수백만 행
# 결과(원시 측정값 탭 등)는 수 분이 걸린다. CSV 는 같은 데이터를 10배 넘게 빨리 쓰고
# 행 수 제한이 없다. 표가 여럿이라 CSV 하나에 못 담으므로 **탭마다 CSV 파일 하나**를
# zip 으로 묶는다. 이름과 목록은 엑셀의 시트·"목록" 과 같은 규칙이다.
#
#   · 한글이 엑셀에서 안 깨지게 UTF-8 BOM(utf-8-sig) 으로 쓴다
#   · 행 단위로 흘려 쓴다 — 메모리가 결과 크기에 비례해 늘지 않는다(읽은 원본만큼)
#   · 압축은 가장 빠른 단계(1). 크기는 1/5 쯤으로 줄고 시간은 거의 안 든다

_FILENAME_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _csv_name(title: str, used: set[str]) -> str:
    base = _FILENAME_BAD.sub("_", str(title or "").strip()).strip(" .") or "표"
    name, n = f"{base}.csv", 2
    while name.lower() in used:
        name = f"{base}_{n}.csv"
        n += 1
    used.add(name.lower())
    return name


# 엑셀 셀 하나의 최대 글자 수(Excel 규격). 넘기면 openpyxl 은 써 주지만 엑셀이 파일을
# "손상됨" 으로 연다. 셀에 HTML·문서 원문이 통째로 든 표(실측: 공정 사고 LIST)에서 난다.
XLSX_CELL_MAX = 32_767
_XLSX_CUT_NOTE = "…(엑셀 셀 한도로 잘림 — 전체는 CSV/원본 참고)"


def _xlsx_cell(v: Any) -> Any:
    """셀 값을 엑셀이 받는 모양으로. 여기서 걸러야 워커가 표 하나 때문에 죽지 않는다.

      · 제어문자(\x00-\x08 등) — openpyxl 이 IllegalCharacterError 로 거절한다(HTML 셀에 흔하다)
      · 32,767자 초과 — 엑셀 규격. 잘라 두고 잘렸다고 적는다
      · 타임존 붙은 날짜 — openpyxl 이 거절한다 → 타임존만 뗀다
      · NaN/inf — 엑셀이 못 읽는 값 → 빈칸
      · dict/list·그 밖의 모르는 형 — 문자열로
    """
    import datetime as _dt
    import math as _math
    if v is None or isinstance(v, (bool, int)):
        return v
    if isinstance(v, float):
        return None if (_math.isnan(v) or _math.isinf(v)) else v
    if isinstance(v, _dt.datetime):
        return v.replace(tzinfo=None) if v.tzinfo else v
    if isinstance(v, (_dt.date, _dt.time, _dt.timedelta)):
        return v
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False, default=str)
    elif not isinstance(v, str):
        try:
            import numbers
            if isinstance(v, numbers.Number):          # numpy·Decimal 등
                f = float(v)
                return None if (_math.isnan(f) or _math.isinf(f)) else v
        except Exception:                                         # noqa: BLE001
            pass
        v = str(v)
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    v = ILLEGAL_CHARACTERS_RE.sub("", v)
    if len(v) > XLSX_CELL_MAX:
        v = v[:XLSX_CELL_MAX - len(_XLSX_CUT_NOTE)] + _XLSX_CUT_NOTE
    return v


def _csv_cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return v


def write_tabs_csv_zip(tabs: list[dict[str, Any]], out_path: Path) -> None:
    """tabs → zip(탭마다 CSV). combine_result_tabs 결과의 "목록" 은 맨 앞 00_목록.csv."""
    import csv
    import zipfile

    if not tabs:
        raise ValueError("CSV 로 만들 표가 없습니다.")
    used: set[str] = set()
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for i, tab in enumerate(tabs):
            title = str(tab.get("title") or f"표{i + 1}")
            name = _csv_name("00_" + title if (i == 0 and title == "목록") else title, used)
            columns = tab.get("columns") or []
            fields = [c["field"] for c in columns]
            with z.open(name, "w", force_zip64=True) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
                w = csv.writer(text)
                w.writerow([c.get("label", c["field"]) for c in columns])
                for row in tab.get("rows") or []:
                    w.writerow([_csv_cell(row.get(f)) for f in fields])
                text.flush()
                text.detach()


# ── 다운로드 자동 형식: 작으면 xlsx 하나, 큰 탭은 CSV 로 빼서 zip ─────────────────
#
# 엑셀이 편하지만 쓰는 데 초당 약 17만 셀이라 큰 탭은 느리고, 시트 한도(1,048,576행)도
# 있다. 그래서 탭마다 정한다:
#
#     XLSX_MAX_ROWS 행 이하   → xlsx 의 시트
#     넘는 탭                 → 따로 CSV 파일
#
# 넘는 탭이 하나도 없으면 xlsx **파일 하나**로 준다(지금까지와 같다). 하나라도 있으면
# zip 하나에 "결과_엑셀.xlsx"(목록 + 작은 탭) 와 큰 탭마다 CSV 를 넣는다. 목록 시트의
# 비고에 어느 탭이 어느 CSV 로 빠졌는지 적는다.

XLSX_MAX_ROWS = max(1, int(os.environ.get("QAI_XLSX_MAX_ROWS", "50000") or "50000"))
SPLIT_XLSX_NAME = "결과_엑셀.xlsx"


def write_download(tabs: list[dict[str, Any]], out_path: Path) -> str:
    """tabs → out_path. 돌려주는 값은 만든 형식 — "xlsx" 또는 "zip"."""
    import csv
    import zipfile

    if not tabs:
        raise ValueError("만들 표가 없습니다.")
    big = [t for t in tabs if len(t.get("rows") or []) > XLSX_MAX_ROWS]
    if not big:
        out_path.write_bytes(tabs_to_xlsx_bytes(tabs))
        return "xlsx"

    used: set[str] = {SPLIT_XLSX_NAME.lower()}
    csv_names = {id(t): _csv_name(str(t.get("title") or "표"), used) for t in big}
    small = []
    for t in tabs:
        if id(t) in csv_names:
            continue
        if t.get("title") == "목록":                      # combine_result_tabs 의 목록 시트
            rows = []
            for r in t.get("rows") or []:
                hit = next((csv_names[id(b)] for b in big if b.get("title") == r.get("시트")), None)
                rows.append({**r, "비고": f"CSV 파일로 분리({XLSX_MAX_ROWS:,}행 초과): {hit}"} if hit else r)
            t = {**t, "rows": rows}
        small.append(t)

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        if small:
            z.writestr(SPLIT_XLSX_NAME, tabs_to_xlsx_bytes(small))
        for t in big:
            columns = t.get("columns") or []
            fields = [c["field"] for c in columns]
            with z.open(csv_names[id(t)], "w", force_zip64=True) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
                w = csv.writer(text)
                w.writerow([c.get("label", c["field"]) for c in columns])
                for row in t.get("rows") or []:
                    w.writerow([_csv_cell(row.get(f)) for f in fields])
                text.flush()
                text.detach()
    return "zip"


class NoTablesError(ValueError):
    """받을 표가 하나도 없다(파일이 모두 지워졌거나 비었다)."""


def build_xlsx_file(results: list[tuple[str, str | None]], out_path: Path,
                    fmt: str = "xlsx") -> dict[str, Any]:
    """[(result_id, 결과 json 경로 또는 None)] → out_path 에 파일. 별도 프로세스에서 만든다.

    fmt="xlsx"   결과가 하나면 그 결과의 시트 그대로, 여럿이면 목록 + 번호 붙은 시트.
    fmt="csvzip" 같은 구성을 탭마다 CSV 파일로, zip 하나에(write_tabs_csv_zip).
    fmt="auto"   큰 탭(XLSX_MAX_ROWS 초과)이 없으면 xlsx 하나, 있으면 xlsx+CSV zip(write_download).
    반환은 {"kind"("xlsx"|"zip"), "rows", "sheets", "read_s", "build_s", "bytes", "wait_s"}.
    표가 없으면 NoTablesError, 그 밖의 실패는 RuntimeError.
    """
    if fmt not in ("xlsx", "csvzip", "auto"):
        raise ValueError(f"지원하지 않는 형식: {fmt}")
    req = json.dumps({"out": str(out_path), "fmt": fmt,
                      "results": [[rid, str(p) if p else None] for rid, p in results]})
    t0 = time.monotonic()
    with _xlsx_slots:
        waited = time.monotonic() - t0
        # 자식의 출력 인코딩을 UTF-8 로 못박는다 — Windows 기본(cp949)이면 한글이 든 오류
        # 메시지를 쓰다가 또 실패해서, 정작 원인은 안 남고 "종료코드 1" 만 보였다.
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        proc = _subprocess.run(
            [_sys.executable, "-m", "qai_utils.excel_worker"],
            input=req, capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=str(_REPO_ROOT), timeout=XLSX_TIMEOUT_SEC, env=env,
        )
    if proc.returncode == 3:
        raise NoTablesError("받을 표가 없습니다.")
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        # 전체 오류는 서버 로그에 — 화면에는 마지막 몇 줄만 간다.
        print(f"[excel] 워커 실패 종료코드={proc.returncode}\n{err or '(오류 출력 없음)'}"
              f"\n[stdout] {(proc.stdout or '').strip()[-500:]}", flush=True)
        tail = err.splitlines()[-3:]
        raise RuntimeError("엑셀 생성 실패: " + (" | ".join(tail) or f"종료코드 {proc.returncode}"))
    info = json.loads((proc.stdout or "{}").strip().splitlines()[-1])
    info["wait_s"] = round(waited, 2)
    return info

