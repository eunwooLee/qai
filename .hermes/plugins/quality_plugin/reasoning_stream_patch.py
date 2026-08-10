"""[선택 기능·제거 가능] Hermes 게이트웨이에 '실시간 추론(reasoning) 스트리밍'을 더하는 몽키패치.

═══════════════════════════════════════════════════════════════════════════════
왜 필요한가
───────────────────────────────────────────────────────────────────────────────
gpt-oss 같은 모델의 진짜 사고과정(chain-of-thought = reasoning_content)은 CLI
(`hermes chat`)엔 "Reasoning" 박스로 뜨지만, Hermes 의 Run API(/v1/runs) 이벤트
스트림으로는 **나오지 않는다**. 게이트웨이가 답변 델타(message.delta)와 tool 이벤트만
run SSE 로 중계하고, reasoning 콜백(_fire_reasoning_delta → agent.reasoning_callback)은
안 걸기 때문이다(설치된 hermes 0.18.2 소스로 확인).

이 패치는 그 reasoning_callback 을 run 스트림에 연결해, 추론 델타를
    {"event": "reasoning.delta", "run_id": ..., "text": "<delta>"}
로 run SSE 에 흘려보낸다. FastAPI(hermes_bridge.hermes_session_agent)가 이걸 받아 추론 패널에
실시간 누적한다.

═══════════════════════════════════════════════════════════════════════════════
무엇을 건드리나 (딱 두 곳, 원본을 감싸는 방식 — 원본 코드 수정 없음)
───────────────────────────────────────────────────────────────────────────────
1. APIServerAdapter._make_run_event_callback  ← 반환 콜백에 "reasoning.delta" 분기 추가
      (다른 이벤트는 원본에 그대로 위임. reasoning.delta 만 run 큐로 push)
2. APIServerAdapter._create_agent             ← 생성된 agent 에 reasoning_callback 주입
      (그 run 의 tool_progress_callback 을 재활용해 reasoning.delta 로 라우팅)

두 함수 다 site-packages 를 **수정하지 않고** 파이썬 런타임에서 감싸기만 한다.
그래서 이 파일(과 __init__.py 의 apply 호출) 하나만 지우면 완전히 원복된다.

═══════════════════════════════════════════════════════════════════════════════
업그레이드 주의 (중요)
───────────────────────────────────────────────────────────────────────────────
Hermes 내부 API 에 의존한다:
  - APIServerAdapter._make_run_event_callback(self, run_id, loop)
  - APIServerAdapter._create_agent(..., tool_progress_callback=...)
  - self._run_streams: Dict[run_id, asyncio.Queue]
  - agent.reasoning_callback (settable), _fire_reasoning_delta 가 이를 호출
hermes-agent 버전을 올리면 이 심볼들이 바뀔 수 있다. 모든 접근을 방어적으로(try/except,
getattr) 감쌌으므로 **패치가 안 먹어도 게이트웨이는 정상 동작**하고, 단지 실시간 추론만
사라진다(로그로 경고). 버전 업 후엔 이 파일 상단 심볼들이 유효한지 재확인할 것.

제거하려면: quality_plugin/__init__.py 의 `reasoning_stream_patch.apply()` 호출 한 줄을
지우면 된다(또는 이 파일 삭제).
"""

from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

_APPLIED = False


def apply() -> bool:
    """게이트웨이 프로세스에서 1회 호출. 성공 True / 미적용(안전 실패) False."""
    global _APPLIED
    if _APPLIED:
        return True
    try:
        from gateway.platforms.api_server import APIServerAdapter
    except Exception as e:
        # CLI 모드 등 게이트웨이가 아닌 컨텍스트 → 조용히 스킵(정상).
        logger.debug("reasoning_stream_patch: API server 없음, 스킵 (%s)", e)
        return False

    if getattr(APIServerAdapter, "_qai_reasoning_patched", False):
        _APPLIED = True
        return True

    # ── 패치 1: run 이벤트 콜백에 reasoning.delta 분기 추가 ────────────────────
    _orig_make_cb = APIServerAdapter._make_run_event_callback

    def _patched_make_cb(self, run_id, loop):
        base_cb = _orig_make_cb(self, run_id, loop)

        def _cb(event_type, tool_name=None, preview=None, args=None, **kwargs):
            if event_type == "reasoning.delta":
                try:
                    q = self._run_streams.get(run_id)
                    if q is not None:
                        loop.call_soon_threadsafe(q.put_nowait, {
                            "event": "reasoning.delta",
                            "run_id": run_id,
                            "timestamp": time.time(),
                            "text": preview or "",
                        })
                except Exception:
                    pass
                return
            return base_cb(event_type, tool_name, preview, args, **kwargs)

        return _cb

    # ── 패치 2: agent 에 reasoning_callback 주입 ──────────────────────────────
    _orig_create = APIServerAdapter._create_agent

    def _patched_create(self, *args, **kwargs):
        agent = _orig_create(self, *args, **kwargs)
        try:
            tpc = kwargs.get("tool_progress_callback")
            if tpc is not None:
                # _fire_reasoning_delta(text) → 이 콜백 → 실시간 추론 스트리밍.
                # 경로별로 콜백 시그니처/처리 분기가 달라 event_type 을 맞춰준다:
                #  · 세션(/api/sessions/{id}/chat/stream): 콜백은 _tool_progress 이고
                #    "reasoning.delta" 분기가 없어 버려진다 → "reasoning.available" + tool_name="_cot"
                #    로 흘려 기존 분기를 태운다(답변 echo 는 tool_name None→"_thinking" 로 구분됨).
                #  · /v1/runs: patch1 이 _make_run_event_callback 에 "reasoning.delta" 분기를
                #    직접 추가해 뒀으므로 그대로 "reasoning.delta" 로 쏜다.
                if getattr(tpc, "__name__", "") == "_tool_progress":
                    agent.reasoning_callback = lambda text: tpc("reasoning.available", "_cot", text, None)
                else:
                    agent.reasoning_callback = lambda text: tpc("reasoning.delta", None, text, None)
        except Exception:
            pass
        return agent

    APIServerAdapter._make_run_event_callback = _patched_make_cb
    APIServerAdapter._create_agent = _patched_create
    APIServerAdapter._qai_reasoning_patched = True
    _APPLIED = True
    logger.info("reasoning_stream_patch: 실시간 추론 스트리밍 활성화(run SSE 에 reasoning.delta)")
    print("[quality_plugin] reasoning_stream_patch 적용 — 실시간 추론 스트리밍 ON", flush=True)
    return True
