"""MCP 툴 취소 신호 — app_server 프로세스 내부 공유.

왜 이렇게 단순한가
───────────────────────────────────────────────────────────────────────────────
정지 요청을 받는 곳(app_server 의 POST /api/threads/{id}/cancel)과 취소돼야 하는
곳(MCP SQL 툴)이 **같은 프로세스**다. 그래서 모듈 전역 딕셔너리 하나면 충분하다.

비교 — 플러그인 경로는 프로세스가 달라 이 체인을 다 거쳐야 했다:
    app_server /cancel → HTTP → 게이트웨이 정지 API(/v1/runs/{id}/stop)
      → session_interrupt_patch(몽키패치) → cancel_registry(게이트웨이 메모리)
MCP 로 옮기면서 이 전체가 아래 한 줄로 줄었다:
    app_server /cancel → signal(thread_id)

왜 threading.Event 인가
───────────────────────────────────────────────────────────────────────────────
세터(/cancel 핸들러)와 감시자(툴)는 보통 같은 이벤트루프에 있지만, SQL 파이프라인
일부는 asyncio.to_thread 로 워커 스레드에서 돈다. threading.Event 는 스레드 경계를
넘어도 안전하고 폴링 비용도 없다시피 하다.

한계(중요)
───────────────────────────────────────────────────────────────────────────────
취소는 **협조적(cooperative)** 이다. 그래프가 다음 await 지점(노드 사이 / LLM 호출 /
SQL 대기)에 닿아야 끊긴다. 이미 실행 중인 DB 쿼리 자체는 스레드라 즉시 못 죽인다
— 그 쿼리는 끝나지만 다음 노드로는 안 넘어간다.
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_events: "dict[str, threading.Event]" = {}


def get_event(thread_id: str) -> threading.Event:
    """thread_id 용 취소 이벤트를 가져온다(없으면 생성)."""
    with _lock:
        ev = _events.get(thread_id)
        if ev is None:
            ev = threading.Event()
            _events[thread_id] = ev
        return ev


def signal(thread_id: str) -> bool:
    """취소를 알린다. 신호를 세웠으면 True."""
    if not thread_id:
        return False
    get_event(thread_id).set()
    return True


def reset(thread_id: str) -> None:
    """새 실행 시작 시 이전 신호가 남지 않도록 초기화."""
    if not thread_id:
        return
    with _lock:
        ev = _events.get(thread_id)
    if ev is not None:
        ev.clear()


def drop(thread_id: str) -> None:
    """실행 종료 시 정리(메모리 누수 방지)."""
    if not thread_id:
        return
    with _lock:
        _events.pop(thread_id, None)
