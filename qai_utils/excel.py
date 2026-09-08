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
"""
from __future__ import annotations

import io
import re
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
    from openpyxl.styles import Font, PatternFill

    wb = openpyxl.Workbook()
    used: set[str] = set()
    for i, tab in enumerate(tabs):
        title = _sheet_title(tab.get("title"), "결과" if i == 0 else f"결과{i + 1}")
        # 같은 제목이 둘이면 openpyxl 이 거절한다. 잘라낸 뒤 겹치는 경우도 있다.
        base, n = title, 2
        while title in used:
            title = f"{base[:_SHEET_MAX - 3]}_{n}"
            n += 1
        used.add(title)

        ws = wb.active if i == 0 else wb.create_sheet()
        ws.title = title

        columns = tab.get("columns") or []
        headers = [c["field"] for c in columns]
        labels = [c.get("label", c["field"]) for c in columns]

        for col_idx, label in enumerate(labels, 1):
            cell = ws.cell(row=1, column=col_idx, value=label)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="2563EB")

        for row_idx, row in enumerate(tab.get("rows") or [], 2):
            for col_idx, field in enumerate(headers, 1):
                ws.cell(row=row_idx, column=col_idx, value=row.get(field))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
