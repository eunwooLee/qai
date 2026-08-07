from __future__ import annotations

import asyncio
import contextlib as _contextlib
import math
import os
import traceback
from pathlib import Path
from typing import Optional
import requests
from urllib.parse import urlencode
from dotenv import load_dotenv
import re as _re
import json
import pandas as pd

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from qai_store import (
    append_message,
    create_session,
    create_thread,
    delete_message_pair,
    delete_session,
    delete_thread,
    get_feedback,
    get_thread,
    get_user_by_session,
    init_db,
    list_feedback,
    list_threads,
    update_thread,
    upsert_feedback,
)
from qai_store import authenticate_user as verify_user
from qai_store import upsert_sso_user
# ── Agent 백엔드 스왑(가역적) ────────────────────────────────────────────────
# AGENT_BACKEND=hermes/hermes_session 이면 stream_agent 를 Hermes 게이트웨이 기반
# 드롭인으로 쓴다. 계약(async generator: stage/done)이 동일하므로 producer/thread저장/
# reconnect/프론트는 전혀 바뀌지 않는다. 미설정(기본) 시 기존 LangGraph 경로 그대로.
#
# ⚠️ import 를 '조건부'로 하는 이유:
#   langgraph_agent 는 모듈 로드 시점에 router_llm = _get_llm(DEFAULT_MODEL) 을 실행한다.
#   그래서 Hermes 백엔드를 쓰는데 모델 env 가 하나라도 없으면, 정작 쓰지도 않는 모듈
#   때문에 app_server 전체가 import 단계에서 죽는다(운영 크래시 실사례).
#   → Hermes 경로에선 아예 import 하지 않는다. 파일은 그대로 두므로
#     AGENT_BACKEND=langgraph 로 언제든 되돌릴 수 있다.
# load_dotenv() 는 이 판정 전에 .env 가 확실히 로드되도록 명시 호출한다(멱등).
load_dotenv()
_AGENT_BACKEND = os.getenv("AGENT_BACKEND", "langgraph").lower()
run_agent = None  # langgraph 백엔드에서만 채워진다(아래 post_message 에서 가드)
if _AGENT_BACKEND == "hermes":
    # /v1/runs (stateless) — 대화이력을 매 요청 주입.
    from hermes_bridge.hermes_agent import stream_agent
    print("[AGENT_BACKEND] hermes — stream_agent routed to Hermes /v1/runs")
elif _AGENT_BACKEND == "hermes_session":
    # 세션-네이티브(A1) — Hermes SessionDB 가 대화이력을 관리(멀티턴 native).
    from hermes_bridge.hermes_session_agent import stream_agent
    print("[AGENT_BACKEND] hermes_session — stream_agent routed to Hermes 세션 엔드포인트")
else:
    from langgraph_agent import run_agent, stream_agent
    print("[AGENT_BACKEND] langgraph — 기존 LangGraph 경로")
from bigdataquery_func import bdq_login
from qai_utils.json_encoder import SafeEncoder as _SafeEncoder

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIST_DIR = BASE_DIR / "frontend" / "dist"
FRONTEND_ASSETS_DIR = FRONTEND_DIST_DIR / "assets"
RESULT_DIR = Path(__file__).resolve().parent / "qai_result"
RESULT_DIR.mkdir(exist_ok=True)

mode_flag = os.getenv('stage', 'dev')
print(f'mode_flag : {mode_flag}')
if mode_flag == 'prod':
    bdq_login()


# thread_id -> asyncio.Task for active streaming jobs
class _StreamSession:
    """Active LangGraph stream with event buffering for late-joining consumers."""

    def __init__(self):
        self.task: asyncio.Task | None = None
        self._stage_events: list[dict] = []  # stage events buffered for replay on reconnect
        self.done = False
        # 정지된 실행은 Hermes 가 뒤늦게 done 을 보내도 답변을 DB 에 저장하지 않는다.
        self.cancelled = False
        self._waiters: list[asyncio.Queue] = []

    def put(self, event: dict):
        # stage/reasoning/artifact 는 재접속(late-join) 시 replay 되도록 버퍼링한다.
        if event.get("event") in ("stage", "reasoning", "artifact"):
            self._stage_events.append(event)
        for q in self._waiters:
            q.put_nowait(event)

    def close(self):
        self.done = True
        for q in self._waiters:
            q.put_nowait(None)

    async def subscribe(self, heartbeat: float | None = None):
        for ev in list(self._stage_events):
            yield ev
        if self.done:
            return
        q: asyncio.Queue = asyncio.Queue()
        self._waiters.append(q)
        try:
            while True:
                if heartbeat:
                    # 이벤트가 heartbeat초 동안 없으면 keepalive(ping)를 흘려보내
                    # 중간 프록시가 유휴 연결로 판단해 끊는 것을 막는다.
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=heartbeat)
                    except asyncio.TimeoutError:
                        yield {"event": "ping"}
                        continue
                else:
                    ev = await q.get()
                if ev is None:
                    break
                yield ev
        finally:
            try:
                self._waiters.remove(q)
            except ValueError:
                pass


# thread_id -> active _StreamSession
_active_sessions: dict[str, _StreamSession] = {}


