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

스킬 표 (같은 길을 쓴다)
───────────────────────────────────────────────────────────────────────────────
스킬 본문에 ```표 [이름] … ``` 블록을 두면(탭 구분 또는 `|` 마크다운 표), 스킬을 쓸 때
expand_skill_tables() 가 그 블록을 결과 파일로 저장하고 표식으로 바꾼다:
    [스킬 표 기준정보 · 5행 × 3열 · result_id=paste_…]
`표` 표시가 없는 ``` 블록은 건드리지 않는다 — 예시·설명 표를 데이터로 넘기면 안 된다.
같은 사용자·같은 내용이면 같은 파일을 다시 쓴다(save_skill_table — 매번 새 파일을 만들지 않게).

왜 주인을 확인하나 — 표식은 질문 글이라 누구나 손으로 쓸 수 있다. 남의 result_id 를
적어 넣으면 그 표가 내 대화에 붙는다. 저장할 때 올린 사람(user_id)을 결과 파일에
남기고, 등록할 때 대화 주인과 대조한다. 확인이 안 되면 붙이지 않는다(fail-closed).
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import uuid
from typing import Any

PASTE_NODE = "paste"
PASTE_TOOL_NAME = "user_pasted_table"
PASTE_TITLE = "붙여넣은 표"

# 화면에서 한 번에 받는 원문 크기 상한. 조회 상한(100만 행)보다 먼저 걸리는 일이 드물게 넉넉히.
MAX_PASTE_CHARS = 50 * 1024 * 1024

MARKER_RE = re.compile(
    r"^\[(?:붙여넣은 표 (?P<n>\d+)|스킬 표 (?P<name>[^·\]\n]{1,60}?)) · (?P<rows>[\d,]+)행 × (?P<cols>\d+)열 · "
    r"result_id=(?P<rid>paste_[0-9]{8}_[0-9]{6}_[0-9a-fA-F-]{36})\]$",
    re.MULTILINE,
)

# 스킬 본문의 표 블록 — 여는 줄이 ```표 [이름]. 이름은 선택. 닫는 줄은 ``` 만.
SKILL_TABLE_RE = re.compile(
    r"^```[ \t]*표(?:[ \t]+(?P<name>[^\n`]*?))?[ \t]*\r?\n(?P<body>[\s\S]*?)^```[ \t]*$",
    re.MULTILINE,
)
_SKILL_NS = uuid.UUID("5d8a8f0e-2c3b-4c6e-9a51-7a2f0e1b9c44")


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


_PIPE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _parse_pipe(text: str) -> tuple[list[str], list[list[str]]]:
    """`| a | b |` 마크다운 표 → 탭 구분 글자로 바꿔 parse_tsv 로 읽는다(규칙을 한 곳에)."""
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line.strip() or _PIPE_SEP_RE.match(line):
            continue
        cells = line.strip()
        if cells.startswith("|"):
            cells = cells[1:]
        if cells.endswith("|"):
            cells = cells[:-1]
        # `\|` 는 칸 안의 글자다(스킬에 표를 넣을 때 personal_skills._insert_tables 가 이렇게 쓴다).
        parts = re.split(r"(?<!\\)\|", cells)
        lines.append("\t".join(c.strip().replace("\\|", "|") for c in parts))
    return parse_tsv("\n".join(lines))


def parse_table_text(text: str) -> tuple[list[str], list[list[str]]]:
    """탭 구분(엑셀 복사) 또는 `|` 마크다운 표. 첫 줄이 머리글."""
    first = next((l for l in str(text or "").splitlines() if l.strip()), "")
    if first.strip().startswith("|") and "\t" not in first:
        return _parse_pipe(text)
    return parse_tsv(text)


# 숫자로 바꾸지 않는 컬럼 — 코드값이다. "0123" 이 123 이 되면 DB 값과 join 이 어긋난다.
_CODE_COL_RE = re.compile(r"(^|_)(id|seq|code|no|step|item|lot|eqp|line|process|grade)$", re.I)


def _is_code_column(name: str, values) -> bool:
    if _CODE_COL_RE.search(str(name or "")):
        return True
    return any(isinstance(v, str) and len(v.strip()) > 1 and v.strip()[0] == "0"
               and v.strip()[1:2].isdigit() for v in values)


def _numeric_frame(columns: list[str], body: list[list[str]]):
    """숫자로만 된 컬럼은 숫자로 바꾼다(빈칸은 None). 하나라도 글자면 그 컬럼은 글자 그대로."""
    import pandas as pd

    df = pd.DataFrame(body, columns=columns, dtype=object)
    for c in columns:
        s = df[c].map(lambda v: v.strip() if isinstance(v, str) else v)
        filled = s[s != ""]
        if filled.empty or _is_code_column(c, filled.tolist()):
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
    columns, body = parse_tsv(text)
    return _save(columns, body, user_id=user_id, loginid=loginid)


def _save(columns: list[str], body: list[list[str]], *, user_id: int | str, loginid: str = "",
          rid: str | None = None, title: str = PASTE_TITLE) -> dict[str, Any]:
    from qai_utils.common import _clean_records, save_result

    df = _numeric_frame(columns, body)
    tabs = [{
        "title": title,
        "columns": [{"field": c, "label": c} for c in columns],
        "rows": _clean_records(df),
        # 주인 확인용(register_for_turn). 앞부분 파일(_head)에도 같이 남는다.
        "source": PASTE_TOOL_NAME,
        "pasted_by_user_id": str(user_id),
        "pasted_by_loginid": str(loginid or ""),
    }]
    result_id = save_result(tabs, node=PASTE_NODE, rid=rid)
    return {"result_id": result_id, "rows": len(body), "cols": len(columns), "columns": columns}


def save_skill_table(text: str, *, user_id: int | str, name: str = "") -> dict[str, Any]:
    """스킬 표 블록 하나를 결과 파일로. 같은 사용자·같은 내용이면 **있는 파일을 다시 쓴다**
    (스킬을 쓸 때마다 새 파일이 쌓이지 않게). 보관기간이 지나 지워졌으면 같은 이름으로 다시 만든다."""
    from qai_utils.common import RESULT_DIR, load_result_head

    columns, body = parse_table_text(text)
    digest = hashlib.sha256(("\x1f".join(columns) + "\x1e" + "\x1e".join(
        "\x1f".join(r) for r in body)).encode("utf-8")).hexdigest()
    rid = str(uuid.uuid5(_SKILL_NS, f"{user_id}|{digest}"))
    for path in sorted(RESULT_DIR.glob(f"{PASTE_NODE}_*_{rid}.json")):
        head = load_result_head(path.stem) or []
        if head and str(head[0].get("pasted_by_user_id")) == str(user_id):
            return {"result_id": path.stem, "rows": len(body), "cols": len(columns), "columns": columns}
    title = f"스킬 표 {name}".strip() if name else "스킬 표"
    return _save(columns, body, user_id=user_id, rid=rid, title=title)


def expand_skill_tables(body: str, *, user_id: int | str) -> tuple[str, list[dict[str, Any]]]:
    """스킬 본문의 ```표 블록을 저장하고 표식 한 줄로 바꾼다. (바꾼 본문, [{name, result_id, rows, cols, columns}]).

    블록을 못 읽으면(머리글만 있음 등) 그 블록은 그대로 두고 앞에 한 줄 안내를 붙인다 — 스킬 사용을
    막지 않는다. 예외를 올리지 않는다.
    """
    tables: list[dict[str, Any]] = []
    if "```" not in str(body or ""):
        return body, tables

    def _one(m: re.Match) -> str:
        name = (m.group("name") or "").strip()[:60] or f"표{len(tables) + 1}"
        try:
            saved = save_skill_table(m.group("body"), user_id=user_id, name=name)
        except Exception as e:                                    # noqa: BLE001
            return f"(스킬 표 '{name}' 를 읽지 못했다 — {e}. 아래 블록은 글자 그대로다.)\n" + m.group(0)
        tables.append({"name": name, **saved})
        return (f"[스킬 표 {name} · {saved['rows']:,}행 × {saved['cols']}열 · "
                f"result_id={saved['result_id']}]")

    try:
        return SKILL_TABLE_RE.sub(_one, body), tables
    except Exception as e:                                        # noqa: BLE001
        print(f"[paste] 스킬 표 풀기 실패(원문 유지): {e!r}", flush=True)
        return body, []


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
        n = int(m.group("n")) if m.group("n") else 0
        label = f"표 {n}" if n else f"스킬 표 '{m.group('name').strip()}'"
        out.append({"n": n, "label": label, "result_id": rid,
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
                rejected.append({"label": mk["label"], "reason": "저장된 표를 찾지 못했습니다(보관기간이 지났을 수 있습니다)."})
                continue
            if owner_id is None or str(tab.get("pasted_by_user_id")) != owner_id:
                rejected.append({"label": mk["label"], "reason": "이 대화의 사용자가 올린 표가 아닙니다."})
                continue
            columns = [c.get("field") if isinstance(c, dict) else str(c) for c in tab.get("columns", [])]
            meta = register_execution_sync(
                reference_id=reference_id,
                tool_name=PASTE_TOOL_NAME,
                result_id=rid,
                tabs=[{"title": tab.get("title") or PASTE_TITLE}],
                input_summary=(f"사용자가 질문에 붙여넣은 엑셀 {mk['label']}" if mk["n"]
                               else f"스킬 본문의 {mk['label']}"),
            )
            tables.append({
                "n": mk["n"], "label": mk["label"], "result_id": rid, "ref": make_ref(rid),
                "data_ref": meta["outputs"][0]["data_ref"],
                "rows": int(tab.get("total_rows") or mk["rows"]), "cols": len(columns),
                "columns": columns,
            })
        except Exception as e:                                    # noqa: BLE001
            print(f"[paste] 표 등록 실패 result_id={rid}: {e!r}", flush=True)
            rejected.append({"label": mk["label"], "reason": f"등록 실패({type(e).__name__})"})
    return {"tables": tables, "rejected": rejected}


def register_tables(*, reference_id: str, tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """expand_skill_tables 가 **방금 이 사용자로** 만든 표를 이번 턴에 바로 등록한다(주인 확인 불필요 —
    만든 쪽이 곧 주인이다). personal_skill_view 처럼 턴 시작(pre_llm_call) 뒤에 표가 생기는 경로용.
    반환: [{label, name, result_id, ref, data_ref, rows, cols, columns}]. 예외를 올리지 않는다."""
    from mcp_server._shared import make_ref
    from mcp_server.tools.artifact.reference_store import register_execution_sync

    out: list[dict[str, Any]] = []
    for t in tables:
        try:
            meta = register_execution_sync(
                reference_id=reference_id, tool_name=PASTE_TOOL_NAME, result_id=t["result_id"],
                tabs=[{"title": f"스킬 표 {t['name']}"}],
                input_summary=f"스킬 본문의 스킬 표 '{t['name']}'",
            )
            out.append({**t, "label": f"스킬 표 '{t['name']}'", "ref": make_ref(t["result_id"]),
                        "data_ref": meta["outputs"][0]["data_ref"]})
        except Exception as e:                                    # noqa: BLE001
            print(f"[paste] 스킬 표 등록 실패 {t.get('result_id')}: {e!r}", flush=True)
    return out


def context_block(reg: dict[str, Any]) -> str:
    """플러그인이 이번 턴 컨텍스트에 붙일 안내. 표가 없으면 ""."""
    tables, rejected = reg.get("tables") or [], reg.get("rejected") or []
    if not tables and not rejected:
        return ""
    lines = ["[QAI_PASTED_TABLES]",
             "이 질문에 표가 딸려 왔습니다(사용자가 붙여넣은 엑셀 표, 또는 스킬 본문의 표). **표 내용은 "
             "질문 글에 없습니다** — 서버에 조회 결과와 같은 형식으로 저장돼 있습니다. 질문 글의 "
             "[붙여넣은 표 N …]·[스킬 표 이름 …] 줄은 표식일 뿐입니다. 스킬 절차가 그 표를 툴 입력으로 "
             "쓰라고 하면 그 표의 data_ref 를 source_refs 에 넣습니다."]
    for t in tables:
        cols = ", ".join(t["columns"][:40]) + (" …" if len(t["columns"]) > 40 else "")
        lines.append(f"- {t['label']}: data_ref=`{t['data_ref']}` · ref=`{t['ref']}` · "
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
        lines.append(f"- {r['label']}: 쓸 수 없습니다 — {r['reason']} 사용자에게 다시 붙여넣어 달라고 하세요.")
    lines.append("[/QAI_PASTED_TABLES]")
    return "\n" + "\n".join(lines) + "\n"
