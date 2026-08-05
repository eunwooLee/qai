"""[PoC 검증 2단계] Hermes 게이트웨이가 우리 MCP 툴을 실제로 쓰는지 확인.

1단계(scripts/poc_mcp.py)는 **MCP 서버 자체**를 직접 찔러봤다면, 여기서는
**게이트웨이 경유**로 에이전트가 MCP 툴을 인식·선택·호출하는지를 본다.
(우리 웹 경로와 동일한 세션 엔드포인트를 쓴다 → 실사용과 같은 조건)

전제
────────────────────────────────────────────────────────────────────────────
1) app_server 를 MCP 켜서 기동
     (windows) $env:QAI_MCP_ENABLED="1"; python -m uvicorn app_server:app --port 8001
   → 기동 로그에 "[MCP] 활성 — POST /mcp"
2) .hermes/config.yaml 에 mcp_servers.qai + platform_toolsets.api_server 의 mcp-qai
   가 들어간 상태로 **게이트웨이 재시작**
3) 환경변수
     $env:HERMES_API_URL="http://127.0.0.1:8642"
     $env:HERMES_API_KEY="<API_SERVER_KEY>"

실행
────────────────────────────────────────────────────────────────────────────
    python scripts/poc_mcp_via_hermes.py

무엇을 보나
────────────────────────────────────────────────────────────────────────────
· /v1/toolsets · /v1/capabilities 에 mcp-qai 툴셋과 mcp__qai__* 툴이 뜨는가
  (안 뜨면 → 게이트웨이가 MCP 서버에 연결 못 했거나 toolset allowlist 누락)
· 계산을 시켰을 때 에이전트가 **그 툴을 실제로 호출**하는가 (tool.started 이벤트로 확인)
  ※ 계산기는 LLM 이 암산으로 답해버릴 수 있어, 툴을 쓰도록 유도하는 질문을 쓴다.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid

import httpx

API_URL = os.getenv("HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/")
API_KEY = os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY", "")


def _headers() -> dict:
    return {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}


def _parse_sse_block(block: str):
    event_name = data_line = None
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


async def main() -> int:
    if not API_KEY:
        print("❌ HERMES_API_KEY(또는 API_SERVER_KEY)가 비어 있음.")
        return 2

    async with httpx.AsyncClient(timeout=60) as client:
        # ── 1) 게이트웨이가 MCP 툴을 로드했는지 ────────────────────────────
        print("[1] 게이트웨이에 MCP 툴이 등록됐는지 확인")
        found = []
        for path in ("/v1/toolsets", "/v1/capabilities"):
            try:
                r = await client.get(f"{API_URL}{path}", headers=_headers())
                if r.status_code >= 400:
                    print(f"    {path}: HTTP {r.status_code}")
                    continue
                blob = json.dumps(r.json(), ensure_ascii=False)
                hits = sorted(set(
                    w.strip('"',) for w in blob.replace(",", " ").split()
                    if "mcp__qai__" in w or "mcp-qai" in w
                ))
                if hits:
                    found.extend(hits)
                    print(f"    {path}: {hits}")
                else:
                    print(f"    {path}: mcp-qai 흔적 없음")
            except Exception as e:
                print(f"    {path}: 조회 실패 {e!r}")

        if not found:
            print("\n❌ 게이트웨이에 MCP 툴이 안 보입니다. 확인할 것:")
            print("  · app_server 가 QAI_MCP_ENABLED=1 로 떠 있고 /mcp 가 응답하는가")
            print("    (먼저 scripts/poc_mcp.py 로 서버 자체를 검증)")
            print("  · config.yaml 의 mcp_servers.qai.url 이 맞는가")
            print("  · platform_toolsets.api_server 에 'mcp-qai' 가 있는가")
            print("  · 게이트웨이를 재시작했는가")
            return 1
        print("    ✅ MCP 툴 등록 확인\n")

        # ── 2) 에이전트가 실제로 그 툴을 호출하는지 ────────────────────────
        print("[2] 에이전트가 MCP 계산기 툴을 호출하는지 (세션 경로)")
        sid = f"mcppoc_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        r = await client.post(f"{API_URL}/api/sessions", headers=_headers(), json={"id": sid})
        if r.status_code not in (200, 201, 409):
            print(f"    ❌ 세션 생성 실패 {r.status_code}: {r.text[:200]}")
            return 1

        # 암산으로 때우지 않도록 '계산기 툴을 써서' 라고 명시한다.
        question = ("계산기 도구를 사용해서 (1234 * 5678) + 91011 을 계산해줘. "
                    "반드시 도구를 사용하고, 결과 숫자만 알려줘.")
        tools_used, answer = [], ""
        try:
            async with client.stream(
                "POST", f"{API_URL}/api/sessions/{sid}/chat/stream",
                headers=_headers(), json={"message": question}, timeout=None,
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")[:200]
                    print(f"    ❌ HTTP {resp.status_code}: {body}")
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
                        if et == "tool.started":
                            name = evt.get("tool_name") or "?"
                            tools_used.append(name)
                            print(f"    · tool.started: {name}")
                        elif et == "assistant.completed":
                            answer = evt.get("content", "") or answer
        except Exception as e:
            print(f"    ❌ 스트림 실패: {e!r}")
            return 1
        finally:
            try:
                await client.delete(f"{API_URL}/api/sessions/{sid}", headers=_headers())
            except Exception:
                pass

        expected = 1234 * 5678 + 91011
        print(f"\n    답변: {answer.strip()[:200]}")
        print(f"    기대값: {expected}")

        mcp_called = [t for t in tools_used if "mcp__qai__" in t]
        print("\n" + "=" * 56)
        if mcp_called:
            print(f"✅ MCP 툴 호출 확인: {mcp_called}")
        elif tools_used:
            print(f"⚠️ 툴은 썼지만 MCP 툴이 아님: {tools_used}")
            print("   (플러그인의 qai_calculator 를 골랐을 수 있음 — 중복 등록 상태)")
        else:
            print("⚠️ 툴을 안 씀 — LLM 이 암산으로 답했을 수 있음")
            print("   툴 등록은 [1] 에서 확인됐으므로 치명적이진 않다.")
        print("   답 일치:", "✅" if str(expected) in answer.replace(",", "") else "❌")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
