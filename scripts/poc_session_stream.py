"""[PoC·검증용] Hermes 세션-네이티브 스트리밍 이벤트 실측 덤프.

A1(세션 기반) 착수 전 마지막 실측: /v1/runs 대신 세션 엔드포인트를 쓸 때
게이트웨이가 **실제로** 어떤 SSE 이벤트를 어떤 순서·필드로 내보내는지 눈으로 확인한다.
(소스로 스키마는 확정했지만, 아래 두 가지는 라이브에서만 확실하다)

  1) reasoning(tool.progress, tool_name="_thinking")이 **증분 스트리밍**인가 **완결본 1회**인가?
     → 증분이면 세션 경로만으로 실시간 추론이 공짜. 1회면 monkeypatch 보강 필요.
  2) 2번째 턴이 1번째 턴 맥락을 **세션 DB에서 자동으로** 이어받는가(멀티턴 이력유지)?

실행(사내 게이트웨이가 뜬 PC에서):
    # PowerShell
    $env:HERMES_API_URL="http://127.0.0.1:8642"
    $env:HERMES_API_KEY="<API_SERVER_KEY>"   # .hermes/.env 의 그 값
    python scripts/poc_session_stream.py

    # 질문/2턴 여부 바꾸기
    python scripts/poc_session_stream.py --q1 "안녕" --q2 "방금 뭐라고 했어?"
    python scripts/poc_session_stream.py --no-turn2      # 1턴만

출력: 각 이벤트를 [t+0.123s] event  {필드...} 로 도착 시각과 함께 찍는다.
      끝에 이벤트 종류별 카운트 + reasoning 조각 수/총길이 요약 → 증분/완결 판별.

이 스크립트는 서버를 건드리지 않고 순수 관찰만 한다(세션 생성/대화 2턴 → 세션 삭제).
"""

from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from collections import Counter

import httpx

API_URL = os.getenv("HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/")
API_KEY = os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY", "")


def _headers() -> dict:
    return {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}


def _parse_sse_block(block: str):
    """SSE 블록에서 event 이름(있으면)과 data JSON 을 뽑는다."""
    event_name = None
    data_line = None
    for line in block.split("\n"):
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_line = line[5:].strip()
    data = None
    if data_line:
        try:
            data = json.loads(data_line)
        except Exception:
            data = {"_raw": data_line}
    return event_name, data


def _short(v, n=120):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = s.replace("\n", "\\n")
    return s if len(s) <= n else s[:n] + f"...(+{len(s)-n})"


