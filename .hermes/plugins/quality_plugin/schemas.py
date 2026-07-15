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
