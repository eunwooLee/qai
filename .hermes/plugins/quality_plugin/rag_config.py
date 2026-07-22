"""Hermes 품질 문서 검색용 RAG DB 설정.

새 문서 DB를 추가할 때는 RAG_CONFIG에 항목만 추가한다.
schemas.py가 db_key enum/설명을 자동 생성하고 tools.py가 같은 설정으로 조회한다.
"""

RAG_CONFIG = {
    "standard": {
        "index": "fdry_qa_standard_m3_v20250729",
        "name": "Foundry 표준문서",
    },
}
