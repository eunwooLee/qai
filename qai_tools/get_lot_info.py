"""LOT 정보 조회 도구"""
import json
import pandas as pd
from langchain_core.tools import tool
from pydantic import BaseModel
from qai_utils.common import _to_tabs, save_result
import asyncio

# from qai_tools.lot_utils import extract_root_lot_id, get_lot_info_from_DB  # 실제 import


class LotInfoArgs(BaseModel):
    input_root_lot_id: str
    call_table_list: list


@tool(args_schema=LotInfoArgs)
def get_lot_info(input_root_lot_id: str, call_table_list: list) -> str:
    """Lot 이름으로 Lot정보를 조회하여 반환 합니다."""
    print("검색 대상 LOT : ", input_root_lot_id)

    if not input_root_lot_id:
        return json.dumps({"content": "LOT ID가 입력되지 않았습니다.", "result_id": None}, ensure_ascii=False)

    root_lot_id_str, status, tmp_message = extract_root_lot_id(input_root_lot_id)

    if status != 'yes':
        return json.dumps({"content": f"Lot 조회에 실패했습니다. {tmp_message}", "result_id": None}, ensure_ascii=False)

    lot_info: dict[str, pd.DataFrame] = get_lot_info_from_DB(root_lot_id_str, call_table_list)
    tabs = asyncio.run(_to_tabs(lot_info))
    result_id = save_result(tabs, node="tool")

    summary = [{"title": t["title"], "row_count": len(t.get("rows", []))} for t in tabs]
    return json.dumps({
        "content": f"**추출된 ROOT LOT ID**: {root_lot_id_str}. {len(tabs)}개 테이블 반환.",
        "result_id": result_id,
        "summary": summary,
    }, ensure_ascii=False)


