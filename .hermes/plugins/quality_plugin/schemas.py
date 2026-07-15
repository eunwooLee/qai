"""Quality Plugin — Tool JSON schemas.

각 Tool의 스키마(이름/설명/파라미터)를 정의한다.
Hermes/LLM은 이 description을 보고 언제 이 Tool을 부를지 판단한다.
"""

# PoC-0 스모크테스트 Tool: 기존 tools/calculator.py 를 감싼다.
QAI_CALCULATOR_SCHEMA = {
    "name": "qai_calculator",
    "description": "수학 표현식을 계산한다. 예: '100 + 200', '(50 * 3) / 2', '2 ** 10', '100 % 7'.",
    "parameters": {
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": "계산할 수식. 숫자와 + - * / ( ) ** % 만 허용.",
            }
        },
        "required": ["expression"],
    },
}


# PoC-1 핵심 Tool: 기존 sql_agent_graph.run_sql_agent_graph 를 업무 단위(coarse)로 감싼다.
# LLM 입장에선 "품질 데이터를 자연어로 조회"하는 Tool 하나. 내부의 SQL 생성→검증→실행→요약은
# Tool 경계 안에 캡슐화되어 결정성이 보존된다.
QUERY_QUALITY_DATA_SCHEMA = {
    "name": "query_quality_data",
    "description": (
        "품질 데이터를 자연어 질문으로 조회한다. 내부에서 SQL 생성·검증·실행·결과요약까지 "
        "모두 수행하며, LOT/설비/SPC/수율 등 품질 DB 조회가 필요할 때 사용한다."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "품질 데이터에 대한 자연어 질문 (예: '최근 3개월 SNOW 라인 불량률').",
            }
        },
        "required": ["question"],
    },
}
