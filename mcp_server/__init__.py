"""Q:AI MCP 서버 — Hermes 네이티브 플러그인의 표준(MCP) 대체.

왜 MCP 인가
───────────────────────────────────────────────────────────────────────────────
지금 툴은 Hermes 전용 계약(`ctx.register_tool`)으로 등록돼 있어 Hermes 밖에서는 못 쓴다.
MCP 는 업계 표준이라 (1) 다른 클라이언트에서 그대로 재사용되고 (2) 스키마가 타입에서
자동 생성돼 스키마-핸들러 불일치가 없어지며 (3) **툴이 qai 프로세스에서 실행**되어
게이트웨이의 sys.path 해킹이 사라지고 대형 SQL 결과의 RAM 도 우리 쪽에서 잡힌다
(실측: 대형쿼리 1건 ≈0.57GB — 게이트웨이가 아니라 여기서 소비되는 게 관리상 명확).

배치 (A안)
───────────────────────────────────────────────────────────────────────────────
app_server(FastAPI, :8001) 안에 HTTP 로 마운트한다. 프로세스를 늘리지 않고 qai 모듈을
그대로 import 할 수 있으며, 진행상황 중계도 같은 프로세스라 단순해진다.
게이트웨이 쪽 설정(.hermes/config.yaml):

    mcp_servers:
      qai:
        url: "http://127.0.0.1:8001/mcp"
        timeout: 600          # SQL 파이프라인이 수분 걸릴 수 있음
        connect_timeout: 30

SDK 호환
───────────────────────────────────────────────────────────────────────────────
mcp 1.x 는 `mcp.server.fastmcp.FastMCP`, 2.x 는 `mcp.server.mcpserver.MCPServer` 로
클래스명이 바뀌었다(데코레이터/앱생성 API 는 동일). 사내 미러 버전을 모르므로 둘 다 시도한다.
"""

from __future__ import annotations

__all__ = ["build_server", "MCP_AVAILABLE"]

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as _Server
    MCP_AVAILABLE = True
except Exception:
    try:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP as _Server
        MCP_AVAILABLE = True
    except Exception:
        _Server = None
        MCP_AVAILABLE = False


def build_server():
    """툴이 등록된 MCP 서버 인스턴스를 만든다. SDK 없으면 None."""
    if not MCP_AVAILABLE:
        return None
    server = _Server(name="qai")
    from . import tools as _tools
    _tools.register(server)
    return server
