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


def _df_to_tab(df: pd.DataFrame, title: str) -> dict:
    """pandas DataFrame을 table tab 형식으로 변환."""
    columns = [{"field": str(c), "label": str(c)} for c in df.columns]
    rows = df.to_dict(orient="records")
    return {"title": title, "columns": columns, "rows": rows}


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

    # ── 실제 코드에서는 get_lot_info_from_DB(root_lot_id_str, call_table_list) 결과를 여기에 ──
    summary_df = pd.DataFrame({
        "LOT ID":    [key],
        "상태":      [d["status"]],
        "제품":      [d["product"]],
        "공정 단계": [d["step"]],
        "수량 (장)": [d["qty"]],
        "불량률 (%)": [d["defect_rate"]],
    })

    tabs = [_df_to_tab(summary_df, f"LOT 조회 결과 · {key}")]

    return json.dumps({
        "content": f"LOT {key} 조회 완료. 상태: {d['status']}, 제품: {d['product']}, 공정: {d['step']}, 수량: {d['qty']}장, 불량률: {d['defect_rate']}%",
        "tabs": tabs,
    }, ensure_ascii=False)
