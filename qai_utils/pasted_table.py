"""엑셀에서 붙여넣은 표 — 질문 글에 싣지 않고 결과 파일로 저장해 ref 로 넘긴다.

흐름
───────────────────────────────────────────────────────────────────────────────
1) 화면: 입력창에 엑셀 셀을 붙이면 POST /api/pasted-tables 로 원문(탭 구분)을 보낸다.
   app_server 가 save_pasted_table() 로 조회 결과와 **같은 형식**의 결과 파일
   (qai_result/paste_….json + _head)을 만들고 result_id 를 돌려준다.
2) 보낼 때: 질문 글에는 표 내용 없이 표식 한 줄만 붙는다(build_marker).
       [붙여넣은 표 1 · 2,300행 × 5열 · result_id=paste_20261105_…]
   ⚠️ 앞 몇 행 미리보기도 싣지 않는다 — 에이전트가 그걸 전체로 알고 답할 수 있다.
3) 턴 시작(qai-data-reference 플러그인 pre_llm_call): register_for_turn() 이 표식을
   찾아 **이 대화 주인이 올린 표인지** 확인하고, 이번 턴의 툴 실행 기록에
   `user_pasted_table` 로 넣는다. 그러면 조회 결과처럼 data_ref 가 생겨
   source_refs·execute_code(/input)·analyze_result 로 그대로 쓰인다.

왜 주인을 확인하나 — 표식은 질문 글이라 누구나 손으로 쓸 수 있다. 남의 result_id 를
적어 넣으면 그 표가 내 대화에 붙는다. 저장할 때 올린 사람(user_id)을 결과 파일에
남기고, 등록할 때 대화 주인과 대조한다. 확인이 안 되면 붙이지 않는다(fail-closed).
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any

PASTE_NODE = "paste"
PASTE_TOOL_NAME = "user_pasted_table"
PASTE_TITLE = "붙여넣은 표"

# 화면에서 한 번에 받는 원문 크기 상한. 조회 상한(100만 행)보다 먼저 걸리는 일이 드물게 넉넉히.
MAX_PASTE_CHARS = 50 * 1024 * 1024

MARKER_RE = re.compile(
    r"^\[붙여넣은 표 (?P<n>\d+) · (?P<rows>[\d,]+)행 × (?P<cols>\d+)열 · "
    r"result_id=(?P<rid>paste_[0-9]{8}_[0-9]{6}_[0-9a-fA-F-]{36})\]$",
    re.MULTILINE,
)


class PasteError(ValueError):
    """사람이 읽을 안내문을 담은 거절."""


def _max_rows() -> int:
    try:
        from qai_utils.row_cap import SQL_MAX_ROWS
        return int(SQL_MAX_ROWS)
    except Exception:                                             # noqa: BLE001
        return 1_000_000


def parse_tsv(text: str) -> tuple[list[str], list[list[str]]]:
    """엑셀 복사(탭 구분) → (컬럼 이름, 행). 첫 줄을 머리글로 쓴다.

    csv 모듈로 읽는다 — 엑셀은 셀 안 줄바꿈·탭·따옴표가 있으면 "..." 로 감싸 내보낸다.
    빈 머리글은 `열N`, 겹치는 이름은 `_2`·`_3` 을 붙인다. 행 길이가 다르면 빈칸으로 맞춘다.
    """
    if not isinstance(text, str) or not text.strip():
        raise PasteError("붙여넣은 내용이 비어 있습니다.")
    if len(text) > MAX_PASTE_CHARS:
        raise PasteError(f"표가 너무 큽니다({len(text) / 1024 / 1024:,.0f}MB). "
                         f"{MAX_PASTE_CHARS // 1024 // 1024}MB 까지 붙일 수 있습니다.")
    rows = [r for r in csv.reader(io.StringIO(text.replace("\r\n", "\n").replace("\r", "\n")),
                                  delimiter="\t")]
    while rows and not any(c.strip() for c in rows[-1]):
        rows.pop()                                   # 엑셀이 끝에 붙이는 빈 줄
    if len(rows) < 2:
        raise PasteError("표로 보려면 머리글 줄과 데이터 줄이 있어야 합니다.")
    width = max(len(r) for r in rows)
    header, body = rows[0], rows[1:]
    if len(body) > _max_rows():
        raise PasteError(f"표가 {len(body):,}행입니다. {_max_rows():,}행까지 붙일 수 있습니다.")

    columns: list[str] = []
    seen: dict[str, int] = {}
    for i in range(width):
        name = (header[i] if i < len(header) else "").strip() or f"열{i + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        columns.append(name)
    body = [r + [""] * (width - len(r)) if len(r) < width else r for r in body]
    return columns, body


def _numeric_frame(columns: list[str], body: list[list[str]]):
    """숫자로만 된 컬럼은 숫자로 바꾼다(빈칸은 None). 하나라도 글자면 그 컬럼은 글자 그대로."""
    import pandas as pd

    df = pd.DataFrame(body, columns=columns, dtype=object)
    for c in columns:
        s = df[c].map(lambda v: v.strip() if isinstance(v, str) else v)
        filled = s[s != ""]
        if filled.empty:
            continue
        num = pd.to_numeric(filled, errors="coerce")
        if num.notna().all():
            if (num == num.round()).all() and num.abs().max() < 2**53:
                num = num.astype("int64")
            out = pd.Series([None] * len(s), index=s.index, dtype=object)
            out[filled.index] = num.astype(object)
            df[c] = out
    return df


def save_pasted_table(text: str, *, user_id: int | str, loginid: str = "") -> dict[str, Any]:
    """원문을 결과 파일로 저장하고 {result_id, rows, cols, columns} 를 돌려준다. 동기(무겁다)."""
    from qai_utils.common import _clean_records, save_result

    columns, body = parse_tsv(text)
    df = _numeric_frame(columns, body)
    tabs = [{
        "title": PASTE_TITLE,
        "columns": [{"field": c, "label": c} for c in columns],
        "rows": _clean_records(df),
        # 주인 확인용(register_for_turn). 앞부분 파일(_head)에도 같이 남는다.
        "source": PASTE_TOOL_NAME,
        "pasted_by_user_id": str(user_id),
        "pasted_by_loginid": str(loginid or ""),
    }]
    result_id = save_result(tabs, node=PASTE_NODE)
    return {"result_id": result_id, "rows": len(body), "cols": len(columns), "columns": columns}


def build_marker(n: int, result_id: str, rows: int, cols: int) -> str:
    """질문 글에 붙는 표식 한 줄 — 화면(App.jsx withPastedTables)과 **같은 모양**이어야 한다."""
    return f"[붙여넣은 표 {n} · {rows:,}행 × {cols}열 · result_id={result_id}]"


def find_markers(user_message: str) -> list[dict[str, Any]]:
    """질문 글의 표식들. 같은 result_id 는 한 번만."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in MARKER_RE.finditer(str(user_message or "")):
        rid = m.group("rid")
        if rid in seen:
            continue
        seen.add(rid)
        out.append({"n": int(m.group("n")), "result_id": rid,
                    "rows": int(m.group("rows").replace(",", "")), "cols": int(m.group("cols"))})
    return out


