"""Q:AI 공용 RAG 문서 DB 설정.

Hermes Tool과 기존 LangGraph RAG Agent가 이 설정을 함께 사용한다.
새 문서 DB는 RAG_CONFIG에 항목만 추가하면 된다.
"""

RAG_CONFIG = {
    "standard": {
        "index": "fdry_qa_standard_m3_v20250729",
        "name": "Foundry 표준문서",
    },
}
