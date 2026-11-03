"""WAVE MCP 서버 — Hermes 네이티브 플러그인의 표준(MCP) 대체.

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

__all__ = ["build_server", "build_sql_server", "build_rag_server", "build_hermes_server",
           "build_app", "attach_routes", "lifespan", "MCP_AVAILABLE",
           "MCP_PATH", "MCP_SQL_PATH", "MCP_RAG_PATH", "MCP_HERMES_PATH"]

# 엔드포인트 경로. 게이트웨이 config 의 mcp_servers.<name>.url 과 반드시 일치해야 한다.
#
# 왜 서버를 둘로 나누나 — 동시성 예산을 분리하기 위해서다.
# ───────────────────────────────────────────────────────────────────────────────
# Hermes 는 MCP 서버 **하나당** 락/세마포어를 하나 둔다(MCPServerTask._rpc_lock).
# 그래서 한 서버에 다 몰아넣으면 수 분짜리 SQL 조회가 슬롯을 물고 있는 동안
# 2초짜리 espec 조회가 뒤에서 기다린다 — 대화(세션)가 서로 달라도 그렇다.
#
# 서버를 나누면 MCPServerTask 가 그만큼 생겨 **예산도 갈린다**:
#   /mcp      가볍고 짧은 툴(espec/lot/analyze/calculator) — 넉넉히
#   /mcp-sql  무겁고 긴 SQL 파이프라인                      — 메모리 기준으로 조임
#   /mcp-rag  문서 검색(RAG)                                — 사외 RAG 서버 대기시간용
# SQL 이 자기 예산을 다 써도 나머지 툴은 자기 예산으로 계속 돈다.
#
# RAG 를 따로 두는 이유는 메모리가 아니라 **대기시간과 장애 격리**다. RAG 는 사내
# RAG 서버로 나가는 네트워크 호출이라 그쪽이 느려지거나 죽으면 호출이 슬롯을 오래
# 문다. /mcp 에 같이 두면 그동안 LOT·espec 조회가 뒤에서 기다린다 — SQL 을 뺀 것과
# 같은 이유다. 문서 DB 와 툴을 여기에 계속 붙일 예정이라 처음부터 나눠 둔다.
#
# ⚠️ 서버 이름에 '_' 를 쓰지 않는다. Hermes 툴 이름이 mcp_{서버}_{툴} 형식이라
#    서버명에 '_' 가 있으면 경계가 모호해진다(mcp_tool.py 주석). 그래서 qaisql/qairag.
MCP_PATH = "/mcp"
MCP_SQL_PATH = "/mcp-sql"
MCP_RAG_PATH = "/mcp-rag"
# 외부 CLI 에이전트(OpenCode 등) 전용 — 게이트웨이 세션 API 를 래핑한 hermes_ask/
# hermes_context. 내부 Hermes 게이트웨이에는 등록하지 않는다(스스로에게 위임하는
# 순환을 만드는 셈이라). 여기는 반대 방향의 소비자를 위한 서버다.
MCP_HERMES_PATH = "/mcp-hermes"

try:
    from fastmcp import FastMCP as _Server
except Exception:
    _Server = None

MCP_AVAILABLE = _Server is not None


def _new(name: str, path: str):
    """이름/경로를 붙인 빈 서버. 경로는 build_app 이 읽는다."""
    server = _Server(name=name)
    try:
        server._qai_path = path
    except Exception:
        pass  # 속성 설정이 막힌 구현이면 MCP_PATH 로 폴백된다
    # 모델이 툴에 없는 인자(thread_id 등)를 붙여도 호출이 통째로 버려지지 않게 —
    # 스키마에 없는 인자만 떼고 실행한다(_extra_args.py 상단 설명).
    from ._extra_args import install as _install_drop_unknown
    _install_drop_unknown(server, name)
    return server


def build_server():
    """가벼운 툴(espec/lot/common)이 등록된 MCP 서버. fastmcp 가 없으면 None.

    SQL 은 여기 없다 — build_sql_server() 로 따로 뜬다(모듈 상단 설명 참고).
    """
    if not MCP_AVAILABLE:
        return None
    server = _new("qai", MCP_PATH)
    from .tools import register_all
    register_all(server)
    _log_registered(server, "qai")
    return server


def build_sql_server():
    """SQL 파이프라인 전용 MCP 서버. fastmcp 가 없으면 None.

    툴은 query_quality_data 하나뿐이지만 실행시간·메모리가 나머지와 자릿수가 달라
    (실측: 대형쿼리 1건 ≈0.57GB, 수 분) 동시성 예산을 따로 준다.
    """
    if not MCP_AVAILABLE:
        return None
    server = _new("qaisql", MCP_SQL_PATH)
    from .tools import register_sql
    register_sql(server)
    _log_registered(server, "qaisql")
    return server


def build_rag_server():
    """문서 검색(RAG) 전용 MCP 서버. fastmcp 가 없으면 None.

    지금은 search_quality_documents 하나지만, 문서 DB 와 검색 툴이 여기에 계속
    붙는다. 나눠 둔 이유는 모듈 상단 참고 — 요약하면 사외 RAG 서버가 느려질 때
    그 대기가 LOT·espec 조회를 막지 않게 하기 위해서다.
    """
    if not MCP_AVAILABLE:
        return None
    server = _new("qairag", MCP_RAG_PATH)
    from .tools import register_rag
    register_rag(server)
    _log_registered(server, "qairag")
    return server


def build_hermes_server():
    """Hermes 게이트웨이 위임 툴(hermes_ask/hermes_context) 전용 MCP 서버.

    QAI_HERMES_MCP=0/false 로 끌 수 있다(기본 on). 이 서버는 외부 CLI 에이전트용이므로
    게이트웨이 config 의 mcp_servers 에 넣지 않는다(MCP_HERMES_PATH 주석 참고).
    """
    if not MCP_AVAILABLE:
        return None
    import os
    if os.getenv("QAI_HERMES_MCP", "1").strip().lower() in ("0", "false", "no", "off"):
        print("[MCP:wave-hermes] QAI_HERMES_MCP=0 — hermes_ask/hermes_context 비활성.",
              flush=True)
        return None
    server = _new("wave-hermes", MCP_HERMES_PATH)
    from hermes_as_mcp import ask as _ask_mod, context as _context_mod
    _ask_mod.register(server)
    _context_mod.register(server)
    _log_registered(server, "wave-hermes")
    return server


def _log_registered(server, name: str = "qai") -> None:
    """등록된 툴 이름을 기동 로그에 찍는다.

    왜 필요한가 — "코드를 고쳤는데 동작이 그대로"의 원인이 늘 셋 중 하나였다:
    (1) 파일은 바꿨는데 app_server 재기동을 안 함(파이썬은 기동 때 한 번만 읽는다)
    (2) 파일이 실제로 안 옮겨짐  (3) 게이트웨이가 MCP 대신 플러그인 툴을 부름.
    기동 때 이 줄이 보이면 (1)(2)가 한 번에 배제되고, 게이트웨이 로그의
    tool.started 이름과 대조하면 (3)도 갈린다.
    """
    try:
        import asyncio
        import inspect
        tools = server.list_tools()
        if inspect.isawaitable(tools):
            # 이 함수는 모듈 import 시점(이벤트루프 없음)에 불리므로 asyncio.run 이 안전하다.
            tools = asyncio.run(tools)
        names = sorted(tools) if isinstance(tools, dict) else sorted(t.name for t in tools)
        print(f"[MCP:{name}] 툴 {len(names)}개 등록: {', '.join(names)}", flush=True)
        print(f"[MCP:{name}] 게이트웨이에서는 'mcp__{name}__' 접두사가 붙는다 "
              "— tool.started 이름이 접두사 없이 나오면 플러그인 툴이 불린 것.", flush=True)
    except Exception as e:
        print(f"[MCP] 등록 툴 조회 실패(무시): {e!r}", flush=True)


def build_app(server):
    """MCP ASGI 앱을 만든다(경로는 MCP_PATH 로 고정).

    ⚠️ 결과를 server 에 캐시해 **항상 같은 인스턴스**를 돌려준다. 이 앱이 lifespan 을
    들고 있어서, 라우트를 가져간 앱과 lifespan 을 돌리는 앱이 다르면 MCP 세션이 안 산다.
    """
    if server is None:
        return None
    cached = getattr(server, "_qai_app", None)
    if cached is not None:
        return cached
    # 서버마다 경로가 다르다(/mcp, /mcp-sql). 빌더가 _qai_path 에 심어 둔다.
    app = server.http_app(path=getattr(server, "_qai_path", MCP_PATH))
    try:
        server._qai_app = app
    except Exception:
        pass  # 속성 설정이 막힌 구현이면 캐시만 포기(동작에는 지장 없음)
    return app


def attach_routes(parent_app, server) -> bool:
    """MCP 라우트를 부모(FastAPI) 앱에 직접 붙인다. 성공 True.

    왜 mount 가 아니라 라우트 병합인가
    ───────────────────────────────────────────────────────────────────────────
    `parent.mount("/mcp", sub)` 로 붙이면 Starlette 가 서브앱 내부 경로를 "" 로 넘겨
    내부 라우트 "/" 와 어긋나고, **`POST /mcp` 가 307 리다이렉트**(→ `/mcp/`)로 응답한다.
    Hermes 의 MCP 클라이언트는 이 리다이렉트를 따라가지 않아 연결이 실패한다
    (증상: 게이트웨이 로그 "initial connection failed", app_server 로그 POST /mcp 404/307).

    서브앱을 MCP_PATH 로 만들고 그 라우트만 부모에 넘기면 `POST /mcp` 가 곧바로 매칭돼
    리다이렉트가 없다. 기존 라우트(/, /api/*)에는 영향이 없다(실측 확인).
    """
    app = build_app(server)
    if app is None:
        return False
    try:
        parent_app.router.routes.extend(app.routes)
        return True
    except Exception as e:
        print(f"[MCP] 라우트 연결 실패: {e!r}", flush=True)
        return False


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