def _thread_owner_id(session_id: str) -> str | None:
    """Hermes 세션 → 웹 대화 주인 user_id. 압축으로 세션이 갈렸으면 뿌리 대화로 간다."""
    from qai_store import get_thread_owner

    owner = None
    try:
        from qai_utils import hermes_lineage as L
        root = L.root_session_id(session_id)
    except Exception:                                             # noqa: BLE001
        root = None
    for sid in [root, session_id]:
        if sid:
            owner = get_thread_owner(sid)
            if owner and owner.get("user_id") is not None:
                return str(owner["user_id"])
    return None


def register_for_turn(*, reference_id: str, session_id: str, user_message: str) -> dict[str, Any]:
    """질문의 표식을 이번 턴 실행 기록에 넣는다. 예외를 올리지 않는다.

    반환: {"tables": [{n, result_id, ref, data_ref, rows, cols, columns}], "rejected": [{n, reason}]}
    """
    markers = find_markers(user_message)
    if not markers:
        return {"tables": [], "rejected": []}

    from mcp_server._shared import make_ref
    from mcp_server.tools.artifact.reference_store import register_execution_sync
    from qai_utils.common import load_result_head

    tables: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    try:
        owner_id = _thread_owner_id(session_id)
    except Exception as e:                                        # noqa: BLE001
        owner_id = None
        print(f"[paste] 대화 주인 확인 실패 session={session_id!r}: {e!r}", flush=True)

    for mk in markers:
        rid = mk["result_id"]
        try:
            head = load_result_head(rid) or []
            tab = head[0] if head else None
            if not tab or tab.get("source") != PASTE_TOOL_NAME:
                rejected.append({"n": mk["n"], "reason": "저장된 표를 찾지 못했습니다(보관기간이 지났을 수 있습니다)."})
                continue
            if owner_id is None or str(tab.get("pasted_by_user_id")) != owner_id:
                rejected.append({"n": mk["n"], "reason": "이 대화의 사용자가 올린 표가 아닙니다."})
                continue
            columns = [c.get("field") if isinstance(c, dict) else str(c) for c in tab.get("columns", [])]
            meta = register_execution_sync(
                reference_id=reference_id,
                tool_name=PASTE_TOOL_NAME,
                result_id=rid,
                tabs=[{"title": PASTE_TITLE}],
                input_summary=f"사용자가 질문에 붙여넣은 엑셀 표 {mk['n']}",
            )
            tables.append({
                "n": mk["n"], "result_id": rid, "ref": make_ref(rid),
                "data_ref": meta["outputs"][0]["data_ref"],
                "rows": int(tab.get("total_rows") or mk["rows"]), "cols": len(columns),
                "columns": columns,
            })
        except Exception as e:                                    # noqa: BLE001
            print(f"[paste] 표 등록 실패 result_id={rid}: {e!r}", flush=True)
            rejected.append({"n": mk["n"], "reason": f"등록 실패({type(e).__name__})"})
    return {"tables": tables, "rejected": rejected}


