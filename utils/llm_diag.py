"""LLM 호출 소요시간/에러를 로그로 남기는 진단용 콜백.

셸 접근 없이 로그만으로 'LLM 호출이 오래 걸려 끊기는지'를 확인하기 위한 도구.
모든 ChatOpenAI에 callbacks=[llm_timing_handler]로 붙이면,
각 호출마다 [DIAG][LLM] 라인이 stdout에 찍힌다.
"""
from __future__ import annotations

import time

from langchain_core.callbacks import AsyncCallbackHandler

# 이 시간(초)을 넘는 호출은 WARN으로 강조한다.
SLOW_THRESHOLD_SEC = 60.0


def _node_name(metadata, tags) -> str:
    """LangGraph가 넘겨주는 metadata/tags에서 현재 노드 이름을 뽑는다."""
    if isinstance(metadata, dict):
        node = metadata.get("langgraph_node")
        if node:
            return str(node)
    # fallback: tags에 노드 정보가 들어오는 경우
    if tags:
        for t in tags:
            if isinstance(t, str) and t.startswith("graph:step:"):
                return t
    return "?"


class LLMTimingHandler(AsyncCallbackHandler):
    def __init__(self) -> None:
        self._starts: dict = {}   # run_id -> (t0, node_name)

    def _start(self, run_id, metadata, tags) -> None:
        self._starts[run_id] = (time.monotonic(), _node_name(metadata, tags))

    async def on_llm_start(self, serialized, prompts, *, run_id=None, metadata=None, tags=None, **kwargs):
        self._start(run_id, metadata, tags)

    async def on_chat_model_start(self, serialized, messages, *, run_id=None, metadata=None, tags=None, **kwargs):
        self._start(run_id, metadata, tags)

    async def on_llm_end(self, response, *, run_id=None, **kwargs):
        entry = self._starts.pop(run_id, None)
        if entry is None:
            return
        t0, node = entry
        dt = time.monotonic() - t0
        tag = "[DIAG][LLM][WARN] slow" if dt >= SLOW_THRESHOLD_SEC else "[DIAG][LLM] ok"
        print(f"{tag} node={node} {dt:.1f}s", flush=True)

    async def on_llm_error(self, error, *, run_id=None, **kwargs):
        entry = self._starts.pop(run_id, None)
        if entry is not None:
            t0, node = entry
            dt = time.monotonic() - t0
        else:
            node, dt = "?", -1.0
        print(f"[DIAG][LLM][ERROR] node={node} after {dt:.1f}s: {type(error).__name__}: {error}", flush=True)


# 프로세스 전역 단일 핸들러
llm_timing_handler = LLMTimingHandler()
