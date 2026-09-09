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
        "index": "fdry_qa_standard_m3_v20250729",
        "name": "Foundry 표준문서",
    },
}
