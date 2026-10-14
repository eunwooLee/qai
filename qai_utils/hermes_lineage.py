"""Hermes 세션 ID → 처음 세션(= 우리 thread_id) → 대화 주인.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
게이트웨이 플러그인 툴은 Hermes 에게서 `session_id` 를 받는다(모델이 쓴 값이 아니다 —
Hermes 의 tool_executor 가 `session_id=agent.session_id` 로 넘긴다). app_server 는 대화
주인을 확인한 뒤 `session_id = thread_id` 로 Hermes 를 돌리므로, 보통은 이 값이 곧
우리 thread_id 다.

session_id 가 thread_id 와 달라지는 경우는 둘이다:
  - **위임(subagent)** — 자식 세션이 새 ID 로 뜨고 부모를 적어 둔다. 그 안의 툴 호출은
    자식 ID 를 받는다. 기본 설정에서도 일어난다.
  - **압축 + `compression.in_place: false`** — Hermes 가 session_id 를 새 랜덤 값
    (`YYYYMMDD_HHMMSS_xxxxxx`)으로 바꾼다. 0.19.0 부터 기본값은 `in_place: true` 라
    압축해도 ID 가 그대로다(게이트웨이 실측 2026-10 — 압축 2번 뒤에도 thread_id 그대로).
    누가 설정을 끄면 되살아나므로 막아 둔다.

Hermes 는 각 세션의 부모를 state.db 의 `sessions.parent_session_id` 에 적어 둔다
(0.19.0 은 create_session(..., parent_session_id=), 0.19.1 이후는
publish_compression_child — 적는 열은 같다). 부모를 끝까지 따라가면 처음 세션이 나온다.
scripts/poc_session_lineage.py 가 0.19.0 · 0.19.1 실제 SessionDB 로 이걸 확인한다.

⚠️ state.db 는 **읽기 전용**으로 연다. 게이트웨이가 쓰고 있는 파일이다.
⚠️ Hermes 내부 함수(_session_lineage_root_to_tip 등 — 밑줄, 버전마다 바뀐다)에 기대지
   않고 표·열 이름만 쓴다.
⚠️ 모르면 None 이다. 부르는 쪽은 None 을 **거부**로 다뤄야 한다(권한 검사의 근거다).
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Callable, Optional

_MAX_DEPTH = 100


def state_db_path() -> Path:
    """Hermes state.db 위치 — HERMES_HOME(없으면 ~/.hermes) 아래."""
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(home) / "state.db"


def root_session_id(session_id: str, db_path: Optional[Path] = None) -> Optional[str]:
    """session_id 의 부모를 끝까지 따라가 처음 세션 ID 를 돌려준다.

    Hermes 가 모르는 ID, 고리(깨진 DB), 너무 깊은 사슬은 None — 판단하지 않는다.
    state.db 를 못 열면 예외를 그대로 올린다(조용히 None 이면 원인을 못 찾는다).
    """
    if not session_id:
        return None
    path = db_path or state_db_path()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        current, seen = session_id, set()
        for _ in range(_MAX_DEPTH):
            if current in seen:
                return None
            seen.add(current)
            row = conn.execute(
                "SELECT parent_session_id FROM sessions WHERE id = ?", (current,)
            ).fetchone()
            if row is None:
                return None
            if not row[0]:
                return current
            current = row[0]
        return None
    finally:
        conn.close()


def owner_of_session(
    session_id: str,
    *,
    db_path: Optional[Path] = None,
    thread_owner: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> Optional[dict[str, Any]]:
    """Hermes 세션 → 우리 대화 주인({"user_id", "loginid", ...}). 모르면 None(= 거부).

    thread_owner 는 테스트용 주입 지점이다. 생략하면 qai_store.get_thread_owner.
    """
    root = root_session_id(session_id, db_path)
    if root is None:
        return None
    if thread_owner is None:
        from qai_store import get_thread_owner as thread_owner   # 앱 DB — 무거워서 늦게
    return thread_owner(root)
