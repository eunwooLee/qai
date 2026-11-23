"""RAG 문서 DB 목록 — **여기가 문서 DB 를 추가하는 유일한 곳이다.**

항목 하나를 넣으면 따라오는 것들:
  · search_quality_documents 의 db_key 로 고를 수 있게 된다
  · 툴 설명의 "사용 가능한 DB" 목록에 자동으로 실린다(search_documents._db_guide)

⚠️ 툴 설명이나 안내 문구에 DB 이름을 **손으로 적지 말 것.** 한쪽만 고쳐지면 LLM 이
   없는 DB 를 부르거나 있는 DB 를 모른다. 목록이 필요한 곳은 전부 이 dict 에서 만든다.

⚠️ DB 가 둘 이상이 되면 db_key 를 틀렸을 때 툴이 **되묻는다**(조용히 첫 DB 로
   폴백하지 않는다). 엉뚱한 DB 를 뒤져 그럴듯한 오답을 내놓는 것보다 낫다 —
   자세한 이유는 search_documents._pick_db_key 참고.

원래 qai_utils/rag_config.py 였다. RAG 가 전용 MCP 서버(/mcp-rag)로 갈라지면서
클라이언트(ragaas_api)와 함께 이 폴더로 모았다.
"""

RAG_CONFIG = {
    "standard": {
        "index": "rp-qa-standard-wave",
        "name": "Foundry 표준문서",
        "desc": "Foundry 표준문서로, 실제 표준 내용에 대한 검색 및 질의 응답",
    },
    "manual": {
        "index": "ds-manual",
        "name": "DS 매뉴얼",
        "desc": """IT 인프라 시스템 (DS Cloud, DS Data Catalog등)
                과제관리 시스템 (시스템 WP, 과제관리 매뉴얼 등)
                데이터 품질 분석 시스템 (One-Q, COPQ, YMS, 통합 PCS 모니터링 등)
                개발 소프트웨어 시스템 (iMOS, DevOps 포탈 등)
                생산 설비 운영 관리 시스템 (CPMS, IQMS, SSCS, SSPS, TPSS 등)""",
    },
    "glossary": {
        "index": "ds-glossary",
        "name": "DS 용어사전",
        "desc": "DS 용어사전 내 등재 된 용어 및 용어 뜻",
    },
    "qna": {
        "index": "ds-qna",
        "name": "DS Q&A",
        "desc": """사내 IT 인프라 시스템 (Data Catalog, Confluence, DBaaS, DS LLM API, RAG Portal 등)
                기타 서비스 (Image Link, Spotfire, Medix, Flow 등)
                과제 심의""",
    },
    "DSDN": {
        "index": "ds-dsdn",
        "name": "DS DSDN",
        "desc": "사내 IT 인프라 사용 방법 또는 사내 환경에서 프로그래밍/SW 개발 관련 질의응답",
    },
    "semiconductor-book": {
        "index": "ds-semiconductor-book",
        "name": "반도체 도서",
        "desc": "반도체/기초과학 도서의 데이터 (이미지 제외)",
    },
    "semiconductor-news": {
        "index": "ds-semiconductor-news",
        "name": "반도체 뉴스",
        "desc": "반도체/기초과학 뉴스 데이터 (이미지 제외)",
    },
}
