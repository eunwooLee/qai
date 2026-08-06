"""[PoC 검증 3단계] MCP 경로로 SQL 툴이 제대로 도는지 확인.

계산기(2단계)는 입출력만 확인하면 됐지만, SQL 툴은 화면에 나가야 할 게 더 있다.
이 스크립트는 우리 웹과 **같은 경로**(FastAPI /messages/stream)로 질문을 보내
아래 네 가지를 한 번에 본다.

  1) 어느 툴이 선택됐나          — MCP(mcp__qai__query_quality_data) vs 플러그인
  2) 진행 상황(fine)이 오는가     — 키워드추출→SQL생성→… 단계 이벤트
  3) 아티팩트가 오는가            — result_id / final_sql (표·SQL 카드 재료)
  4) 최종 답변이 나오는가

특히 (3)이 핵심이다. MCP 툴은 thread_id 를 파라미터로 받아야만 아티팩트를 되쏠 수
있는데, 그 값은 system_message 로 안내해 에이전트가 채우게 되어 있다. 카드가 안 뜨면
보통 에이전트가 thread_id 를 빠뜨린 것이다.

전제
────────────────────────────────────────────────────────────────────────────
· app_server 가 QAI_MCP_ENABLED=1 로 기동 (로그: "[MCP] 활성 — POST /mcp")
· 게이트웨이가 그 뒤에 재시작되어 MCP 에 연결된 상태
· AGENT_BACKEND=hermes_session

실행
────────────────────────────────────────────────────────────────────────────
    python scripts/poc_mcp_sql.py --token <세션토큰> --question "실제 SQL 질문"

세션 토큰은 브라우저에서 로그인한 뒤 localStorage 의 qai_token 값을 쓰면 된다
(개발자도구 콘솔에서  localStorage.getItem('qai_token')  ).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

import httpx


def _parse_sse_block(block: str):
    data_line = None
    for line in block.split("\n"):
        if line.startswith("data:"):
            data_line = line[5:].strip()
    if not data_line:
        return None
    try:
        return json.loads(data_line)
    except Exception:
        return None


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8001", help="app_server 주소")
    ap.add_argument("--token", required=True, help="세션 토큰(localStorage 의 qai_token)")
    ap.add_argument("--question", required=True, help="SQL 조회를 유발하는 실제 질문")
    ap.add_argument("--thread", default="", help="기존 스레드 id (없으면 새로 만듦)")
    args = ap.parse_args()

    headers = {"X-Session-Token": args.token}

    async with httpx.AsyncClient(base_url=args.base, timeout=None) as client:
        # 스레드 준비
        thread_id = args.thread
        if not thread_id:
            r = await client.post("/api/threads", headers=headers)
            if r.status_code >= 400:
                print(f"❌ 스레드 생성 실패 {r.status_code}: {r.text[:200]}")
                print("   토큰이 유효한지 확인하세요.")
                return 1
            thread_id = (r.json().get("thread") or {}).get("id")
        print(f"스레드: {thread_id}\n질문: {args.question}\n")

        stages, tools, artifact, answer, err = [], [], {}, "", None
        t0 = time.monotonic()
        try:
            async with client.stream(
                "POST", f"/api/threads/{thread_id}/messages/stream",
                headers={**headers, "Content-Type": "application/json"},
                json={"content": args.question},
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")[:300]
                    print(f"❌ HTTP {resp.status_code}: {body}")
                    return 1
                buffer = ""
                async for chunk in resp.aiter_text():
                    buffer += chunk
                    while "\n\n" in buffer:
                        block, buffer = buffer.split("\n\n", 1)
                        evt = _parse_sse_block(block)
                        if not evt:
                            continue
                        et = evt.get("event")
                        if et == "stage":
                            node = evt.get("node") or evt.get("label")
                            if node and node not in stages:
                                stages.append(node)
                                print(f"  · stage: {node}")
                            if node:
                                tools.append(node)
                        elif et == "artifact":
                            artifact.update(evt.get("artifact") or {})
                            print(f"  · artifact: {sorted(artifact)}")
                        elif et == "done":
                            answer = evt.get("answer", "") or ""
                            pl = evt.get("payload") or {}
                            for k in ("sql", "result_id", "tabs"):
                                if pl.get(k) and k not in artifact:
                                    artifact[k] = pl[k]
        except Exception as e:
            err = repr(e)

        elapsed = time.monotonic() - t0

    # ── 판정 ────────────────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print(f"소요 {elapsed:.1f}s")
    if err:
        print(f"❌ 스트림 오류: {err}")

    mcp_used = any("mcp__qai__" in str(t) for t in tools)
    plugin_used = any(str(t) == "query_quality_data" for t in tools)

    print("\n[1] 어느 툴이 선택됐나")
    if mcp_used:
        print("  ✅ MCP 툴 (mcp__qai__query_quality_data)")
    elif plugin_used:
        print("  ⚠️ 플러그인 툴 (query_quality_data) — MCP 가 아님")
        print("     둘 다 등록돼 있어 LLM 이 플러그인 쪽을 골랐다.")
        print("     MCP 만 쓰게 하려면 quality_plugin 에서 이 툴을 제거한다.")
    else:
        print(f"  ⚠️ SQL 툴을 안 쓴 것으로 보임. 관측된 stage: {stages or '(없음)'}")

    print("\n[2] 진행 상황(fine)")
    print(f"  단계 {len(stages)}개: {stages or '(없음)'}")

    print("\n[3] 아티팩트(표·SQL 카드 재료)")
    if artifact:
        print(f"  ✅ 수신: {sorted(artifact)}")
        if artifact.get("result_id"):
            print(f"     result_id = {artifact['result_id']}")
    else:
        print("  ❌ 없음 — 화면에 표/SQL 카드가 안 뜬다.")
        if mcp_used:
            print("     원인: 에이전트가 thread_id 파라미터를 안 채웠을 가능성이 크다.")
            print("     (system_message 로 안내하지만 LLM 이 빠뜨릴 수 있음)")

    print("\n[4] 최종 답변")
    print(f"  {(answer or '(없음)')[:300]}")

    print("\n" + "=" * 60)
    ok = bool(answer) and bool(artifact)
    print("✅ MCP SQL 경로 정상" if (ok and mcp_used) else
          "⚠️ 위 항목을 확인하세요")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
