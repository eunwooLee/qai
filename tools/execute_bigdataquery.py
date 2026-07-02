"""SQL문을 그대로 실행하는 도구"""
import asyncio
import json
from langchain_core.tools import tool
from pydantic import BaseModel, Field
from utils.common import _to_tabs, save_result
from bigdataquery_func import bdq_getData


class ExecuteBigDataQueryArgs(BaseModel):
    sql_query: str = Field(
        ...,
        description=(
            "실행할 SQL 쿼리문만 추출하여 전달합니다. "
            "사용자 메시지에 설명·요청 등 다른 텍스트가 섞여 있어도 순수한 SQL 구문만 포함해야 하며, "
            "마크다운 코드펜스(```sql```)나 주석, 자연어 설명은 제외합니다. "
            "예: 'SELECT col1, col2 FROM table_a WHERE date >= '2024-01-01''"
        ),
    )


@tool(args_schema=ExecuteBigDataQueryArgs)
async def execute_bigdataquery_tool(sql_query: str) -> str:
    """사용자가 제공한 SQL문을 그대로 DB에 실행하여 결과를 반환합니다. SQL을 직접 생성하지 않고, 주어진 쿼리를 곧바로 실행할 때 사용합니다."""
    if not sql_query or not sql_query.strip():
        return json.dumps({"content": "실행할 SQL이 입력되지 않았습니다.", "result_id": None}, ensure_ascii=False)

    try:
        df = await bdq_getData(sql_query, convert_type=True)
    except Exception as e:
        return json.dumps({
            "content": f"SQL 실행 중 오류가 발생했습니다: {e}",
            "result_id": None,
            "sql": sql_query,
        }, ensure_ascii=False)

    if df is None or df.empty:
        return json.dumps({
            "content": "쿼리 실행 결과가 없습니다 (0 rows).",
            "result_id": None,
            "sql": sql_query,
        }, ensure_ascii=False)

    tabs = await _to_tabs({"실행 결과": df})
    # save_result는 json.dumps + 파일쓰기(동기)라 결과가 크면 루프를 막으므로 스레드로 offload.
    result_id = await asyncio.to_thread(save_result, tabs, node="tool")

    return json.dumps({
        "content": f"SQL 실행 완료. {len(df)}행, {len(df.columns)}열 반환.",
        "result_id": result_id,
        "sql": sql_query,
        "row_count": len(df),
        "column_count": len(df.columns),
    }, ensure_ascii=False)