# =========================================================
# 운영 진단(diagnostics) — 셸 접근 없이 로그만으로 원인 파악용
#   [DIAG] 라인을 주기적으로 stdout에 남긴다.
#   - loop_lag: 이벤트 루프가 얼마나 밀렸는지(동시성 블로킹 탐지)
#   - mem: cgroup 메모리 사용률(OOM 근접 탐지)
#   - active_streams: 동시에 열려있는 스트림 수
# =========================================================
import time as _time


def _read_mem_ratio() -> str:
    """cgroup v1/v2 메모리 사용률을 'used/limit (xx%)' 문자열로. 실패 시 'n/a'."""
    pairs = [
        ("/sys/fs/cgroup/memory/memory.usage_in_bytes",
         "/sys/fs/cgroup/memory/memory.limit_in_bytes"),
        ("/sys/fs/cgroup/memory.current",
         "/sys/fs/cgroup/memory.max"),
    ]
    for usage_path, limit_path in pairs:
        try:
            if not os.path.exists(usage_path):
                continue
            with open(usage_path) as f:
                used = int(f.read().strip())
            with open(limit_path) as f:
                raw = f.read().strip()
            if raw == "max" or int(raw) > (1 << 60):
                return f"{used/1024/1024:.0f}MB / (no limit)"
            limit = int(raw)
            return f"{used/1024/1024:.0f}MB / {limit/1024/1024:.0f}MB ({used/limit:.0%})"
        except Exception:
            continue
    return "n/a"


async def _diag_monitor() -> None:
    """0.5초마다 루프 지연을 샘플링하고, ~10초마다 요약을 로그로 남긴다.
    단발성 지연이 크면 즉시 경고를 찍는다."""
    print(f"[DIAG] monitor started pid={os.getpid()}", flush=True)
    tick = 0.5
    max_lag = 0.0
    count = 0
    while True:
        t0 = _time.monotonic()
        await asyncio.sleep(tick)
        lag = _time.monotonic() - t0 - tick
        if lag > max_lag:
            max_lag = lag
        count += 1
        # 단발 지연이 크면(루프가 그만큼 멈췄다는 뜻) 즉시 경고
        if lag > 0.5:
            print(f"[DIAG][WARN] event loop stalled ~{lag:.2f}s "
                  f"active_streams={len(_active_sessions)} mem={_read_mem_ratio()}", flush=True)
        # 약 10초(20틱)마다 요약 (주석처리: 로그 소음 감소. 즉시 WARN 은 위에서 계속 동작)
        if count >= 20:
            # print(f"[DIAG] loop_lag_max={max_lag*1000:.0f}ms "
            #       f"active_streams={len(_active_sessions)} mem={_read_mem_ratio()}", flush=True)
            max_lag = 0.0
            count = 0


# ── MCP 서버 (표준 툴 프로토콜) — 옵트인 ──────────────────────────────────────
# 기존 Hermes 네이티브 플러그인(.hermes/plugins/quality_plugin)을 업계 표준인 MCP 로
# 옮기는 중간 단계. QAI_MCP_ENABLED=1 일 때만 켜지므로 기본 배포에는 영향이 없다.
# 여기(app_server) 안에 마운트하는 이유: 프로세스를 늘리지 않고 qai 모듈을 그대로
# import 할 수 있고(게이트웨이 쪽 sys.path 해킹 불필요), 대형 SQL 결과의 RAM 도
# 게이트웨이가 아니라 이 프로세스에서 잡혀 자원 관리가 명확해진다.
_MCP_ENABLED = os.getenv("QAI_MCP_ENABLED", "").strip().lower() in ("1", "true", "yes")
_mcp_server = None
if not _MCP_ENABLED:
    # 이 줄이 안 보이면 로그를 놓친 것이고, 보이면 env 가 안 들어온 것 → /mcp 는 404 가 된다.
    print(f"[MCP] 비활성 (QAI_MCP_ENABLED={os.getenv('QAI_MCP_ENABLED')!r}) — "
          f"/mcp 라우트 없음. 켜려면 QAI_MCP_ENABLED=1 로 재기동.", flush=True)
if _MCP_ENABLED:
    try:
        import mcp_server as _mcp_pkg
        if not hasattr(_mcp_pkg, "build_server"):
            # 보통 (1) 최신 코드를 pull 안 했거나 (2) 같은 이름의 다른 모듈이 잡힌 경우.
            # 어느 파일이 잡혔고 뭐가 들어있는지 찍어야 진단이 된다.
            print(f"[MCP] build_server 없음 — 잡힌 파일: {getattr(_mcp_pkg, '__file__', '?')}",
                  flush=True)
            print(f"[MCP] 그 모듈이 가진 이름: "
                  f"{[n for n in dir(_mcp_pkg) if not n.startswith('_')]}", flush=True)
            raise ImportError("mcp_server.build_server not found (코드 최신인지 확인)")
        _mcp_server = _mcp_pkg.build_server()
        if _mcp_server is None:
            print("[MCP] fastmcp 미설치 — 비활성 (pip install fastmcp)", flush=True)
    except Exception as _e:
        print(f"[MCP] 초기화 실패(무시): {_e!r}", flush=True)