def stream_turn(client: httpx.Client, session_id: str, message: str, t0: float, stats: dict):
    """한 턴을 chat/stream 으로 보내고 도착 이벤트를 순서대로 찍는다."""
    print(f"\n{'='*70}\n▶ 턴 전송: {message!r}\n{'='*70}")
    body = {"message": message}
    with client.stream(
        "POST", f"{API_URL}/api/sessions/{session_id}/chat/stream",
        headers=_headers(), json=body, timeout=None,
    ) as resp:
        if resp.status_code >= 400:
            print(f"  ❌ HTTP {resp.status_code}: {resp.read().decode('utf-8', 'replace')[:300]}")
            return
        buffer = ""
        for chunk in resp.iter_text():
            buffer += chunk
            while "\n\n" in buffer:
                block, buffer = buffer.split("\n\n", 1)
                if not block.strip() or block.lstrip().startswith(":"):
                    continue  # keepalive
                name, data = _parse_sse_block(block)
                etype = (data or {}).get("event") or name or "?"
                dt = time.monotonic() - t0
                stats["counter"][etype] += 1

                # 관심 필드만 골라 짧게
                d = data or {}
                if etype == "assistant.delta":
                    frag = d.get("delta", "")
                    stats["answer_len"] += len(frag)
                    print(f"[t+{dt:6.3f}s] assistant.delta   token={_short(frag, 40)}")
                elif etype == "tool.progress":
                    frag = d.get("delta", "")
                    tname = d.get("tool_name")
                    if tname == "_cot":
                        stats["cot_parts"] += 1
                        stats["cot_len"] += len(frag)
                    else:  # _thinking = 답변 echo
                        stats["echo_parts"] += 1
                        stats["echo_len"] += len(frag)
                    print(f"[t+{dt:6.3f}s] tool.progress     tool={tname!r} "
                          f"delta={_short(frag, 60)}")
                elif etype in ("tool.started", "tool.completed", "tool.failed"):
                    print(f"[t+{dt:6.3f}s] {etype:<16} tool={d.get('tool_name')!r} "
                          f"preview={_short(d.get('preview',''), 40)}")
                elif etype == "assistant.completed":
                    print(f"[t+{dt:6.3f}s] assistant.completed content={_short(d.get('content',''), 80)}")
                elif etype == "run.completed":
                    msgs = d.get("messages")
                    usage = d.get("usage")
                    print(f"[t+{dt:6.3f}s] run.completed     usage={usage} "
                          f"messages={len(msgs) if isinstance(msgs, list) else msgs}")
                else:
                    print(f"[t+{dt:6.3f}s] {etype:<16} {_short(d, 100)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--q1", default="현재 진행 중인 LOT 이력을 알려줘")
    ap.add_argument("--q2", default="방금 답변을 한 문장으로 요약해줘")
    ap.add_argument("--no-turn2", action="store_true", help="2번째 턴(멀티턴 확인) 생략")
    ap.add_argument("--keep", action="store_true", help="끝나고 세션 삭제 안 함")
    args = ap.parse_args()

    if not API_KEY:
        print("❌ HERMES_API_KEY(또는 API_SERVER_KEY) 환경변수가 비어 있음. .hermes/.env 값을 넣어라.")
        raise SystemExit(1)

    session_id = f"poc_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    print(f"API_URL={API_URL}\nsession_id={session_id}")

    stats = {"counter": Counter(), "answer_len": 0,
             "cot_parts": 0, "cot_len": 0, "echo_parts": 0, "echo_len": 0}
    with httpx.Client() as client:
        # 1) 세션 생성
        cr = client.post(f"{API_URL}/api/sessions", headers=_headers(),
                         json={"id": session_id}, timeout=30)
        if cr.status_code >= 400:
            print(f"❌ 세션 생성 실패 HTTP {cr.status_code}: {cr.text[:300]}")
            raise SystemExit(1)
        print(f"✔ 세션 생성됨: {cr.json().get('id', session_id)}")

        t0 = time.monotonic()
        # 2) 턴 1
        stream_turn(client, session_id, args.q1, t0, stats)
        # 3) 턴 2 (멀티턴 이력유지 확인 — conversation_history 를 우리가 안 넣었는데
        #    2턴이 1턴을 알면 세션 DB 가 native 로 이력을 이어준다는 증거)
        if not args.no_turn2:
            stream_turn(client, session_id, args.q2, t0, stats)

        # 4) 정리
        if not args.keep:
            client.delete(f"{API_URL}/api/sessions/{session_id}", headers=_headers(), timeout=30)
            print(f"\n✔ 세션 삭제됨: {session_id}")

    # ── 요약 (판별용) ──────────────────────────────────────────────
    print(f"\n{'='*70}\n요약\n{'='*70}")
    print("이벤트 카운트:")
    for k, v in stats["counter"].most_common():
        print(f"  {k:<20} {v}")
    print(f"\n답변 토큰 총길이(assistant.delta 합): {stats['answer_len']}자")
    print(f"실시간 추론 CoT(tool.progress tool='_cot'): {stats['cot_parts']}조각, "
          f"총 {stats['cot_len']}자")
    print(f"답변 echo(tool.progress tool='_thinking'): {stats['echo_parts']}조각, "
          f"총 {stats['echo_len']}자")
    print("\n판별 가이드:")
    print("  · _cot 조각이 여러 개(수십~수백)면 → 실시간 추론 스트리밍 복원 ✅ "
          "(reasoning_stream_patch 보강 성공)")
    print("  · _cot 이 0개면 → 아직 실시간 추론 안 붙음(패치/게이트웨이 재기동 확인). "
          "echo 만 있으면 답변 복제본일 뿐 추론 아님")
    print("  · 턴2가 턴1 내용을 알고 답하면 → 멀티턴 이력유지 ✅ (세션 DB native)")


if __name__ == "__main__":
    main()
