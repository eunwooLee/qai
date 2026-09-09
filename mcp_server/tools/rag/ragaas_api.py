"""RAGaaS API 클라이언트 — 문서 검색이 실제로 나가는 곳.

⚠️ 이 체크아웃의 구현은 **더미**다. 실제 RAGaaS 로 붙일 때 이 파일만 갈아끼우면
   되도록 반환 구조를 실제 API 와 똑같이 유지한다:
       {"hits": {"hits": [{"_source": {"merge_title_content": "..."}}]}}
   툴(search_documents)은 이 구조에만 의존하므로, 여기를 바꿔도 툴은 그대로다.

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