@_contextlib.asynccontextmanager
async def _lifespan(_app):
    """앱 수명주기. 기존 startup 로직 + (활성 시) MCP 세션매니저를 함께 연다.

    ⚠️ FastAPI 는 lifespan 을 주면 @app.on_event("startup") 을 실행하지 않는다
    (Starlette 동작, 실측 확인). 그래서 기존 startup 내용을 여기로 합쳤다 —
    on_event 를 그대로 두면 init_db 가 조용히 안 돌아 DB 가 없는 채로 뜬다.
    """
    init_db()
    # 프로세스 재시작 마커 — 이 줄이 다시 뜨면 프로세스가 죽었다가 살아난 것(크래시/OOM 의심).
    print(f"[DIAG] ===== QAI server started pid={os.getpid()} at "
          f"{_time.strftime('%Y-%m-%d %H:%M:%S')} mem={_read_mem_ratio()} =====", flush=True)
    asyncio.create_task(_diag_monitor())

    if _mcp_server is not None:
        # MCP 세션을 살아있게 한다. streamable HTTP 는 세션이 떠 있어야
        # 동작한다 — 없으면 요청이 500.
        from mcp_server import lifespan as _mcp_lifespan
        async with _mcp_lifespan(_mcp_server, _app):
            print("[MCP] 활성 — POST /mcp", flush=True)
            yield
    else:
        yield


app = FastAPI(title="Q:AI", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
if FRONTEND_ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_ASSETS_DIR), name="assets")

# Hermes 백엔드(runs/세션)일 때만: SQL 세부 진행(fine) 수신 라우터를 얹는다.
# (게이트웨이 플러그인 → POST /internal/hermes/progress → stream_agent 가 병합)
if _AGENT_BACKEND in ("hermes", "hermes_session"):
    from hermes_bridge.fine_progress import router as _fine_progress_router
    app.include_router(_fine_progress_router)

# MCP 엔드포인트 → POST /mcp (게이트웨이 config 의 mcp_servers.qai.url 과 일치).
# mount 가 아니라 라우트 병합을 쓴다 — mount 하면 POST /mcp 가 307 리다이렉트가 되고
# Hermes 클라이언트가 이를 따라가지 않아 연결이 실패한다(자세한 내용: mcp_server.attach_routes).
if _mcp_server is not None:
    from mcp_server import attach_routes as _attach_mcp, MCP_PATH as _MCP_PATH
    if _attach_mcp(app, _mcp_server):
        # 실제로 등록된 경로를 그대로 찍는다 — 404 가 날 때 경로/등록 여부를 바로 판별.
        _paths = sorted({getattr(r, "path", "?") for r in app.router.routes
                         if str(getattr(r, "path", "")).startswith(_MCP_PATH)})
        print(f"[MCP] 라우트 등록됨: {_paths}  (게이트웨이 url 은 …{_MCP_PATH} 이어야 함)",
              flush=True)
    else:
        print("[MCP] 라우트 등록 실패 — /mcp 는 404 가 된다.", flush=True)

load_dotenv()

SSO_LOGIN_URL = os.getenv("SSO_LOGIN_URL", "")
SSO_VERIFY_URL = os.getenv("SSO_VERIFY_URL", "")


def _verify_sso_token(sso_token: str) -> tuple[str, str]:
    """SSO 토큰 유효성 검증. (permission, reason) 반환."""
    print('_verify_sso_token🤩')
    print(sso_token)
    query_dict = {"token": sso_token}
    json_data = json.dumps(query_dict)
    api_url = SSO_VERIFY_URL + f"?{urlencode(query_dict)}"
    try:
        resp = requests.post(
            api_url,
            headers={'Content-Type': 'application/json'},
            data=json_data,
            verify=False  # 운영 시 True
        )

        result = resp.json()
        print(result)
        return result.get("permission", "N"), result.get("reason", "알 수 없는 오류")
    except Exception as exc:
        return "N", f"검증 서버 연결 실패: {exc}"


class LoginRequest(BaseModel):
    username: str
    password: str


class SSOCallbackRequest(BaseModel):
    token: str
    username: str
    loginid: str
    sabun: str
    deptname: str


class MessageRequest(BaseModel):
    content: str
    model: Optional[str] = None


class ThreadUpdateRequest(BaseModel):
    title: Optional[str] = None
    favorite: Optional[bool] = None


class FeedbackRequest(BaseModel):
    reaction: Optional[str] = None   # "like" | "dislike" | None
    comment: Optional[str] = None


class NoteRequest(BaseModel):
    content: str = ""
    payload: Optional[dict] = None


