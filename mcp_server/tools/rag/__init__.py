"""rag — 문서 검색. **별도 MCP 서버(/mcp-rag)로 나간다.**

여기 있는 툴은 register_all 이 아니라 register_rag 로 등록되고,
mcp_server.build_rag_server() 가 만든 서버(qairag)에 올라간다.

왜 따로 두나 — 대기시간과 장애 격리
───────────────────────────────────────────────────────────────────────────────
RAG 는 사내 RAG 서버로 나가는 네트워크 호출이다. 그쪽이 느려지거나 죽으면 호출이
동시성 슬롯을 오래 문다. Hermes 는 MCP 서버당 락을 하나 두므로, /mcp 에 같이 두면
그동안 LOT·espec 같은 짧은 조회가 전부 뒤에서 기다린다 — SQL 을 뺀 것과 같은 이유다
(mcp_server/__init__.py 상단).

앞으로 문서 DB 와 검색 툴이 여기 붙는다. 툴을 추가할 때는 이 파일의 register 에
한 줄만 더하면 된다.

문서 DB 추가는 코드 수정이 아니다
───────────────────────────────────────────────────────────────────────────────
qai_utils/rag_config.py 의 RAG_CONFIG 에 항목만 넣으면 db_key 목록과 툴 설명이
자동으로 따라온다(search_documents._db_guide). 설명 문구를 손으로 적지 말 것 —
한쪽만 고쳐져서 LLM 이 없는 DB 를 부르거나 있는 DB 를 모르게 된다.
"""

from __future__ import annotations

from . import search_documents


def register(server) -> None:
    search_documents.register(server)
