"""플러그인 훅 → execute_code 실행기로 스테이징 경로를 넘긴다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
스테이징 디렉터리는 reference_id 로 키를 잡는다(exec_staging 참고). 그런데 실행기
(tools/code_execution_tool.py)는 task_id 와 enabled_tools 만 받고 **reference_id 를
모른다.** 어느 폴더를 /input 으로 넣어줄지 알 방법이 없다.

다행히 둘은 **같은 프로세스**에 있다:

    pre_tool_call 훅  → 게이트웨이 프로세스
    execute_code 실행 → 게이트웨이 프로세스(subprocess 를 띄우는 쪽)

그래서 프로세스 내 dict 하나면 충분하다. 파일로 주고받을 필요도, Hermes 내부
구조에 의존할 필요도 없다.

왜 task_id 로 키를 잡나
───────────────────────────────────────────────────────────────────────────────
훅은 task_id 와 tool_call_id 를 둘 다 받지만, 실행기가 아는 건 task_id 뿐이다.
그래서 겹치는 쪽을 쓴다.

한 turn 에서 execute_code 가 병렬로 여러 번 불리면 같은 task_id 로 덮어쓰는데,
스테이징 내용이 reference_id 에만 의존하므로(현재 세션의 결과 전체) 어느 것이
남든 같다. 그래서 덮어써도 무해하다.

⚠️ 남은 값이 무한정 쌓이지 않게 한다 — 훅은 돌았는데 실행기가 안 부르는 경우가
   있을 수 있다(도구 호출이 취소되는 등). 오래된 항목은 버린다.
"""

from __future__ import annotations

import threading
import time

# task_id → (staging_dir, 기록 시각)
_PENDING: dict[str, tuple[str, float]] = {}
_LOCK = threading.Lock()

# 훅과 실행기 사이는 밀리초 단위다. 넉넉히 잡아도 이보다 오래 남아 있으면
# 짝이 안 맞은 것이므로 버린다.
TTL_SECONDS = 300
MAX_ENTRIES = 64


def _prune(now: float) -> None:
    """만료·초과분 정리. 호출자가 _LOCK 을 쥔 상태로 부른다."""
    stale = [key for key, (_, at) in _PENDING.items() if now - at > TTL_SECONDS]
    for key in stale:
        _PENDING.pop(key, None)
    if len(_PENDING) > MAX_ENTRIES:
        # 오래된 것부터 버린다.
        for key, _ in sorted(_PENDING.items(), key=lambda kv: kv[1][1])[:-MAX_ENTRIES]:
            _PENDING.pop(key, None)


def set_staging_dir(task_id: str, path: str) -> None:
    """스테이징 직후 플러그인이 호출한다."""
    key = str(task_id or "")
    if not key or not path:
        return
    now = time.time()
    with _LOCK:
        _PENDING[key] = (str(path), now)
        _prune(now)


def pop_staging_dir(task_id: str) -> str | None:
    """실행기가 Popen 직전에 호출한다. 한 번 쓰면 지운다.

    없으면 None — 그때는 /input 없이 실행한다(스테이징이 실패했거나, QAI 와 무관한
    execute_code 호출이다). 데이터가 없다는 이유로 실행을 막지는 않는다.
    """
    key = str(task_id or "")
    now = time.time()
    with _LOCK:
        _prune(now)
        found = _PENDING.pop(key, None)
    return found[0] if found else None


def peek(task_id: str) -> str | None:
    """진단용 — 지우지 않고 본다."""
    with _LOCK:
        found = _PENDING.get(str(task_id or ""))
    return found[0] if found else None


def clear() -> None:
    """테스트용."""
    with _LOCK:
        _PENDING.clear()
