"""LOT 정보 조회 도구"""
import json
import pandas as pd
from langchain_core.tools import tool
from pydantic import BaseModel

# from tools.lot_utils import extract_root_lot_id, get_lot_info_from_DB  # 실제 import


class LotInfoArgs(BaseModel):
    input_root_lot_id: str
    call_table_list: list


def _summary_to_tabs(summary: dict[str, pd.DataFrame]) -> list[dict]:
    """
    {title: DataFrame} 형태의 dict를 tabs 리스트로 변환.
    빈 DataFrame은 건너뜀.
    """
    tabs = []
    for title, df in summary.items():
        if df is None or df.empty:
            continue
        clean = df.replace({float('inf'): None, float('-inf'): None}).where(df.notna(), None)
        tabs.append({
            "title":   title,
            "columns": [{"field": str(c), "label": str(c)} for c in df.columns],
            "rows":    clean.to_dict(orient="records"),
        })
    return tabs


@tool(args_schema=LotInfoArgs)
def get_lot_info(input_root_lot_id: str, call_table_list: list) -> str:
    """Lot 이름으로 Lot정보를 조회하여 반환 합니다."""
    print("검색 대상 LOT : ", input_root_lot_id)

    if not input_root_lot_id:
        return json.dumps({"content": "LOT ID가 입력되지 않았습니다.", "tabs": []}, ensure_ascii=False)

    root_lot_id_str, status, tmp_message = extract_root_lot_id(input_root_lot_id)

    if status != 'yes':
        return json.dumps({"content": f"Lot 조회에 실패했습니다. {tmp_message}", "tabs": []}, ensure_ascii=False)

    lot_info: dict[str, pd.DataFrame] = get_lot_info_from_DB(root_lot_id_str, call_table_list)
    tabs = _summary_to_tabs(lot_info)

    return json.dumps({
        "content": f"**추출된 ROOT LOT ID**: {root_lot_id_str}. {len(tabs)}개 테이블 반환.",
        "tabs": tabs,
    }, ensure_ascii=False)


