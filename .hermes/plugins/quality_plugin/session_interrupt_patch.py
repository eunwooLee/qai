"""[중요·정지 UX] 세션 경로의 실행을 게이트웨이 표준 정지 API 로 중단 가능하게 만든다.

═══════════════════════════════════════════════════════════════════════════════
문제 (설치된 게이트웨이 0.19.0 소스로 확인)
───────────────────────────────────────────────────────────────────────────────
게이트웨이엔 이미 실제 중지 API 가 있다:  POST /v1/runs/{run_id}/stop
    → _handle_stop_run() 이 self._active_run_agents[run_id] 를 찾아 agent.interrupt() 한다.
      (대화 루프는 loop.run_in_executor 로 '스레드'에서 동기로 돌기 때문에 task.cancel()
       로는 못 멈추고, interrupt() 로 중단 플래그를 세워야만 멈춘다.)

그런데 **세션 스트림**(POST /api/sessions/{id}/chat/stream)은 실행 에이전트를
_active_run_agents 에 **등록하지 않는다**. 그래서 프론트에서 정지를 눌러 SSE 를 끊어도
게이트웨이 에이전트는 계속 LLM 을 재시도한다(운영 로그의 503/timeout 반복 + 최대
180s 스톨). /v1/chat/completions·/v1/responses 는 끊길 때 interrupt 하지만 세션 경로엔
그 배선이 없다.

═══════════════════════════════════════════════════════════════════════════════
해결 (핸들러·라우트 본체는 안 건드림 — 업그레이드/바인딩순서 내성)
───────────────────────────────────────────────────────────────────────────────
APIServerAdapter._run_agent 하나만 감싼다(요청마다 self 로 동적 조회되므로 라우트가
언제 바인딩됐든 항상 먹는다). 여기서:

  1. 호출자가 agent_ref 를 안 넘겼으면(=세션 경로) 우리가 [None] 을 만들어 넘긴다.
     게이트웨이는 run_conversation 직전에 agent_ref[0]=agent 로 실제 에이전트를 넣는다.
  2. **session_id 를 키로** self._active_run_agents 에 '프록시'를 등록한다. 프록시는
     .interrupt() 호출을 agent_ref[0] 로 전달한다(에이전트는 잠시 뒤 스레드에서 생성되므로
     프록시로 지연 바인딩). → **수정하지 않은** _handle_stop_run 이 그대로
     POST /v1/runs/{session_id}/stop 을 처리해 세션 에이전트를 중단할 수 있게 된다.
     (QAI 는 session_id = thread_id 를 알고 있으므로 그 값으로 stop 을 부른다.)
  3. 추가 안전망: 이 run 이 취소(CancelledError)되면 = 끊김으로 태스크가 cancel 된 것이므로
     agent_ref[0].interrupt() 도 직접 부른다(끊김→취소 경로까지 커버).
  4. run 종료 시 등록한 프록시를 정리한다.

_active_run_agents 를 실제로 '사용'하는 곳은 정지 핸들러의 agent.interrupt() 한 곳뿐이고
(그 외는 키로 set/pop 만 함), 스윕(orphaned run 청소)은 _run_streams_created 의 run_id 만
훑으므로 우리의 session_id 키를 건드리지 않는다 → 프록시 등록은 안전하다.

이 파일과 __init__.py 의 apply 호출 한 줄만 지우면 완전 원복. 실패해도(심볼 변경 등)
게이트웨이는 정상 동작하고 세션 정지만 비활성된다(=기존 동작 폴백).
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)

_APPLIED = False


def _signal_tool_cancel(sid: str) -> None:
    """실행 중인 Tool(sql_agent_graph)까지 협조적으로 취소하도록 신호(같은 프로세스 공유)."""
    if not sid:
        return
    try:
        from . import cancel_registry
        cancel_registry.signal_cancel(sid)
    except Exception:
        pass


class _AgentInterruptProxy:
    """_active_run_agents 에 등록되는 지연 바인딩 프록시. 정지 핸들러가 .interrupt() 만
    부르므로 그것만 agent_ref[0] 로 전달하고, 동시에 실행 중 Tool 취소도 신호한다."""

    __slots__ = ("_ref", "_sid")

    def __init__(self, ref: list, sid: str):
        self._ref = ref
        self._sid = sid

    def interrupt(self, reason: str = "") -> None:
        # 1) 실행 중인 Tool(SQL 그래프) 협조적 취소 신호 — 에이전트 interrupt 는 대화 루프만
        #    멈추므로 이 신호로 실행 중 Tool 도 다음 await 에서 끊기게 한다.
        _signal_tool_cancel(self._sid)
        # 2) 에이전트 대화 루프 interrupt(스텝 사이 중단).
        agent = self._ref[0] if self._ref else None
        if agent is not None:
            fn = getattr(agent, "interrupt", None)
            if callable(fn):
                fn(reason)


def apply() -> bool:
    """게이트웨이 프로세스에서 1회 호출. 성공 True / 미적용(안전 실패) False."""
    global _APPLIED
    if _APPLIED:
        return True
    try:
        from gateway.platforms.api_server import APIServerAdapter
    except Exception as e:
        logger.debug("session_interrupt_patch: API server 없음, 스킵 (%s)", e)
        return False

    if getattr(APIServerAdapter, "_qai_session_interrupt_patched", False):
        _APPLIED = True
        return True

    _orig_run_agent = APIServerAdapter._run_agent

    async def _patched_run_agent(self, *args, **kwargs):
        ref = kwargs.get("agent_ref")
        sid = kwargs.get("session_id")
        if ref is None:
            # 세션 경로. 에이전트가 들어오는 순간 clarify 콜백도 꽂는다(clarify_bridge 참고) —
            # API 서버는 콜백을 안 넣어 웹에서 되묻기가 안 됐다.
            try:
                from .clarify_bridge import ClarifyAgentRef
                ref = ClarifyAgentRef(sid if isinstance(sid, str) else "")
            except Exception:
                ref = [None]
            kwargs["agent_ref"] = ref
        registered = False
        # session_id 키가 아직 _active_run_agents 에 없을 때만 우리 프록시를 등록한다
        # (다른 경로가 진짜 run_id 로 이미 등록한 경우와 충돌하지 않게).
        if isinstance(sid, str) and sid:
            try:
                store = self._active_run_agents
                if sid not in store:
                    store[sid] = _AgentInterruptProxy(ref, sid)
                    registered = True
            except Exception:
                registered = False
        try:
            return await _orig_run_agent(self, *args, **kwargs)
        except (asyncio.CancelledError, GeneratorExit):
            # 끊김/취소 → 실행 중 Tool 취소 신호 + 대화 루프 interrupt.
            _signal_tool_cancel(sid)
            agent = ref[0] if ref else None
            if agent is not None:
                try:
                    agent.interrupt("run cancelled (client disconnected)")
                    logger.info("session_interrupt_patch: 취소로 agent interrupt (sid=%s)", sid)
                except Exception:
                    pass
            raise
        finally:
            if registered:
                try:
                    if isinstance(self._active_run_agents.get(sid), _AgentInterruptProxy):
                        self._active_run_agents.pop(sid, None)
                except Exception:
                    pass

    APIServerAdapter._run_agent = _patched_run_agent
    APIServerAdapter._qai_session_interrupt_patched = True
    _APPLIED = True
    logger.info("session_interrupt_patch: 세션 정지(POST /v1/runs/{session_id}/stop) 활성화")
    print("[quality_plugin] session_interrupt_patch 적용 — 세션 정지 API 연결", flush=True)
    return True
