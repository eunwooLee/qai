"""테스트용 mock LOT 조회 도구"""
from langchain_core.tools import tool

_MOCK_LOT_DB = {
    "LOT001": {"status": "진행중", "product": "반도체A", "step": "노광",    "qty": 25, "defect_rate": 0.3},
    "LOT002": {"status": "완료",   "product": "반도체B", "step": "검사",    "qty": 50, "defect_rate": 0.1},
    "LOT003": {"status": "대기",   "product": "반도체C", "step": "증착",    "qty": 30, "defect_rate": 0.0},
    "LOT004": {"status": "진행중", "product": "반도체A", "step": "식각",    "qty": 20, "defect_rate": 0.5},
    "LOT005": {"status": "홀드",   "product": "반도체D", "step": "CMP",     "qty": 15, "defect_rate": 1.2},
}


@tool
def get_lot_info(lot_id: str) -> str:
    """LOT ID로 반도체 LOT의 현재 상태, 제품, 공정 단계, 수량, 불량률 정보를 조회합니다.

    Args:
        lot_id: 조회할 LOT ID (예: LOT001)
    """
    key = lot_id.strip().upper()
    if key in _MOCK_LOT_DB:
        d = _MOCK_LOT_DB[key]
        return (
            f"[LOT 조회 결과]\n"
            f"  LOT ID    : {key}\n"
            f"  상태      : {d['status']}\n"
            f"  제품      : {d['product']}\n"
            f"  공정 단계 : {d['step']}\n"
            f"  수량      : {d['qty']} 장\n"
            f"  불량률    : {d['defect_rate']}%"
        )
    available = ", ".join(_MOCK_LOT_DB.keys())
    return f"LOT '{lot_id}'를 찾을 수 없습니다. 테스트 데이터: {available}"
