"""[PoC 검증] app_server 에 마운트된 MCP 서버가 정상 동작하는지 확인.

전제
────────────────────────────────────────────────────────────────────────────
1) MCP 라이브러리 설치:      pip install fastmcp   (팀 표준. mcp SDK 도 지원)
2) app_server 를 MCP 켜서 기동:
     (linux)   QAI_MCP_ENABLED=1 python -m uvicorn app_server:app --port 8001
     (windows) $env:QAI_MCP_ENABLED="1"; python -m uvicorn app_server:app --port 8001
   기동 로그에 "[MCP] 활성 — POST /mcp (streamable http)" 가 떠야 한다.

실행
────────────────────────────────────────────────────────────────────────────
    python scripts/poc_mcp.py                       # 기본 http://127.0.0.1:8001/mcp
    python scripts/poc_mcp.py --url http://호스트:포트/mcp

무엇을 확인하나
────────────────────────────────────────────────────────────────────────────
· 연결(initialize) 되는가
· 툴 목록과 **자동 생성된 JSON Schema** 가 제대로 오는가 (파라미터명/설명 포함)
· 실제 호출 결과가 맞는가
게이트웨이(Hermes)가 붙기 전에 서버 자체를 먼저 검증하는 단계다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8001/mcp",
                    help="MCP 엔드포인트 (기본: app_server 마운트 경로)")
    args = ap.parse_args()

    # 클라이언트도 라이브러리에 따라 위치가 다르다 — 팀 표준(fastmcp) 우선.
    try:
        from fastmcp import Client
    except Exception:
        try:
            from mcp import Client
        except Exception as e:
            print(f"❌ MCP 클라이언트 라이브러리가 없습니다: {e!r}\n   pip install fastmcp")
            return 2

    print(f"대상: {args.url}\n")
    try:
        async with Client(args.url) as client:
            print("✅ 연결 성공 (initialize)")

            result = await client.list_tools()
            tools = getattr(result, "tools", result)
            print(f"\n[툴 {len(tools)}개]")
            for t in tools:
                schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", {}) or {}
                props = schema.get("properties", {})
                print(f"\n  ● {t.name}")
                print(f"    설명: {t.description}")
                print(f"    파라미터:")
                for pname, pinfo in props.items():
                    req = "필수" if pname in schema.get("required", []) else "선택"
                    print(f"      - {pname} ({pinfo.get('type','?')}, {req}): "
                          f"{pinfo.get('description', '(설명 없음)')}")

            # 스모크 호출 — qai_calculator 가 있으면 실제로 계산시켜 본다.
            names = [t.name for t in tools]
            if "qai_calculator" in names:
                expr = "(50 * 3) / 2"
                print(f"\n[호출 테스트] qai_calculator(expression={expr!r})")
                res = await client.call_tool("qai_calculator", {"expression": expr})
                text = res.content[0].text if getattr(res, "content", None) else str(res)
                print(f"  결과: {text}")
                print("  기대: 75.0")
                print("  → " + ("✅ 일치" if "75" in str(text) else "⚠️ 불일치 — 확인 필요"))
            print("\n" + "=" * 56)
            print("다음 단계: .hermes/config.yaml 에 아래를 추가하고 게이트웨이 재시작\n")
            print("mcp_servers:")
            print("  qai:")
            print(f'    url: "{args.url}"')
            print("    timeout: 600          # SQL 파이프라인이 수분 걸릴 수 있음")
            print("    connect_timeout: 30")
            return 0
    except Exception as e:
        print(f"❌ 실패: {type(e).__name__}: {e}")
        print("\n확인할 것:")
        print("  · app_server 가 QAI_MCP_ENABLED=1 로 떠 있는가")
        print("  · 기동 로그에 '[MCP] 활성' 이 찍혔는가")
        print("  · URL/포트가 맞는가")
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
