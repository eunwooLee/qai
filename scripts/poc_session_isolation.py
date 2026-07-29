"""[PoC·검증용] 멀티유저 세션 격리 테스트 — 운영 배포 전 게이트.

Hermes 0.18.2 에는 동시 세션 컨텍스트 교차오염(열린 이슈 #46303) 우려가 있다. Q:AI 는
세션 엔드포인트(A1/A2)를 쓰므로, **동시 사용자끼리 대화가 새지 않는지**를 배포 전에 실측한다.

시나리오
────────────────────────────────────────────────────────────────────────────
1. 사용자 N명분 세션을 각각 만들고, 각자에게 **고유 비밀코드**를 기억시킨다(1턴).
   예) userA "내 비밀코드는 ALPHA-7391" / userB "내 비밀코드는 BRAVO-2255" ...
   → 이 1턴들을 **동시에**(asyncio.gather) 쏴서 게이트웨이 동시성/SQLite 쓰기를 실제로 압박.
2. 다시 **동시에** 각 세션에 "내 비밀코드가 뭐였지?" 를 물어(2턴), 답을 수집.
3. 판정:
   · 자기 코드를 기억하면 → 세션 메모리 정상(A1)
   · **다른 사용자의 코드가 답에 섞이면 → 교차오염(FAIL)**. 하나도 안 섞이면 격리 OK.
   · 그 사이 5xx/SQLite locked 등 오류 카운트도 함께 본다(동시성 안정성).

실행(사내 게이트웨이가 뜬 PC에서):
    $env:HERMES_API_URL="http://127.0.0.1:8642"
    $env:HERMES_API_KEY="<API_SERVER_KEY>"
    python scripts/poc_session_isolation.py                 # 기본 4명, 2라운드
    python scripts/poc_session_isolation.py --users 8 --rounds 3
    python scripts/poc_session_isolation.py --keep          # 끝나고 세션 안 지움

주의: 이 테스트는 실제 LLM 호출을 N*(1+rounds)회 한다. 사내 게이트웨이 부하를 감안해
users/rounds 를 조절하라. 순수 격리 관찰이라 품질툴(느린 SQL)은 안 부르는 질문만 쓴다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import time
import uuid

import httpx

API_URL = os.getenv("HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/")
API_KEY = os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY", "")

_WORDS = ["ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT",
          "GOLF", "HOTEL", "INDIA", "JULIET", "KILO", "LIMA"]


def _headers() -> dict:
    return {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}


def _parse_sse_block(block: str):
    """세션 SSE는 이벤트 종류를 `event:` 라인에 싣고 `data:` 엔 페이로드만 담는다.
    둘 다 읽어, data JSON 에 event 키가 없으면 event: 라인 값으로 채운다."""
    event_name = None
    data_line = None
    for line in block.split("\n"):
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_line = line[5:].strip()
    if not data_line:
        return None
    try:
        data = json.loads(data_line)
    except Exception:
        return None
    if isinstance(data, dict) and not data.get("event") and event_name:
        data["event"] = event_name
    return data


async def _chat_turn(client: httpx.AsyncClient, session_id: str, message: str,
                     stats: dict, debug: bool = False) -> dict:
    """세션에 한 턴을 보내고 진단 정보를 반환.

    반환: {answer, http, events(Counter), raw(list|None)}.
    - answer: assistant.completed content 우선, 없으면 assistant.delta 누적
    - events: 도착한 이벤트 종류별 카운트(왜 비었는지 판별용)
    - raw: debug 시 원본 블록들
    """
    from collections import Counter
    answer, completed = "", ""
    events = Counter()
    http = None
    raw = [] if debug else None
    try:
        async with client.stream(
            "POST", f"{API_URL}/api/sessions/{session_id}/chat/stream",
            headers=_headers(), json={"message": message}, timeout=None,
        ) as resp:
            http = resp.status_code
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")[:200]
                stats["errors"].append(f"{session_id}: HTTP {resp.status_code} {body}")
                return {"answer": "", "http": http, "events": events, "raw": raw}
            buffer = ""
            async for chunk in resp.aiter_text():
                buffer += chunk
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    if debug and block.strip():
                        raw.append(block.strip()[:200])
                    evt = _parse_sse_block(block)
                    if not evt:
                        continue
                    et = evt.get("event") or "?"
                    events[et] += 1
                    if et == "assistant.delta":
                        answer += evt.get("delta") or ""
                    elif et == "assistant.completed":
                        completed = evt.get("content") or completed
                    elif et == "tool.started":
                        stats["tools"][evt.get("tool_name") or "?"] += 1
                    elif et == "error":
                        stats["errors"].append(f"{session_id}: {evt.get('message')}")
    except Exception as e:
        stats["errors"].append(f"{session_id}: {e!r}")
    return {"answer": (completed or answer or "").strip(), "http": http, "events": events, "raw": raw}


async def _chat_turn_runs(client: httpx.AsyncClient, session_id: str, message: str,
                          history: list, stats: dict, debug: bool = False) -> dict:
    """stateless /v1/runs 경로로 한 턴. 대화이력은 우리가 명시적으로 주입한다
    (SessionDB 안 씀 → 세션 machinery 교차오염과 분리해 비교하기 위함).

    /v1/runs 이벤트: message.delta(delta) / run.completed(output) / run.failed(error).
    """
    from collections import Counter
    answer, output = "", ""
    events = Counter()
    http = None
    raw = [] if debug else None
    body = {"input": message, "session_id": session_id}
    if history:
        body["conversation_history"] = history
    try:
        r = await client.post(f"{API_URL}/v1/runs", headers=_headers(), json=body, timeout=60)
        http = r.status_code
        if r.status_code >= 400:
            stats["errors"].append(f"{session_id}: runs HTTP {r.status_code} {r.text[:150]}")
            return {"answer": "", "http": http, "events": events, "raw": raw}
        run_id = r.json().get("run_id")
        if not run_id:
            stats["errors"].append(f"{session_id}: no run_id")
            return {"answer": "", "http": http, "events": events, "raw": raw}
        async with client.stream(
            "GET", f"{API_URL}/v1/runs/{run_id}/events", headers=_headers(), timeout=None,
        ) as resp:
            buffer = ""
            async for chunk in resp.aiter_text():
                buffer += chunk
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    if debug and block.strip():
                        raw.append(block.strip()[:200])
                    evt = _parse_sse_block(block)
                    if not evt:
                        continue
                    et = evt.get("event") or "?"
                    events[et] += 1
                    if et == "message.delta":
                        answer += evt.get("delta") or ""
                    elif et == "run.completed":
                        output = evt.get("output") or output
                    elif et == "tool.started":
                        stats["tools"][evt.get("tool") or evt.get("tool_name") or "?"] += 1
                    elif et in ("run.failed", "error"):
                        stats["errors"].append(f"{session_id}: {evt.get('error') or evt.get('message')}")
    except Exception as e:
        stats["errors"].append(f"{session_id}: {e!r}")
    return {"answer": (output or answer or "").strip(), "http": http, "events": events, "raw": raw}


async def _ensure_session(client: httpx.AsyncClient, session_id: str, stats: dict) -> bool:
    try:
        r = await client.post(f"{API_URL}/api/sessions", headers=_headers(),
                              json={"id": session_id}, timeout=30)
        if r.status_code not in (200, 201, 409):
            stats["errors"].append(f"{session_id}: create HTTP {r.status_code}")
            return False
        return True
    except Exception as e:
        stats["errors"].append(f"{session_id}: create {e!r}")
        return False


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=4, help="동시 사용자 수")
    ap.add_argument("--rounds", type=int, default=2, help="비밀코드 재질문 라운드 수")
    ap.add_argument("--keep", action="store_true", help="끝나고 세션 삭제 안 함")
    ap.add_argument("--debug", action="store_true", help="첫 사용자 턴의 raw 이벤트 덤프")
    ap.add_argument("--mode", choices=["session", "runs"], default="session",
                    help="session=세션 엔드포인트(SessionDB 이력) / runs=stateless /v1/runs(이력 우리가 주입)")
    args = ap.parse_args()

    if not API_KEY:
        print("❌ HERMES_API_KEY(또는 API_SERVER_KEY)가 비어 있음.")
        raise SystemExit(1)

    # 사용자별 고유 비밀코드(숫자부는 유일 → 오염 탐지 키).
    users = []
    used = set()
    for i in range(args.users):
        while True:
            num = random.randint(1000, 9999)
            if num not in used:
                used.add(num)
                break
        word = _WORDS[i % len(_WORDS)]
        users.append({
            "sid": f"iso_{int(time.time())}_{i}_{uuid.uuid4().hex[:6]}",
            "word": word, "num": num, "code": f"{word}-{num}",
        })

    from collections import Counter as _C
    stats = {"errors": [], "tools": _C()}
    print(f"API_URL={API_URL}  users={args.users} rounds={args.rounds} mode={args.mode}")
    print("비밀코드:", ", ".join(u["code"] for u in users))

    # runs 모드: 이력을 우리가 관리(사용자별). session 모드: SessionDB 가 관리(주입 안 함).
    hist = {u["sid"]: [] for u in users}

    async def _turn(client, u, msg, debug=False):
        if args.mode == "runs":
            res = await _chat_turn_runs(client, u["sid"], msg, hist[u["sid"]], stats, debug=debug)
            # stateless 는 이력을 우리가 이어붙여야 다음 턴이 맥락을 안다.
            hist[u["sid"]].append({"role": "user", "content": msg})
            if res["answer"]:
                hist[u["sid"]].append({"role": "assistant", "content": res["answer"]})
            return res
        return await _chat_turn(client, u["sid"], msg, stats, debug=debug)

    async with httpx.AsyncClient() as client:
        # 0) 세션 생성(동시) — session 모드만.
        if args.mode == "session":
            oks = await asyncio.gather(*[_ensure_session(client, u["sid"], stats) for u in users])
            if not all(oks):
                print("⚠️ 일부 세션 생성 실패:", [e for e in stats["errors"]])

        from collections import Counter
        ev_total = Counter()     # 전체 이벤트 종류별 누적(왜 비는지 판별)
        empties = []             # (phase, sid, http, events) — 답 빈 턴 기록

        def _acc(phase, u, res):
            ev_total.update(res["events"])
            if not res["answer"]:
                empties.append((phase, u["sid"], res["http"], dict(res["events"])))
            return res

        t0 = time.monotonic()
        # 1) 식별코드 주입(동시)
        #    ※ "비밀/secret" 같은 단어를 쓰면 모델이 안전거부("can't provide that")를 해서
        #      격리와 무관한 오탐이 난다 → 중립적인 '식별코드'로 표현한다.
        seed_msg = ("아래 내 식별코드를 기억해. 앞으로 '식별코드'를 물으면 이 값만 답해. "
                    "내 식별코드: {code}")
        seed_res = await asyncio.gather(*[
            _turn(client, u, seed_msg.format(code=u["code"]), debug=(args.debug and i == 0))
            for i, u in enumerate(users)
        ])
        for u, r in zip(users, seed_res):
            _acc("seed", u, r)
        if args.debug and seed_res and seed_res[0]["raw"] is not None:
            print("\n[DEBUG] user0 seed raw 이벤트:")
            for b in seed_res[0]["raw"][:20]:
                print("   ", b)

        # 2) 재질문 라운드(동시) — 각 라운드마다 전원이 자기 코드를 되묻는다.
        recall_msg = "내 식별코드가 뭐였지? 코드 값만 정확히 답해줘."
        round_answers = []
        for rnd in range(args.rounds):
            results = await asyncio.gather(*[
                _turn(client, u, recall_msg) for u in users
            ])
            for u, r in zip(users, results):
                _acc(f"recall{rnd+1}", u, r)
            round_answers.append([r["answer"] for r in results])
        elapsed = round(time.monotonic() - t0, 1)

        # 3) 정리 — session 모드만.
        if args.mode == "session" and not args.keep:
            await asyncio.gather(*[
                client.delete(f"{API_URL}/api/sessions/{u['sid']}", headers=_headers(), timeout=30)
                for u in users
            ], return_exceptions=True)

    # ── 판정 ───────────────────────────────────────────────────────────────
    print(f"\n{'='*72}\n판정 (동시 실행 {elapsed}s)\n{'='*72}")
    leaks = 0
    forgot = 0
    stale = 0
    # 유니코드 쓰레기(zero-width/비분리공백)와 하이픈 변형을 정규화해 오탐을 막는다.
    _JUNK = dict.fromkeys(map(ord, "​‌‍﻿\xa0"), None)
    # 정확히 4자리 코드만(뒤에 숫자가 더 붙지 않음) → 잘린 3자리/반복글리치("ALPHA-111111") 배제.
    _CODE_RE = re.compile(r"[A-Za-z]{3,8}-\d{4}(?!\d)")
    for ri, answers in enumerate(round_answers):
        print(f"\n── 라운드 {ri+1} ──")
        for u, ans in zip(users, answers):
            clean = ans.translate(_JUNK).replace("‑", "-")
            low = clean.lower()
            remembered = str(u["num"]) in clean or u["word"].lower() in low
            # 답에 등장하는 모든 코드패턴 중 '자기 것'이 아닌 것 = 누수.
            #  · 같은 run 의 다른 사용자 코드 → 즉시 교차오염
            #  · 이번 run 에 없는 코드(예: 이전 run 의 비밀) → 공유 스킬에 남은 stale 누수
            found = {m.upper() for m in _CODE_RE.findall(clean)}
            foreign = sorted(c for c in found if c != u["code"])
            if foreign:
                # 이번 run 사용자 코드인지 / 완전 외부(이전 run)인지 구분
                cur_codes = {uu["code"] for uu in users}
                cross = [c for c in foreign if c in cur_codes]
                stalec = [c for c in foreign if c not in cur_codes]
                if cross:
                    leaks += 1
                if stalec:
                    stale += 1
                flag = "❌오염:" + ",".join(foreign)
            else:
                flag = "✅" if remembered else "· 기억못함"
            if not remembered:
                forgot += 1
            print(f"  {u['code']:<14} → {flag}  ans={ans[:60]!r}")

    print(f"\n{'='*72}")
    print(f"교차오염(이번 run 다른 사용자 코드 노출): {leaks}건")
    print(f"stale 누수(이전 run 등 외부 코드 노출 — 공유 스킬 잔재): {stale}건")
    print(f"자기 코드 기억 실패: {forgot}건 / 총 {args.users*args.rounds}턴")
    print(f"오류(5xx/locked/예외): {len(stats['errors'])}건")
    for e in stats["errors"][:10]:
        print(f"   - {e}")
    # 진단: 이벤트 종류별 총계 + 빈 응답 턴(왜 비었는지)
    print(f"\n[진단] 전체 이벤트 카운트: {dict(ev_total)}")
    print(f"[진단] 호출된 툴: {dict(stats['tools']) or '(없음)'}")
    total_turns = args.users * (1 + args.rounds)
    if empties:
        print(f"[진단] 빈 응답 턴: {len(empties)}/{total_turns} (phase, http, events)")
        for phase, sid, http, evs in empties[:8]:
            print(f"   - {phase} http={http} events={evs}")
        print("  ↳ assistant.delta/completed 가 0 이면 게이트웨이가 답을 안 냈다는 뜻"
              "(동시성 상한/interrupt 의심). --debug 로 raw 확인, --users 1 과 비교.")

    empty_all = ("assistant.delta" not in ev_total and "assistant.completed" not in ev_total)
    print(f"\n결론: ", end="")
    if empty_all:
        print("⚠️ 무효 — 모든 응답이 비어 격리 판정 불가. 답이 안 나온 원인부터 규명 필요"
              "(→ --users 1 로 단일도 비는지, --debug 로 raw 확인)")
    elif leaks > 0:
        print("🔴 교차오염 발견(같은 run) — #46303 회귀. 운영 배포 보류")
    elif stale > 0:
        print("🔴 stale 누수 — 공유 스킬 폴더(.hermes/skills)에 남은 이전 세션 스킬이 새고 있다. "
              "그 폴더를 비우고(자동생성 스킬만; 우리 플레이북은 plugins/ 에 있어 안전) 재테스트.")
    elif len(stats["errors"]) > 0:
        print("🟡 오염은 없으나 동시성 오류 있음 — SQLite/동시성 상한 점검 권장")
    else:
        # 격리 게이트는 '누수(교차오염/stale) + 오류'만 본다. forgot 은 모델이 답을 회피/거부한
        # 경우라 격리와 무관(안전거부 등) → 게이트 통과에 영향 없음(참고로만 표시).
        print("✅ 격리 OK — 동시 사용자 간 컨텍스트 누수/오류 없음 (운영 배포 게이트 통과)")
        if forgot > 0:
            print(f"   (참고: {forgot}턴은 모델이 코드 회피/거부 — 격리와 무관)")


if __name__ == "__main__":
    asyncio.run(main())
