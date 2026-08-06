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

import asyncio
import functools
import json
import threading

_lock = threading.Lock()
_events: "dict[str, threading.Event]" = {}


class ToolCancelled(Exception):
    """사용자 정지로 툴 실행이 중단됨. run_cancellable() 이 던진다."""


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


async def run_cancellable(thread_id: str, coro, poll: float = 0.2):
    """coro 를 정지 신호에 반응하도록 실행한다. 툴마다 감시 코드를 쓰지 않게 하는 헬퍼.

        result = await run_cancellable(thread_id, run_sql_agent_graph(q, thread_id=tid))

    · 정지되면 ToolCancelled 를 던진다(호출부가 '중지됨' 결과를 돌려주면 된다).
    · thread_id 가 없으면 취소 감시 없이 그냥 await 한다(상관키를 못 받은 경우).
    · 시작 시 이전 신호를 지워, 직전 실행의 잔여 신호로 즉시 취소되는 일이 없게 한다.
    · 정리(drop)는 호출부의 finally 에서 한다 — 한 턴에 여러 툴이 같은 thread_id 를
      쓸 수 있어 여기서 지우면 다른 툴의 감시가 끊길 수 있다.

    ⚠️ 취소는 협조적이다. coro 가 다음 await 지점에 닿아야 끊긴다. 이미 실행 중인
    블로킹 작업(예: to_thread 로 도는 DB 쿼리)은 즉시 죽지 않고, 그 다음 단계로
    넘어가지 않는 식으로 멈춘다.
    """
    if not thread_id:
        return await coro

    ev = get_event(thread_id)
    reset(thread_id)
    task = asyncio.ensure_future(coro)

    async def _watch():
        try:
            while not task.done():
                if ev.is_set():
                    task.cancel()
                    return
                await asyncio.sleep(poll)
        except asyncio.CancelledError:
            pass

    watcher = asyncio.ensure_future(_watch())
    try:
        return await task
    except asyncio.CancelledError:
        # 사용자 정지로 끊긴 것만 ToolCancelled 로 바꾼다(그 외 취소는 그대로 전파).
        if ev.is_set():
            raise ToolCancelled()
        raise
    finally:
        watcher.cancel()


CANCELLED_MESSAGE = "사용자가 요청을 중지했습니다."


def cancelled_result(thread_id: str | None = None, **extra) -> str:
    """정지 시 에이전트에게 돌려줄 표준 결과(JSON 문자열).

    'cancelled' 를 명시해 에이전트가 재시도하지 않고 곧바로 마무리하게 한다.
    """
    payload = {
        "cancelled": True,
        "thread_id": thread_id,
        "answer": CANCELLED_MESSAGE,
        "termination_reason": "cancelled_by_user",
    }
    payload.update(extra)
    return json.dumps(payload, ensure_ascii=False)


def cancellable(fn):
    """정지 지원을 자동으로 입히는 데코레이터 — 오래 걸리는 툴에 한 줄로 붙인다.

        @server.tool
        @cancellable
        async def get_lot_info(root_lot_id: str, thread_id: str | None = None) -> str:
            ...

    thread_id 키워드를 읽어 그 대화의 정지 신호를 감시하고, 정지되면 표준 '중지됨'
    결과를 돌려준다. thread_id 가 없으면 감시 없이 그대로 실행한다.
    실행이 끝나면 신호를 정리한다.

    ⚠️ 반드시 @server.tool **안쪽**에 둔다(먼저 감싼 뒤 등록되도록).
       functools.wraps 가 __wrapped__ 를 남기므로 inspect.signature 가 원본
       시그니처를 따라가 **JSON Schema 자동 생성이 그대로 동작**한다(실측 확인).
    """
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        thread_id = kwargs.get("thread_id")
        try:
            return await run_cancellable(thread_id, fn(*args, **kwargs))
        except ToolCancelled:
            return cancelled_result(thread_id)
        finally:
            if thread_id:
                drop(thread_id)

    return wrapper
