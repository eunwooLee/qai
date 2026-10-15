"""Hermes 플러그인의 공용 RAG 설정 re-export."""

import sys
from pathlib import Path


_QAI_ROOT = Path(__file__).resolve().parents[3]
if str(_QAI_ROOT) not in sys.path:
    sys.path.insert(0, str(_QAI_ROOT))

# RAG 는 MCP(/mcp-rag)로 이관됐다 — 설정도 거기로 옮겼다.
from mcp_server.tools.rag.rag_config import RAG_CONFIG  # noqa: E402

__all__ = ["RAG_CONFIG"]
