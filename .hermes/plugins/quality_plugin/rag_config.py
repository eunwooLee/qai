"""Hermes 플러그인의 공용 RAG 설정 re-export."""

import sys
from pathlib import Path


_QAI_ROOT = Path(__file__).resolve().parents[3]
if str(_QAI_ROOT) not in sys.path:
    sys.path.insert(0, str(_QAI_ROOT))

from qai_utils.rag_config import RAG_CONFIG  # noqa: E402

__all__ = ["RAG_CONFIG"]
