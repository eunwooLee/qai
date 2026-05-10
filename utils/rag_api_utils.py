"""테스트용 RAG 유틸 — 실제 RAGaaS API 연결 전 더미 데이터로 동작 확인용"""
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
