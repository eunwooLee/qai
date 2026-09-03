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

두 번째 채널 — /output (결과 회수)
───────────────────────────────────────────────────────────────────────────────
/input 이 "안으로 넣는" 길이라면 /output 은 "밖으로 꺼내는" 길이다. 샌드박스의
/work 와 /tmp 는 tmpfs 라 프로세스가 끝나면 통째로 사라지고, stdout 은 64KB 에서
잘린다. 그래서 표를 화면에 띄우려면 **쓰기 가능한 bind** 가 하나 필요하다.

경로를 세 번 봐야 한다는 점이 /input 과 다르다:

    1) pre_tool_call 훅   폴더를 만들고 등록
    2) sandbox_exec.wrap  --bind 로 /output 에 걸어 준다
    3) transform_tool_result 훅  안에 생긴 파일을 수거

pop_staging_dir 은 **한 번 읽으면 지우므로** 그대로 쓸 수 없다(2에서 사라져 3이
빈손이 된다). 그래서 꺼내는 시점을 호출자가 정하도록 get/pop 을 나눠 둔다.
"""

from __future__ import annotations

import threading
import time

# task_id → (staging_dir, 기록 시각)
_PENDING: dict[str, tuple[str, float]] = {}
# task_id → (출력 컨텍스트 dict, 기록 시각)
_OUTPUT: dict[str, tuple[dict, float]] = {}
_LOCK = threading.Lock()

# 훅과 실행기 사이는 밀리초 단위다. 넉넉히 잡아도 이보다 오래 남아 있으면
# 짝이 안 맞은 것이므로 버린다.
TTL_SECONDS = 300
MAX_ENTRIES = 64


def _prune_one(store: dict, now: float) -> None:
    """만료·초과분 정리. 호출자가 _LOCK 을 쥔 상태로 부른다."""
    stale = [key for key, (_, at) in store.items() if now - at > TTL_SECONDS]
    for key in stale:
        store.pop(key, None)
    if len(store) > MAX_ENTRIES:
        # 오래된 것부터 버린다.
        for key, _ in sorted(store.items(), key=lambda kv: kv[1][1])[:-MAX_ENTRIES]:
            store.pop(key, None)


def _prune(now: float) -> None:
    _prune_one(_PENDING, now)
    _prune_one(_OUTPUT, now)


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


# ── /output — 결과 회수 채널 ─────────────────────────────────────────────────
def set_output_dir(task_id: str, path: str, *, session_id: str = "",
                   reference_id: str = "") -> None:
    """출력 폴더를 만든 직후 플러그인이 호출한다.

    session_id / reference_id 를 같이 실어 둔다 — 수거 시점(transform_tool_result)에
    카드를 어느 대화로 보낼지 알아야 하는데, 그 훅이 session_id 를 준다는 보장이
    없다. 만든 쪽은 확실히 알고 있으므로 여기서 함께 넘긴다.
    """
    key = str(task_id or "")
    if not key or not path:
        return
    now = time.time()
    with _LOCK:
        _OUTPUT[key] = ({"path": str(path),
                         "session_id": str(session_id or ""),
                         "reference_id": str(reference_id or "")}, now)
        _prune(now)


def get_output_dir(task_id: str) -> str | None:
    """실행기가 Popen 직전에 호출한다. **지우지 않는다** — 수거가 아직 남았다."""
    key = str(task_id or "")
    now = time.time()
    with _LOCK:
        _prune(now)
        found = _OUTPUT.get(key)
    return found[0]["path"] if found else None


def pop_output_context(task_id: str) -> dict | None:
    """수거하는 쪽이 마지막에 호출한다. 여기서 지운다.

    반환 {"path", "session_id", "reference_id"} — 없으면 None(격리 밖 호출이거나
    폴더를 못 만든 경우다. 그때는 회수할 것도 없다).
    """
    key = str(task_id or "")
    now = time.time()
    with _LOCK:
        _prune(now)
        found = _OUTPUT.pop(key, None)
    return dict(found[0]) if found else None


def clear() -> None:
    """테스트용."""
    with _LOCK:
        _PENDING.clear()
        _OUTPUT.clear()
