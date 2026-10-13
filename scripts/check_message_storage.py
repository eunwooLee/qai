#!/usr/bin/env python3
"""답변 저장 실패("MySQL server has gone away" / "Lost connection") 진단.

DB 에 **쓰지 않는다.** 읽기와, 크기만 재 보는 SELECT 만 한다.

    python scripts/check_message_storage.py            # 1~4 전부
    python scripts/check_message_storage.py --top 20 --days 7
    python scripts/check_message_storage.py --no-probe # 4번(패킷 실측) 생략

  1. DB 한도   — max_allowed_packet
  2. 코드 반영 — 서버의 qai_store.py 에 크기 줄이기(_fit_payload)가 들어 있는지
  3. 큰 메시지 — 최근 저장된 답변 중 큰 것 순으로, 무엇이 크게 만들었는지(표·본문·추론…)
                 와 지금 코드로 저장하면 몇 MB 가 되는지
  4. 패킷 실측 — 1MB·2MB·3.5MB·5MB 짜리 값을 SELECT 로 보내 보고 어디서 끊기는지
                 (한도를 넘으면 실제로 "gone away" 가 나는지 눈으로 확인)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import text  # noqa: E402

from db_connect import get_engine_eve  # noqa: E402

MB = 1024 * 1024


def _mb(n: int) -> str:
    return f"{n / MB:.2f}MB"


def _size(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8", "surrogatepass"))


def check_packet(engine) -> int:
    with engine.connect() as c:
        packet = int(c.execute(text("SELECT @@max_allowed_packet")).scalar())
    print(f"[1] max_allowed_packet = {packet:,} bytes ({_mb(packet)})")
    return packet


def check_code() -> bool:
    import qai_store
    ok = all(hasattr(qai_store, n) for n in ("_fit_payload", "slim_payload_for_storage"))
    limit = getattr(qai_store, "PAYLOAD_MAX_BYTES", None)
    print(f"[2] qai_store 크기 줄이기 반영: {'예' if ok else '아니오 — pull 후 app_server 재시작 필요'}"
          + (f" (payload 상한 {_mb(limit)})" if limit else ""))
    return ok


def _breakdown(payload: dict) -> list[str]:
    parts = []
    for key in ("reasoning", "insights", "usage"):
        if payload.get(key):
            parts.append(f"{key}={_mb(_size(payload[key]))}")
    for a in payload.get("artifacts") or []:
        if not isinstance(a, dict):
            continue
        aid = a.get("id") or "?"
        if a.get("tabs"):
            rows = sum(len(t.get("rows") or []) for t in a["tabs"] if isinstance(t, dict))
            parts.append(f"카드[{aid}] tabs={_mb(_size(a['tabs']))}({rows}행, result_id={'있음' if a.get('result_id') else '없음'})")
        if a.get("html"):
            parts.append(f"카드[{aid}] html={_mb(_size(a['html']))}")
        if isinstance(a.get("mail"), dict) and a["mail"].get("body_html"):
            parts.append(f"카드[{aid}] mail본문={_mb(_size(a['mail']['body_html']))}")
    return parts


def check_messages(engine, packet: int, top: int, days: int, code_ok: bool) -> None:
    print(f"\n[3] 최근 {days}일 답변 중 큰 순서 {top}개 (content + payload_json)")
    sql = text("""
        SELECT id, thread_id, created_at,
               LENGTH(content) AS c_bytes, LENGTH(payload_json) AS p_bytes
          FROM chat_messages
         WHERE role = 'assistant' AND created_at >= :since
         ORDER BY (LENGTH(content) + COALESCE(LENGTH(payload_json), 0)) DESC
         LIMIT :n
    """)
    from datetime import datetime, timedelta, timezone
    since = (datetime.now(timezone(timedelta(hours=9))) - timedelta(days=days)).isoformat()
    with engine.connect() as c:
        rows = c.execute(sql, {"since": since, "n": top}).fetchall()
        if not rows:
            print("    (해당 기간 답변 없음)")
            return
        for r in rows:
            total = (r.c_bytes or 0) + (r.p_bytes or 0)
            warn = "  ⚠️ 한도의 70% 이상" if total >= packet * 0.7 else ""
            print(f"  · {r.created_at}  id={r.id}  합계 {_mb(total)} "
                  f"(content {_mb(r.c_bytes or 0)} + payload {_mb(r.p_bytes or 0)}){warn}")
            pj = c.execute(text("SELECT payload_json FROM chat_messages WHERE id=:id"), {"id": r.id}).scalar()
            try:
                payload = json.loads(pj) if pj else {}
            except Exception:                                     # noqa: BLE001
                payload = {}
            parts = _breakdown(payload)
            if parts:
                print("      구성: " + ", ".join(parts))
            if code_ok and payload:
                import qai_store
                now = len(qai_store._fit_payload(qai_store.slim_payload_for_storage(payload)).encode("utf-8", "surrogatepass"))
                print(f"      지금 코드로 저장하면 payload {_mb(now)} + content {_mb(r.c_bytes or 0)} = {_mb(now + (r.c_bytes or 0))}")
    print("    ※ 저장에 **실패한** 답변은 DB 에 없다 — 그건 app_server 로그의 "
          "'[qai_store] 메시지 저장 실패 … payload+content=' 줄로 본다.")


def probe(engine, packet: int) -> None:
    print("\n[4] 패킷 실측 — 쓰지 않고 SELECT LENGTH(:v) 로 크기만 보내 본다")
    for size in (1 * MB, 2 * MB, int(3.5 * MB), 5 * MB):
        value = "x" * size
        try:
            engine.dispose()                      # 앞 시도에서 끊긴 연결을 버리고 새로 붙는다
            with engine.connect() as c:
                n = c.execute(text("SELECT LENGTH(:v)"), {"v": value}).scalar()
            print(f"    {_mb(size):>8}  통과 (서버가 {n:,} bytes 받음)")
        except Exception as e:                                    # noqa: BLE001
            msg = str(getattr(e, "orig", e)).splitlines()[0][:110]
            print(f"    {_mb(size):>8}  실패 — {msg}")
    engine.dispose()
    print(f"    → 한도({_mb(packet)}) 근처부터 실패하면, 저장 실패의 원인은 '보낸 크기' 다.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--no-probe", action="store_true")
    a = ap.parse_args()

    engine = get_engine_eve()
    packet = check_packet(engine)
    code_ok = check_code()
    check_messages(engine, packet, a.top, a.days, code_ok)
    if not a.no_probe:
        probe(engine, packet)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
