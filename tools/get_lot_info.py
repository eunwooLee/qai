"""테스트용 mock LOT 조회 도구"""
import json
import pandas as pd
from langchain_core.tools import tool

_MOCK_LOT_DB = {
    "LOT001": {"status": "진행중", "product": "반도체A", "step": "노광",    "qty": 25, "defect_rate": 0.3},
    "LOT002": {"status": "완료",   "product": "반도체B", "step": "검사",    "qty": 50, "defect_rate": 0.1},
    "LOT003": {"status": "대기",   "product": "반도체C", "step": "증착",    "qty": 30, "defect_rate": 0.0},
    "LOT004": {"status": "진행중", "product": "반도체A", "step": "식각",    "qty": 20, "defect_rate": 0.5},
    "LOT005": {"status": "홀드",   "product": "반도체D", "step": "CMP",     "qty": 15, "defect_rate": 1.2},
}


def _summary_to_tabs(summary: dict[str, pd.DataFrame]) -> list[dict]:
    """
    {title: DataFrame} 형태의 dict를 tabs 리스트로 변환.
    빈 DataFrame은 건너뜀.
    """
    tabs = []
    for title, df in summary.items():
        if df is None or df.empty:
            continue
        tabs.append({
            "title":   title,
            "columns": [{"field": str(c), "label": str(c)} for c in df.columns],
            "rows":    df.to_dict(orient="records"),
        })
    return tabs


@tool
def get_lot_info(lot_id: str) -> str:
    """LOT ID로 반도체 LOT의 현재 상태, 제품, 공정 단계, 수량, 불량률 정보를 조회합니다.

    Args:
        lot_id: 조회할 LOT ID (예: LOT001)
    """
    key = lot_id.strip().upper()
    if key not in _MOCK_LOT_DB:
        available = ", ".join(_MOCK_LOT_DB.keys())
        return json.dumps({
            "content": f"LOT '{lot_id}'를 찾을 수 없습니다. 테스트 데이터: {available}",
            "tabs": [],
        }, ensure_ascii=False)

    d = _MOCK_LOT_DB[key]

    # ── 실제 코드에서는 get_lot_info_from_DB() 결과로 교체 ──────────────────
    # summary = {
    #     "부적합":      tmp_alps_data,
    #     "불발통":      tmp_bbt_data,
    #     "SPC INTLK":  tmp_spc_intlk_data,
    #     ...
    # }
    summary = {
        "LOT 기본 정보": pd.DataFrame({
            "LOT ID":    [key],
            "상태":      [d["status"]],
            "제품":      [d["product"]],
            "공정 단계": [d["step"]],
            "수량 (장)": [d["qty"]],
            "불량률 (%)": [d["defect_rate"]],
        }),
    }
    # ────────────────────────────────────────────────────────────────────────

    tabs = _summary_to_tabs(summary)

    return json.dumps({
        "content": f"LOT {key} 조회 완료. {len(tabs)}개 테이블 반환.",
        "tabs": tabs,
    }, ensure_ascii=False)

