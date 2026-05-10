"""테스트용 mock SQL 에이전트 노드 — 실제 DB 없이 가짜 데이터 반환"""
from __future__ import annotations
import re
import pandas as pd
from typing_extensions import TypedDict


class SQLAgentState(TypedDict, total=False):
    question:        str
    final_sql:       str
    data:            object   # pandas DataFrame
    selected_tables: list
    error:           str | None


_MOCK_TABLES = {
    "master_list": pd.DataFrame({
        "lot_id":    ["LOT001", "LOT002", "LOT003", "LOT004", "LOT005"],
        "product":   ["반도체A", "반도체B", "반도체C", "반도체A", "반도체D"],
        "step":      ["노광", "검사", "증착", "식각", "CMP"],
        "status":    ["진행중", "완료", "대기", "진행중", "홀드"],
        "qty":       [25, 50, 30, 20, 15],
        "defect_pct":[0.3, 0.1, 0.0, 0.5, 1.2],
    }),
    "fra_data": pd.DataFrame({
        "week":       ["2025-W01", "2025-W02", "2025-W03", "2025-W04"],
        "product":    ["반도체A", "반도체A", "반도체B", "반도체B"],
        "yield_rate": [98.5, 97.8, 99.1, 98.9],
        "output":     [1200, 1150, 980, 1020],
        "defect_cnt": [18, 25, 9, 11],
    }),
    "equipment": pd.DataFrame({
        "eq_id":    ["EQ001", "EQ002", "EQ003"],
        "eq_name":  ["노광기A", "식각기B", "증착기C"],
        "status":   ["가동", "점검", "가동"],
        "uptime_pct":[95.2, 0.0, 88.7],
    }),
}

_KEYWORD_TABLE_MAP = {
    "master":    "master_list",
    "lot":       "master_list",
    "랏":        "master_list",
    "fra":       "fra_data",
    "yield":     "fra_data",
    "수율":      "fra_data",
    "equipment": "equipment",
    "설비":      "equipment",
    "장비":      "equipment",
}


def sql_agent_node(state: dict) -> dict:
    """질문을 분석해 적절한 mock 테이블에서 데이터를 조회하고 SQL을 생성한다."""
    question = state.get("question", "")
    q_lower  = question.lower()

    selected_table = "master_list"
    for keyword, table in _KEYWORD_TABLE_MAP.items():
        if keyword in q_lower:
            selected_table = table
            break

    df = _MOCK_TABLES[selected_table].copy()

    # 간단한 필터링: status/step 조건 파악
    filter_clause = ""
    status_match  = re.search(r"(진행중|완료|대기|홀드|점검|가동)", question)
    if status_match and "status" in df.columns:
        val          = status_match.group(1)
        df           = df[df["status"] == val]
        filter_clause = f" WHERE status = '{val}'"

    # 간단한 정렬: 수량, 수율 등 기준
    order_clause = ""
    if any(kw in q_lower for kw in ["많", "높", "상위", "top"]):
        num_cols = df.select_dtypes("number").columns
        if len(num_cols):
            sort_col     = num_cols[0]
            df           = df.sort_values(sort_col, ascending=False)
            order_clause = f" ORDER BY {sort_col} DESC"

    final_sql = f"SELECT * FROM {selected_table}{filter_clause}{order_clause} LIMIT 100;"

    return {
        "final_sql":       final_sql,
        "data":            df.reset_index(drop=True),
        "selected_tables": [selected_table],
        "error":           None,
    }
