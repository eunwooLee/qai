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


# ── 나머지 품질 도메인 Tool ───────────────────────────────────────────────
# 원칙: 기존 함수는 수정하지 않고 lazy import 로 호출.
# ⚠️ 이 체크아웃에 존재: search_quality_documents(=search_ragaas_docs), get_lot_info(@tool).
#    미존재(다른 브랜치/미포함): cpk_ppk / spc_grade / lot_history / audit_alarm.
#    → 미존재 Tool은 스키마만 잡아두고, 핸들러가 안전하게 "미연결" JSON을 반환한다(플러그인 로드는 정상).
#    미존재 Tool의 parameters 는 실제 함수 시그니처로 최종 검증 필요.

SEARCH_QUALITY_DOCUMENTS_SCHEMA = {
    "name": "search_quality_documents",
    "description": "품질 표준/절차 문서를 검색한다(RAG). OCAP·기준·프로세스 등 문서 근거가 필요할 때 사용.",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "검색할 자연어 질의."},
            "n": {"type": "integer", "description": "반환 문서 수 (기본 5).", "default": 5},
        },
        "required": ["query"],
    },
}

GET_LOT_INFO_SCHEMA = {
    "name": "get_lot_info",
    "description": "LOT ID로 LOT 정보를 조회한다.",
    "parameters": {
        "type": "object",
        "properties": {
            "input_root_lot_id": {"type": "string", "description": "조회할 ROOT LOT ID."},
            "call_table_list": {
                "type": "array",
                "items": {"type": "string"},
                "description": "조회할 테이블 목록.",
            },
        },
        "required": ["input_root_lot_id"],
    },
}

# ⚠️ 아래 4개는 현재 체크아웃에 함수 미존재 → parameters 는 잠정(placeholder).
CPK_PPK_CALCULATION_SCHEMA = {
    "name": "cpk_ppk_calculation",
    "description": "공정능력지수(CPK/PPK)를 계산한다.",
    "parameters": {
        "type": "object",
        "properties": {
            "lot_id": {"type": "string", "description": "대상 LOT ID."},
            "item": {"type": "string", "description": "대상 측정 항목."},
        },
        "required": ["lot_id"],
    },
}

SPC_GRADE_ITEM_SCHEMA = {
    "name": "spc_grade_item",
    "description": "SPC GRADE 항목 정보를 조회한다.",
    "parameters": {
        "type": "object",
        "properties": {
            "item": {"type": "string", "description": "조회할 항목/기준."},
        },
        "required": ["item"],
    },
}

LOT_HISTORY_SCHEMA = {
    "name": "lot_history",
    "description": "LOT의 이력(공정/설비 진행 이력)을 조회한다.",
    "parameters": {
        "type": "object",
        "properties": {
            "lot_id": {"type": "string", "description": "이력을 조회할 LOT ID."},
        },
        "required": ["lot_id"],
    },
}

AUDIT_ALARM_SCHEMA = {
    "name": "audit_alarm",
    "description": "설비 알람(감사/이상) 이력을 조회한다.",
    "parameters": {
        "type": "object",
        "properties": {
            "equipment": {"type": "string", "description": "설비 ID/이름."},
            "period": {"type": "string", "description": "조회 기간(예: '최근 7일')."},
        },
        "required": [],
    },
}
