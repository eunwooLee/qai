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


def fmt_float(x):
    try:
        if pd.isna(x):
            return None
        f = float(x)
        if math.isinf(f):
            return None
        return f"{round(f, 6):.6f}"
    except (TypeError, ValueError):
        return x


def _to_tabs_sync(summary: dict[str, pd.DataFrame]) -> list[dict]:
    tabs = []
    for title, df in summary.items():
        if df is None or df.empty:
            continue
        clean = df.replace({float('inf'): None, float('-inf'): None}).where(df.notna(), None)
        for c in clean.columns:
            c_ = str(c).lower()
            if ('spec' in c_) or ('value' in c_) or (c_ in ['ucl', 'lcl', 'usl', 'lsl', 'target']):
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
