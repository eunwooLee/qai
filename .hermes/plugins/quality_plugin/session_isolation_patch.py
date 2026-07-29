"""[중요·멀티유저 격리] 동시 세션 교차오염(#46303) 차단 몽키패치.

═══════════════════════════════════════════════════════════════════════════════
문제 (격리 테스트로 재현·확정)
───────────────────────────────────────────────────────────────────────────────
게이트웨이는 요청을 asyncio 로 동시에 처리하고, 에이전트 실행은 스레드풀
(run_in_executor)에서 돈다. 그런데 에이전트 생성 시
    gateway.session_context.set_current_session_id(session_id)
가 세션ID를 **contextvar 뿐 아니라 os.environ["HERMES_SESSION_ID"](프로세스 전역)**
에도 쓴다(agent/agent_init.py 등). 동시에 두 세션이 뜨면 이 전역이 서로 덮어써져
(last-writer-wins) → 이후 이 전역을 읽어 세션 컨텍스트를 당기는 경로가 **다른 사용자의
세션**을 읽어온다. 실측: 동시 4세션에서 한 세션이 다른 세션의 비밀코드를 답함(교차오염).

이건 session_context.py 자신이 "예전 os.environ 방식의 교차오염 버그"라고 경고한 바로 그
패턴이며, contextvar 로 옮겼다면서도 호환용으로 os.environ 미러를 계속 쓰고 있어 재발한다.

═══════════════════════════════════════════════════════════════════════════════
해결 (프로세스 전역 쓰기 제거 → contextvar 만 신뢰)
───────────────────────────────────────────────────────────────────────────────
set_current_session_id 를 감싸 **contextvar 만 설정하고 os.environ 전역은 안 쓰게** 한다.
- 같은 실행 컨텍스트(스레드)에서 읽으면 contextvar 로 자기 세션ID 를 정확히 얻는다.
- 다른 컨텍스트라 contextvar 가 비면 → 빈 문자열(폴백 없음) → 남의 세션을 당기지 않는다
  ("교차오염" 대신 "그 경로는 세션 못 찾음"이라는 안전한 실패로 바뀜).
→ 동시 사용자 간 세션 컨텍스트 누수가 원천 차단된다. 세션 기능/성능은 그대로(직렬화 안 함).

우리 배포 config 는 파일/셸/execute_code/browser 툴이 전부 꺼져 있고, kanban 을 안 쓰며,
플레이북 SKILL.md 도 ${HERMES_SESSION_ID} 토큰을 안 써서 os.environ 미러가 필요 없다.
(그 미러를 실제로 읽는 코드가 우리 경로엔 없음.)

═══════════════════════════════════════════════════════════════════════════════
주의 / 원복
───────────────────────────────────────────────────────────────────────────────
- 방어적(try/except)·멱등. 게이트웨이 밖(CLI 등)에서는 조용히 스킵.
- 효과는 **반드시 scripts/poc_session_isolation.py 로 실증**할 것(교차오염 0 확인).
- 원복: quality_plugin/__init__.py 의 apply 호출 한 줄 제거(또는 이 파일 삭제).
- 참고: 아주 긴 대화의 conversation_compression 경로에도 유사한 os.environ 직접 쓰기가
  있으나(짧은 턴엔 무관), 필요시 후속으로 동일하게 차단 가능.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_APPLIED = False


def apply() -> bool:
    """게이트웨이 프로세스에서 1회 호출. 성공 True / 미적용(안전 실패) False."""
    global _APPLIED
    if _APPLIED:
        return True
    try:
        from gateway import session_context as _sc
    except Exception as e:
        logger.debug("session_isolation_patch: session_context 없음, 스킵 (%s)", e)
        return False

    if getattr(_sc, "_qai_isolation_patched", False):
        _APPLIED = True
        return True

    # set_current_session_id 를 contextvar 전용으로 교체(프로세스 전역 os.environ 쓰기 제거).
    def _patched_set_current_session_id(session_id: str) -> None:
        try:
            _sc._SESSION_ID.set(session_id)   # task/thread-local — 안전
        except Exception:
            pass
        # os.environ["HERMES_SESSION_ID"] 는 의도적으로 쓰지 않는다(교차오염 근원).

    _sc.set_current_session_id = _patched_set_current_session_id
    _sc._qai_isolation_patched = True
    _APPLIED = True
    logger.info("session_isolation_patch: 동시 세션 교차오염 차단(os.environ 전역 세션ID 제거)")
    print("[quality_plugin] session_isolation_patch 적용 — 동시 세션 격리 강화", flush=True)
    return True