def current_user(x_session_token: Optional[str]) -> dict:
    user = get_user_by_session(x_session_token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired session.")
    return user


def _ui(user: dict) -> dict:
    """user dict에서 snapshot용 필드만 추출."""
    return {k: user.get(k) or "" for k in ("username", "loginid", "sabun", "deptname")}


# (startup 로직은 위 _lifespan 으로 이동 — FastAPI 는 lifespan 이 있으면
#  on_event("startup") 을 실행하지 않기 때문. 중복 정의하면 조용히 안 돈다.)


@app.get("/")
def serve_index():
    index_file = FRONTEND_DIST_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file)

    return JSONResponse(
        {
            "message": "Frontend build not found.",
            "next_step": "Run `npm install` and `npm run dev` in `frontend`, or `npm run build` to generate `frontend/dist`.",
        },
        status_code=503,
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/login")
def login(payload: LoginRequest) -> dict:
    # admin id/pw 로그인은 SSO 권한체크를 우회하므로 기본 차단.
    # 환경변수 ENABLE_ADMIN_LOGIN == "Y" 일 때만 허용(디버그용).
    if os.getenv("ENABLE_ADMIN_LOGIN", "") != "Y":
        raise HTTPException(status_code=403, detail="비활성화된 로그인 방식입니다.")

    user = verify_user(payload.username.strip(), payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="Incorrect username or password.")

    token = create_session(user["id"])
    threads = list_threads(user["id"])
    if not threads:
        thread = create_thread(user["id"], **_ui(user))
    else:
        thread = get_thread(user["id"], threads[0]["id"])

    return {
        "token": token,
        "user": user,
        "threads": list_threads(user["id"]),
        "active_thread": thread,
    }


@app.post("/api/logout")
def logout(x_session_token: Optional[str] = Header(default=None)) -> dict[str, bool]:
    if x_session_token:
        delete_session(x_session_token)
    return {"ok": True}


@app.get("/api/config")
def get_config() -> dict:
    return {"sso_login_url": SSO_LOGIN_URL}


@app.post("/api/sso/callback")
def sso_callback(payload: SSOCallbackRequest) -> dict:
    try:
        print(f"[SSO] payload 수신: loginid={payload.loginid}, username={payload.username}")

        print('sso_collback🤩')
        print(payload)

        query_dict = {"token": payload.token}

        json_data = json.dumps(query_dict, ensure_ascii=False, default=str)
        api_url = SSO_VERIFY_URL + f"?{urlencode(query_dict)}"
        print(api_url)
        resp = requests.post(
            api_url,
            headers={'Content-Type': 'application/json'},
            data=json_data,
            timeout=5,
            verify=False
        )
        print('collback resp:')
        print(resp.text)
        result = resp.json()
        permission = result.get("permission", "N")

        print(f"[SSO] permission={permission}")

        if permission != "Y":
            raise HTTPException(status_code=403, detail="권한이 없습니다.\n필요 시 eunwooo.lee에게 문의 주세요")

        print("[SSO] upsert_sso_user 시작")
        user = upsert_sso_user(
            loginid=payload.loginid,
            username=payload.username,
            sabun=payload.sabun,
            deptname=payload.deptname,
        )
        print(f"[SSO] upsert_sso_user 완료: user_id={user['id']}")

        token = create_session(user["id"], sso_token=payload.token)
        print(f"[SSO] create_session 완료: token={token[:8]}...")

        threads = list_threads(user["id"])
        thread = get_thread(user["id"], threads[0]["id"]) if threads else create_thread(user["id"], **_ui(user))
        print("[SSO] 로그인 완료")

        return {
            "token": token,
            "user": user,
            "threads": list_threads(user["id"]),
            "active_thread": thread,
        }
    except HTTPException:
        raise
    except Exception:
        tb = traceback.format_exc()
        print(f"[SSO] 오류 발생:\n{tb}")
        raise HTTPException(status_code=500, detail=tb)


@app.get("/api/me")
def me(x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)

    # SSO 사용자인 경우 앱 진입 시 토큰 재검증
    if user.get("sso_token"):
        permission, reason = _verify_sso_token(user["sso_token"])
        if permission != "Y":
            delete_session(x_session_token)
            raise HTTPException(status_code=403, detail="권한이 없습니다.\n필요 시 eunwooo.lee에게 문의 주세요")

    threads = list_threads(user["id"])
    active_thread = get_thread(user["id"], threads[0]["id"]) if threads else create_thread(user["id"], **_ui(user))
    return {"user": user, "threads": list_threads(user["id"]), "active_thread": active_thread}


@app.post("/api/threads")
def new_thread(x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    thread = create_thread(user["id"], **_ui(user))
    return {"thread": thread, "threads": list_threads(user["id"])}


@app.get("/api/threads/{thread_id}")
def fetch_thread(thread_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    thread = get_thread(user["id"], thread_id)
    if not thread:
        raise HTTPException(status_code=404, detail="Thread not found.")
    return {"thread": thread, "threads": list_threads(user["id"])}


@app.patch("/api/threads/{thread_id}")
def patch_thread(
    thread_id: str,
    payload: ThreadUpdateRequest,
    x_session_token: Optional[str] = Header(default=None),
) -> dict:
    user = current_user(x_session_token)
    thread = update_thread(user["id"], thread_id, title=payload.title, favorite=payload.favorite)
    if not thread:
        raise HTTPException(status_code=404, detail="Thread not found.")
    return {"thread": thread, "threads": list_threads(user["id"])}


@app.delete("/api/threads/{thread_id}")
async def remove_thread(thread_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    session_obj = _active_sessions.pop(thread_id, None)
    if session_obj and session_obj.task and not session_obj.task.done():
        session_obj.task.cancel()
    user = current_user(x_session_token)
    if not delete_thread(user["id"], thread_id):
        raise HTTPException(status_code=404, detail="Thread not found.")
    threads = list_threads(user["id"])
    active = get_thread(user["id"], threads[0]["id"]) if threads else create_thread(user["id"], **_ui(user))
    return {"thread": active, "threads": list_threads(user["id"])}


@app.delete("/api/threads/{thread_id}/messages/{user_message_id}")
async def remove_message_pair(
    thread_id: str,
    user_message_id: str,
    x_session_token: Optional[str] = Header(default=None),
) -> dict:
    from qai_utils.csv_history import csv_manager

    user = current_user(x_session_token)
    info = delete_message_pair(user["id"], thread_id, user_message_id)
    if not info:
        raise HTTPException(status_code=404, detail="Message pair not found.")

    # 한 답변에 툴이 여러 번 불렸으면 결과 파일도 여러 개다 — 전부 지운다.
    for result_id in info.get("result_ids") or []:
        # Delete result file
        if _RESULT_ID_RE.fullmatch(result_id) and ".." not in result_id:
            result_file = RESULT_DIR / f"{result_id}.json"
            result_file.unlink(missing_ok=True)
            # Remove from csv_history — path stored as absolute path
            csv_manager.remove_records_by_path(str(result_file), thread_id)

    thread = get_thread(user["id"], thread_id)
    # If no messages remain, delete the thread entirely
    if thread and not thread.get("messages"):
        delete_thread(user["id"], thread_id)
        threads = list_threads(user["id"])
        active = get_thread(user["id"], threads[0]["id"]) if threads else create_thread(user["id"], **_ui(user))
        return {"thread": None, "threads": list_threads(user["id"]), "deleted_thread": True, "new_active": active}

    return {"thread": thread, "threads": list_threads(user["id"])}


async def _sse_from_session(stream_session: "_StreamSession", user_id: str, thread_id: str):
    """Async generator: consumes a _StreamSession and yields SSE-formatted strings."""
    async for event in stream_session.subscribe(heartbeat=15):
        if event["event"] == "ping":
            # SSE 주석(comment) 라인 — 클라이언트는 무시하지만 연결은 살아있게 유지된다.
            yield ": ping\n\n"
        elif event["event"] == "stage":
            yield f"data: {json.dumps(event, ensure_ascii=False, cls=_SafeEncoder)}\n\n"
        elif event["event"] == "reasoning":
            yield f"data: {json.dumps(event, ensure_ascii=False, cls=_SafeEncoder)}\n\n"
        elif event["event"] == "token":
            yield f"data: {json.dumps(event, ensure_ascii=False, cls=_SafeEncoder)}\n\n"
        elif event["event"] == "artifact":
            yield f"data: {json.dumps(event, ensure_ascii=False, cls=_SafeEncoder)}\n\n"
        elif event["event"] == "done":
            final = {
                "event": "done",
                "thread": get_thread(user_id, thread_id),
                "threads": list_threads(user_id),
            }
            yield f"data: {json.dumps(final, ensure_ascii=False, cls=_SafeEncoder)}\n\n"


_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@app.post("/api/threads/{thread_id}/messages/stream")
async def post_message_stream(
    thread_id: str,
    payload: MessageRequest,
    x_session_token: Optional[str] = Header(default=None),
):
    user = current_user(x_session_token)
    thread = get_thread(user["id"], thread_id)
    if not thread:
        raise HTTPException(status_code=404, detail="Thread not found.")

    content = payload.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="Message content is required.")

    # thread_id 기반 Hermes 세션/MCP 취소·진행 큐는 동시에 한 실행만 안전하게 소유한다.
    # 이전 실행이 stopping 중이면 새 실행으로 덮어쓰지 말고 프론트가 종료를 기다리게 한다.
    existing_session = _active_sessions.get(thread_id)
    if existing_session is not None and not existing_session.done:
        raise HTTPException(status_code=409, detail="Previous response is still stopping.")

    history = thread.get("messages", [])
    ui = _ui(user)
    append_message(thread_id, "user", content, user_id=user["id"], **ui)
    user_id = user["id"]
    selected_model = payload.model or "GaussO4.1"

    stream_session = _StreamSession()
    _active_sessions[thread_id] = stream_session

    # MCP 툴 취소 신호의 수명 = 이 턴. 여기서 만들고 producer 의 finally 에서 지운다.
    # 툴이 직접 만들거나 지우면, 정지 뒤에 이어서 호출된 툴이 신호를 못 보고
    # 끝까지 실행된다(mcp_server/_cancel.py 상단 설명).
    try:
        from mcp_server import _cancel as _mcp_cancel
        _mcp_cancel.begin_turn(thread_id)
    except Exception:
        pass

    # 질문 수신 시각 — 응답 완료(done)까지의 경과를 상태줄에 찍는다(백엔드 종류 무관).
    _t0 = _time.monotonic()

    async def producer():
        try:
            async for event in stream_agent(content, model=selected_model, history=history, thread_id=thread_id):
                # 정지 이후 게이트웨이에서 늦게 도착한 stage/token/done 은 모두 폐기한다.
                if stream_session.cancelled:
                    break
                if event["event"] == "stage":
                    stream_session.put(event)
                elif event["event"] == "reasoning":
                    stream_session.put(event)
                elif event["event"] == "token":
                    stream_session.put(event)
                elif event["event"] == "artifact":
                    stream_session.put(event)
                elif event["event"] == "done":
                    answer = event.get("answer", "") or "분석 완료"
                    agent_payload = event.get("payload") or {}
                    if not agent_payload.get("status"):
                        agent_payload = {**agent_payload, "status": {"label": "Q:AI · 응답", "detail": answer}}
                    # 응답시간(질문→완료)을 상태줄 detail 에 붙인다 → 프론트가 "detail · model" 로
                    # 렌더하므로 "…응답 · 3.2s · GaussO4.1" 형태로 보인다.
                    elapsed = round(_time.monotonic() - _t0, 1)
                    status = agent_payload.get("status")
                    if isinstance(status, dict):
                        base = (status.get("detail") or "").strip()
                        status["detail"] = f"{base} · {elapsed}s" if base else f"{elapsed}s"
                        status["latency_ms"] = elapsed
                    append_message(thread_id, "assistant", answer, agent_payload, user_id=user_id, **ui)
                    stream_session.put({"event": "done"})
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            # 정지 과정에서 연결 종료 예외가 늦게 올라와도 오류 답변으로 저장하지 않는다.
            if stream_session.cancelled:
                return
            # 전체 트레이스백을 로그로 남겨 어느 await/노드에서 터졌는지 정확히 특정한다.
            print(f"[ERROR][producer] stream_agent 실패: {exc!r}")
            traceback.print_exc()
            error_msg = f"AI 응답 오류: {exc}"
            err_payload = {"status": {"label": "Q:AI · Error", "detail": str(exc)}}
            append_message(thread_id, "assistant", error_msg, err_payload, user_id=user_id, **ui)
            stream_session.put({"event": "done"})
        finally:
            # 이전 producer 가 늦게 끝나더라도 같은 thread_id 의 새 세션을 지우지 않는다.
            if _active_sessions.get(thread_id) is stream_session:
                _active_sessions.pop(thread_id, None)
                try:
                    from mcp_server import _cancel as _mcp_cancel
                    _mcp_cancel.end_turn(thread_id)   # 턴 종료 — 취소 신호 폐기
                except Exception:
                    pass
            stream_session.close()

    task = asyncio.create_task(producer())
    stream_session.task = task

    return StreamingResponse(
        _sse_from_session(stream_session, user_id, thread_id),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@app.get("/api/threads/{thread_id}/messages/streaming")
def get_streaming_status(
    thread_id: str,
    x_session_token: Optional[str] = Header(default=None),
):
    current_user(x_session_token)
    return {"streaming": thread_id in _active_sessions}


@app.get("/api/threads/{thread_id}/messages/reconnect")
async def reconnect_stream(
    thread_id: str,
    x_session_token: Optional[str] = Header(default=None),
):
    user = current_user(x_session_token)
    stream_session = _active_sessions.get(thread_id)
    if not stream_session:
        return JSONResponse({"streaming": False})

    return StreamingResponse(
        _sse_from_session(stream_session, user["id"], thread_id),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@app.post("/api/threads/{thread_id}/cancel")
async def cancel_thread_stream(
    thread_id: str,
    x_session_token: Optional[str] = Header(default=None),
):
    current_user(x_session_token)
    session_obj = _active_sessions.get(thread_id)
    if session_obj is not None:
        # producer 가 자연 종료되더라도 늦은 답변을 DB 에 저장하지 않게 먼저 표시한다.
        session_obj.cancelled = True

    # (MCP 경로) 이 프로세스 안에서 도는 MCP 툴에 취소를 알린다. 정지 요청과 툴이 같은
    # 프로세스라 이벤트 하나면 끝난다 — 게이트웨이 몽키패치·HTTP 왕복이 필요 없다.
    # MCP 를 안 쓰는 구성이면 아무 효과 없이 지나간다(설정 분기 불필요).
    if _mcp_server is not None:
        try:
            from mcp_server import _cancel as _mcp_cancel
            _mcp_cancel.signal(thread_id)
        except Exception as _e:
            print(f"[cancel] MCP 취소 신호 실패(무시): {_e!r}", flush=True)

    # 세션 백엔드(hermes_session): 프론트 정지 시 SSE 만 끊지 말고 게이트웨이 실행도
    # 실제로 멈춘다. thread_id == Hermes session_id 이므로 표준 정지 API 를 그 값으로 부른다.
    #   POST /v1/runs/{session_id}/stop → _handle_stop_run 이 agent.interrupt().
    # (게이트웨이의 session_interrupt_patch 가 session_id 키로 에이전트를 등록해 둬야 동작.
    #  미적용/이미 종료면 404 → 무시하고 아래 폴백.)
    #
    # ⚠️ 한계: interrupt 는 에이전트 대화 루프를 '스텝 사이'에서 멈춘다. 이미 실행 중인
    #    Tool(예: SQL sql_agent_graph, executor 스레드에서 동기 실행)은 못 죽이므로 그 Tool 은
    #    끝까지 돌고 '그 다음'에 에이전트가 멈춘다(추가 LLM 호출/재시도 없이 종료).
    if _AGENT_BACKEND == "hermes_session":
        try:
            import httpx
            from hermes_bridge.hermes_agent import HERMES_API_URL, _headers
            async with httpx.AsyncClient(timeout=5.0) as _c:
                r = await _c.post(f"{HERMES_API_URL}/v1/runs/{thread_id}/stop", headers=_headers())
                print(f"[cancel] gateway stop {thread_id} -> {r.status_code}", flush=True)
        except Exception as _e:
            print(f"[cancel] 게이트웨이 stop 호출 실패(무시): {_e!r}", flush=True)

        # producer(브리지)를 '강제로' 취소하지 않는다. 강제 취소하면 app_server↔게이트웨이
        # httpx 연결이 닫히고, 그 뒤 게이트웨이가 (실행 중이던 Tool 이 끝나) 이벤트를 쓸 때
        # ClientConnectionResetError 트레이스백이 뜬다. 대신 interrupt 후 게이트웨이가 done 을
        # 보내 스트림이 '자연 종료'되도록 두면 연결이 정상적으로 닫혀 트레이스백이 없다.
        # 다만 interrupt 가 끝내 안 먹혀 오래 끌 경우를 대비해 백그라운드 상한(60s)만 둔다.
        stopped = True
        if session_obj and session_obj.task and not session_obj.task.done():
            _t = session_obj.task

            async def _safety_cancel(task):
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=60.0)
                except asyncio.TimeoutError:
                    task.cancel()
                except Exception:
                    pass

            asyncio.create_task(_safety_cancel(_t))
            try:
                # 보통 interrupt + Tool cancel 로 수 초 안에 자연 종료된다.
                # 바로 pop 하지 않아 새 실행이 이전 실행을 덮어쓰는 경쟁 조건을 막는다.
                await asyncio.wait_for(asyncio.shield(_t), timeout=10.0)
            except asyncio.TimeoutError:
                stopped = False
            except asyncio.CancelledError:
                stopped = True
            except Exception:
                stopped = True
        return {"ok": True, "stopped": stopped}

    # 그 외 백엔드: 즉시 취소하되 producer 의 finally 가 자기 세션만 정리하게 한다.
    if session_obj and session_obj.task and not session_obj.task.done():
        session_obj.task.cancel()
        await asyncio.gather(session_obj.task, return_exceptions=True)
    if session_obj is not None and _active_sessions.get(thread_id) is session_obj:
        _active_sessions.pop(thread_id, None)
        session_obj.close()
    return {"ok": True, "stopped": True}


@app.post("/api/threads/{thread_id}/messages")
async def post_message(
    thread_id: str,
    payload: MessageRequest,
    x_session_token: Optional[str] = Header(default=None),
) -> dict:
    user = current_user(x_session_token)
    thread = get_thread(user["id"], thread_id)
    if not thread:
        raise HTTPException(status_code=404, detail="Thread not found.")

    content = payload.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="Message content is required.")

    # 비스트리밍 경로는 langgraph 백엔드 전용이다(프론트는 /messages/stream 만 사용).
    # Hermes 백엔드에선 langgraph_agent 를 import 하지 않으므로 run_agent 가 없다.
    if run_agent is None:
        raise HTTPException(
            status_code=501,
            detail=f"비스트리밍 경로는 AGENT_BACKEND=langgraph 에서만 지원합니다 "
                   f"(현재: {_AGENT_BACKEND}). 스트리밍 경로(/messages/stream)를 사용하세요.",
        )

    ui = _ui(user)
    append_message(thread_id, "user", content, user_id=user["id"], **ui)
    answer, agent_payload = await run_agent(content, model=payload.model or "GPT-OSS")
    append_message(thread_id, "assistant", answer or "분석 완료", agent_payload, user_id=user["id"], **ui)

    return {
        "thread": get_thread(user["id"], thread_id),
        "threads": list_threads(user["id"]),
    }


@app.post("/api/threads/{thread_id}/messages/note")
def post_note(
    thread_id: str,
    body: NoteRequest,
    x_session_token: Optional[str] = Header(default=None),
) -> dict:
    user = current_user(x_session_token)
    if not get_thread(user["id"], thread_id):
        raise HTTPException(status_code=404, detail="Thread not found.")
    append_message(thread_id, "assistant", body.content, body.payload or {}, user_id=user["id"], **_ui(user))
    return {
        "thread": get_thread(user["id"], thread_id),
        "threads": list_threads(user["id"]),
    }


# ── Feedback ──────────────────────────────────────────────────────────────────

@app.post("/api/messages/{message_id}/feedback")
def post_feedback(
    message_id: str,
    payload: FeedbackRequest,
    x_session_token: Optional[str] = Header(default=None),
) -> dict:
    user = current_user(x_session_token)
    # thread_id 조회
    from qai_store import get_conn
    from sqlalchemy import text as sa_text
    with get_conn() as conn:
        row = conn.execute(sa_text("SELECT thread_id FROM chat_messages WHERE id = :mid"), {"mid": message_id}).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Message not found.")
    result = upsert_feedback(
        message_id=message_id,
        thread_id=row.thread_id,
        user_id=user["id"],
        reaction=payload.reaction,
        comment=payload.comment,
        **_ui(user),
    )
    return {"feedback": result}


@app.get("/api/feedback")
def get_all_feedback(x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    return {"feedback": list_feedback(user["id"])}


_RESULT_ID_RE = _re.compile(r"^[a-zA-Z0-9_-]+$")

PREVIEW_LIMIT = 200

# result_id -> (mtime, raw_tabs(meta only, no rows), [DataFrame per tab])
_RESULT_CACHE: dict[str, tuple[float, list, list]] = {}


def _result_path(result_id: str) -> Path:
    if not _RESULT_ID_RE.fullmatch(result_id) or ".." in result_id:
        raise HTTPException(status_code=400, detail="Invalid result_id")
    path = RESULT_DIR / f"{result_id}.json"

    if not path.exists():
        raise HTTPException(status_code=404, detail="Result not found")
    return path


def _read_tabs(path: Path) -> list:
    return json.loads(path.read_text(encoding="utf-8")).get("tabs", [])


def _load_cached(result_id: str, path: Path) -> tuple[list, list]:
    """tabs(메타: title/columns만) + tab별 DataFrame을 캐싱해서 반환."""
    mtime = path.stat().st_mtime
    cached = _RESULT_CACHE.get(result_id)
    if cached and cached[0] == mtime:
        return cached[1], cached[2]

    raw_tabs = _read_tabs(path)
    dfs = [pd.DataFrame(t.get("rows", [])) for t in raw_tabs]
    meta_tabs = [
        {"title": t.get("title"), "columns": t.get("columns", [])}
        for t in raw_tabs
    ]
    _RESULT_CACHE[result_id] = (mtime, meta_tabs, dfs)
    return meta_tabs, dfs


def _json_safe(obj):
    """NaN/Infinity float을 None으로 재귀 변환한다.
    pandas의 float 컬럼은 None을 다시 NaN으로 되돌리므로, JSON 직렬화 직전
    Python 객체 레벨에서 확실히 정리한다(Starlette는 allow_nan=False라 NaN이면 500)."""
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


@app.get("/api/result/{result_id}")
def get_result(result_id: str, x_session_token: Optional[str] = Header(default=None)):
    """탭별 메타데이터 + 상위 N건 미리보기만 반환 (전체 rows는 /rows 페이지네이션 API로 조회)."""
    current_user(x_session_token)
    path = _result_path(result_id)
    meta_tabs, dfs = _load_cached(result_id, path)

    tabs = []
    for meta, df in zip(meta_tabs, dfs):
        preview = df.iloc[:PREVIEW_LIMIT].to_dict(orient="records") if not df.empty else []
        tabs.append({
            "title":      meta["title"],
            "columns":    meta["columns"],
            "rows":       preview,
            "total_rows": len(df),
        })
    # NaN/Infinity는 JSON 직렬화(allow_nan=False)에서 500을 유발하므로 최종 단계에서 정리
    return JSONResponse(_json_safe({"tabs": tabs}))


@app.get("/api/result/{result_id}/rows")
def get_result_rows(
    result_id: str,
    tab: int = 0,
    page: int = 1,
    page_size: int = 500,
    search: str = "",
    sort_field: str = "",
    sort_dir: str = "asc",
    filters: str = "",
    x_session_token: Optional[str] = Header(default=None),
):
    """테이블 탐색기용 서버사이드 검색/정렬/페이지네이션."""
    current_user(x_session_token)
    path = _result_path(result_id)
    meta_tabs, dfs = _load_cached(result_id, path)

    if tab < 0 or tab >= len(dfs):
        raise HTTPException(status_code=400, detail="Invalid tab index")

    df = dfs[tab]
    page_size = max(1, min(page_size, 5000))
    page = max(1, page)

    if not df.empty:
        if search:
            mask = df.astype(str).apply(lambda col: col.str.contains(search, case=False, na=False))
            df = df[mask.any(axis=1)]

        if filters:
            try:
                filter_map = json.loads(filters)
            except (json.JSONDecodeError, TypeError):
                filter_map = {}
            for field, value in filter_map.items():
                if value and field in df.columns:
                    df = df[df[field].astype(str).str.contains(str(value), case=False, na=False)]

        if sort_field and sort_field in df.columns:
            df = df.sort_values(sort_field, ascending=(sort_dir != "desc"), kind="stable")

    total = len(df)
    start = (page - 1) * page_size
    page_df = df.iloc[start:start + page_size]
    rows = page_df.to_dict(orient="records") if not page_df.empty else []

    return JSONResponse(_json_safe({"rows": rows, "total": total, "page": page, "page_size": page_size}))


@app.get("/api/result/{result_id}/excel")
def download_excel(result_id: str, x_session_token: Optional[str] = Header(default=None)):

    current_user(x_session_token)
    path = _result_path(result_id)
    tabs = _read_tabs(path)
    if not tabs:
        raise HTTPException(status_code=404, detail="No data")

    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill
        from fastapi.responses import Response
        import io

        wb = openpyxl.Workbook()
        for i, tab in enumerate(tabs):
            if i == 0:
                ws = wb.active
                ws.title = (tab.get("title") or "결과")[:31]
            else:
                ws = wb.create_sheet(title=(tab.get("title") or f"결과{i+1}")[:31])
            headers = [c["field"] for c in tab.get("columns", [])]
            labels  = [c.get("label", c["field"]) for c in tab.get("columns", [])]

            # 헤더
            for col_idx, label in enumerate(labels, 1):
                cell = ws.cell(row=1, column=col_idx, value=label)
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="2563EB")

            # 데이터
            for row_idx, row in enumerate(tab.get("rows", []), 2):
                for col_idx, field in enumerate(headers, 1):
                    ws.cell(row=row_idx, column=col_idx, value=row.get(field))

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        return Response(
            content=buf.read(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{result_id}.xlsx"'},
        )
    except ImportError:
        raise HTTPException(status_code=501, detail="openpyxl not installed")
