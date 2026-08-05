"""Q:AI MCP 서버 — Hermes 네이티브 플러그인의 표준(MCP) 대체.

왜 MCP 인가
───────────────────────────────────────────────────────────────────────────────
지금 툴은 Hermes 전용 계약(`ctx.register_tool`)으로 등록돼 있어 Hermes 밖에서는 못 쓴다.
MCP 는 업계 표준이라 (1) 다른 클라이언트에서 그대로 재사용되고 (2) 스키마가 타입에서
자동 생성돼 스키마-핸들러 불일치가 없어지며 (3) **툴이 qai 프로세스에서 실행**되어
게이트웨이의 sys.path 해킹이 사라지고 대형 SQL 결과의 RAM 도 우리 쪽에서 잡힌다
(실측: 대형쿼리 1건 ≈0.57GB — 게이트웨이가 아니라 여기서 소비되는 게 관리상 명확).

구현체는 **fastmcp** 하나로 고정한다(팀 표준). mcp SDK 도 같은 프로토콜을 내지만,
API(앱 생성·lifespan)가 달라 분기 코드가 생기므로 쓰지 않는 쪽은 두지 않는다.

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
"""

from __future__ import annotations

import contextlib

__all__ = ["build_server", "build_app", "lifespan", "MCP_AVAILABLE"]

try:
    from fastmcp import FastMCP as _Server
except Exception:
    _Server = None

MCP_AVAILABLE = _Server is not None


def build_server():
    """툴이 등록된 MCP 서버 인스턴스를 만든다. fastmcp 가 없으면 None."""
    if not MCP_AVAILABLE:
        return None
    server = _Server(name="qai")
    from . import tools as _tools
    _tools.register(server)
    return server


def build_app(server):
    """마운트할 ASGI 앱을 만든다. 내부 경로를 "/" 로 두므로 app_server 는 /mcp 에 마운트한다.

    ("/" 에 마운트하면 서브앱이 모든 경로를 가로채 기존 API 가 죽으므로 반드시 하위 경로에.)

    ⚠️ 결과를 server 에 캐시해 **항상 같은 인스턴스**를 돌려준다. 이 앱이 lifespan 을
    들고 있어서, 마운트한 앱과 lifespan 을 돌리는 앱이 다르면 MCP 세션이 안 산다.
    """
    if server is None:
        return None
    cached = getattr(server, "_qai_app", None)
    if cached is not None:
        return cached
    app = server.http_app(path="/")
    try:
        server._qai_app = app
    except Exception:
        pass  # 속성 설정이 막힌 구현이면 캐시만 포기(동작에는 지장 없음)
    return app


@contextlib.asynccontextmanager
async def lifespan(server, app=None):
    """MCP 를 살아있게 하는 컨텍스트.

    streamable HTTP 는 세션이 떠 있어야 동작한다 — 없으면 요청이 500.
    server 가 None 이면 아무것도 하지 않으므로 호출부에서 분기할 필요가 없다.
    """
    if server is None:
        yield
        return
    async with build_app(server).lifespan(app):
        yield
