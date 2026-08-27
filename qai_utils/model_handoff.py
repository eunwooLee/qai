"""사용자가 고른 모델을 app_server → MCP 툴로 넘긴다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
모델 선택은 **게이트웨이 세션 레벨**에만 실린다:

    프론트 → app_server(selected_model) → stream_agent → body["model"] → Hermes 세션

Hermes 가 답변을 쓸 때는 그 모델을 쓴다. 그런데 SQL 생성은 MCP 툴 호출이라 그
경로 밖이다:

    Hermes → MCP 툴(query_quality_data) → run_sql_agent_graph(model=...)
                                            ↑ 툴 호출 인자에 모델이 없다

그래서 run_sql_agent_graph 의 기본값("GPT-OSS")이 그대로 먹었다. UI 에서 무엇을
고르든 SQL 은 항상 같은 모델로 돌던 것이다 — 조용히 틀린 게 아니라 조용히
무시된 쪽이라 더 안 보였다.

왜 이렇게 넘기나
───────────────────────────────────────────────────────────────────────────────
MCP 서버는 app_server 와 **같은 프로세스**다(config.yaml 의 mcp_servers 가
127.0.0.1:8001/mcp, /mcp-sql 를 가리킨다). 그래서 프로세스 내 dict 하나면 된다 —
Hermes 의 툴 호출 규약을 건드리지 않아도 되고, 툴 스키마에 model 파라미터를
추가하지 않아도 된다.

⚠️ 툴 스키마에 넣지 않는 이유가 하나 더 있다: 그러면 **LLM 이 모델을 고르게**
   된다. 사용자가 UI 에서 고른 것을 그대로 쓰는 게 맞지, 에이전트가 임의로
   바꿀 수 있게 만들 이유가 없다.

⚠️ 같은 프로세스일 때만 통한다. `.hermes/plugins/quality_plugin` 도
   run_sql_agent_graph 를 부르지만 그건 **게이트웨이 프로세스**라 이 dict 가
   안 보인다. 지금은 그 툴들이 toolset="quality" 로 등록되고 config.yaml 의
   platform_toolsets 에 그 toolset 이 없어 노출되지 않으므로 문제가 없다.
   그 경로를 다시 켠다면 여기 dict 로는 안 되고 다른 통로가 필요하다
   (예: plugin-ping 처럼 HTTP).

왜 thread_id 로 키를 잡나
───────────────────────────────────────────────────────────────────────────────
툴이 확실히 아는 상관키가 그것뿐이다. 툴은 reference_id 를 받고, 그 접두가
thread_id 다(`thread_id + "+" + ...`). app_server 도 턴 시작 때 thread_id 를 안다.

같은 대화에서 모델을 바꾸면 다음 턴에 덮어쓴다 — 그게 맞는 동작이다.
"""

from __future__ import annotations

import threading
import time

# thread_id → (모델명, 기록 시각)
_SELECTED: dict[str, tuple[str, float]] = {}
_LOCK = threading.Lock()

# 한 턴이 아무리 길어도 이보다는 짧다(SQL 파이프라인 상한이 1000초다).
# 그보다 오래 남아 있으면 짝이 안 맞은 것이므로 버린다.
TTL_SECONDS = 3600
MAX_ENTRIES = 256


def _prune(now: float) -> None:
    """만료·초과분 정리. 호출자가 _LOCK 을 쥔 상태로 부른다."""
    stale = [key for key, (_, at) in _SELECTED.items() if now - at > TTL_SECONDS]
    for key in stale:
        _SELECTED.pop(key, None)
    if len(_SELECTED) > MAX_ENTRIES:
        for key, _ in sorted(_SELECTED.items(), key=lambda kv: kv[1][1])[:-MAX_ENTRIES]:
            _SELECTED.pop(key, None)


def set_model(thread_id: str, model: str) -> None:
    """턴 시작 때 app_server 가 호출한다."""
    key = str(thread_id or "").strip()
    name = str(model or "").strip()
    if not key or not name:
        return
    now = time.time()
    with _LOCK:
        _SELECTED[key] = (name, now)
        _prune(now)


def get_model(thread_id: str, default: str | None = None) -> str | None:
    """툴이 호출한다. **지우지 않는다** — 한 턴에서 여러 번 불릴 수 있다.

    (에이전트가 query_quality_data 를 병렬로 두 번 부르는 경우가 실제로 있다.)

    없으면 default — 그때는 호출부의 기본값으로 돈다. 모델을 못 찾았다고 조회를
    막지는 않는다.
    """
    key = str(thread_id or "").strip()
    if not key:
        return default
    now = time.time()
    with _LOCK:
        _prune(now)
        found = _SELECTED.get(key)
    return found[0] if found else default


def clear() -> None:
    """테스트용."""
    with _LOCK:
        _SELECTED.clear()
