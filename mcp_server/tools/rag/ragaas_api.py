"""RAGaaS API 클라이언트 — 문서 검색이 실제로 나가는 곳.

사내 APIGW 경로를 통해 RAGaaS (Elasticsearch 기반) 에 접근한다.
두 엔드포인트를 사용한다:

  · retrieve-rrf   문서 검색(RRF 하이브리드 검색). search_ragaas_docs 가 여기로 나간다.
  · index-info     인덱스 메타정보(문서 수 등). 진단용.

반환 구조는 Elasticsearch 표준을 그대로 유지한다:
    {"hits": {"hits": [{"_source": {"merge_title_content": "..."}}]}}
search_documents.py 는 이 구조에만 의존하므로, 툴 쪽은 건드리지 않아도 된다.

⚠️ 동기 HTTP 다. 호출부는 asyncio.to_thread 로 넘겨야 한다 — async 안에서 그냥
   부르면 이벤트 루프가 막혀 다른 대화의 SSE 스트림까지 멈춘다
   (search_documents 가 그렇게 부르고 있고, 테스트가 그걸 지킨다).

인증
───────────────────────────────────────────────────────────────────────────────
헤더 두 개가 필요하다:
  · x-dep-ticket   사내 CREDENTIAL_KEY (.env 에서 읽는다 — LLM 게이트웨이와 공용)
  · api-key        RAG Portal 키 (.env 의 RAG_API_KEY)

왜 qai_utils 가 아니라 여기 있나
───────────────────────────────────────────────────────────────────────────────
원래 qai_utils/rag_api_utils.py 였는데, RAG 가 전용 MCP 서버(/mcp-rag)로 분리되면서
같이 옮겼다. 이 모듈을 쓰는 것은 RAG 툴뿐이므로, 공용 유틸 폴더에 두면 "누가 쓰는지"
가 흐려진다 — 문서 DB 와 검색 툴이 여기에 계속 붙을 예정이라 한 폴더에 모은다.
"""
from __future__ import annotations

import json
import os

import requests

# ── 엔드포인트 ────────────────────────────────────────────────────────────────
# APIGW 기본 경로. v2 는 RAGaaS API 의 현재 버전이다.
_BASE = "http://apigw.samsungds.net:8000/ds_llm_rag/2/dsllmrag/elastic/v2"
SEARCH_URL = f"{_BASE}/retrieve-rrf"
INDEX_INFO_URL = f"{_BASE}/index-info"

# 검색 타임아웃. RAG 서버가 느려질 수 있지만, 무한정 기다릴 수는 없다.
# search_documents 의 asyncio.to_thread 호출이 이 시간 동안 블록된다.
TIMEOUT = 30

# ── 프록시 바이패스 ──────────────────────────────────────────────────────────
# apigw.samsungds.net 은 사내망이라 프록시(12.26.204.100:8080)를 거치면
# 403 New_All_deny_Page 가 뜬다. requests 는 HTTP_PROXY/HTTPS_PROXY 환경변수를
# 자동으로 따르므로, 사내 도메인은 프록시를 타지 않게 명시해야 한다.
#
# ⚠️ NO_PROXY 환경변수에 .samsungds.net 이 없는 환경(현재 Windows 호스트)이
#    있어서, 여기서 강제로 프록시를 끄고 보낸다. Knox Mail API 와 같은 패턴
#    (qai_utils/knox_mail_api.py 의 _should_bypass_proxy 참고).
_NO_PROXY = {"http": None, "https": None}


def _cred_ticket() -> str:
    """사내 CREDENTIAL_KEY (.env). LLM 게이트웨이 인증과 같은 키를 쓴다."""
    return os.getenv("CREDENTIAL_KEY", "").strip()


def _rag_api_key() -> str:
    """RAG Portal API 키 (.env 의 RAG_API_KEY)."""
    return os.getenv("RAG_API_KEY", "").strip()


def _headers() -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "x-dep-ticket": _cred_ticket(),
        "api-key": _rag_api_key(),
    }


def search_ragaas_docs(
    index: str,
    dep_ticket: str,
    api_key: str,
    query: str,
    n: int = 5,
) -> dict:
    """RAGaaS retrieve-rrf 검색.

    반환 구조 (Elasticsearch 표준 — 기존 더미와 동일):
        {"hits": {"hits": [{"_source": {"merge_title_content": "..."}}, ...]}}

    인자는 기존 더미와 동일한 시그니처를 유지한다 — search_documents.py 가
    위치 인자로 부르고 있으므로 파라미터 순서를 바꾸면 안 된다.

    dep_ticket / api_key 인자가 있으면 그 값으로 헤더를 덮어쓴다(하위호환).
    없으면(빈 문자열) .env 의 CREDENTIAL_KEY / RAG_API_KEY 를 사용한다.
    search_documents.py 는 os.getenv 로 읽은 값을 인자로 넘기므로, 실제 동작은
    양쪽 모두 같은 값이 된다.
    """
    headers = _headers()
    # 호출부가 넘긴 값이 있으면 그것으로 덮어쓴다(하위호환).
    if dep_ticket:
        headers["x-dep-ticket"] = dep_ticket
    if api_key:
        headers["api-key"] = api_key

    body = {
        "index_name": index,
        "permission_groups": ["rag-public"],
        "query_text": query,
        "num_result_doc": n,
        "fields_exclude": ["v_merge_title_content"],
    }

    resp = requests.post(
        SEARCH_URL,
        data=json.dumps(body),
        headers=headers,
        timeout=TIMEOUT,
        proxies=_NO_PROXY,
    )
    resp.raise_for_status()
    return resp.json()


def get_index_info(index: str) -> dict:
    """인덱스 메타정보(문서 수 등). 진단용.

    search_ragaas_docs 와 달리 GET 요청이고 query 를 받지 않는다.
    """
    headers = _headers()
    params = {"index_name": index}

    resp = requests.get(
        INDEX_INFO_URL,
        headers=headers,
        params=params,
        timeout=TIMEOUT,
        proxies=_NO_PROXY,
    )
    resp.raise_for_status()
    return resp.json()


# ── 레거시 호환 — 기존 코드가 import 하는 클래스들 ─────────────────────────
# search_documents.py 는 더 이상 이 클래스들을 쓰지 않지만, 혹시 다른 곳에서
# import 할 수 있으니 더미 구현을 남겨둔다. 실제 임베딩은 RAGaaS 서버 내부에서
# 처리되므로 클라이언트 쪽에서 할 일이 없다.


class Config:
    """레거시 설정 클래스 — 실제 값은 .env 에서 읽는다."""
    X_DEP_TICKET = "test-dep-ticket"
    RAG_API_KEY = "test-rag-api-key"
    EMBEDDING_URL = "http://localhost:8001/embeddings"


class APIHubEmbeddings:
    """레거시 임베딩 클래스 — RAGaaS 가 내부적으로 임베딩을 처리하므로 미사용."""

    def __init__(self, api_url: str, api_token: str | None = None):
        self.api_url = api_url
        self.api_token = api_token

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 768 for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [0.0] * 768
