"""[정지·Tool 취소] 게이트웨이 프로세스 내부 공유 취소 신호(session_id 키).

정지 흐름:
  QAI /cancel → POST /v1/runs/{session_id}/stop → _handle_stop_run → (프록시).interrupt()
    → session_interrupt_patch 가 signal_cancel(session_id) 로 여기 이벤트를 세팅
  ↕ (같은 게이트웨이 프로세스, 다른 스레드/루프여도 안전하도록 threading.Event 사용)
  tools.query_quality_data_handler 가 get_cancel_event(session_id) 를 감시(polling) →
    세팅되면 실행 중인 sql_agent_graph asyncio task 를 cancel → 그래프가 다음 await
    (노드 사이/LLM/SQL) 에서 CancelledError 로 끊긴다.

에이전트 interrupt() 는 '대화 루프'만 스텝 사이에서 멈추고 실행 중 Tool 은 못 멈춘다.
이 레지스트리는 그 빈틈을 메워, 실행 중인 SQL 파이프라인까지 협조적으로 취소한다.

threading.Event 인 이유: 정지 API 는 메인 aiohttp 루프에서, Tool 은 에이전트 executor
스레드의 (별도) 루프에서 돌 수 있어 스레드 경계를 넘는다. Event 는 스레드 세이프하고,
Tool 쪽은 짧은 주기로 폴링해 확인한다.
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_events: "dict[str, threading.Event]" = {}


def get_cancel_event(key: str) -> threading.Event:
    """session_id(key)용 취소 이벤트를 가져온다(없으면 생성)."""
    with _lock:
        ev = _events.get(key)
        if ev is None:
            ev = threading.Event()
            _events[key] = ev
        return ev


def signal_cancel(key: str) -> bool:
    """해당 key 의 취소 이벤트를 세팅. 세팅했으면 True."""
    if not key:
        return False
    ev = get_cancel_event(key)
    ev.set()
    return True


def reset_cancel(key: str) -> None:
    """새 실행 시작 시 이전 정지 신호가 남아있지 않도록 초기화."""
    if not key:
        return
    with _lock:
        ev = _events.get(key)
    if ev is not None:
        ev.clear()


def drop_cancel(key: str) -> None:
    """실행 종료 시 정리(메모리 누수 방지)."""
    if not key:
        return
    with _lock:
        _events.pop(key, None)
