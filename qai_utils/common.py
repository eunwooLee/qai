import asyncio
import json
import uuid
import pandas as pd
import numpy as np
import math
from datetime import datetime, timezone, timedelta
from pathlib import Path

RESULT_DIR = Path(__file__).resolve().parent.parent / "qai_result"
RESULT_DIR.mkdir(exist_ok=True)

from qai_utils.json_encoder import SafeEncoder


def save_result(tabs: list[dict], node: str = "tool") -> str:
    """tabs를 qai_result/{node}_{timestamp}_{uuid}.json에 저장하고 파일명(확장자 제외) 반환."""
    rid = str(uuid.uuid4())
    KST = timezone(timedelta(hours=9))
    ts  = datetime.now(KST).strftime("%Y%m%d_%H%M%S")
    filename = f"{node}_{ts}_{rid}"
    (RESULT_DIR / f"{filename}.json").write_text(
        json.dumps({"tabs": tabs}, ensure_ascii=False, cls=SafeEncoder), encoding="utf-8"
    )
    return filename


# 측정값 계열 컬럼 — 소수 자릿수를 6자리로 맞춰 보여주는 대상.
# ⚠️ 프론트(App.jsx 의 SPEC_FIELD_RE)와 **같은 규칙**이어야 화면 표기가 어긋나지 않는다.
_SPEC_EXACT = ("ucl", "lcl", "usl", "lsl", "target")


def is_spec_column(name) -> bool:
    n = str(name).lower()
    return ("spec" in n) or ("value" in n) or (n in _SPEC_EXACT)


def fmt_float(x):
    """측정값을 6자리로 **반올림한다. 문자열로 만들지 않는다.**

    예전엔 `f"{round(f,6):.6f}"` 로 문자열을 만들었는데, 이 값이 그대로
    qai_result 에 저장되고 load_data_refs 가 다시 DataFrame 으로 복원하면서
    숫자 컬럼이 통째로 object dtype 이 됐다. 그러면 비교가 **사전순**이 된다:

        [9.5, 10.2, 100.0] 을 저장 → "9.500000", "10.200000", "100.000000"
        max()            → "9.500000"   (기대 100.0)
        mean()           → TypeError
        UCL(11.0) 초과행 → S01(9.5)     (실제는 S03=100.0)

    마지막이 특히 위험하다 — **건수는 맞는데 지목하는 행이 틀린다**. 크로스턴
    비교(load_data_refs)가 켜진 뒤로는 이 경로를 매번 밟는다.

    자릿수 표기는 저장이 아니라 **표시**의 책임이다 → 프론트 valueForField 가
    같은 컬럼 규칙으로 toFixed(6) 을 건다(화면 결과는 종전과 동일).
    """
    try:
        if pd.isna(x):
            return None
        f = float(x)
        if math.isinf(f):
            return None
        return round(f, 6)
    except (TypeError, ValueError):
        return x


def _to_tabs_sync(summary: dict[str, pd.DataFrame]) -> list[dict]:
    tabs = []
    for title, df in summary.items():
        if df is None or df.empty:
            continue
        clean = df.replace({float('inf'): None, float('-inf'): None}).where(df.notna(), None)
        for c in clean.columns:
            if is_spec_column(c):
                clean[c] = clean[c].apply(fmt_float)
        tabs.append({
            "title":   title,
            "columns": [{"field": str(c), "label": str(c)} for c in clean.columns],
            "rows":    clean.to_dict(orient="records"),
        })
    return tabs


async def _to_tabs(summary: dict[str, pd.DataFrame]) -> list[dict]:
    # pandas 변환은 순수 동기 CPU 작업이라 결과가 크면 이벤트 루프를 오래 막는다.
    # 스레드로 offload해 동시 요청(SSE 스트림)이 멈추지 않게 한다.
    return await asyncio.to_thread(_to_tabs_sync, summary)


def _tabs_sample(tabs: list[dict], n: int = 15) -> list[dict]:
    """tabs(전체) → LLM에 넣어도 되는 크기. 표당 앞 n행만 남긴다.

    툴 반환값에 tabs를 통째로 실으면 수천 행이 컨텍스트를 다 먹어 답변이 밀려난다.
    전체 데이터는 save_result가 파일(result_id)에 남기므로, 에이전트에는 해석에
    필요한 만큼(앞 n행)과 전체 행수(row_count)만 준다 — 더 필요하면 analyze_result.

    columns는 field 이름만 남긴다(label은 field와 같은 값이라 두 벌 보낼 이유가 없다).
    """
    limit = max(0, int(n))
    out: list[dict] = []
    for tab in tabs or []:
        rows = tab.get("rows") or []
        out.append({
            "title":     tab.get("title"),
            "columns":   [str(c.get("field")) for c in (tab.get("columns") or [])],
            "row_count": len(rows),
            "rows":      rows[:limit],
        })
    return out
