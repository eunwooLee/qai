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

신호의 수명은 '턴' 이다 (중요)
───────────────────────────────────────────────────────────────────────────────
한 번의 질문(턴)에 툴이 **여러 개** 불릴 수 있다. 신호를 툴 단위로 만들고 지우면
아래 버그가 난다(실측 확인):

    툴A 실행 중 정지 → A 는 '중지됨' 반환하며 신호를 drop
    에이전트가 이어서 툴B 호출 → 신호가 없으니 새로 만들어짐(clear 상태) → **B 가 끝까지 실행**

즉 "정지했는데 뒤따르는 툴은 계속 도는" 상황. 그래서 신호의 주인을 툴이 아니라
**턴**으로 바꿨다:

    app_server 스트림 시작   → begin_turn(thread_id)   신호 생성·초기화
    POST /api/threads/{}/cancel → signal(thread_id)    이 턴의 **모든** 툴이 취소
    app_server 스트림 종료   → end_turn(thread_id)     신호 폐기

툴(run_cancellable / @cancellable)은 신호를 **관찰만** 한다 — 만들지도, 지우지도 않는다.
그 결과 정지 이후에 호출된 툴은 시작하자마자 '중지됨' 을 돌려준다.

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


def begin_turn(thread_id: str) -> None:
    """턴 시작 — 취소 신호를 만들고 이전 잔여 신호를 지운다(app_server 가 호출)."""
    if not thread_id:
        return
    with _lock:
        ev = _events.get(thread_id)
        if ev is None:
            ev = threading.Event()
            _events[thread_id] = ev
    ev.clear()


def end_turn(thread_id: str) -> None:
    """턴 종료 — 신호를 폐기한다(app_server 가 finally 에서 호출).

    여기서만 지운다. 툴이 지우면 뒤따르는 툴이 정지 신호를 못 본다(모듈 설명 참고).
    """
    if not thread_id:
        return
    with _lock:
        _events.pop(thread_id, None)


def peek_event(thread_id: str):
    """관찰용 — 진행 중인 턴의 신호를 돌려준다. 없으면 None(**생성하지 않는다**).

    생성까지 하면 begin_turn/end_turn 짝이 없는 경로(PoC 스크립트 등)에서
    신호가 영원히 남는다.
    """
    if not thread_id:
        return None
    with _lock:
        return _events.get(thread_id)


def is_cancelled(thread_id: str) -> bool:
    ev = peek_event(thread_id)
    return bool(ev and ev.is_set())


def signal(thread_id: str) -> bool:
    """취소를 알린다 — 이 턴의 모든 툴이 대상. 신호를 세웠으면 True.

    턴이 시작되지 않았으면(신호 없음) 취소할 대상도 없으므로 False.
    """
    ev = peek_event(thread_id)
    if ev is None:
        return False
    ev.set()
    return True


async def run_cancellable(thread_id: str, coro, poll: float = 0.2):
    """coro 를 정지 신호에 반응하도록 실행한다. 툴마다 감시 코드를 쓰지 않게 하는 헬퍼.

        result = await run_cancellable(thread_id, run_sql_agent_graph(q, thread_id=tid))

    · 정지되면 ToolCancelled 를 던진다(호출부가 '중지됨' 결과를 돌려주면 된다).
    · thread_id 가 없거나 턴이 시작되지 않았으면 감시 없이 그냥 await 한다.
    · **이미 정지된 턴이면 시작조차 하지 않는다** — coro 를 닫고 곧바로 ToolCancelled.
      (정지 후 에이전트가 이어서 부른 툴이 끝까지 도는 버그를 여기서 막는다.)
    · 신호의 생성·폐기는 begin_turn/end_turn 이 한다 — 여기서는 관찰만 한다.

    ⚠️ 취소는 협조적이다. coro 가 다음 await 지점에 닿아야 끊긴다. 이미 실행 중인
    블로킹 작업(예: to_thread 로 도는 DB 쿼리)은 즉시 죽지 않고, 그 다음 단계로
    넘어가지 않는 식으로 멈춘다.
    """
    ev = peek_event(thread_id)
    if ev is None:
        return await coro

    if ev.is_set():
        # 아직 안 돌린 코루틴은 닫아준다(안 그러면 "never awaited" 경고).
        coro.close()
        raise ToolCancelled()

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

    ⚠️ 신호를 **지우지 않는다**. 한 턴에 툴이 여러 개 불리므로 정리는 턴 주인
       (app_server 의 end_turn)이 한다 — 모듈 상단 설명 참고.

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

    return wrapper
