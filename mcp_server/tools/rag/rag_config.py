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

# search — 1차 검색 방식(DB 마다). 빠뜨리면 "bm25"(예전 그대로).
#   "rrf"  : BM25(단어 일치) + KNN(의미) 결과를 순위로 합친 하이브리드(RAGaaS retrieve-rrf).
#            정확한 용어(문서번호·OCAP)와 풀어 쓴 질문을 둘 다 잡는다. 가중치 조정이 필요 없다.
#   "bm25" : 단어 일치만.
#   rrf 는 문서가 벡터로 색인돼 있어야 한다(인덱스의 v_merge_* 필드). rrf 가 실패하면 그 호출만
#   bm25 로 한 번 더 시도한다(search_documents._retrieve) — 검색 자체가 사라지지 않게.
RAG_CONFIG = {
    "standard": {
        "index": "fdry_qa_standard_m3_v20250729",
        "name": "Foundry 표준문서",
        "search": "rrf",
    },
}