def context_block(reg: dict[str, Any]) -> str:
    """플러그인이 이번 턴 컨텍스트에 붙일 안내. 표가 없으면 ""."""
    tables, rejected = reg.get("tables") or [], reg.get("rejected") or []
    if not tables and not rejected:
        return ""
    lines = ["[QAI_PASTED_TABLES]",
             "사용자가 질문에 엑셀 표를 붙여넣었습니다. **표 내용은 질문 글에 없습니다** — 서버에 "
             "조회 결과와 같은 형식으로 저장돼 있습니다. 질문 글의 [붙여넣은 표 N …] 줄은 표식일 뿐입니다."]
    for t in tables:
        cols = ", ".join(t["columns"][:40]) + (" …" if len(t["columns"]) > 40 else "")
        lines.append(f"- 표 {t['n']}: data_ref=`{t['data_ref']}` · ref=`{t['ref']}` · "
                     f"{t['rows']:,}행 × {t['cols']}열 · 컬럼: {cols}")
    if tables:
        lines += [
            "값을 보거나 계산하려면 직접 읽어야 합니다:",
            "  · 계산·집계·필터 → execute_code (이 표가 /input 에 자동으로 들어갑니다. manifest 의 "
            "tool_name 이 user_pasted_table 인 것)",
            "  · 컬럼·기초통계 → analyze_result(ref=위 ref)",
            "  · 다른 QAI Tool 의 입력 → source_refs 에 위 data_ref",
            "읽지 않은 값을 짐작해 말하지 마세요. 행 수는 위에 적힌 값이 전체입니다.",
        ]
    for r in rejected:
        lines.append(f"- 표 {r['n']}: 쓸 수 없습니다 — {r['reason']} 사용자에게 다시 붙여넣어 달라고 하세요.")
    lines.append("[/QAI_PASTED_TABLES]")
    return "\n" + "\n".join(lines) + "\n"
