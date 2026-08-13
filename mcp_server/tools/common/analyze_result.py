"""저장된 조회 결과를 다시 들여다보는 툴 — 툴 연계(tool chaining)의 뒷단.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
query_quality_data 는 표를 파일로 저장하고(result_id) 에이전트에겐 요약만 준다.
표 자체를 컨텍스트에 넣으면 10만 행짜리가 그대로 들어와 터지기 때문이다.
그래서 "방금 그 결과에서 상위 5개 공정은?" 같은 후속 질문은 **결과를 다시 열어야**
답할 수 있다. 그 통로가 이 툴이다.

    query_quality_data(...) → {"ref": "a1b2c3d4", ...}
    analyze_result(ref="a1b2c3d4") → 컬럼/행수/통계/샘플행

핸들(ref)이 8자리인 이유
───────────────────────────────────────────────────────────────────────────────
에이전트가 이 값을 **직접 옮겨 적어야** 한다. result_id 원본은
`sql_20260807_071530_<uuid4>` 로 60자쯤 되고, 한 턴에 결과가 3~4개면 자릿수를 섞어
엉뚱한 결과를 분석하는 사고가 난다. 8자리면 그 위험이 사실상 사라진다.
(둘 다 받는다 — 전체 result_id 를 넣어도 동작한다. _shared.resolve_ref 참고.)

못 찾으면 **목록을 돌려준다**
───────────────────────────────────────────────────────────────────────────────
에러 문자열에 이번 턴의 가용 ref 를 실어 보낸다. 에이전트가 그걸 읽고 스스로
다시 시도할 수 있어, 오타 한 번이 답변 실패로 이어지지 않는다.

반환값은 항상 유한하다 — 표 전체가 아니라 프로파일(+ 샘플 몇 행)만 준다.
"""

from __future__ import annotations

import json
from typing import Annotated, Optional

from pydantic import Field

from ... import _cancel
from ..._shared import resolve_ref

# 에이전트 컨텍스트를 지키기 위한 상한. 요청이 이보다 커도 여기서 잘린다.
_MAX_SAMPLE_ROWS = 100

# LLM 이 읽는 문구 — 이 툴을 고를지 판단하는 근거다(아래 함수 docstring 은 개발자용).
_DESCRIPTION = (
    "이미 조회한 결과 표를 열어 컬럼·행수·기초통계·샘플 행을 돌려준다. "
    '"방금 결과에서 상위 N개는?", "이 표 요약해줘" 같은 후속 질문에 쓴다. '
    "이미 조회한 데이터를 다시 들여다보는 것이므로, 같은 데이터를 또 물으면 "
    "query_quality_data 로 재조회하지 말고 이 툴을 쓴다(빠르고 DB 부하가 없다)."
)


def _available(thread_id: Optional[str]) -> list[dict]:
    """이번 턴에 만들어진 결과 목록(ref/title/rows). 실패해도 빈 목록."""
    if not thread_id:
        return []
    try:
        from hermes_bridge.fine_progress import list_artifacts
    except Exception:
        return []
    out = []
    for a in list_artifacts(thread_id):
        if a.get("result_id"):
            out.append({"ref": a.get("id"), "title": a.get("title"), "rows": a.get("rows")})
    return out


def _profile_tabs(result_id: str, tab: int, max_rows: int) -> dict:
    """결과 파일을 열어 유한한 프로파일을 만든다(동기 — to_thread 로 호출할 것)."""
    import pandas as pd
    from qai_utils.common import RESULT_DIR

    raw = json.loads((RESULT_DIR / f"{result_id}.json").read_text(encoding="utf-8"))
    tabs = raw.get("tabs") or []
    if not tabs:
        return {"error": "결과 파일에 표가 없습니다.", "result_id": result_id}

    idx = tab if 0 <= tab < len(tabs) else 0
    t = tabs[idx]
    rows = t.get("rows") or []
    df = pd.DataFrame(rows)

    out: dict = {
        "result_id": result_id,
        "tab_index": idx,
        "tab_count": len(tabs),
        "tab_titles": [x.get("title") for x in tabs],
        "title": t.get("title"),
        "row_count": int(len(df)),
        "columns": [c.get("field") for c in (t.get("columns") or [])] or list(df.columns),
        "sample_rows": rows[:max_rows],
        "truncated": len(rows) > max_rows,
    }
    if not df.empty:
        out["null_counts"] = df.isna().sum().astype(int).to_dict()
        num = df.select_dtypes(include="number")
        if not num.empty:
            # describe() 는 NaN 을 담을 수 있어 JSON 직렬화 전에 None 으로 바꾼다.
            out["numeric_summary"] = json.loads(
                num.describe().to_json(orient="columns")
            )
    return out


async def analyze_result(
    ref: Annotated[
        str, Field(description="분석할 결과의 손잡이. 앞선 조회 툴이 돌려준 "
                               "`ref` 값(8자리)을 그대로 넣는다. "
                               "전체 result_id 를 넣어도 된다."),
    ],
    thread_id: Annotated[
        Optional[str],
        Field(description="현재 대화 ID. 시스템 프롬프트에서 안내된 값을 그대로 넣는다."),
    ] = None,
    tab: Annotated[
        int, Field(description="여러 표가 있을 때 볼 표의 인덱스(0부터). 기본 0."),
    ] = 0,
    max_rows: Annotated[
        int, Field(description=f"돌려받을 샘플 행 수(최대 {_MAX_SAMPLE_ROWS}). 기본 30."),
    ] = 30,
) -> str:
    """resolve_ref 로 파일을 찾아 _profile_tabs 로 유한한 요약을 만든다.

    모듈 레벨 함수라 다른 툴이 그대로 import 해 부를 수 있다(반환은 JSON 문자열이므로
    받는 쪽에서 json.loads 한 번). 그때 _cancel.cancellable 로 다시 감싸지 말 것 —
    바깥 툴이 이미 감싸져 있어 정지 신호가 안쪽 await 까지 전달된다.
    """
    import asyncio

    result_id = resolve_ref(ref)
    if not result_id:
        return json.dumps({
            "error": f"'{ref}' 에 해당하는 결과를 찾을 수 없습니다.",
            "available": _available(thread_id),
            "hint": "조회 툴이 돌려준 ref 값을 그대로 넣으세요.",
        }, ensure_ascii=False)

    max_rows = max(1, min(int(max_rows or 30), _MAX_SAMPLE_ROWS))
    try:
        # 결과 파일이 클 수 있다(대형 쿼리 실측 ≈0.57GB) — 이벤트 루프를 막지 않는다.
        out = await asyncio.to_thread(_profile_tabs, result_id, int(tab or 0), max_rows)
    except FileNotFoundError:
        return json.dumps({
            "error": f"결과 파일이 없습니다(삭제되었을 수 있음): {result_id}",
            "available": _available(thread_id),
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e), "result_id": result_id}, ensure_ascii=False)

    out["ref"] = ref
    out["thread_id"] = thread_id
    return json.dumps(out, ensure_ascii=False, default=str)


def register(server) -> None:
    server.tool(
        _cancel.cancellable(analyze_result),
        name="analyze_result",
        tags={"result", "quality"},
        description=_DESCRIPTION,
    )
