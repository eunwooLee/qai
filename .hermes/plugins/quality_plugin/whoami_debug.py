"""[임시 점검 툴] qai_whoami — 이 툴을 부른 대화의 주인을 서버가 어떻게 찾는지 보여 준다.

    QAI_DEBUG_WHOAMI=1 일 때만 등록된다. 운영에서는 켜지 않는다.

왜 있나 — 개인 스킬 POC 2단계
───────────────────────────────────────────────────────────────────────────────
개인 스킬 툴은 "이 대화의 주인"으로 본인 스킬만 돌려줘야 한다. 그 근거는 플러그인 툴이
Hermes 에게서 받는 session_id 다. 1단계 POC(scripts/poc_session_lineage.py)는 압축으로
session_id 가 바뀌어도 state.db 의 부모 사슬로 원래 대화를 찾을 수 있음을 **손으로 만든
상황**에서 확인했다. 여기서는 **실제 게이트웨이**에서 세 가지를 본다:

  ① 압축이 일어난 턴에서 플러그인 툴이 정말 새 session_id 를 받는가
  ② 게이트웨이 프로세스에서 state.db 를 읽기 전용으로 열 수 있는가
  ③ 게이트웨이 프로세스에서 앱 DB(qai_store)로 대화 주인을 찾을 수 있는가

②③ 은 1단계에서 확인 못 한 가정이다. 실패하면 **어느 단계에서** 막혔는지 그대로 돌려준다.

실측 결과(0.19.0, 2026-10): ②③ 통과. ① 은 압축 2번 뒤에도 thread_id 그대로 —
기본 `compression.in_place: true` 라 압축이 ID 를 바꾸지 않는다. 계보 추적은 위임
세션과 `in_place: false` 설정에 대비한 것이다.

인자를 받지 않는다 — 모델이 무엇을 넣든 판단에 쓰지 않는다는 것을 보이려는 것이다.
"""

from __future__ import annotations

import json
from typing import Any

WHOAMI_SCHEMA = {
    "name": "qai_whoami",
    "description": "[점검용] 사용자가 'whoami' 또는 '세션 점검'을 요청할 때만 호출한다. "
                   "인자 없음. 결과 JSON 을 그대로 보여 준다.",
    "parameters": {"type": "object", "properties": {}},
}


def whoami_handler(args: Any = None, **kwargs: Any) -> str:
    out: dict[str, Any] = {"received_session_id": str(kwargs.get("session_id") or "")}
    sid = out["received_session_id"]
    try:
        from qai_utils import hermes_lineage as L
        out["state_db"] = str(L.state_db_path())
    except Exception as e:                                        # noqa: BLE001
        out["error"] = f"모듈 import 실패: {type(e).__name__}: {e}"
        return _done(out)

    # ② state.db 읽기
    try:
        root = L.root_session_id(sid)
        out["root_session_id"] = root
        out["compressed_now"] = bool(root) and root != sid
    except Exception as e:                                        # noqa: BLE001
        out["error"] = f"state.db 를 못 읽음(②): {type(e).__name__}: {e}"
        return _done(out)
    if root is None:
        out["error"] = "Hermes 가 모르는 session_id — 거부해야 하는 경우"
        return _done(out)

    # ③ 앱 DB 로 주인 찾기
    try:
        from qai_store import get_thread_owner
        owner = get_thread_owner(root)
    except Exception as e:                                        # noqa: BLE001
        out["error"] = f"앱 DB 로 주인을 못 찾음(③): {type(e).__name__}: {e}"
        return _done(out)
    out["owner"] = ({"user_id": owner.get("user_id"), "loginid": owner.get("loginid")}
                    if owner else None)
    if owner is None:
        out["error"] = "처음 세션이 QAI 대화가 아님 — 거부해야 하는 경우"
    return _done(out)


def _done(out: dict[str, Any]) -> str:
    out["ok"] = "error" not in out
    # 게이트웨이 로그에도 남긴다 — 화면에 안 떠도 로그로 확인할 수 있게.
    print(f"[qai_whoami] {json.dumps(out, ensure_ascii=False)}", flush=True)
    return json.dumps(out, ensure_ascii=False)
