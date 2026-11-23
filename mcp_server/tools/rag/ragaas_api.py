"""RAGaaS API 클라이언트 — 문서 검색이 실제로 나가는 곳.

⚠️ 이 체크아웃의 구현은 **더미**다. 실제 RAGaaS 로 붙일 때 이 파일만 갈아끼우면
   되도록 반환 구조를 실제 API 와 똑같이 유지한다:
       {"hits": {"hits": [{"_source": {"merge_title_content": "..."}}]}}
   툴(search_documents)은 이 구조에만 의존하므로, 여기를 바꿔도 툴은 그대로다.

운영 구현과의 계약 — **인자는 위치로 넘어온다**
───────────────────────────────────────────────────────────────────────────────
search_documents 가 키워드가 아니라 위치로 부른다(파라미터 이름이 환경마다 달라서).
그래서 **순서가 계약**이다. 운영 함수는 이름만 다르고 순서는 같다:

    search_ragaas_docs(INDEX_NAME, PASS_KEY, RAG_KEY, QUERY_TEXT, N_NUM)
                       index       dep_ticket api_key  query       n

여기에 인자를 **끼워 넣으면 안 된다.** 가운데에 하나 추가하는 순간 호출부의
n 이 다른 자리로 들어가는데, 관대하게 받는 함수면 에러도 없이 엉뚱하게 돈다.
늘려야 하면 맨 뒤에 기본값과 함께 붙이고, 호출부도 같이 고친다.

permission_groups 는 인자가 아니라 **요청 본문에서 채운다**
───────────────────────────────────────────────────────────────────────────────
운영 구현은 body 에 permission_groups: ['rag-public'] 을 넣는다. 이 API 의 필수
필드이고, 지금은 공개 문서만 보도록 고정돼 있다 — 못 보는 문서가 생길 수는 있어도
볼 수 없는 문서가 새지는 않는 방향이라 기본값으로 안전하다.

⚠️ 비공개 문서 DB 를 추가하게 되면 이 값이 DB 마다 달라야 한다. 그때는 함수에
   박아 두지 말고 rag_config.RAG_CONFIG 의 항목으로 옮길 것 — 거기가 "문서 DB 를
   추가하는 유일한 곳" 이라, 인덱스와 권한 그룹이 따로 놀면 한쪽만 고쳐진다.

왜 qai_utils 가 아니라 여기 있나
───────────────────────────────────────────────────────────────────────────────
원래 qai_utils/rag_api_utils.py 였는데, RAG 가 전용 MCP 서버(/mcp-rag)로 분리되면서
같이 옮겼다. 이 모듈을 쓰는 것은 RAG 툴뿐이므로, 공용 유틸 폴더에 두면 "누가 쓰는지"
가 흐려진다 — 문서 DB 와 검색 툴이 여기에 계속 붙을 예정이라 한 폴더에 모은다.

⚠️ 동기 HTTP 다. 호출부는 asyncio.to_thread 로 넘겨야 한다 — async 안에서 그냥
   부르면 이벤트 루프가 막혀 다른 대화의 SSE 스트림까지 멈춘다
   (search_documents 가 그렇게 부르고 있고, 테스트가 그걸 지킨다).
"""
from __future__ import annotations


def search_ragaas_docs(index: str, dep_ticket: str, api_key: str, query: str, n: int = 5) -> dict:
    """실제 RAGaaS API 대신 더미 문서를 반환하는 테스트 mock.

    반환 구조는 실제 API와 동일하게 유지:
    {"hits": {"hits": [{"_source": {"merge_title_content": "..."}}]}}
    """
    fake_contents = [
        f"[문서 {i + 1}] 제목: {query} 관련 표준 절차\n\n"
        f"본 문서는 '{index}' 인덱스의 테스트 더미 문서입니다.\n"
        f"검색어 '{query}'에 대한 {i + 1}번째 결과로, 실제 RAGaaS API 연결 시 "
        f"해당 인덱스에서 검색된 실제 문서 내용이 반환됩니다.\n\n"
        f"주요 내용:\n"
        f"- 항목 A: {query}에 관한 기준 사항\n"
        f"- 항목 B: 관련 프로세스 및 절차\n"
        f"- 항목 C: 담당 부서 및 참조 문서"
        for i in range(n)
    ]
    hits = [{"_source": {"merge_title_content": c}} for c in fake_contents]
    return {"hits": {"hits": hits}}


def search_ragaas_docs_rrf(index: str, dep_ticket: str, api_key: str, query: str, n: int = 5) -> dict:
    """하이브리드(BM25+KNN, RRF) 검색 — 더미. **인자 순서·반환 구조는 search_ragaas_docs 와 같다.**

    운영 구현(RAGaaS):
        POST http://apigw.samsungds.net:8000/ds_llm_rag/2/dsllmrag/elastic/v2/retrieve-rrf
        headers: x-dep-ticket=<dep_ticket>, api-key=<api_key>, Content-Type: application/json
        body:    {"index_name": index, "permission_groups": ["rag-public"], "query_text": query,
                  "num_result_doc": n, "fields_exclude": [<기존 함수와 같은 값>]}
    filter 는 보내지 않는다(빈 값이면 생략) — 쓰게 되면 rag_config 항목으로 올린다.

    운영 파일에 이 함수가 **없으면** 툴이 알아서 bm25(search_ragaas_docs)로 돈다 — 그래서
    기존 함수는 건드리지 않고 이 함수를 **추가**하는 방식이다(위치 인자 계약을 안 깬다).
    """
    return search_ragaas_docs(index, dep_ticket, api_key, query, n)


class Config:
    """테스트용 설정 클래스 — 실제 운영 시 환경변수 또는 config 파일로 대체"""
    X_DEP_TICKET  = "test-dep-ticket"
    RAG_API_KEY   = "test-rag-api-key"
    EMBEDDING_URL = "http://localhost:8001/embeddings"


class APIHubEmbeddings:
    """테스트용 임베딩 클래스 — 실제 운영 시 API 호출로 대체"""

    def __init__(self, api_url: str, api_token: str | None = None):
        self.api_url   = api_url
        self.api_token = api_token

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 768 for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [0.0] * 768
