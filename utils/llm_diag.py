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


class LLMTimingHandler(AsyncCallbackHandler):
    def __init__(self) -> None:
        self._starts: dict = {}

    def _start(self, run_id) -> None:
        self._starts[run_id] = time.monotonic()

    async def on_llm_start(self, serialized, prompts, *, run_id=None, **kwargs):
        self._start(run_id)

    async def on_chat_model_start(self, serialized, messages, *, run_id=None, **kwargs):
        self._start(run_id)

    async def on_llm_end(self, response, *, run_id=None, **kwargs):
        t0 = self._starts.pop(run_id, None)
        if t0 is None:
            return
        dt = time.monotonic() - t0
        tag = "[DIAG][LLM][WARN] slow" if dt >= SLOW_THRESHOLD_SEC else "[DIAG][LLM] ok"
        print(f"{tag} {dt:.1f}s", flush=True)

    async def on_llm_error(self, error, *, run_id=None, **kwargs):
        t0 = self._starts.pop(run_id, None)
        dt = (time.monotonic() - t0) if t0 is not None else -1.0
        print(f"[DIAG][LLM][ERROR] after {dt:.1f}s: {type(error).__name__}: {error}", flush=True)


# 프로세스 전역 단일 핸들러
llm_timing_handler = LLMTimingHandler()
