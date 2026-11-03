"""hermes_as_mcp — 외부 CLI 에이전트(OpenCode 등)용 Hermes 품질 Q&A MCP 툴 패키지.

배치(B안, 04 §1.2): app_server(:8001) 의 4번째 fastmcp 서버(/mcp-hermes)에 붙는
수신측 로직. 추가 프로세스 0개, 게이트웨이 세션 API(8642)를 그대로 래핑한다.

    OpenCode ─ streamable-HTTP ─▶ app_server /mcp-hermes
                                   └ hermes_as_mcp.ask (hermes_ask 툴)
                                        └ httpx ─▶ gateway:8642 /api/sessions (canonical)

툴:
    hermes_ask   — ask.py (질문 위임 + reasoning/분석요약/download_url 반환)
    hermes_context — context.py (P1-4, 읽기 전용 맥락 재수집)

등록 지점은 mcp_server.build_hermes_server()(별도 커밋에서 추가) — 이 패키지는
그것이 import 해 쓰는 순수 로직만 담는다. 기존 파일(hermes_bridge/*, mcp_server/tools/*,
qai_utils/*)은 1줄도 수정하지 않는다(04 §3.1 무수정 원칙).
"""
