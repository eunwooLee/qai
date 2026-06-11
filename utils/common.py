import pandas as pd
import numpy as np
import math


def fmt_float(x):
    try:
        if pd.isna(x):
            return None        # 'nan' 대신 None으로 통일 (JSON null)
        f = float(x)
        if math.isinf(f):
            return None        # inf도 None
        return f"{round(f, 6):.6f}"
    except (TypeError, ValueError):
        return x               # 문자열 등 변환 불가한 값은 그대로 반환


async def _to_tabs(summary: dict[str, pd.DataFrame]) -> list[dict]:
    tabs = []
    for title, df in summary.items():
        if df is None or df.empty:
            continue
        # clean 먼저 만들기
        clean = df.replace({float('inf'): None, float('-inf'): None}).where(df.notna(), None)
        # fmt_float는 clean에 적용 (df가 아니라)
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
