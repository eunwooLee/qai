"""웹(API 서버) 세션에 Hermes clarify(되묻기)를 연결한다.

문제 (게이트웨이 0.19.0 소스로 확인)
───────────────────────────────────────────────────────────────────────────────
clarify 툴은 질문을 화면에 띄우고 답을 기다리는 일을 `agent.clarify_callback` 에 맡긴다
(tools/clarify_tool.py). CLI 는 input(), 메신저 게이트웨이(gateway/run.py)는 버튼으로 이
콜백을 넣는데, **API 서버의 _run_agent 는 넣지 않는다.** 그래서 웹에서 모델이 clarify 를
부르면 "Clarify tool is not available in this execution context." 가 돌아오고, 모델은
"Clarify 도구를 사용할 수 없으므로 가장 일반적인 해석으로 진행하겠습니다" 라며 추측했다.

해결
───────────────────────────────────────────────────────────────────────────────
session_interrupt_patch 가 _run_agent 에 넘기는 agent_ref 에 갈고리를 걸어, 게이트웨이가
`agent_ref[0] = agent` 로 에이전트를 넣는 순간 이 모듈의 콜백을 꽂는다. 콜백은 에이전트
스레드(동기)에서 돈다:

  1. 질문을 카드로 되쏜다 — 표 카드와 같은 통로(QAI_PROGRESS_URL, 아티팩트 "clarify::{id}")
  2. app_server 의 GET …/clarify/{id} 를 짧게(10초) 끊어 묻는다 — 답이 오면 돌려준다
  3. 사이사이 에이전트 정지 플래그를 본다 — 정지·끼어들기면 곧바로 빠진다
  4. 시간이 다 되면 카드를 "만료" 로 바꾸고 모델에게 답이 없었다고 알린다

대기 시간은 Hermes 설정(agent.clarify_timeout, 기본 1시간)을 따르고 QAI_CLARIFY_TIMEOUT_SEC
로 덮을 수 있다.

실패는 조용히가 아니라 **모델에게 알리는 문자열**로 돌려준다(예외를 던지면 툴 오류로 세어
진다). 카드를 못 띄웠으면 모델이 기다리지 말고 답변으로 되묻게 한다.
"""

from __future__ import annotations

import logging
import os
import time
import uuid

logger = logging.getLogger(__name__)

_POLL_SEC = 10.0


def _endpoints():
    """(카드 POST 주소, 답 GET 주소 접두) — QAI_PROGRESS_URL(…/internal/hermes/progress) 기준."""
    progress_url = os.getenv("QAI_PROGRESS_URL", "").strip()
    if not progress_url:
        return None, None
    base = progress_url.rsplit("/progress", 1)[0]
    return progress_url, f"{base}/clarify"


def _headers() -> dict:
    tok = os.getenv("QAI_PROGRESS_TOKEN", "")
    return {"X-Progress-Token": tok} if tok else {}


def _timeout_sec() -> float:
    env = os.getenv("QAI_CLARIFY_TIMEOUT_SEC", "").strip()
    if env:
        try:
            return max(30.0, float(env))
        except ValueError:
            pass
    try:
        from tools.clarify_gateway import get_clarify_timeout
        return float(get_clarify_timeout())
    except Exception:                                             # noqa: BLE001
        return 3600.0


def make_callback(session_id: str, agent_getter):
    """clarify_callback(question, choices) -> str. agent_getter() 는 정지 플래그 확인용."""

    def _callback(question, choices) -> str:
        post_url, wait_base = _endpoints()
        if not post_url or not session_id:
            return ("[질문 카드를 띄울 수 없는 환경입니다. 기다리지 말고, 답변에서 사용자에게 "
                    "직접 물어보세요.]")
        try:
            import httpx
        except ImportError:
            return "[질문 카드를 띄울 수 없습니다. 답변에서 사용자에게 직접 물어보세요.]"

        cid = uuid.uuid4().hex[:10]
        card = {"id": cid, "question": str(question or ""),
                "choices": [str(c) for c in (choices or [])], "status": "pending"}

        def _post(c: dict) -> bool:
            try:
                r = httpx.post(post_url, json={"thread_id": session_id, "artifact": {"clarify": c},
                                               "artifact_id": f"clarify::{cid}"},
                               headers=_headers(), timeout=5)
                return r.status_code < 400
            except Exception as e:                                # noqa: BLE001
                logger.warning("clarify 카드 전송 실패: %r", e)
                return False

        if not _post(card):
            return "[질문 카드를 화면에 띄우지 못했습니다. 답변에서 사용자에게 직접 물어보세요.]"

        print(f"[clarify] 질문 대기 sid={session_id} id={cid}", flush=True)
        deadline = time.monotonic() + _timeout_sec()
        while time.monotonic() < deadline:
            agent = agent_getter()
            if agent is not None and getattr(agent, "_interrupt_requested", False):
                return "[사용자가 답하지 않고 실행을 멈췄습니다.]"
            try:
                r = httpx.get(f"{wait_base}/{cid}", params={"thread_id": session_id, "wait": _POLL_SEC},
                              headers=_headers(), timeout=_POLL_SEC + 10)
                data = r.json() if r.status_code < 400 else {}
            except Exception as e:                                # noqa: BLE001
                logger.debug("clarify 대기 조회 실패(재시도): %r", e)
                time.sleep(2)
                continue
            status = data.get("status")
            if status == "answered":
                print(f"[clarify] 답변 받음 sid={session_id} id={cid}", flush=True)
                return str(data.get("answer") or "")
            if status in ("cancelled", "interrupted"):
                return "[사용자가 답하지 않고 새 요청을 보냈습니다. 이 질문은 버리세요.]"
            if status in ("expired", "missing"):
                break
        _post({**card, "status": "expired"})
        minutes = int(_timeout_sec() // 60)
        return f"[사용자가 {minutes}분 안에 답하지 않았습니다. 가장 무난한 해석으로 진행하고, 그 가정을 답변에 밝히세요.]"

    return _callback


class ClarifyAgentRef(list):
    """agent_ref 대신 넘기는 리스트. 게이트웨이가 [0] 에 에이전트를 넣을 때 콜백을 꽂는다.

    다른 플랫폼이 이미 콜백을 넣었으면 건드리지 않는다."""

    def __init__(self, session_id: str):
        super().__init__([None])
        self._sid = session_id

    def __setitem__(self, index, value):
        super().__setitem__(index, value)
        if index == 0 and value is not None and getattr(value, "clarify_callback", None) is None:
            try:
                value.clarify_callback = make_callback(self._sid, lambda: self[0])
            except Exception as e:                                # noqa: BLE001
                logger.warning("clarify 콜백 연결 실패(무시): %r", e)
