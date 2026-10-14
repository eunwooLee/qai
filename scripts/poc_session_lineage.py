#!/usr/bin/env python3
"""POC — 대화가 압축돼 Hermes 세션 ID 가 바뀌어도 "누구의 대화인가"를 찾을 수 있나.

    python scripts/poc_session_lineage.py                       # 설치된 Hermes 로
    python scripts/poc_session_lineage.py --hermes-src <폴더>   # Hermes 소스로

**임시 폴더에 새 state.db 를 만들어서 돈다.** 운영 state.db 는 열지도 않는다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
개인 스킬 툴은 "지금 이 대화의 주인"을 알아야 본인 스킬만 돌려줄 수 있다. 그 단서는
플러그인 툴이 Hermes 에게서 받는 `session_id` 다(모델이 쓴 값이 아니다 —
agent/tool_executor.py 가 `session_id=agent.session_id` 로 넘긴다). app_server 는
대화 주인을 확인한 뒤 `session_id = thread_id` 로 Hermes 를 돌리므로 보통은
`qai_store.get_thread_owner(session_id)` 한 번이면 끝난다.

그런데 대화가 길어져 **압축되면 Hermes 가 session_id 를 새 랜덤 값으로 바꾼다**
(agent/conversation_compression.py: `agent.session_id = new_session_id`,
`YYYYMMDD_HHMMSS_xxxxxx`). 그 턴의 나머지 툴 호출은 새 ID 를 받고, 우리 DB 에는 그런
대화가 없다. 다음 압축은 그 자식에서 또 갈라지고, 위임(subagent) 세션도 자식으로 붙는다.

Hermes 세션 DB 는 각 세션의 부모를 `sessions.parent_session_id` 에 적어 둔다. 이 POC 는
**부모를 끝까지 따라가면 처음 세션(= thread_id)이 나오는지**, 그걸로 주인을 찾고
남의 스킬을 거부할 수 있는지를 실제 Hermes SessionDB 로 확인한다.

확인하는 것
  1. 압축 1번·2번 뒤의 세션 ID → 원래 대화와 주인
  2. 압축된 대화에 붙은 위임 세션 ID → 원래 대화와 주인
  3. 다른 사용자의 대화는 섞이지 않는다
  4. 모르는 ID, QAI 대화가 아닌 Hermes 세션 → 거부
  5. 다른 사용자의 개인 스킬 ID → 거부
  6. 여러 스레드가 동시에 찾아도 섞이지 않는다
  7. Hermes 자체의 계보 함수(_session_lineage_root_to_tip)와 결과가 같다
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path


# ── 실제로 쓸 해석기 후보 ───────────────────────────────────────────────────
# Hermes 내부 함수(밑줄로 시작 — 바뀔 수 있다)에 기대지 않고, 표 이름·열 이름만 쓴다.
# 읽기 전용으로 연다 — 플러그인은 게이트웨이가 쓰는 state.db 를 건드리면 안 된다.

_MAX_DEPTH = 100


def root_session_id(db_path: Path, session_id: str) -> str | None:
    """session_id 의 부모를 끝까지 따라가 처음 세션 ID 를 돌려준다. 모르는 ID 면 None."""
    if not session_id:
        return None
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        current, seen = session_id, set()
        for _ in range(_MAX_DEPTH):
            if current in seen:              # 고리 — 깨진 DB. 판단하지 않는다
                return None
            seen.add(current)
            row = conn.execute(
                "SELECT parent_session_id FROM sessions WHERE id = ?", (current,)
            ).fetchone()
            if row is None:                  # Hermes 가 모르는 ID
                return None
            parent = row[0]
            if not parent:
                return current
            current = parent
        return None                          # 너무 깊다 — 판단하지 않는다
    finally:
        conn.close()


def owner_of_session(db_path: Path, session_id: str, thread_owner) -> str | None:
    """세션 → 처음 세션 → QAI 대화 주인. 하나라도 모르면 None(= 거부)."""
    root = root_session_id(db_path, session_id)
    if root is None:
        return None
    return thread_owner(root)               # 운영에선 qai_store.get_thread_owner


def can_view_skill(db_path: Path, session_id: str, skill_owner: str,
                   thread_owner) -> bool:
    user = owner_of_session(db_path, session_id, thread_owner)
    return user is not None and user == skill_owner


# ── 시나리오 ─────────────────────────────────────────────────────────────────

def _new_id() -> str:
    """Hermes 가 압축 때 만드는 ID 와 같은 모양."""
    return f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


def _load_hermes(src: str | None):
    if src:
        sys.path.insert(0, str(Path(src).resolve()))
    import hermes_state                                           # noqa: E402
    return hermes_state


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hermes-src", help="Hermes 소스 폴더(설치돼 있으면 생략)")
    a = ap.parse_args()

    home = Path(tempfile.mkdtemp(prefix="poc_lineage_"))
    os.environ["HERMES_HOME"] = str(home)       # 운영 state.db 를 절대 열지 않게
    hs = _load_hermes(a.hermes_src)
    db_path = home / "state.db"
    db = hs.SessionDB(db_path)
    try:
        from importlib.metadata import version as _ver
        hv = _ver("hermes-agent")
    except Exception:                                             # noqa: BLE001
        hv = "알 수 없음(소스에서 실행)"
    print(f"Hermes {hv} — {hs.__file__}\n임시 state.db: {db_path}\n")

    # QAI 쪽 — 대화 주인(운영에선 chat_threads). 아이디는 thread_id 모양으로.
    t_a, t_b = f"thr_{uuid.uuid4().hex[:12]}", f"thr_{uuid.uuid4().hex[:12]}"
    threads = {t_a: "user_1", t_b: "user_2"}
    skills = {"skill_u1": "user_1", "skill_u2": "user_2"}

    # app_server 가 하는 것과 같게: 대화마다 세션을 thread_id 로 만든다.
    for t in (t_a, t_b):
        db.create_session(t, "api_server", model="GaussO3.7")
        for i in range(3):
            db.append_message(t, "user", f"{t} 질문 {i}")
            db.append_message(t, "assistant", f"{t} 답변 {i}")

    compressed = [{"role": "user", "content": "[요약] 앞선 대화"},
                  {"role": "assistant", "content": "알겠습니다."}]

    # Hermes 가 압축할 때 하는 일 그대로 — A 를 두 번 압축, B 를 한 번.
    # 버전마다 방식이 다르다(부모를 적는 열은 같다):
    #   0.19.0      end_session(부모, "compression") + create_session(자식, parent_session_id=부모)
    #   0.19.1 이후 publish_compression_child(...) 한 번(위 두 일을 한 트랜잭션으로)
    def compress(parent: str, child: str) -> None:
        if hasattr(db, "publish_compression_child"):
            db.publish_compression_child(parent_session_id=parent, child_session_id=child,
                                         source="api_server", messages=compressed,
                                         require_compression_lease=False)
        else:
            db.end_session(parent, "compression")
            db.create_session(child, "api_server", model="GaussO3.7",
                              parent_session_id=parent)
            for m in compressed:
                db.append_message(child, m["role"], m["content"])

    print(f"압축 방식: {'publish_compression_child' if hasattr(db, 'publish_compression_child') else 'end_session + create_session(parent_session_id)'}")
    a1, a2, b1 = _new_id(), _new_id(), _new_id()
    compress(t_a, a1)
    compress(a1, a2)
    compress(t_b, b1)
    # 압축된 A 에서 띄운 위임(subagent) 세션.
    sub = f"sub_{uuid.uuid4().hex[:8]}"
    db.create_session(sub, "subagent", parent_session_id=a2)
    # QAI 대화가 아닌 Hermes 세션(예: 게이트웨이를 CLI 로 직접 쓴 것).
    stray = _new_id()
    db.create_session(stray, "cli")

    owner = threads.get
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))

    # 1·2·3. 각 세션 ID → 원래 대화·주인
    cases = [("원래 대화 A", t_a, t_a, "user_1"),
             ("A 압축 1번 뒤", a1, t_a, "user_1"),
             ("A 압축 2번 뒤", a2, t_a, "user_1"),
             ("A 압축 뒤 위임 세션", sub, t_a, "user_1"),
             ("원래 대화 B", t_b, t_b, "user_2"),
             ("B 압축 1번 뒤", b1, t_b, "user_2")]
    for name, sid, want_root, want_user in cases:
        root = root_session_id(db_path, sid)
        user = owner_of_session(db_path, sid, owner)
        check(name, root == want_root and user == want_user,
              f"{sid[:22]:<22} → 처음 {str(root)[:16]:<16} 주인 {user}")

    # 4. 모르는 ID · QAI 대화가 아닌 세션
    check("Hermes 가 모르는 ID → 거부", owner_of_session(db_path, "nope_123", owner) is None)
    check("QAI 대화가 아닌 세션 → 거부", owner_of_session(db_path, stray, owner) is None)
    check("빈 ID → 거부", owner_of_session(db_path, "", owner) is None)

    # 5. 스킬 권한
    check("압축 뒤 A 가 자기 스킬", can_view_skill(db_path, a2, skills["skill_u1"], owner))
    check("압축 뒤 A 가 B 의 스킬 → 거부", not can_view_skill(db_path, a2, skills["skill_u2"], owner))
    check("위임 세션이 B 의 스킬 → 거부", not can_view_skill(db_path, sub, skills["skill_u2"], owner))
    check("B 압축 뒤 A 의 스킬 → 거부", not can_view_skill(db_path, b1, skills["skill_u1"], owner))

    # 6. 동시에 — 스레드 8개 × 500번, A·B 세션을 섞어서
    mix = [(a1, "user_1"), (a2, "user_1"), (sub, "user_1"), (b1, "user_2"), (t_b, "user_2")]
    bad: list[str] = []

    def worker(k: int) -> None:
        for i in range(500):
            sid, want = mix[(k + i) % len(mix)]
            got = owner_of_session(db_path, sid, owner)
            if got != want:
                bad.append(f"{sid}->{got}")

    ts = [threading.Thread(target=worker, args=(k,)) for k in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    check("동시 4,000번 조회에서 섞임 없음", not bad, f"틀린 것 {len(bad)}건")

    # 7. Hermes 자체 계보 함수와 같은가(있는 버전에서만)
    if hasattr(db, "_session_lineage_root_to_tip"):
        same = all(root_session_id(db_path, sid) == db._session_lineage_root_to_tip(sid)[0]
                   for _, sid, _, _ in cases)
        check("Hermes 계보 함수와 같은 결과", same)

    # 덤: 압축된 부모는 어떻게 남나 — 다음 턴 동작을 판단하는 근거
    row = db._conn.execute("SELECT end_reason FROM sessions WHERE id = ?", (t_a,)).fetchone()
    print(f"참고: 압축된 원래 대화 A 의 end_reason = {row[0]!r}\n")

    width = max(len(n) for n, _, _ in results)
    for name, ok, detail in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name:<{width}}  {detail}")
    failed = sum(not ok for _, ok, _ in results)
    print(f"\n{len(results) - failed}/{len(results)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
