from __future__ import annotations

# glibc 메모리 설정(아레나 2개) — 스레드가 생기기 **전에** 한다(qai_utils.common.tune_malloc).
try:
    from qai_utils.common import tune_malloc as _tune_malloc
    _MALLOC_TUNE = _tune_malloc()
    print(f"[MEM] {_MALLOC_TUNE}", flush=True)
except Exception as _e:                                          # noqa: BLE001
    _MALLOC_TUNE = f"malloc tune 생략: {_e!r}"
    print(f"[MEM] {_MALLOC_TUNE}", flush=True)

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

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse,
)
from html import escape as html_escape
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from qai_store import (
    THREAD_MESSAGE_LIMIT,
    THREAD_WINDOW_DAYS,
    append_message,
    claim_download_token,
    count_threads,
    create_session,
    create_thread,
    delete_message_pair,
    delete_session,
    delete_thread,
    thread_owned,
    get_feedback,
    get_thread,
    get_user_by_session,
    init_db,
    list_feedback,
    list_threads,
    record_tool_call,
    update_thread,
    upsert_feedback,
    utc_now,
)
from qai_store import authenticate_user as verify_user
from qai_store import upsert_sso_user
# ── Agent ────────────────────────────────────────────────────────────────────
# Hermes 세션 엔드포인트가 유일한 경로다. 대화이력은 Hermes SessionDB 가 관리하고
# (멀티턴 native), 품질 툴은 MCP 서버(아래)로 나간다.
# stream_agent 는 async generator 로 stage/token/reasoning/artifact/done 을 낸다.
# load_dotenv() 는 아래 import 들이 env 를 읽기 전에 .env 를 확실히 로드한다(멱등).
load_dotenv()

# requests 기본 시간 제한(안전망). .env 를 읽은 직후, MCP 툴·사내 모듈이 올라오기
# **전에** 건다. timeout 없는 외부 호출 하나가 스레드를 영원히 물어 서버가 멈춘 적이
# 있다(qai_utils/http_timeout.py 머리말).
from qai_utils import http_timeout as _http_timeout  # noqa: E402
_http_timeout.install()
from hermes_bridge.hermes_session_agent import stream_agent
from bigdataquery_func import bdq_login
from qai_utils.brand import BRAND  # 화면 이름(상태 라벨·다운로드 파일 이름)
from qai_utils.json_encoder import SafeEncoder as _SafeEncoder

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIST_DIR = BASE_DIR / "frontend" / "dist"
FRONTEND_ASSETS_DIR = FRONTEND_DIST_DIR / "assets"
RESULT_DIR = Path(__file__).resolve().parent / "qai_result"
RESULT_DIR.mkdir(exist_ok=True)

# ⚠️ 기동하자마자 **무엇이 돌고 있는지** 찍는다. 운영·개발 서버는 셸이 없어
#    `git rev-parse` 를 손으로 못 친다 — espec 사고 때 "로컬은 되는데" 를 좁히는 데
#    오래 걸린 이유가 이 한 줄이 없어서였다. 자세한 내용: qai_utils/build_info.py
try:
    from qai_utils.build_info import log_line as _log_build
    _log_build()
except Exception as _e:                                          # noqa: BLE001
    print(f'[BUILD] 지문 생략: {_e!r}', flush=True)

mode_flag = os.getenv('stage', 'dev')
print(f'mode_flag : {mode_flag}')
if mode_flag == 'prod':
    bdq_login()


# thread_id -> asyncio.Task for active streaming jobs
# 끼어들기(실행 중 새 질문)로 멈춘 답변의 본문 — Hermes 의 영어 중단 안내문 대신 쓴다.
INTERRUPTED_ANSWER = "덧붙인 내용을 반영해 이어서 답변합니다."


class _StreamSession:
    """Active LangGraph stream with event buffering for late-joining consumers."""

    def __init__(self):
        self.task: asyncio.Task | None = None
        self._stage_events: list[dict] = []  # stage events buffered for replay on reconnect
        self.done = False
        # 정지된 실행은 Hermes 가 뒤늦게 done 을 보내도 답변을 DB 에 저장하지 않는다.
        self.cancelled = False
        # 끼어들기(실행 중 새 질문)로 멈춘 실행 — 정지와 달리 중간까지의 답변을 "중단됨" 으로
        # 남긴다. Hermes 도 중간 작업을 세션 기록에 남기므로 다음 질문이 그걸 이어받는다.
        self.interrupted = False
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


def _proc_rss_mb() -> int:
    """이 프로세스(app_server)가 실제로 잡은 메모리(RSS, MB). 실패하면 -1.
    리눅스는 /proc, 윈도우(로컬 PC)는 GetProcessMemoryInfo 의 WorkingSetSize."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except Exception:                                             # noqa: BLE001
        pass
    try:                                    # 설치돼 있으면 가장 확실하다(윈도우·맥·리눅스)
        import psutil
        return int(psutil.Process().memory_info().rss) // 1048576
    except Exception:                                             # noqa: BLE001
        pass
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t),
                            ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t)]
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            # ⚠️ 타입을 꼭 지정한다 — 안 하면 핸들(64비트)이 int(32비트)로 잘려 넘어가 실패한다.
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            get_info = k32.K32GetProcessMemoryInfo
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
            get_info.restype = wintypes.BOOL
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            if get_info(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return int(pmc.WorkingSetSize) // 1048576
        except Exception:                                         # noqa: BLE001
            pass
    return -1


def _mem_snapshot() -> dict:
    """메모리 상태 한 벌 — 5분마다 로그 한 줄([MEM])과 GET /api/diag/memory 가 같은 값을 쓴다.

    cgroup 은 컨테이너 전체(게이트웨이 등 다른 프로세스 포함), rss 는 app_server 만이다.
    둘의 차이가 크게 벌어지면 다른 프로세스(Hermes 게이트웨이 등)가 먹고 있는 것이다.
    fine_queues·artifact_threads 는 열린 화면 스트림 수(active_streams) 근처여야 정상이다 —
    계속 늘면 진행표시·카드가 새는 것이다.
    """
    snap: dict = {"cgroup": _read_mem_ratio(), "rss_mb": _proc_rss_mb(),
                  "active_streams": len(_active_sessions)}
    try:
        c = _RESULT_CACHE.stats()
        snap["result_cache"] = {"entries": c["entries"], "mb": round(c["bytes"] / 1048576),
                                "limit_mb": round(c["limit_bytes"] / 1048576)}
    except Exception:                                             # noqa: BLE001
        pass
    try:
        from hermes_bridge import fine_progress as _fp
        snap["fine_queues"] = len(_fp._fine_queues)
        snap["artifact_threads"] = len(_fp._artifacts)
    except Exception:                                             # noqa: BLE001
        pass
    return snap


def _mem_log_line() -> str:
    s = _mem_snapshot()
    c = s.get("result_cache") or {}
    return (f"[MEM] cgroup={s['cgroup']} rss={s['rss_mb']}MB "
            f"cache={c.get('entries', '?')}개/{c.get('mb', '?')}MB/{c.get('limit_mb', '?')}MB "
            f"streams={s['active_streams']} fine_queues={s.get('fine_queues', '?')} "
            f"artifact_threads={s.get('artifact_threads', '?')}")


MEM_LOG_SEC = 300          # [MEM] 한 줄 주기(5분)


async def _diag_monitor() -> None:
    """0.5초마다 루프 지연을 샘플링하고, ~10초마다 요약을 로그로 남긴다.
    단발성 지연이 크면 즉시 경고를 찍는다."""
    print(f"[DIAG] monitor started pid={os.getpid()}", flush=True)
    tick = 0.5
    max_lag = 0.0
    count = 0
    mem_ticks = 0
    while True:
        t0 = _time.monotonic()
        await asyncio.sleep(tick)
        lag = _time.monotonic() - t0 - tick
        if lag > max_lag:
            max_lag = lag
        count += 1
        mem_ticks += 1
        # 5분마다 메모리 한 줄 — 운영 파드에 셸이 없어 이 로그가 메모리 추이를 보는 길이다.
        if mem_ticks * tick >= MEM_LOG_SEC:
            mem_ticks = 0
            try:
                print(_mem_log_line(), flush=True)
            except Exception as _e:                                  # noqa: BLE001
                print(f"[MEM] 기록 실패: {_e!r}", flush=True)
        # 단발 지연이 크면(루프가 그만큼 멈췄다는 뜻) 즉시 경고
        if lag > 0.5:
            print(f"[DIAG][WARN] event loop stalled ~{lag:.2f}s "
                  f"active_streams={len(_active_sessions)} mem={_read_mem_ratio()}", flush=True)
        # 약 10초(20틱)마다 요약 (주석처리: 로그 소음 감소. 즉시 WARN 은 위에서 계속 동작)
        if count >= 20:
            # 결과 캐시 유휴 만료 — 화면을 아무도 안 쓰고 외부 MCP 호출만 몰릴 때가
            # 바로 메모리가 필요한 때다. 접근할 때만 청소하면 그때 안 빠진다.
            # 큰 DataFrame 해제는 수십 ms 걸릴 수 있어 루프 밖(스레드)에서 한다.
            try:
                await asyncio.to_thread(_RESULT_CACHE.sweep)
            except Exception as _e:                                  # noqa: BLE001
                print(f"[DIAG][WARN] result cache sweep failed: {_e!r}", flush=True)
            # print(f"[DIAG] loop_lag_max={max_lag*1000:.0f}ms "
            #       f"active_streams={len(_active_sessions)} mem={_read_mem_ratio()}", flush=True)
            max_lag = 0.0
            count = 0


# ── MCP 서버 (표준 툴 프로토콜) — 항상 켠다 ──────────────────────────────────
# 품질 툴의 정식 경로다(예전 Hermes 네이티브 플러그인 경로를 대체). 이관이 끝나
# 게이트웨이가 이 엔드포인트에 의존하므로 토글을 두지 않는다 — env 하나 빠뜨리면
# 게이트웨이가 기동 시 접속에 실패하고 그대로 "parking" 되어 툴이 통째로 사라진다
# (자동 재접속 없음). 켜고 끄는 실수를 만들 여지 자체를 없앤다.
#
# 여기(app_server) 안에 마운트하는 이유: 프로세스를 늘리지 않고 qai 모듈을 그대로
# import 할 수 있고(게이트웨이 쪽 sys.path 해킹 불필요), 대형 SQL 결과의 RAM 도
# 게이트웨이가 아니라 이 프로세스에서 잡혀 자원 관리가 명확해진다.
_mcp_server = None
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
        print("[MCP] ⚠️ fastmcp 미설치 — 품질 툴이 전부 비활성된다 "
              "(pip install fastmcp)", flush=True)
except Exception as _e:
    print(f"[MCP] ⚠️ 초기화 실패 — 품질 툴이 전부 비활성된다: {_e!r}", flush=True)

# SQL 전용 MCP 서버 (/mcp-sql). 별도 서버로 띄우는 이유는 동시성 예산 분리다 —
# Hermes 는 MCP 서버당 락/세마포어를 하나 두므로, 수 분짜리 SQL 을 같은 서버에 두면
# 짧은 조회(espec/lot)가 그 뒤에서 대기한다(mcp_server/__init__.py 상단 설명).
# 여기가 실패해도 /mcp 는 그대로 뜬다 — SQL 툴만 빠진다.
_mcp_sql_server = None
try:
    _mcp_sql_server = _mcp_pkg.build_sql_server()
except Exception as _e:
    print(f"[MCP] ⚠️ SQL 서버 초기화 실패 — query_quality_data 가 비활성된다: {_e!r}",
          flush=True)

# 문서 검색(RAG) 전용 MCP 서버 (/mcp-rag). 나눈 이유는 메모리가 아니라 **대기시간**이다
# — 사외 RAG 서버가 느려지면 그 호출이 슬롯을 오래 물고, 같은 서버에 있는 짧은 조회들이
# 뒤에서 기다린다. 여기가 실패해도 /mcp 는 그대로 뜬다 — 문서 검색만 빠진다.
_mcp_rag_server = None
try:
    _mcp_rag_server = _mcp_pkg.build_rag_server()
except Exception as _e:
    print(f"[MCP] ⚠️ RAG 서버 초기화 실패 — search_quality_documents 가 비활성된다: {_e!r}",
          flush=True)

# 외부 CLI 에이전트용 Hermes 위임 서버 (/mcp-hermes, hermes_ask/hermes_context).
# QAI_HERMES_MCP=0 이면 None 이 돌아온다(mcp_server.build_hermes_server 참고).
_mcp_hermes_server = None
try:
    _mcp_hermes_server = _mcp_pkg.build_hermes_server()
except Exception as _e:
    print(f"[MCP] ⚠️ Hermes 서버 초기화 실패 — hermes_ask/hermes_context 가 비활성된다: "
          f"{_e!r}", flush=True)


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
    # 결과 캐시 상한이 실제로 몇 MB 로 잡혔는지(메모리 한도의 25% — 자동 감지).
    print(_RESULT_CACHE.describe_limit(), flush=True)
    asyncio.create_task(_diag_monitor())

    # 보관기간이 지난 결과 파일 정리. qai_result 는 지금까지 지우는 코드가 사용자의
    # 메시지 삭제 한 군데뿐이라 무한히 쌓였다(실측 최대 0.57GB/파일).
    # ⚠️ 게이트웨이도 같은 폴더에 쓰지만 파일시스템을 공유하므로 스위퍼는 여기 하나면 된다.
    from qai_utils import retention as _retention
    _retention_task = asyncio.create_task(_retention.run_forever())

    # MCP 세션을 살아있게 한다. streamable HTTP 는 세션이 떠 있어야 동작한다
    # — 없으면 요청이 500. 서버가 둘이라 AsyncExitStack 으로 겹쳐 연다
    # (None 인 서버는 mcp_server.lifespan 이 알아서 no-op 이라 분기가 필요 없다).
    from mcp_server import lifespan as _mcp_lifespan
    try:
        async with _contextlib.AsyncExitStack() as _stack:
            for _srv, _label in ((_mcp_server, "/mcp"), (_mcp_sql_server, "/mcp-sql"),
                                 (_mcp_rag_server, "/mcp-rag"),
                                 (_mcp_hermes_server, "/mcp-hermes")):
                await _stack.enter_async_context(_mcp_lifespan(_srv, _app))
                if _srv is not None:
                    print(f"[MCP] 활성 — POST {_label}", flush=True)
            yield
    finally:
        # 종료할 때 정리 태스크를 세운다 — 안 세우면 "Task was destroyed but it is
        # pending" 경고가 뜨고, 재시작이 잦은 배포에서 그 줄이 로그를 덮는다.
        _retention_task.cancel()


app = FastAPI(title=BRAND, lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
if FRONTEND_ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_ASSETS_DIR), name="assets")


# ── /mcp 접근 통제 ───────────────────────────────────────────────────────────
# 루프백(게이트웨이)은 통과, 외부는 SSO. 판정은 qai_utils/mcp_auth.py 에 있다
# (거기 상단에 왜 그냥 인증을 걸면 안 되는지 적어 뒀다 — 게이트웨이가 기동 시
#  토큰 없이 붙으므로 막으면 툴이 통째로 사라진다).
from qai_utils import mcp_auth as _mcp_auth
# 개인 MCP 토큰(사이드바 [MCP 가이드] 에서 발급) — 정적 토큰이 아니면 DB 를 본다(1분 기억).
try:
    from qai_store import lookup_mcp_token as _lookup_mcp_token
    _mcp_auth.set_personal_lookup(_lookup_mcp_token)
except Exception as _e:                                           # noqa: BLE001
    print(f"[mcp-auth] ⚠️ 개인 토큰 조회 등록 실패 — 정적 토큰만 받는다: {_e!r}", flush=True)
from qai_utils import mcp_caller as _mcp_caller
from qai_utils import s3_export as _s3_export


def _sha_head(raw: str) -> str:
    """토큰을 로그에 남길 때 쓰는 8자리 지문.

    ⚠️ 원문을 절대 로그에 쓰지 않는다 — 로그를 볼 수 있는 사람이 곧 그 링크를
       쓸 수 있게 된다. 발급(감사 테이블)과 수령(이 로그)을 잇는 상관키로는
       해시 앞 8자면 충분하다.
    """
    import hashlib
    return hashlib.sha256((raw or "").encode("utf-8")).hexdigest()[:8]


# ── 다운로드 링크의 사람용 얼굴 ───────────────────────────────────────────────
#
# 이 링크는 **사람이 브라우저에서 누른다.** 그런데 FastAPI 의 HTTPException 은
# `{"detail": "..."}` 를 그대로 띄우므로, 실패하면 탭에 날것의 JSON 이 남는다.
#
# 성공 응답은 302 그대로 둔다 — 그래야 브라우저가 다운로드 후 탭을 닫아 준다
# (download_by_token 끝의 경고 참고). 실패 응답만 Accept 헤더로 갈라 사람에게는
# 문장을, 프로그램에는 기존 JSON 을 준다.

_PAGE_CSS = (
    "body{margin:0;min-height:100vh;display:flex;align-items:center;"
    "justify-content:center;background:#f6f7f9;color:#1a1a1a;"
    "font:15px/1.6 system-ui,-apple-system,'Malgun Gothic',sans-serif}"
    "@media(prefers-color-scheme:dark){body{background:#17181a;color:#e8e8e8}"
    ".card{background:#212327!important;border-color:#33363b!important}}"
    ".card{background:#fff;border:1px solid #e3e5e8;border-radius:12px;"
    "padding:28px 32px;max-width:420px;margin:16px;text-align:center}"
    "h1{margin:0 0 8px;font-size:17px;font-weight:600}"
    "p{margin:0;font-size:14px;opacity:.75}"
    ".sub{margin-top:14px;font-size:13px;opacity:.55}"
)


def _download_fail(html: bool, status: int, detail: str, friendly: str = ""):
    """실패 응답 — 사람에겐 문장, 프로그램에겐 JSON."""
    if not html:
        raise HTTPException(status_code=status, detail=detail)
    return HTMLResponse(
        "<!doctype html><html lang=ko><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>받을 수 없습니다</title><style>{_PAGE_CSS}</style>"
        "<div class=card><h1>파일을 받을 수 없습니다</h1>"
        f"<p>{html_escape(friendly or detail)}</p>"
        "<p class=sub>이 창은 닫으셔도 됩니다.</p></div></html>",
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )

_MCP_PATHS = ("/mcp", "/mcp-sql")


@app.middleware("http")
async def _mcp_access_control(request, call_next):
    path = request.url.path
    if not path.startswith(_MCP_PATHS):
        return await call_next(request)

    client_host = request.client.host if request.client else None
    allowed, reason = _mcp_auth.decide(
        client_host=client_host,
        headers=request.headers,
    )
    if not allowed:
        # 거부는 **반드시** 남긴다 — 게이트웨이가 루프백이 아닌 경로로 붙는
        # 배포라면 이 줄이 유일한 단서다(셸이 없어 확인할 방법이 없다).
        print(f"[mcp-auth] 거부 path={path} host={client_host!r} 이유={reason}",
              flush=True)
        # ⚠️ 401 이 아니라 403 이다. MCP 클라이언트는 401 을 받으면 규격대로
        #    OAuth 협상을 시작한다(/.well-known/oauth-authorization-server 탐색).
        #    우리는 OAuth 를 안 쓰므로 그 경로는 404 로 끝나고, 사용자에게는
        #    "토큰이 틀렸다" 대신 이런 게 보인다(실측):
        #        HTTP 404: Invalid OAuth error response: SyntaxError: ...
        #    403 은 "협상할 것 없이 거부" 라 클라이언트가 우리 메시지를 그대로
        #    보여준다.
        return JSONResponse(status_code=403,
                            content={"error": "forbidden", "reason": reason})

    # 판정 결과를 툴 함수까지 나른다 — 툴은 자기를 누가 불렀는지 알아야 한다.
    # (외부 호출에만 download_url 을 싣고, 감사 이력에 호출자를 남긴다.
    #  자세한 이유는 qai_utils/mcp_caller.py 의 docstring)
    # 인자로 흘리지 않는 이유: 툴 시그니처에 넣으면 fastmcp 가 그걸 LLM 스키마에
    # 노출해 **모델이 자기 신원을 채워 넣을 수 있게** 된다.
    _tok = _mcp_caller.set_caller(_mcp_caller.from_decision(reason))
    try:
        return await call_next(request)
    finally:
        _mcp_caller.reset_caller(_tok)


print(f"[mcp-auth] {'켜짐' if _mcp_auth.auth_enabled() else '꺼짐(QAI_MCP_AUTH)'} — "
      f"통과 호스트: {sorted(_mcp_auth.trusted_hosts())}", flush=True)

# SQL 세부 진행(fine) 수신 라우터.
# (게이트웨이 플러그인 → POST /internal/hermes/progress → stream_agent 가 병합)
from hermes_bridge.fine_progress import router as _fine_progress_router
app.include_router(_fine_progress_router)

# 코드 격리(bubblewrap) 가능 여부를 기동 시 한 줄 남긴다.
# 운영 반영이 git → CI/CD 뿐이라 Pod 에서 스크립트를 못 돌리므로, 로그와
# GET /api/diag/sandbox 두 경로로 결과를 볼 수 있게 한다. 실패해도 기동을
# 막지 않는다 — 지금은 execute_code 를 켜지 않은 상태라 진단 정보일 뿐이다.
try:
    from qai_utils.sandbox_probe import one_line as _sandbox_one_line
    print(_sandbox_one_line(), flush=True)
except Exception as _e:
    print(f"[sandbox] 진단 실패(무시): {_e!r}", flush=True)

# MCP 엔드포인트 → POST /mcp (게이트웨이 config 의 mcp_servers.qai.url 과 일치).
# mount 가 아니라 라우트 병합을 쓴다 — mount 하면 POST /mcp 가 307 리다이렉트가 되고
# Hermes 클라이언트가 이를 따라가지 않아 연결이 실패한다(자세한 내용: mcp_server.attach_routes).
from mcp_server import (attach_routes as _attach_mcp, MCP_PATH as _MCP_PATH,
                        MCP_SQL_PATH as _MCP_SQL_PATH, MCP_RAG_PATH as _MCP_RAG_PATH,
                        MCP_HERMES_PATH as _MCP_HERMES_PATH)
if _mcp_server is None and _mcp_sql_server is None and _mcp_rag_server is None:
    print("[MCP] ⚠️ 서버 없음 — /mcp, /mcp-sql, /mcp-rag 라우트 없음. 게이트웨이는 기동 시 "
          "한 번만 접속을 시도하므로, 이 상태로 게이트웨이를 띄우면 품질 툴이 통째로 빠진다.",
          flush=True)
for _srv, _path in ((_mcp_server, _MCP_PATH), (_mcp_sql_server, _MCP_SQL_PATH),
                    (_mcp_rag_server, _MCP_RAG_PATH), (_mcp_hermes_server, _MCP_HERMES_PATH)):
    if _srv is None:
        continue
    if _attach_mcp(app, _srv):
        # 실제로 등록된 경로를 그대로 찍는다 — 404 가 날 때 경로/등록 여부를 바로 판별.
        _paths = sorted({getattr(r, "path", "?") for r in app.router.routes
                         if str(getattr(r, "path", "")).startswith(_path)})
        print(f"[MCP] 라우트 등록됨: {_paths}  (게이트웨이 url 은 …{_path} 이어야 함)",
              flush=True)
    else:
        print(f"[MCP] ⚠️ 라우트 등록 실패 — {_path} 는 404, 게이트웨이가 툴을 못 찾는다.",
              flush=True)

load_dotenv()

SSO_LOGIN_URL = os.getenv("SSO_LOGIN_URL", "")
SSO_VERIFY_URL = os.getenv("SSO_VERIFY_URL", "")


# SSO 재검증 시간 제한(초). 로그인 콜백(sso_callback)과 같은 값이다.
SSO_VERIFY_TIMEOUT = 5


def _verify_sso_token(sso_token: str) -> tuple[Optional[str], str]:
    """SSO 토큰 재검증. (permission, reason) — permission 은 "Y" / "N" / None.

    None 은 **답을 못 들었다**는 뜻이다(연결 실패·시간 초과·5xx·JSON 이 아닌 응답).
    "권한 없음"(N)과 다르다 — 호출부(/api/me)가 둘을 다르게 다룬다.

    ⚠️ 시간 제한이 꼭 있어야 한다. 예전엔 없어서, SSO 서버나 사내 프록시가 잠깐 응답을
       안 주면 이 요청이 **영원히** 기다렸다. /api/me 는 동기(def) 엔드포인트라 FastAPI
       작업 스레드(기본 40개)를 하나씩 물고 있는데, 페이지를 열 때마다 하나씩 더 묶여
       40개가 다 차면 동기 엔드포인트 전부(/api/config 포함)가 멈췄다. 화면은 "로그인
       중입니다..." 만 무한히 돌고, MCP(비동기·별도 스레드)는 멀쩡해서 서버가 살아 있는
       것처럼 보였다. 붙잡힌 요청은 끝나지 않으므로 SSO 가 금방 돌아와도 **재시작 전까지**
       풀리지 않았고, 프로세스는 살아 있어 Docker 재시작 정책에도 안 걸렸다.
    """
    query_dict = {"token": sso_token}
    json_data = json.dumps(query_dict)
    api_url = SSO_VERIFY_URL + f"?{urlencode(query_dict)}"
    try:
        resp = requests.post(
            api_url,
            headers={'Content-Type': 'application/json'},
            data=json_data,
            timeout=SSO_VERIFY_TIMEOUT,
            verify=False  # 운영 시 True
        )
    except requests.exceptions.RequestException as exc:
        return None, f"검증 서버 연결 실패: {type(exc).__name__}: {exc}"
    if resp.status_code >= 500:
        return None, f"검증 서버 오류: HTTP {resp.status_code}"
    try:
        result = resp.json()
    except ValueError:
        # 사내 프록시가 JSON 대신 차단 안내 HTML 을 돌려준 적이 있다 — SSO 의 답이 아니다.
        return None, f"검증 서버 응답이 JSON 이 아님: HTTP {resp.status_code} {resp.text[:80]!r}"
    if not isinstance(result, dict):
        return None, f"검증 서버 응답 형식이 다름: {type(result).__name__}"
    # 토큰은 로그에 남기지 않는다(그 자체로 로그인 수단이다). 응답은 사용자 정보뿐이라 남긴다.
    print(f"[SSO] 재검증 응답: {result}", flush=True)
    return result.get("permission", "N"), result.get("reason", "알 수 없는 오류")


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
    content: str = ""
    model: Optional[str] = None
    # 입력창에 붙인 이미지 [{name, data_url}] — qai_utils/chat_images.py 가 저장해 Hermes 에 경로로 넘긴다
    images: list[dict] = []
    # 위젯 [화면 내용] {title, url, text, ...} — qai_utils/page_context.py 가 검사해 질문 끝에 붙인다
    page: Optional[dict] = None
    # 위젯 입력칸 채우기 {title, url, fields:[...]} — qai_utils/form_fill.py 가 검사해 질문 끝에 붙인다
    fields: Optional[dict] = None
    # 어디서 물었나 {kind: web|widget, origin} — qai_utils/embed.clean_source
    source: Optional[dict] = None


class ThreadUpdateRequest(BaseModel):
    title: Optional[str] = None
    favorite: Optional[bool] = None


class FeedbackRequest(BaseModel):
    reaction: Optional[str] = None   # "like" | "dislike" | None
    comment: Optional[str] = None


class NoteRequest(BaseModel):
    content: str = ""
    payload: Optional[dict] = None


class ClarifyAnswerRequest(BaseModel):
    answer: str
    clarify_id: Optional[str] = None     # 없으면 이 대화에서 기다리는 질문


def current_user(x_session_token: Optional[str]) -> dict:
    user = get_user_by_session(x_session_token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired session.")
    return user


async def current_user_async(x_session_token: Optional[str]) -> dict:
    """async 라우트용 current_user. DB(pymysql, 동기)를 스레드에서 읽는다 —
    루프에서 바로 부르면 DB 가 느린 동안 다른 사람의 실시간 답변까지 같이 멈춘다."""
    return await asyncio.to_thread(current_user, x_session_token)


def _next_active_thread(user: dict) -> tuple[dict, list]:
    """대화를 지운 뒤 열 대화와 사이드바 목록. 남은 게 없으면 새 대화를 만든다."""
    threads = list_threads(user["id"], days=THREAD_WINDOW_DAYS)
    active = _thread_page(user, threads[0]["id"]) if threads else create_thread(user["id"], **_ui(user))
    return active, list_threads(user["id"], days=THREAD_WINDOW_DAYS)


def _ui(user: dict) -> dict:
    """user dict에서 snapshot용 필드만 추출."""
    return {k: user.get(k) or "" for k in ("username", "loginid", "sabun", "deptname")}


def _thread_page(user: dict, thread_id: str, *, full: bool = False):
    """대화 하나를 **최근 몇 턴만** 실어 보낸다(full 이면 전량).

    메시지의 payload 에는 표 카드와 추론 전문이 들어가고 추론은 길이 제한이 없다.
    답변이 수십 개 쌓인 대화를 열면 화면에 보이는 것은 마지막 몇 턴인데 전송·파싱은
    전량이었다. 잘린 경우 has_more 가 서고, 프론트가 full=1 로 다시 받는다.
    """
    return get_thread(user["id"], thread_id,
                      limit=None if full else THREAD_MESSAGE_LIMIT)


def _threads_truncated(user: dict, shown: list) -> bool:
    """사이드바가 기간 창 때문에 뭔가 숨겼는가 — "이전 대화 더 보기" 를 띄울 근거.

    COUNT 하나뿐이라 값싸다. 예전의 message_count(사용자의 **모든 메시지**를 세던
    조인)와는 비용이 다르다.
    """
    try:
        return count_threads(user["id"]) > len(shown)
    except Exception as e:                                        # noqa: BLE001
        print(f"[threads] 전체 개수 확인 실패(무시): {e!r}", flush=True)
        return False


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


# 빌드 결과(dist) 바로 아래의 아이콘. "/" 와 /assets 만 내주면 브라우저 탭 아이콘이 404 다
# (vite 개발 서버에서만 보였다). 이름을 정해 두고 그 파일만 내준다 — 경로를 받아 열지 않는다.
_ROOT_ICONS = {"favicon.ico": "image/x-icon", "apple-touch-icon.png": "image/png"}


@app.get("/favicon.ico")
@app.get("/apple-touch-icon.png")
def serve_root_icon(request: Request):
    name = request.url.path.lstrip("/")
    path = FRONTEND_DIST_DIR / name
    if name not in _ROOT_ICONS or not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type=_ROOT_ICONS[name])


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# ── 임시 진단 엔드포인트 스위치 ──────────────────────────────────────────────
# /api/diag/* 는 execute_code 격리 도입을 판단하기 위한 **한시적** 경로다.
# 판단이 끝났으므로 **기본값은 닫힘**이다. 필요할 때만 QAI_DIAG=1 로 연다.
#
# 판단 근거와 기본값이 닫힘인 이유는 qai_utils/diag_switch.py 에 적어 두었다.
# (정책을 그쪽에 둔 이유: app_server 는 DB 드라이버까지 끌어오므로 그게 없는
#  환경에서는 import 가 안 된다 — "기본이 닫힘인가" 는 거기서도 시험돼야 한다.)
# 열려면 배포 환경에 ENV QAI_DIAG=1 을 주고 재배포한다.
from qai_utils.diag_switch import diag_enabled as _diag_enabled

_DIAG_ENABLED = _diag_enabled()


def _diag_guard() -> None:
    if not _DIAG_ENABLED:
        raise HTTPException(status_code=404, detail="Not Found")


@app.get("/api/diag/memory")
def diag_memory() -> dict:
    """지금 메모리 상태 — 브라우저로 연다. 셸 없는 운영 파드에서 메모리를 보는 길.

    다른 진단 경로와 달리 QAI_DIAG 없이 열린다 — 수치뿐이라(경로·설정·커널 정보 없음)
    노출돼도 위험이 없고, 메모리가 오를 때 **바로** 봐야 해서 재배포를 기다릴 수 없다.
    5분마다 찍히는 [MEM] 로그와 같은 값이다(_mem_snapshot 참고).
    """
    return _diag_safe("memory", lambda: {**_mem_snapshot(), "malloc_tune": _MALLOC_TUNE})


@app.get("/api/diag/sandbox")
def diag_sandbox(qai_root: Optional[str] = None) -> dict:
    """이 컨테이너에서 코드 격리(bubblewrap)가 가능한지 — execute_code 0단계 게이트.

    운영 반영 경로가 git → CI/CD 뿐이라 Pod 안에서 스크립트를 손으로 못 돌린다
    (kubectl exec/cp 불가). 그래서 같은 검사를 앱이 스스로 하고 결과를 여기로 낸다.
    셸이 있는 환경에서는 scripts/poc_bwrap_isolation.py --precheck 와 같은 결과다.

    핵심은 userns_ok 하나다 — bubblewrap 의 --unshare-user 가 부르는 시스템콜을
    직접 시도한 결과라, false 면 bubblewrap 을 설치해도 소용없다(이미지를
    건드리기 전에 알 수 있다). 나머지 필드는 막혔을 때 운영팀에 전달할 근거다.

    읽기 전용이고 부작용이 없지만 커널·securityContext 정보를 노출하므로,
    격리 도입 여부가 결정되면 이 엔드포인트는 지우는 게 좋다.
    """
    _diag_guard()
    return _diag_safe("sandbox", lambda: _sandbox_collect()(qai_root))


def _sandbox_collect():
    from qai_utils.sandbox_probe import collect
    return collect


def _diag_safe(name: str, fn) -> dict:
    """진단 엔드포인트가 500 을 내지 않게 한다.

    500 은 브라우저에 "Internal Server Error" 일곱 글자만 남기고 끝난다 — 셸이
    없어서 로그도 못 보는 환경에서는 아무것도 알 수 없다는 뜻이다. 진단이
    실패하는 것 자체가 진단 결과이므로, 예외를 잡아 traceback 을 그대로 돌려준다.
    (일반 API 였다면 traceback 노출은 하지 않는다. 이건 임시 진단 경로다.)
    """
    import sys as _sys          # 모듈 상단에 sys 가 없다(traceback 은 있다)
    try:
        return fn()
    except Exception as e:
        traceback.print_exc()
        return {
            "ok": False,
            "error": f"{type(e).__name__}: {e}",
            "traceback": traceback.format_exc().splitlines()[-25:],
            "where": f"/api/diag/{name}",
            "python": _sys.version,
        }


@app.get("/api/diag/sandbox/full")
def diag_sandbox_full(qai_root: Optional[str] = None, scenarios: bool = False,
                      drop_privs: bool = True) -> dict:
    """실제로 bubblewrap 샌드박스를 띄워 격리를 검증한다 — 0단계 2차 검사.

    위 /api/diag/sandbox 는 unshare 한 방(사전점검)이고, 이건 진짜 샌드박스를
    띄워서 QAI 소스 차단·네트워크 차단·환경변수 제거·capability·쓰기 권한 등을
    확인한다. Pod 에 셸이 없어(git → CI/CD 만 가능) 스크립트를 못 돌리므로,
    검증 없이 execute_code 를 켜는 것보다 낫다는 판단으로 진단 경로를 연다.
    scripts/poc_bwrap_isolation.py --full 과 **같은 코드**를 쓴다.

    bwrap 이 없으면 무엇을 설치해야 하는지 알려주고 끝난다(에러가 아니라 결과).
    scenarios=true 를 주면 timeout/프로세스 폭주/출력 상한까지 확인한다(더 느리다).

    drop_privs=false 는 진단용 비교 스위치다. 기본값(true)은 setpriv 로 uid 를
    먼저 떨어뜨리는데 — root 는 RLIMIT_NPROC 을 면제받으므로 그래야 프로세스
    제한이 걸린다 — 그 과정에서 뭔가 깨지면 false 로 돌려 이전 동작과 비교할 수
    있다(재배포 없이 원인을 좁히기 위한 것이다).

    수 초가 걸리고 하위 프로세스를 띄우므로 기동 경로에서는 절대 부르지 않는다.
    **격리 도입 여부가 결정되면 이 엔드포인트는 지운다.**
    """
    _diag_guard()
    def _run():
        from qai_utils.sandbox_check import run_full
        return run_full(qai_root, include_scenarios=scenarios, drop_privs=drop_privs)
    return _diag_safe("sandbox/full", _run)


@app.get("/api/diag/patches")
def diag_patches() -> dict:
    """Hermes 패치가 지금 이 컨테이너에 실제로 걸려 있는가 — 배포 후 합격 판정.

    배포 경로가 git → CI/CD 뿐이라 Pod 안에서 `apply_*.py --verify` 를 손으로
    못 돌린다. 그런데 이 패치들은 site-packages 를 고치는 것이라 pip 재설치·
    이미지 재빌드·Hermes 업그레이드로 **조용히** 사라진다. 사라진 증상이
    "코드 실행이 잘 됨" 이라 눈으로는 안 보인다 — 격리 없이 잘 되는 것이다.

    그래서 앱이 소스를 직접 읽어 확인한다. 게이트웨이와 같은 site-packages 를
    보므로 여기서 읽은 결과가 곧 게이트웨이의 상태다. 부작용이 없고 빠르다
    (Hermes 를 import 하지 않는다 — qai_utils/patch_probe.py 참고).

    배포 직후 이거 하나만 보면 된다:  ok=true 면 격리가 걸린 것이고,
    false 면 problems 에 무엇이 왜 잘못됐는지 한국어로 적혀 있다.
    """
    _diag_guard()
    def _run():
        from qai_utils.patch_probe import collect
        from qai_utils.patch_status import read as _gateway_patches
        out = collect()
        # ⚠️ 종류가 다른 두 패치를 한 화면에 모은다.
        #    static  : site-packages 소스를 고친 것 — 파일을 읽어 확인한다(collect).
        #    runtime : 게이트웨이가 메모리에서 갈아끼운 것 — 프로세스가 달라 여기서
        #              직접 못 본다. 게이트웨이가 적어 둔 파일을 읽는다.
        #    한쪽만 보고 "패치 정상" 이라 판단하면 나머지 절반이 조용히 빠진다.
        out["gateway_runtime"] = _gateway_patches()
        return out
    return _diag_safe("patches", _run)


# 플러그인(게이트웨이 프로세스)이 보내는 생존 신호. 파일시스템이 갈려도 닿는
# 유일한 경로라, "플러그인이 안 떴다" 와 "떴는데 파일이 안 보인다" 를 가른다.
# 프로세스 메모리에만 둔다 — 재시작하면 비는 게 맞다(지금 살아 있는지가 궁금한 것).
_PLUGIN_PINGS: "list[dict]" = []


@app.post("/api/diag/plugin-ping")
async def diag_plugin_ping(request: Request) -> dict:
    """플러그인·기동 스크립트가 보내는 상태 신호 수신.

    ⚠️ 여기만 QAI_DIAG 스위치를 안 탄다. 이유는 방향이 반대라서다 — 이 엔드포인트는
       **받기만 하고 아무것도 내주지 않는다.** 정보 노출이 걱정이라 닫는 것인데,
       내주는 게 없으면 닫을 이유도 없다(읽는 쪽인 /api/diag/reference 는 닫힌다).

       그리고 닫으면 잃는 게 크다. start-gateway.sh 가 격리 실패를 여기로 알리는데,
       404 가 나면 notify 가 조용히 삼킨다(|| true). 셸 없는 서버에서 게이트웨이가
       왜 반쪽으로 떴는지 알 방법이 사라진다 — 진단을 닫으려다 안전망까지 끄는 꼴이다.

       기록은 app_server stdout 에 남으므로 배포 로그에서 보인다.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {"raw": str(body)[:200]}
    from datetime import datetime as _dt
    body["received_at"] = _dt.now().isoformat(timespec="seconds")
    _PLUGIN_PINGS.append(body)
    del _PLUGIN_PINGS[:-50]          # 최근 50개만
    # 게이트웨이 로그는 안 보이고 app_server 로그만 보이는 환경이 있다. 플러그인이
    # 살아 있다는 사실이 **보이는 로그**에 남아야 진단이 된다.
    # start-gateway.sh 도 여기로 기동 결과를 보낸다(셸이 없는 서버에서 게이트웨이가
    # 왜 안 떴는지 알 수 있는 유일한 경로다). 그쪽은 detail 에 사유를 담으므로
    # 그 필드가 로그에서 빠지면 안 된다 — 정작 중요한 한 줄이 그것이다.
    print(f"[plugin-ping] {body.get('event')} pid={body.get('pid')} "
          f"store={body.get('store')} registered={body.get('registered')} "
          f"{body.get('detail') or ''} {body.get('store_error') or ''}".rstrip(), flush=True)
    return {"ok": True}


@app.get("/api/diag/reference")
def diag_reference(limit: int = 200) -> dict:
    """qai-data-reference 플러그인이 실제로 검증을 걸고 있는지 확인한다.

    reference_id 소유권 검증 전체가 pre_tool_call 훅이 session_id 를 받는지에
    달려 있다 — 안 받으면 expected 가 항상 '' 이 되어, LLM 이 다른 세션의
    reference_id 를 넣어도 통과한다. 그 사실은 플러그인 로그에만 남는데 Pod 에
    셸이 없어 볼 수 없으므로(sandbox 진단과 같은 사정) 앱이 읽어서 요약한다.

    ⚠️ 사용자 질문(user_message)과 툴 인자 값은 **싣지 않는다**. 여기서 알아야
       하는 건 "session_id 가 넘어오는가" 라는 구조이지 내용이 아니다.
    """
    _diag_guard()
    def _run():
        from qai_utils.reference_diag import collect
        report = collect(limit)
        # 파일시스템이 갈려도 닿는 신호 — 플러그인이 **로드는 됐는지** 를 가른다.
        report["plugin_pings"] = {
            "count": len(_PLUGIN_PINGS),
            "recent": _PLUGIN_PINGS[-10:],
            "verdict": ("플러그인이 살아 있고 app_server 까지 닿습니다."
                        if _PLUGIN_PINGS else
                        "⚠️ 신호가 하나도 없습니다 — 플러그인이 로드되지 않았거나, "
                        "게이트웨이에서 app_server(QAI_APP_URL)로 못 닿습니다."),
        }
        return report
    return _diag_safe("reference", _run)


@app.get("/api/diag/external-link")
def diag_external_link() -> dict:
    """외부 MCP 클라이언트가 **다운로드 링크를 받을 수 있는 상태인가.**

    외부 에이전트에는 표 카드가 없다 — 링크가 전체 데이터를 받는 유일한 통로다.
    그런데 링크는 조건 네 개가 모두 맞아야 실리고(mcp_server/tools/__init__.py),
    하나라도 빠지면 그냥 안 온다. Pod 에 셸이 없어 환경변수를 직접 볼 수 없으므로
    앱이 대신 읽어 어디가 빠졌는지 알려준다.

    ⚠️ 값은 싣지 않는다 — 있는지 없는지만 본다. 키·토큰이 진단 응답으로 새면 안 된다.
    """
    _diag_guard()

    def _run():
        from qai_utils import s3_export
        base = (os.getenv("QAI_PUBLIC_BASE_URL") or "").strip()
        missing_s3 = s3_export.missing_config()
        auth_on = _mcp_auth.auth_enabled()
        # 이름만 센다 — 토큰 값은 절대 싣지 않는다(service_tokens 는 토큰→이름 맵이다).
        token_names = sorted(_mcp_auth.service_tokens().values())

        blockers = []
        if not auth_on:
            blockers.append(
                "QAI_MCP_AUTH 가 꺼져 있다 — 모든 호출이 auth-disabled 로 판정돼 "
                "외부로 치지 않으므로 링크가 절대 안 나간다")
        elif not token_names:
            blockers.append(
                "등록된 service token 이 없다 — 외부 클라이언트가 external 로 "
                "판정되려면 Authorization: Bearer <등록된 토큰> 으로 붙어야 한다")
        if not base:
            blockers.append("QAI_PUBLIC_BASE_URL 미설정 — 절대 URL 을 만들 수 없다")
        if missing_s3:
            blockers.append(f"S3 설정 누락: {', '.join(missing_s3)}")

        return {
            "ready": not blockers,
            "blockers": blockers,
            "checks": {
                "mcp_auth_enabled": auth_on,
                "service_tokens": len(token_names),
                "public_base_url": bool(base),
                "s3_export_enabled": s3_export.enabled(),
                "s3_missing": missing_s3,
            },
            "note": ("외부 클라이언트가 링크를 받을 수 있는 상태입니다."
                     if not blockers else
                     "위 blockers 를 채우기 전에는 외부 호출에 download_url 이 실리지 "
                     "않습니다. 웹 UI 는 카드의 다운로드 버튼을 쓰므로 영향이 없습니다."),
        }

    return _diag_safe("external-link", _run)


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
    threads = list_threads(user["id"], days=THREAD_WINDOW_DAYS)
    if not threads:
        thread = create_thread(user["id"], **_ui(user))
    else:
        thread = _thread_page(user, threads[0]["id"])

    return {
        "token": token,
        # ⚠️ list_threads 를 다시 부르지 않는다 — 위에서 이미 받아 뒀다.
        #    새 대화를 만든 경우에만 그 하나를 앞에 붙인다.
        "user": user,
        "threads": threads if threads else [thread],
        "active_thread": thread,
    }


@app.post("/api/logout")
def logout(x_session_token: Optional[str] = Header(default=None)) -> dict[str, bool]:
    if x_session_token:
        delete_session(x_session_token)
    return {"ok": True}


@app.get("/api/config")
def get_config() -> dict:
    # 모델 목록·기본값은 models.yaml 에서 — 화면은 이걸 받아 선택 목록을 그린다(빌드 없이 반영).
    from qai_utils import model_registry
    return {"sso_login_url": SSO_LOGIN_URL,
            "models": model_registry.names(),
            "default_model": model_registry.default_model()}


# ── MCP 가이드 (사이드바 [MCP 가이드]) ──────────────────────────────────────────
# 토큰은 프론트 코드가 아니라 서버 .env(QAI_MCP_GUIDE_TOKEN)에서 — 로그인한 사람에게만 준다.
# 자세한 이유·타임아웃 단위는 qai_utils/mcp_guide.py.

@app.get("/api/mcp-guide")
def mcp_guide(request: Request, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """MCP 가이드 내용 — 설정 JSON 에는 **내 개인 토큰**이 들어간다(없으면 자리표시)."""
    user = current_user(x_session_token)
    from qai_store import get_mcp_token
    from qai_utils import mcp_guide as _mg
    mine = get_mcp_token(user["id"])
    base = _mg.public_base(request.headers, str(request.base_url))
    out = _mg.guide(base, (mine or {}).get("token") or "")
    out["my_token"] = mine
    return out


@app.post("/api/mcp-guide/token")
def mcp_guide_issue(request: Request, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """내 MCP 토큰 발급·재발급. 재발급하면 이전 토큰은 즉시 끊긴다."""
    user = current_user(x_session_token)
    from qai_store import issue_mcp_token
    from qai_utils import mcp_guide as _mg
    mine, revoked = issue_mcp_token(user["id"], user.get("loginid") or "")
    for old in revoked:
        _mcp_auth.forget_token(old)          # 1분 기억을 기다리지 않고 바로 끊는다
    print(f"[mcp-auth] 개인 토큰 {'재' if revoked else ''}발급 loginid={user.get('loginid')!r}", flush=True)
    base = _mg.public_base(request.headers, str(request.base_url))
    out = _mg.guide(base, mine["token"])
    out["my_token"] = mine
    return out


@app.get("/api/mcp-guide/setup.ps1")
def mcp_guide_script(request: Request, x_session_token: Optional[str] = Header(default=None)):
    """설정 스크립트 — 내 개인 토큰이 들어간다. 토큰이 없으면 먼저 발급하라고 돌려보낸다."""
    user = current_user(x_session_token)
    from qai_store import get_mcp_token
    from qai_utils import mcp_guide as _mg
    mine = get_mcp_token(user["id"])
    if not mine:
        raise HTTPException(status_code=409, detail="먼저 [내 토큰 발급] 을 눌러 주세요.")
    base = _mg.public_base(request.headers, str(request.base_url))
    return Response(
        content=_mg.setup_script(base, mine["token"]),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{_mg.SCRIPT_NAME}"',
                 "Cache-Control": "no-store"},
    )


@app.post("/api/sso/callback")
def sso_callback(payload: SSOCallbackRequest) -> dict:
    try:
        print(f"[SSO] payload 수신: loginid={payload.loginid}, username={payload.username}")

        # 토큰·검증 응답 원문은 남기지 않는다(토큰은 그 자체로 로그인 수단 — URL 에도 들어 있다).
        query_dict = {"token": payload.token}

        json_data = json.dumps(query_dict, ensure_ascii=False, default=str)
        api_url = SSO_VERIFY_URL + f"?{urlencode(query_dict)}"
        resp = requests.post(
            api_url,
            headers={'Content-Type': 'application/json'},
            data=json_data,
            timeout=5,
            verify=False
        )
        result = resp.json()
        print(f"[SSO] 검증 응답: {result}")      # 사용자 정보만 — 토큰은 들어 있지 않다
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

        threads = list_threads(user["id"], days=THREAD_WINDOW_DAYS)
        thread = _thread_page(user, threads[0]["id"]) if threads else create_thread(user["id"], **_ui(user))
        print("[SSO] 로그인 완료")

        return {
            "token": token,
            "user": user,
            "threads": threads if threads else [thread],   # 위에서 받아 둔 것을 쓴다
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
        if permission is None:
            # 답을 못 들었다 — "권한 없음" 이 아니다. 로그인할 때 이미 검증을 통과한
            # 세션이므로 이번 재검증만 건너뛰고, 다음에 페이지를 열 때 다시 묻는다.
            # 여기서 로그아웃시키면 SSO 가 흔들릴 때마다 페이지를 연 사람이 전부 튕기고,
            # 다시 들어오려 해도 로그인 자체가 SSO 를 거쳐야 해서 못 들어온다.
            # SSO 가 명확히 N 이라고 답한 경우는 아래에서 그대로 로그아웃시킨다.
            print(f"[SSO] 재검증 건너뜀(세션 유지) "
                  f"user={user.get('loginid') or user.get('id')}: {reason}", flush=True)
        elif permission != "Y":
            delete_session(x_session_token)
            raise HTTPException(status_code=403, detail="권한이 없습니다.\n필요 시 eunwooo.lee에게 문의 주세요")

    threads = list_threads(user["id"], days=THREAD_WINDOW_DAYS)
    active_thread = (_thread_page(user, threads[0]["id"]) if threads
                     else create_thread(user["id"], **_ui(user)))
    return {"user": user, "threads": threads if threads else [active_thread],
            "active_thread": active_thread,
            "threads_truncated": _threads_truncated(user, threads)}


# ── 위젯(embed) — 다른 사내 사이트에 WAVE 를 띄운다 ──────────────────────────────
# 구성·허용 사이트·로그인 방식은 qai_utils/embed.py 머리말. 화면은 frontend/src/EmbedApp.jsx,
# 상대 사이트에 넣는 스크립트는 frontend/public/embed.js(빌드하면 dist 바로 아래로 간다).
from qai_utils import embed as _embed  # noqa: E402

_EMBED_SCRIPTS = ("embed.js", "embed-capture.js")


@app.get("/embed")
def serve_embed():
    """팝업 안의 미니 WAVE. 허용 사이트(embed_sites.yaml · QAI_EMBED_ORIGINS) 안에서만 열리게 헤더를 붙인다."""
    index_file = FRONTEND_DIST_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=503, detail="Frontend build not found.")
    return FileResponse(index_file, headers={
        "Content-Security-Policy": _embed.frame_ancestors(),
        "Cache-Control": "no-store",
    })


@app.get("/embed.js")
@app.get("/embed-capture.js")
def serve_embed_script(request: Request):
    """상대 사이트가 불러가는 스크립트. 이름을 정해 두고 그 파일만 내준다."""
    name = request.url.path.lstrip("/")
    path = FRONTEND_DIST_DIR / name
    if name not in _EMBED_SCRIPTS or not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Access-Control-Allow-Origin": "*"})


@app.get("/embed-fill-test.html")
def serve_embed_fill_test():
    """위젯 [입력칸 채우기] 시험용 양식(frontend/public/embed-fill-test.html). WAVE 자기 주소라 허용 목록 없이 열린다."""
    path = FRONTEND_DIST_DIR / "embed-fill-test.html"
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="text/html", headers={"Cache-Control": "no-cache"})


class EmbedSsoRequest(BaseModel):
    """상대 사이트가 넘기는 SSO 정보. 사이트마다 가진 칸이 달라 token 외에는 비어 있어도 받는다
    (아이디가 비면 SSO 검증 응답의 아이디를 쓴다)."""
    token: str
    loginid: str = ""
    username: str = ""
    sabun: str = ""
    deptname: str = ""
    origin: str = ""          # 토큰을 넘긴 상대 사이트 주소(위젯이 postMessage 의 origin 을 그대로 싣는다)


def _sso_verify_result(sso_token: str) -> dict:
    """SSO 검증 응답 원문(dict). 실패하면 HTTPException — 토큰은 남기지 않는다."""
    try:
        resp = requests.post(SSO_VERIFY_URL + f"?{urlencode({'token': sso_token})}",
                             headers={"Content-Type": "application/json"},
                             data=json.dumps({"token": sso_token}), timeout=SSO_VERIFY_TIMEOUT, verify=False)
        result = resp.json()
    except Exception as e:                                        # noqa: BLE001
        print(f"[embed-sso] 검증 실패: {type(e).__name__}", flush=True)
        raise HTTPException(status_code=502, detail="SSO 검증 서버에 닿지 못했습니다. 잠시 뒤 다시 시도해 주세요.")
    return result if isinstance(result, dict) else {}


@app.post("/api/embed/sso")
def embed_sso(payload: EmbedSsoRequest) -> dict:
    """상대 사이트가 이미 가진 SSO 토큰으로 위젯 로그인 — 사용자는 로그인 화면을 안 본다.

    ⚠️ 상대 사이트용으로 발급된 토큰이 우리 SSO 검증을 통과하는지는 SSO 쪽 정책에 달렸다.
       안 통과하면 위젯은 작은 창 로그인으로 넘어간다(EmbedApp).
    ⚠️ SSO 검증 응답에 사용자 아이디가 있으면 넘겨받은 loginid 와 같은지 본다 — 남의 아이디를
       끼워 넣지 못하게. 응답에 아이디가 없으면 기존 로그인(/api/sso/callback)과 같은 수준이다.
    """
    if not _embed.is_allowed(payload.origin):
        print(f"[embed-sso] 허용되지 않은 사이트 origin={payload.origin!r}", flush=True)
        raise HTTPException(status_code=403, detail="WAVE 위젯이 허용되지 않은 사이트입니다(embed_sites.yaml).")
    result = _sso_verify_result(payload.token)
    if result.get("permission", "N") != "Y":
        # 왜 거절됐는지(reason)를 남긴다 — 토큰은 남기지 않는다. 사이트 토큰이 다른 환경(개발/운영)·다른 앱 것이면 여기서 갈린다.
        print(f"[embed-sso] SSO 검증 거절 site={_embed.normalize_origin(payload.origin)} loginid={payload.loginid!r} "
              f"permission={result.get('permission')!r} reason={result.get('reason')!r}", flush=True)
        raise HTTPException(status_code=403, detail="권한이 없습니다.\n필요 시 eunwooo.lee에게 문의 주세요")
    ident = _embed.sso_identity(result)
    if not (payload.loginid or "").strip():
        if not ident:
            raise HTTPException(status_code=400, detail="로그인 아이디를 알 수 없습니다(WAVE_SSO 에 loginid 를 넣어 주세요).")
        payload.loginid = ident
    if ident and ident.lower() != (payload.loginid or "").strip().lower():
        print(f"[embed-sso] 아이디 불일치 sso={ident!r} 넘겨받음={payload.loginid!r}", flush=True)
        raise HTTPException(status_code=403, detail="SSO 토큰의 사용자와 넘겨받은 아이디가 다릅니다.")
    if not ident:
        print("[embed-sso] ⚠️ SSO 검증 응답에 사용자 아이디가 없어 loginid 대조를 건너뜀", flush=True)
    user = upsert_sso_user(loginid=payload.loginid, username=payload.username or payload.loginid,
                           sabun=payload.sabun, deptname=payload.deptname)
    token = create_session(user["id"], sso_token=payload.token)
    print(f"[embed-sso] 위젯 로그인 loginid={payload.loginid!r} site={_embed.normalize_origin(payload.origin)}", flush=True)
    return {"token": token, "user": user}


@app.get("/api/embed/site")
def embed_site(origin: str = ""):
    """위젯이 뜬 사이트의 설정 중 화면이 알아야 할 것 — 지금은 SSO 토큰 키 이름(token_key)뿐.
    키 **이름**만 알려 준다(값은 embed.js 가 사이트에서 읽어 /api/embed/sso 로 보내고, 서버가 SSO 로 검증한다)."""
    # embed.js 도 사이트 페이지에서 바로 부른다(페이지가 뜰 때 미리 — 첫 클릭에 작은 창을 안 열게). 키 이름뿐이라 공개해도 된다.
    key = _embed.token_key_of(origin) if _embed.is_allowed(origin) else ""
    return JSONResponse({"token_key": key}, headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-cache"})


@app.post("/api/embed/login/start")
def embed_login_start() -> dict:
    """작은 창 로그인 1단계 — 일회용 코드. 위젯이 이 주소로 작은 창을 연다."""
    code = _embed.start_login()
    if not code:
        raise HTTPException(status_code=429, detail="로그인 요청이 너무 많습니다. 잠시 뒤 다시 눌러 주세요.")
    return {"code": code, "url": f"/?embed_login={code}", "ttl": _embed.LOGIN_CODE_TTL}


class EmbedLoginComplete(BaseModel):
    code: str
    # 작은 창을 연 쪽(opener)이 "이 코드를 기다리던 위젯" 이라고 대답한 주소 — main.jsx 가 확인해 싣는다.
    # 'self' 는 위젯(iframe, WAVE 주소)이 직접 연 창. 남이 만든 링크로 열린 창은 이 값을 얻지 못한다.
    origin: str = ""


@app.post("/api/embed/login/complete")
def embed_login_complete(req: EmbedLoginComplete, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """작은 창(WAVE 본 화면)에서 로그인이 끝나면 부른다 — 위젯용 세션을 **새로** 만들어 코드에 묶는다."""
    user = current_user(x_session_token)
    if req.origin != "self" and not _embed.is_allowed(req.origin):
        print(f"[embed] 작은 창 로그인 거절 — 위젯이 연 창이 아님 origin={req.origin!r} loginid={user.get('loginid')!r}", flush=True)
        raise HTTPException(status_code=403, detail="위젯에서 연 로그인 창이 아닙니다. 위젯에서 다시 눌러 주세요.")
    token = create_session(user["id"], sso_token=user.get("sso_token"))
    if not _embed.complete_login(req.code, token):
        delete_session(token)
        raise HTTPException(status_code=410, detail="로그인 요청이 만료되었습니다. 위젯에서 다시 눌러 주세요.")
    print(f"[embed] 작은 창 로그인 완료 loginid={user.get('loginid')!r}", flush=True)
    return {"ok": True}


@app.get("/api/embed/login/poll")
def embed_login_poll(code: str = "") -> dict:
    """작은 창 로그인 결과를 위젯이 받아 간다. done 은 한 번만."""
    status, token = _embed.poll_login(code)
    return {"status": status, **({"token": token} if token else {})}


@app.post("/api/threads")
def new_thread(x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    thread = create_thread(user["id"], **_ui(user))
    return {"thread": thread, "threads": list_threads(user["id"], days=THREAD_WINDOW_DAYS)}


@app.get("/api/threads")
def thread_list(x_session_token: Optional[str] = Header(default=None)) -> dict:
    """대화 목록만 — 위젯의 [대화 목록] 이 쓴다(/api/me 처럼 첫 대화를 읽거나 SSO 를 다시 묻지 않는다)."""
    user = current_user(x_session_token)
    return {"threads": list_threads(user["id"], days=THREAD_WINDOW_DAYS)}


@app.get("/api/threads/{thread_id}")
def fetch_thread(
    thread_id: str,
    full: int = 0,
    days: float = -1,
    x_session_token: Optional[str] = Header(default=None),
) -> dict:
    """대화 하나 + 사이드바 목록.

    full=1   이 대화의 메시지를 전량 싣는다("이전 대화 더 보기").
    days=0   사이드바 기간 창을 푼다(전체). 음수면 기본 창.
    """
    user = current_user(x_session_token)
    thread = _thread_page(user, thread_id, full=bool(full))
    if not thread:
        raise HTTPException(status_code=404, detail="Thread not found.")
    window = THREAD_WINDOW_DAYS if days < 0 else days
    threads = list_threads(user["id"], days=window)
    return {"thread": thread, "threads": threads,
            "threads_truncated": _threads_truncated(user, threads)}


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
    return {"thread": thread, "threads": list_threads(user["id"], days=THREAD_WINDOW_DAYS)}


@app.delete("/api/threads/{thread_id}")
async def remove_thread(thread_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    # ⚠️ 로그인·주인 확인이 **먼저**다. 예전엔 확인 전에 실행 중인 답변부터 취소했다 —
    #    토큰 없이도, 남의 대화 id 로도 남의 답변을 멈출 수 있었다.
    user = await current_user_async(x_session_token)
    if not await asyncio.to_thread(thread_owned, user["id"], thread_id):
        raise HTTPException(status_code=404, detail="Thread not found.")
    session_obj = _active_sessions.pop(thread_id, None)
    if session_obj is not None:
        session_obj.cancelled = True              # 늦게 온 답변을 지운 대화에 저장하지 않게
        if session_obj.task and not session_obj.task.done():
            session_obj.task.cancel()
    try:
        from hermes_bridge.fine_progress import cancel_clarifies
        cancel_clarifies(thread_id)               # 답을 기다리던 되묻기도 깨운다
    except Exception:                                             # noqa: BLE001
        pass
    if not await asyncio.to_thread(delete_thread, user["id"], thread_id):
        raise HTTPException(status_code=404, detail="Thread not found.")
    active, threads = await asyncio.to_thread(_next_active_thread, user)
    return {"thread": active, "threads": threads}


# 메시지를 지우면 그 결과의 다운로드 사본(S3)도 지운다 — 응답을 기다리게 하지 않게 뒤에서.
_s3_cleanup_tasks: set = set()


def _forget_s3_copy(result_id: str) -> None:
    try:
        from qai_utils import s3_export
        if not s3_export.enabled():
            return
        task = asyncio.get_running_loop().create_task(
            asyncio.to_thread(s3_export.delete_result_exports, result_id))
        _s3_cleanup_tasks.add(task)
        task.add_done_callback(_s3_cleanup_tasks.discard)
    except Exception as e:                                        # noqa: BLE001
        print(f"[s3] 사본 삭제 예약 실패 result_id={result_id}: {e!r}", flush=True)


@app.delete("/api/threads/{thread_id}/messages/{user_message_id}")
async def remove_message_pair(
    thread_id: str,
    user_message_id: str,
    x_session_token: Optional[str] = Header(default=None),
) -> dict:
    from qai_utils.csv_history import csv_manager

    user = await current_user_async(x_session_token)
    info = await asyncio.to_thread(delete_message_pair, user["id"], thread_id, user_message_id)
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
            _forget_s3_copy(result_id)

    thread = await asyncio.to_thread(get_thread, user["id"], thread_id)
    # If no messages remain, delete the thread entirely
    if thread and not thread.get("messages"):
        await asyncio.to_thread(delete_thread, user["id"], thread_id)
        active, threads = await asyncio.to_thread(_next_active_thread, user)
        return {"thread": None, "threads": threads, "deleted_thread": True, "new_active": active}

    return {"thread": thread, "threads": await asyncio.to_thread(list_threads, user["id"], days=THREAD_WINDOW_DAYS)}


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
        elif event["event"] in ("token", "answer_reset"):
            yield f"data: {json.dumps(event, ensure_ascii=False, cls=_SafeEncoder)}\n\n"
        elif event["event"] == "artifact":
            yield f"data: {json.dumps(event, ensure_ascii=False, cls=_SafeEncoder)}\n\n"
        elif event["event"] == "done":
            final = {
                "event": "done",
                "thread": await asyncio.to_thread(get_thread, user_id, thread_id),
                "threads": await asyncio.to_thread(list_threads, user_id),
            }
            yield f"data: {json.dumps(final, ensure_ascii=False, cls=_SafeEncoder)}\n\n"


_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@app.post("/api/threads/{thread_id}/messages/stream")
async def post_message_stream(
    thread_id: str,
    payload: MessageRequest,
    x_session_token: Optional[str] = Header(default=None),
):
    user = await current_user_async(x_session_token)
    thread = await asyncio.to_thread(get_thread, user["id"], thread_id)
    if not thread:
        raise HTTPException(status_code=404, detail="Thread not found.")

    content = payload.content.strip()
    from qai_utils import page_context as _page_context
    try:
        page_ctx = _page_context.clean(payload.page)
    except _page_context.PageError as e:
        raise HTTPException(status_code=400, detail=str(e))
    from qai_utils import form_fill as _form_fill
    try:
        fields_ctx = _form_fill.clean(payload.fields)
    except _form_fill.FieldsError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not content and not payload.images and not page_ctx:
        raise HTTPException(status_code=400, detail="Message content is required.")
    if not content:
        content = "첨부한 화면을 분석해줘" if page_ctx else "첨부한 이미지를 분석해줘"   # 첨부만 하고 보냈다

    # thread_id 기반 Hermes 세션/MCP 취소·진행 큐는 동시에 한 실행만 안전하게 소유한다.
    # 이전 실행이 stopping 중이면 새 실행으로 덮어쓰지 말고 프론트가 종료를 기다리게 한다.
    existing_session = _active_sessions.get(thread_id)
    if existing_session is not None and not existing_session.done:
        raise HTTPException(status_code=409, detail="Previous response is still stopping.")

    # 붙인 이미지 — 대화 기록에 남기기 **전에** 검사·저장한다(형식·크기가 틀리면 질문도 남기지 않는다).
    image_paths = []
    if payload.images:
        from qai_utils import chat_images as _chat_images
        try:
            image_paths = await asyncio.to_thread(_chat_images.save, thread_id, payload.images)
        except _chat_images.ImageError as e:
            raise HTTPException(status_code=400, detail=str(e))
        print(f"[image] thread={thread_id} {len(image_paths)}장 저장", flush=True)

    history = thread.get("messages", [])
    src = _embed.clean_source(payload.source)
    ui = _ui(user)
    from qai_utils.chat_images import stored_note as _image_stored_note
    await asyncio.to_thread(append_message, thread_id, "user",
                            content + _page_context.stored_note(page_ctx) + _image_stored_note(len(image_paths)),
                            user_id=user["id"], src=src, **ui)
    if page_ctx:
        print(f"[page] thread={thread_id} " + ("변화 없음" if page_ctx.get("unchanged") else
              f"{len(page_ctx['text'])}자 표{page_ctx['tables']} 차트{page_ctx['charts']}"
              + (" 전체(HTML {html}→읽음 {read}→필터 {sent}자)".format(**page_ctx["sizes"]) if page_ctx.get("sizes") else "")), flush=True)
    user_id = user["id"]
    # 안 골랐으면 models.yaml 의 default — SQL(llm_conn.DEFAULT_MODEL_NAME)·화면과 같은 값이다.
    from qai_utils import model_registry as _models
    selected_model = payload.model or _models.default_model()
    # SQL 생성은 MCP 툴 안에서 별도 LLM 을 띄우므로 게이트웨이 세션의 모델 선택이
    # 닿지 않는다. 같은 프로세스이니 thread_id 로 넘겨 준다 — 안 하면 툴이
    # run_sql_agent_graph 의 기본값으로 돌아, UI 에서 무엇을 골라도 SQL 은 늘
    # 같은 모델을 쓴다(qai_utils/model_handoff.py 참고).
    try:
        from qai_utils.model_handoff import set_model as _set_turn_model
        _set_turn_model(thread_id, selected_model)
    except Exception:
        pass                     # 넘기기 실패가 대화를 막으면 안 된다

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

    # 입력창 `/` 명령 — `/스킬명` 은 스킬 본문을 붙여, `/개인스킬생성` 은 초안 지시로 풀어 Hermes 에
    # 보낸다(qai_utils/slash_skills.py). 대화 기록에는 위에서 저장한 원문이 남는다.
    agent_content = content
    if content.startswith("/"):
        try:
            from qai_utils.slash_skills import expand as _expand_slash
            agent_content, _slash = await asyncio.to_thread(_expand_slash, content, user_id, thread_id=thread_id,
                                                             site=src["site_origin"])
            print(f"[slash] thread={thread_id} {_slash}", flush=True)
            # 이 대화에서 쓴 스킬로 적어 둔다 — `/개인스킬수정` 이 이름 없이 고칠 스킬을 찾는다.
            if _slash and _slash.get("kind") in ("personal", "public"):
                from qai_store import record_skill_use as _record_skill_use
                await asyncio.to_thread(_record_skill_use, thread_id, user_id, _slash["kind"],
                                        _slash.get("name") or "", _slash.get("skill_id") or "",
                                        opened_by="user")
        except Exception as _e:                                   # noqa: BLE001
            print(f"[slash] 풀기 생략: {_e!r}", flush=True)
    agent_content += _page_context.agent_note(page_ctx)
    agent_content += _form_fill.agent_note(fields_ctx)
    if image_paths:
        from qai_utils.chat_images import agent_note as _image_agent_note
        agent_content += _image_agent_note(image_paths)

    async def producer():
        try:
            async for event in stream_agent(agent_content, model=selected_model, history=history, thread_id=thread_id):
                # 정지 이후 게이트웨이에서 늦게 도착한 stage/token/done 은 모두 폐기한다.
                if stream_session.cancelled:
                    break
                if event["event"] == "stage":
                    stream_session.put(event)
                elif event["event"] == "reasoning":
                    stream_session.put(event)
                elif event["event"] in ("token", "answer_reset"):
                    # answer_reset 은 token 처럼 버퍼링하지 않는다(재접속 replay 대상 아님) —
                    # 옮겨진 말은 reasoning 으로 이미 replay 되고, 지난 reset 을 다시 틀면
                    # 재접속 전부터 보이던 현재 답변까지 지운다.
                    stream_session.put(event)
                elif event["event"] == "artifact":
                    stream_session.put(event)
                elif event["event"] == "done":
                    answer = event.get("answer", "") or "분석 완료"
                    agent_payload = event.get("payload") or {}
                    if stream_session.interrupted:
                        # 끼어들기로 멈췄다. Hermes 는 최종 답 없이 턴을 닫으므로 본문이
                        # "분석 완료" 폴백이거나, Hermes 의 영어 중단 안내문("Operation
                        # interrupted: waiting for model response (13.0s elapsed)." 등 —
                        # 대기·재시도·오류 처리 중 어디서 멈췄느냐에 따라 문구가 다르다)이다.
                        # 둘 다 사용자에게 뜻이 없으니 한국어 안내로 바꾼다. 중간까지 실제로
                        # 답한 글이 있으면 그건 그대로 둔다.
                        _a = answer.strip()
                        if _a == "분석 완료" or _a.startswith("Operation interrupted"):
                            answer = INTERRUPTED_ANSWER
                            agent_payload = {**agent_payload, "insights": [INTERRUPTED_ANSWER]}
                        agent_payload = {**agent_payload, "interrupted": True, "status": {
                            **(agent_payload.get("status") or {}),
                            "label": f"{BRAND} · 중단됨", "detail": "새 질문으로 이어갑니다"}}
                    if not agent_payload.get("status"):
                        agent_payload = {**agent_payload, "status": {"label": f"{BRAND} · 응답", "detail": answer}}
                    # 응답시간(질문→완료)을 상태줄 detail 에 붙인다 → 프론트가 "detail · model" 로
                    # 렌더하므로 "…응답 · 3.2s · GaussO4.1" 형태로 보인다.
                    elapsed = round(_time.monotonic() - _t0, 1)
                    status = agent_payload.get("status")
                    if isinstance(status, dict):
                        base = (status.get("detail") or "").strip()
                        status["detail"] = f"{base} · {elapsed}s" if base else f"{elapsed}s"
                        status["latency_ms"] = elapsed
                    await asyncio.to_thread(append_message, thread_id, "assistant", answer, agent_payload,
                                            user_id=user_id, src=src, **ui)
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
            err_payload = {"status": {"label": f"{BRAND} · Error", "detail": str(exc)}}
            await asyncio.to_thread(append_message, thread_id, "assistant", error_msg, err_payload,
                                    user_id=user_id, src=src, **ui)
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
    user = await current_user_async(x_session_token)
    stream_session = _active_sessions.get(thread_id)
    if not stream_session:
        return JSONResponse({"streaming": False})

    return StreamingResponse(
        _sse_from_session(stream_session, user["id"], thread_id),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


async def _halt_run(thread_id: str, *, keep_partial: bool) -> dict:
    """실행 중인 답변을 멈춘다. 정지 버튼(keep_partial=False)과 끼어들기(True)가 같이 쓴다.

    둘 다 Hermes 에는 같은 interrupt 다 — 중간까지 한 일은 Hermes 세션 기록에 남아 다음
    질문이 이어받는다(CLI 의 끼어들기와 같다). 다른 건 우리 쪽 저장뿐이다: 정지는 중간
    답변을 버리고, 끼어들기는 "중단됨" 으로 남긴다."""
    session_obj = _active_sessions.get(thread_id)
    if session_obj is not None:
        if keep_partial:
            # 끼어들기 — 중간 답변을 "중단됨" 으로 남긴다(producer 의 done 처리 참고).
            session_obj.interrupted = True
        else:
            # producer 가 자연 종료되더라도 늦은 답변을 DB 에 저장하지 않게 먼저 표시한다.
            session_obj.cancelled = True

    # 답을 기다리는 되묻기(clarify)가 있으면 먼저 깨운다 — 에이전트 스레드가 답을 기다리며
    # 멈춰 있으면 정지 신호를 못 본다(hermes_bridge/fine_progress.py "되묻기").
    try:
        from hermes_bridge.fine_progress import cancel_clarifies
        cancel_clarifies(thread_id, "interrupted" if keep_partial else "cancelled")
    except Exception as _e:
        print(f"[cancel] 되묻기 정리 실패(무시): {_e!r}", flush=True)

    # (MCP 경로) 이 프로세스 안에서 도는 MCP 툴에 취소를 알린다. 정지 요청과 툴이 같은
    # 프로세스라 이벤트 하나면 끝난다 — 게이트웨이 몽키패치·HTTP 왕복이 필요 없다.
    # MCP 를 안 쓰는 구성이면 아무 효과 없이 지나간다(설정 분기 불필요).
    if _mcp_server is not None:
        try:
            from mcp_server import _cancel as _mcp_cancel
            _mcp_cancel.signal(thread_id)
        except Exception as _e:
            print(f"[cancel] MCP 취소 신호 실패(무시): {_e!r}", flush=True)

    # 게이트웨이 실행도 실제로 멈춘다(SSE 만 끊으면 LLM 재시도가 계속 돈다).
    # thread_id == Hermes session_id 이므로 표준 정지 API 를 그 값으로 부른다.
    #   POST /v1/runs/{session_id}/stop → _handle_stop_run 이 agent.interrupt().
    # (게이트웨이의 session_interrupt_patch 가 session_id 키로 에이전트를 등록해 둬야 동작.
    #  미적용/이미 종료면 404 → 무시.)
    #
    # ⚠️ 한계: interrupt 는 에이전트 대화 루프를 '스텝 사이'에서 멈춘다. 이미 실행 중인
    #    Tool(예: SQL sql_agent_graph, executor 스레드에서 동기 실행)은 못 죽이므로 그 Tool 은
    #    끝까지 돌고 '그 다음'에 에이전트가 멈춘다(추가 LLM 호출/재시도 없이 종료).
    try:
        import httpx
        from hermes_bridge.hermes_session_agent import GATEWAY_TRUST_ENV, HERMES_API_URL, _headers
        async with httpx.AsyncClient(timeout=5.0, trust_env=GATEWAY_TRUST_ENV) as _c:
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


@app.post("/api/threads/{thread_id}/cancel")
async def cancel_thread_stream(
    thread_id: str,
    x_session_token: Optional[str] = Header(default=None),
):
    await current_user_async(x_session_token)
    return await _halt_run(thread_id, keep_partial=False)


@app.post("/api/threads/{thread_id}/interrupt")
async def interrupt_thread_stream(
    thread_id: str,
    x_session_token: Optional[str] = Header(default=None),
):
    """실행 중에 새 질문을 보냈을 때 — 지금 실행을 멈추고 중간 답변을 "중단됨" 으로 남긴다.

    화면은 이게 끝난 뒤(stopped) 새 질문을 보낸다. 아직 멈추는 중이면(stopped=False)
    /messages/streaming 이 false 가 될 때까지 기다렸다 보낸다(정지 버튼과 같다)."""
    user = await current_user_async(x_session_token)
    if not await asyncio.to_thread(get_thread, user["id"], thread_id):
        raise HTTPException(status_code=404, detail="Thread not found.")
    return await _halt_run(thread_id, keep_partial=True)


@app.post("/api/threads/{thread_id}/clarify")
async def answer_clarify(
    thread_id: str,
    body: ClarifyAnswerRequest,
    x_session_token: Optional[str] = Header(default=None),
):
    """되묻기(clarify) 질문에 답한다. 카드의 선택지를 누르거나, 질문이 떠 있을 때 입력창에
    친 말이 여기로 온다. 기다리던 에이전트가 이 답을 받아 같은 실행을 이어간다.

    ⚠️ async 여야 한다. 대기 슬롯의 asyncio.Event·화면 큐를 깨우는데, 일반 def 는 FastAPI 가
       스레드풀에서 돌려 다른 스레드에서 깨우게 된다 — 루프가 못 알아채 답이 늦게 닿는다."""
    user = await current_user_async(x_session_token)
    if not await asyncio.to_thread(get_thread, user["id"], thread_id):
        raise HTTPException(status_code=404, detail="Thread not found.")
    answer = (body.answer or "").strip()
    if not answer:
        raise HTTPException(status_code=400, detail="답변이 비어 있습니다.")
    from hermes_bridge.fine_progress import pending_clarify, resolve_clarify
    cid = body.clarify_id
    if not cid:
        slot = pending_clarify(thread_id)
        if slot is None:
            raise HTTPException(status_code=409, detail="답을 기다리는 질문이 없습니다.")
        cid = slot["card"]["id"]
    status = resolve_clarify(thread_id, cid, answer)
    if status == "missing":
        raise HTTPException(status_code=404, detail="질문을 찾을 수 없습니다(이미 끝났을 수 있습니다).")
    if status != "answered":
        raise HTTPException(status_code=409, detail=f"이미 끝난 질문입니다({status}).")
    return {"ok": True, "clarify_id": cid}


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
        "threads": list_threads(user["id"], days=THREAD_WINDOW_DAYS),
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

# 화면으로 보내는 셀 하나의 최대 글자 수. 셀에 회의록 전문이 든 표(실측: MRB 회의록 —
# "회의 내용" 한 칸이 2~5MB)는 미리보기 몇 행만으로 브라우저가 수십 MB 를 받아 멈췄다.
# 화면은 긴 셀을 접어 보이고(App.jsx CellValue), 전문은 엑셀/CSV·결과 파일에 그대로 있다.
# 검색·필터·정렬은 자르기 **전** 원본으로 한다(/rows).
PREVIEW_CELL_MAX_CHARS = int(os.environ.get("QAI_PREVIEW_CELL_CHARS", "20000"))


def _preview_rows(records: list) -> list:
    from qai_utils.common import _clip_rows
    return _clip_rows(records, PREVIEW_CELL_MAX_CHARS)[0]

# result_id -> (meta_tabs, [DataFrame per tab]). 상한(크기·유휴)이 있다 —
# 예전 dict 는 지우는 코드가 없어 메모리가 계단식으로 올라 내려오지 않았다
# (qai_utils/result_cache.py 머리말). _diag_monitor 가 주기적으로 sweep 한다.
from qai_utils.result_cache import ResultCache as _ResultCache  # noqa: E402

_RESULT_CACHE = _ResultCache()


def _result_path(result_id: str) -> Path:
    if not _RESULT_ID_RE.fullmatch(result_id) or ".." in result_id:
        raise HTTPException(status_code=400, detail="Invalid result_id")
    path = RESULT_DIR / f"{result_id}.json"

    if not path.exists():
        raise HTTPException(status_code=404, detail="Result not found")
    return path


from qai_utils.common import load_result_head as _load_result_head


def _read_tabs(path: Path) -> list:
    # 통째로 읽기엔 큰 결과는 읽기 **전에** 거절한다(qai_utils.common.result_load_block).
    from qai_utils.common import result_load_block
    msg = result_load_block(path.stem)
    if msg:
        raise HTTPException(status_code=413, detail=msg)
    return json.loads(path.read_text(encoding="utf-8")).get("tabs", [])


def _load_cached(result_id: str, path: Path) -> tuple[list, list]:
    """tabs(메타: title/columns만) + tab별 DataFrame을 캐싱해서 반환."""

    def _load() -> tuple[list, list]:
        raw_tabs = _read_tabs(path)
        dfs = [pd.DataFrame(t.get("rows", [])) for t in raw_tabs]
        meta_tabs = [
            {"title": t.get("title"), "columns": t.get("columns", [])}
            for t in raw_tabs
        ]
        return meta_tabs, dfs

    return _RESULT_CACHE.get_or_load(result_id, path.stat().st_mtime, _load)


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


class RagImagesRequest(BaseModel):
    names: list[str] = []


@app.post("/api/rag-images")
def rag_image_urls(req: RagImagesRequest, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """근거 페이지 이미지 파일명들 → 화면 표시용 presigned 주소들(qai_utils/rag_images.py).

    이미지는 서버가 받지 않는다 — 주소만 만들어 주고 브라우저가 S3 에서 직접 받는다.
    <img> 는 X-Session-Token 헤더를 못 보내서, 화면이 이 API 로 주소를 먼저 받아 간다.
    주소는 짧게 살고(QAI_RAG_IMAGE_URL_TTL, 기본 600초) 대화 기록에 저장하지 않는다 —
    뷰어를 열 때마다 새로 받는다.
    """
    current_user(x_session_token)
    from qai_utils import rag_images, s3_export

    if not s3_export.enabled():
        raise HTTPException(status_code=503, detail="이미지 저장소(S3) 설정이 없습니다: "
                                                    + ", ".join(s3_export.missing_config()))
    names = [n for n in dict.fromkeys(str(x or "").strip() for x in (req.names or [])) if n][:200]
    urls: dict[str, str] = {}
    rejected: list[str] = []
    for name in names:
        if not rag_images.is_safe(name):
            rejected.append(name)
            continue
        urls[name] = s3_export.presign_get(rag_images.image_key(name),
                                           content_type=rag_images.content_type(name))
    return {"urls": urls, "rejected": rejected}


class PastedTableRequest(BaseModel):
    text: str = ""


@app.post("/api/pasted-tables")
async def create_pasted_table(req: PastedTableRequest, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """입력창에 붙여넣은 엑셀 표(탭 구분)를 결과 파일로 저장한다(qai_utils/pasted_table.py).

    질문 글에는 표식 한 줄만 실리고, 에이전트는 이 result_id 를 ref 로 받아 툴·execute_code 로 읽는다.
    저장이 무겁다(행마다 dict) — 스레드에서 돈다.
    """
    user = await current_user_async(x_session_token)
    from qai_utils import pasted_table as _paste
    try:
        saved = await asyncio.to_thread(_paste.save_pasted_table, req.text,
                                        user_id=user["id"], loginid=user.get("loginid") or "")
    except _paste.PasteError as e:
        raise HTTPException(status_code=400, detail=str(e))
    print(f"[paste] 표 저장 user={user.get('loginid')} result_id={saved['result_id']} "
          f"{saved['rows']:,}행 × {saved['cols']}열", flush=True)
    return saved


@app.get("/api/result/{result_id}")
def get_result(result_id: str, x_session_token: Optional[str] = Header(default=None)):
    """탭별 메타데이터 + 상위 N건 미리보기만 반환 (전체 rows는 /rows 페이지네이션 API로 조회)."""
    current_user(x_session_token)
    path = _result_path(result_id)

    # 미리보기는 앞부분 파일만 읽는다(qai_utils.common "큰 결과가 서버 전체를 멈추지
    # 않게"). 예전엔 카드 하나 띄울 때마다 전체 JSON 을 파싱했고, 그동안 GIL 이 잡혀
    # **서버 전체가** 수 초씩 멈췄다 — 다른 버튼이 하나도 안 듣던 원인이다. 전체를
    # DataFrame 으로 캐시에 넣지도 않는다 — 표 탐색기(/rows)를 열 때만 올린다.
    head = _load_result_head(result_id)
    if head is not None:
        tabs = []
        for t in head:
            df = pd.DataFrame(t.get("rows") or [])
            tabs.append({
                "title":      t.get("title"),
                "columns":    t.get("columns", []),
                "rows":       _preview_rows(df.iloc[:PREVIEW_LIMIT].to_dict(orient="records")) if not df.empty else [],
                "total_rows": int(t.get("total_rows") or len(df)),
            })
        return JSONResponse(_json_safe({"tabs": tabs}))

    # 앞부분 파일이 없는 예전 결과 — 전체를 읽는다(예전과 같다).
    meta_tabs, dfs = _load_cached(result_id, path)

    tabs = []
    for meta, df in zip(meta_tabs, dfs):
        preview = _preview_rows(df.iloc[:PREVIEW_LIMIT].to_dict(orient="records")) if not df.empty else []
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
    rows = _preview_rows(page_df.to_dict(orient="records")) if not page_df.empty else []

    return JSONResponse(_json_safe({"rows": rows, "total": total, "page": page, "page_size": page_size}))


@app.get("/api/body/{body_id}")
def get_stored_body(body_id: str, x_session_token: Optional[str] = Header(default=None)):
    """저장된 레포트·메일 본문 HTML. 대화 기록에는 본문 대신 body_id 만 남기므로
    (qai_store.slim_payload_for_storage) 새로고침한 화면은 여기서 불러온다.

    본인 대화에서 만든 본문만 준다 — 본문은 사내 데이터다. 만든 대화를 기록하지 못한
    본문(thread_id 없음)은 로그인만 확인한다(표 결과 /api/result 와 같은 수준).
    404 = 보관기간이 지나 지워졌다(retention 이 qai_result 와 함께 정리한다)."""
    user = current_user(x_session_token)
    from qai_utils.mail_store import body_thread, body_title, load_body
    from qai_store import get_thread_owner

    try:
        html = load_body(body_id)
        thread_id = body_thread(body_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="잘못된 본문 id 입니다.")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="보관기간이 지나 본문이 삭제됐습니다.")

    if thread_id:
        owner = get_thread_owner(thread_id)
        if owner and str(owner.get("user_id") or "") != str(user["id"]):
            raise HTTPException(status_code=403, detail="본인 대화의 본문만 볼 수 있습니다.")

    return JSONResponse({"body_id": body_id, "title": body_title(body_id), "html": html})


# ── 스킬북 ────────────────────────────────────────────────────────────────────
#
# 공용 스킬(SKILL.md, 모두에게 보임)은 **읽기만**, 개인 스킬(DB, 본인만)은 보기·고치기·
# 지우기. 개인 스킬을 처음 만드는 길은 대화뿐이다 — 에이전트가 personal_skill_propose 로
# 초안 카드를 띄우고, 사용자가 카드에서 [저장] 을 누르면 아래 drafts/{id}/save 가 받는다.
#
# ⚠️ 모든 개인 스킬 경로는 **세션 사용자의 user_id 로만** 찾는다(qai_store 함수가 거른다).
#    남의 id 는 404 다 — 403 으로 구분하면 남의 스킬이 있는지 떠볼 수 있다.

class SkillBody(BaseModel):
    name: str
    description: str
    body: str
    folder: Optional[str] = None     # 스킬북 정리용 폴더("" = 폴더 없음). 안 보내면 그대로


class SkillDraftSave(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    body: Optional[str] = None
    site_only: bool = True           # 위젯에서 만든 새 스킬은 기본이 그 사이트 전용(웹에서 만들면 무시)


class SkillScope(BaseModel):
    site_only: bool


class SkillReviseRequest(BaseModel):
    instruction: str
    model: Optional[str] = None      # 화면에서 고른 대화 모델 — 그걸로 고친다
    # 화면에서 아직 저장 안 한 편집본을 고치게 할 때. 없으면 저장된 내용을 고친다.
    name: Optional[str] = None
    description: Optional[str] = None
    body: Optional[str] = None


def _skill_error(e: Exception):
    from qai_store import SkillValidationError
    if isinstance(e, SkillValidationError):
        raise HTTPException(status_code=400, detail=str(e))
    raise e


@app.get("/api/skills")
def skillbook_list(site_origin: str = "", x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import PERSONAL_SKILL_LIMIT, list_personal_skills, list_skill_folders, skill_usable
    from qai_utils.skillbook import list_public_categories, list_public_skills
    from qai_store import my_shares
    from qai_utils.slash_skills import COMMANDS as _slash_commands
    # usable — 지금 있는 곳에서 쓸 수 있나(위젯은 자기 사이트를 실어 부른다). 스킬북은 전부 보이고
    # 입력창 `/` 목록만 이 값으로 거른다.
    return {"public": [{**s, "usable": _embed.site_matches(s["sites"], site_origin),
                        "site_names": [_embed.site_label(x) for x in s["sites"]]} for s in list_public_skills()],
            "public_categories": list_public_categories(),
            "commands": _slash_commands,          # 입력창 `/` 목록 맨 위(qai_utils/slash_skills.py)
            "personal": [{**s, "usable": skill_usable(s, site_origin)} for s in list_personal_skills(user["id"])],
            "my_shares": my_shares(user["id"]),
            "personal_folders": list_skill_folders(user["id"]),
            "personal_limit": PERSONAL_SKILL_LIMIT}


@app.get("/api/skills/public/{name}")
def skillbook_public(name: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    current_user(x_session_token)
    from qai_utils.skillbook import get_public_skill
    skill = get_public_skill(name)
    if skill is None:
        raise HTTPException(status_code=404, detail="공용 스킬을 찾을 수 없습니다.")
    return {"skill": {**skill, "site_names": [_embed.site_label(x) for x in skill["sites"]]}}


@app.get("/api/skills/personal/{skill_id}")
def skillbook_personal(skill_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import get_personal_skill
    skill = get_personal_skill(user["id"], skill_id)
    if skill is None:
        raise HTTPException(status_code=404, detail="스킬을 찾을 수 없습니다.")
    return {"skill": skill}


class VocImage(BaseModel):
    name: str = ""
    data_url: str


class VocRequest(BaseModel):
    type: str
    title: str = ""
    text: str
    anonymous: bool = False
    images: list[VocImage] = []
    client: str = ""            # 브라우저·화면 크기(UI 오류 확인용, 개인정보 없음)


@app.post("/api/voc")
def send_voc(payload: VocRequest, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """VOC 를 관리자에게 메일로 바로 보낸다 — qai_utils/voc.py.

    ⚠️ 아무것도 저장하지 않는다(익명 약속). 익명이면 발신자도 본인 계정이 아니라 첫 번째
       관리자 계정이다 — 본인 계정으로 보내면 메일 발신자에 이름이 찍힌다.
    """
    user = current_user(x_session_token)
    import tempfile
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from pathlib import Path as _Path

    from qai_utils import voc as _voc
    from qai_utils.knox_mail_api import _build_recipients, send_mail

    voc_type = str(payload.type or "").strip()
    title = " ".join(str(payload.title or "").split())
    text = str(payload.text or "").strip()
    try:
        if voc_type not in _voc.VOC_TYPES:
            raise _voc.VocError("유형을 골라 주세요.")
        if not title:
            raise _voc.VocError("제목을 적어 주세요.")
        if len(title) > _voc.MAX_TITLE:
            raise _voc.VocError(f"제목은 {_voc.MAX_TITLE}자까지 쓸 수 있습니다.")
        if not text:
            raise _voc.VocError("내용을 적어 주세요.")
        if len(text) > _voc.MAX_TEXT:
            raise _voc.VocError(f"내용은 {_voc.MAX_TEXT:,}자까지 쓸 수 있습니다.")
        images = _voc.decode_images([i.model_dump() if hasattr(i, "model_dump") else i.dict()
                                     for i in payload.images])
        _voc.check_interval(str(user["id"]))
    except _voc.VocError as e:
        raise HTTPException(status_code=400, detail=str(e))

    to = _voc.admins()
    if payload.anonymous:
        sender_email = to[0]
        sender_id = sender_email.split("@", 1)[0]
        sender_label = None
    else:
        sender_id = str(user.get("loginid") or "").strip()
        if not sender_id:
            raise HTTPException(status_code=400,
                                detail="로그인 계정에 Knox 아이디가 없어 내 이름으로 보낼 수 없습니다. 익명으로 보내 주세요.")
        sender_email = f"{sender_id}@samsung.com"
        dept = str(user.get("deptname") or "").strip()
        sender_label = f"{user.get('username') or sender_id} ({sender_id}{' · ' + dept if dept else ''})"

    sent_at = _dt.now(_tz(_td(hours=9))).strftime("%Y-%m-%d %H:%M")
    subject, body = _voc.build_mail(voc_type=voc_type, title=title, text=text, sender=sender_label, sent_at=sent_at,
                                    image_names=[n for n, _ in images], client=payload.client)
    try:
        with tempfile.TemporaryDirectory(prefix="qai_voc_") as tmp:
            paths = []
            for name, data in images:
                f = _Path(tmp) / name
                f.write_bytes(data)
                paths.append(str(f))
            result = send_mail(subject=subject, contents=body, recipients=_build_recipients(to),
                               user_id=sender_id, sender_email=sender_email, content_type="HTML",
                               attachments=paths or None)
    except Exception as e:                                        # noqa: BLE001
        print(f"[voc] 발송 실패 {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"VOC 를 보내지 못했습니다. 잠시 후 다시 시도해 주세요. ({e})")
    if str(result.get("result", "")).lower() != "success":
        print(f"[voc] 발송 거절 {result}", flush=True)
        raise HTTPException(status_code=502,
                            detail=f"VOC 를 보내지 못했습니다: {result.get('error_message') or result.get('result')}")
    _voc.mark_sent(str(user["id"]))
    # 누가 보냈는지는 로그에도 남기지 않는다(익명 약속) — 유형·첨부 수만.
    print(f"[voc] 발송 완료 type={voc_type} 이미지={len(images)}장 익명={payload.anonymous}", flush=True)
    return {"ok": True}


@app.post("/api/skills/personal")
def skillbook_create(payload: SkillBody, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """스킬북에서 직접 쓴 새 스킬. 이름 중복·개수 한도는 create_personal_skill 이 막는다."""
    user = current_user(x_session_token)
    from qai_store import create_personal_skill
    try:
        skill = create_personal_skill(user["id"], name=payload.name, description=payload.description,
                                      body=payload.body, loginid=user.get("loginid") or "",
                                      folder=payload.folder or "")
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    return {"skill": skill}


@app.put("/api/skills/personal/{skill_id}")
def skillbook_update(skill_id: str, payload: SkillBody,
                     x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import update_personal_skill
    try:
        skill = update_personal_skill(user["id"], skill_id, name=payload.name,
                                      description=payload.description, body=payload.body,
                                      folder=payload.folder)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    if skill is None:
        raise HTTPException(status_code=404, detail="스킬을 찾을 수 없습니다.")
    return {"skill": skill}


@app.patch("/api/skills/personal/{skill_id}/scope")
def skillbook_scope(skill_id: str, payload: SkillScope,
                    x_session_token: Optional[str] = Header(default=None)) -> dict:
    """적용 범위 변경 — 만든 사이트 전용 / 전체."""
    user = current_user(x_session_token)
    from qai_store import set_skill_site_only
    try:
        skill = set_skill_site_only(user["id"], skill_id, payload.site_only)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    if skill is None:
        raise HTTPException(status_code=404, detail="스킬을 찾을 수 없습니다.")
    return {"skill": skill}


@app.delete("/api/skills/personal/{skill_id}")
def skillbook_delete(skill_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import delete_personal_skill
    if not delete_personal_skill(user["id"], skill_id):
        raise HTTPException(status_code=404, detail="스킬을 찾을 수 없습니다.")
    return {"ok": True}


@app.post("/api/skills/personal/{skill_id}/revise")
async def skillbook_revise(skill_id: str, payload: SkillReviseRequest,
                           x_session_token: Optional[str] = Header(default=None)) -> dict:
    """AI 로 수정 — 고친 **초안만** 돌려준다. 저장은 화면이 PUT 으로 한다."""
    user = await current_user_async(x_session_token)
    instruction = (payload.instruction or "").strip()
    if not instruction:
        raise HTTPException(status_code=400, detail="무엇을 고칠지 적어 주세요.")
    if len(instruction) > 2000:
        raise HTTPException(status_code=400, detail="요청은 2,000자 이하로 적어 주세요.")
    from qai_store import get_personal_skill
    saved = await asyncio.to_thread(get_personal_skill, user["id"], skill_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="스킬을 찾을 수 없습니다.")
    current = {k: (getattr(payload, k) if getattr(payload, k) is not None else saved[k])
               for k in ("name", "description", "body")}
    from qai_utils.skillbook import revise_skill
    try:
        draft = await revise_skill(current, instruction, model=payload.model)
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return {"draft": draft}


class SkillFolderRequest(BaseModel):
    path: str = ""                   # 만들 폴더 / 옮길 곳("" = 분류 없음)
    new_path: Optional[str] = None   # 이름 바꾸기


@app.post("/api/skills/folders")
def skillbook_folder_create(payload: SkillFolderRequest,
                            x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import create_skill_folder, list_skill_folders
    try:
        create_skill_folder(user["id"], payload.path)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    return {"folders": list_skill_folders(user["id"])}


@app.patch("/api/skills/folders")
def skillbook_folder_rename(payload: SkillFolderRequest,
                            x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import list_personal_skills, list_skill_folders, rename_skill_folder
    try:
        rename_skill_folder(user["id"], payload.path, payload.new_path or "")
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    return {"folders": list_skill_folders(user["id"]), "personal": list_personal_skills(user["id"])}


@app.delete("/api/skills/folders")
def skillbook_folder_delete(path: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """폴더만 지운다 — 안의 스킬은 위 폴더로 옮겨진다(지워지지 않는다)."""
    user = current_user(x_session_token)
    from qai_store import delete_skill_folder, list_personal_skills, list_skill_folders
    try:
        moved = delete_skill_folder(user["id"], path)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    return {"moved": moved, "folders": list_skill_folders(user["id"]),
            "personal": list_personal_skills(user["id"])}


@app.patch("/api/skills/personal/{skill_id}/folder")
def skillbook_move(skill_id: str, payload: SkillFolderRequest,
                   x_session_token: Optional[str] = Header(default=None)) -> dict:
    """끌어다 놓기 — 스킬 하나를 폴더로 옮긴다("" = 분류 없음)."""
    user = current_user(x_session_token)
    from qai_store import move_personal_skill
    try:
        skill = move_personal_skill(user["id"], skill_id, payload.path)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    if skill is None:
        raise HTTPException(status_code=404, detail="스킬을 찾을 수 없습니다.")
    return {"skill": skill}


# ── 스킬 공유 ────────────────────────────────────────────────────────────────
#
# 공유본은 사본이다(qai_store 의 '스킬 공유' 참고). 고치기·취소는 공유한 사람만, 가져오기·
# 좋아요는 그 외 누구나. 작성자는 실명(이름·부서) 또는 닉네임 — 닉네임이어도 DB 에는
# 실제 계정이 남는다(응답에는 안 나간다).

class SkillShareRequest(BaseModel):
    skill_id: str
    nickname: Optional[str] = None   # 주면 실명 대신 이 닉네임으로 보인다


class SkillNicknameRequest(BaseModel):
    nickname: str


@app.get("/api/skills/shared")
def shared_list(sort: str = "likes", x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import get_skill_nickname, list_shared_skills, my_shares
    return {"shared": list_shared_skills(user["id"], sort=sort),
            "my_shares": my_shares(user["id"]),
            "my_nickname": get_skill_nickname(user["id"])}


@app.get("/api/skills/shared/{shared_id}")
def shared_get(shared_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import get_shared_skill
    got = get_shared_skill(user["id"], shared_id)
    if got is None:
        raise HTTPException(status_code=404, detail="공유된 스킬을 찾을 수 없습니다(공유가 취소됐을 수 있습니다).")
    return {"skill": got}


@app.post("/api/skills/shared")
def shared_create(payload: SkillShareRequest, x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import share_personal_skill
    try:
        got = share_personal_skill(user["id"], payload.skill_id,
                                   author_name=user.get("username") or user.get("loginid") or "",
                                   author_dept=user.get("deptname") or "",
                                   loginid=user.get("loginid") or "",
                                   nickname=payload.nickname)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    return {"skill": got}


@app.put("/api/skills/shared/{shared_id}")
def shared_refresh(shared_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """공유본 업데이트 — 원본(내 스킬)의 지금 내용으로."""
    user = current_user(x_session_token)
    from qai_store import refresh_shared_skill
    try:
        got = refresh_shared_skill(user["id"], shared_id)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    if got is None:
        raise HTTPException(status_code=404, detail="내가 공유한 스킬이 아닙니다.")
    return {"skill": got}


@app.delete("/api/skills/shared/{shared_id}")
def shared_delete(shared_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import unshare_skill
    if not unshare_skill(user["id"], shared_id):
        raise HTTPException(status_code=404, detail="내가 공유한 스킬이 아닙니다.")
    return {"ok": True}


class SharedImportRequest(BaseModel):
    as_copy: bool = False       # 이미 가져온 사본이 있어도 하나 더 받는다


@app.post("/api/skills/shared/{shared_id}/import")
def shared_import(shared_id: str, req: Optional[SharedImportRequest] = None,
                  x_session_token: Optional[str] = Header(default=None)) -> dict:
    """내 스킬로 가져오기 — 사본이 생긴다(원작자가 고쳐도 내 사본은 안 바뀐다).
    이미 가져왔으면 막는다 — as_copy=true 일 때만 사본을 하나 더 만든다."""
    user = current_user(x_session_token)
    from qai_store import import_shared_skill
    try:
        got = import_shared_skill(user["id"], shared_id, loginid=user.get("loginid") or "",
                                  as_copy=bool(req and req.as_copy))
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    if got is None:
        raise HTTPException(status_code=404, detail="공유된 스킬을 찾을 수 없습니다.")
    return {"skill": got}


@app.post("/api/skills/shared/{shared_id}/sync")
def shared_sync(shared_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """가져온 내 사본을 공유본 최신 내용으로 — 설명·본문만 바뀌고 내가 바꾼 이름은 그대로."""
    user = current_user(x_session_token)
    from qai_store import sync_imported_skill
    try:
        got = sync_imported_skill(user["id"], shared_id)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    if got is None:
        raise HTTPException(status_code=404, detail="가져온 사본이나 공유된 스킬을 찾을 수 없습니다.")
    return {"skill": got}


@app.post("/api/skills/shared/{shared_id}/like")
def shared_like(shared_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """좋아요 누르기/취소 — 계정당 한 번."""
    user = current_user(x_session_token)
    from qai_store import toggle_shared_like
    try:
        got = toggle_shared_like(user["id"], shared_id)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    if got is None:
        raise HTTPException(status_code=404, detail="공유된 스킬을 찾을 수 없습니다.")
    return got


@app.get("/api/skills/shared/{shared_id}/download")
def shared_download(shared_id: str, x_session_token: Optional[str] = Header(default=None)):
    """SKILL.md 로 내려받기 — 관리자가 공용 스킬로 넣을 때 쓴다."""
    user = current_user(x_session_token)
    from urllib.parse import quote

    from qai_store import get_shared_skill, shared_skill_markdown
    got = get_shared_skill(user["id"], shared_id)
    if got is None:
        raise HTTPException(status_code=404, detail="공유된 스킬을 찾을 수 없습니다.")
    fname = _re.sub(r'[\\/:*?"<>|\s]+', "_", got["name"]).strip("_") or "skill"
    return Response(
        content=shared_skill_markdown(got).encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=\"SKILL.md\"; "
                                        f"filename*=UTF-8''{quote(fname + '_SKILL.md')}"},
    )


@app.put("/api/skills/nickname")
def skill_nickname(payload: SkillNicknameRequest, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """공유 닉네임 바꾸기 — 닉네임으로 올린 공유본의 작성자 표시도 함께 바뀐다."""
    user = current_user(x_session_token)
    from qai_store import set_skill_nickname
    try:
        nick = set_skill_nickname(user["id"], payload.nickname)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    return {"nickname": nick}


@app.get("/api/skills/drafts/{draft_id}")
def skillbook_draft(draft_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    """대화 속 초안 카드가 새로고침 뒤에도 상태(저장됨·취소됨)를 되찾게 한다."""
    user = current_user(x_session_token)
    from qai_store import get_personal_skill, get_skill_draft
    draft = get_skill_draft(user["id"], draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="초안을 찾을 수 없습니다.")
    # 저장한 뒤 다시 열어도 카드가 적용 범위를 맞게 보이도록 지금 값을 함께 준다.
    saved = get_personal_skill(user["id"], draft["saved_skill_id"] or "")
    return {"draft": {**{k: draft[k] for k in ("id", "status", "saved_skill_id", "skill_id", "name")},
                      "site_only": bool(saved and saved["site_only"])}}


@app.post("/api/skills/drafts/{draft_id}/save")
def skillbook_draft_save(draft_id: str, payload: SkillDraftSave,
                         x_session_token: Optional[str] = Header(default=None)) -> dict:
    """대화 속 초안 카드의 [저장]. **스킬이 만들어지는 유일한 길**이다(사람이 누른다)."""
    user = current_user(x_session_token)
    from qai_store import decide_skill_draft
    try:
        got = decide_skill_draft(user["id"], draft_id, save=True, loginid=user.get("loginid") or "",
                                 name=payload.name, description=payload.description, body=payload.body,
                                 site_only=payload.site_only)
    except Exception as e:                                        # noqa: BLE001
        _skill_error(e)
    if got is None:
        raise HTTPException(status_code=404, detail="초안을 찾을 수 없습니다.")
    if got["already"] and got["draft"]["status"] != "saved":
        raise HTTPException(status_code=409, detail="이미 취소한 초안입니다.")
    return {"skill": got["skill"], "status": got["draft"]["status"]}


@app.post("/api/skills/drafts/{draft_id}/discard")
def skillbook_draft_discard(draft_id: str, x_session_token: Optional[str] = Header(default=None)) -> dict:
    user = current_user(x_session_token)
    from qai_store import decide_skill_draft
    got = decide_skill_draft(user["id"], draft_id, save=False)
    if got is None:
        raise HTTPException(status_code=404, detail="초안을 찾을 수 없습니다.")
    return {"status": got["draft"]["status"]}


@app.get("/api/mail/{pending_id}")
def get_pending_mail(pending_id: str, x_session_token: Optional[str] = Header(default=None)):
    """발송 대기 건의 현재 상태. 새로고침 후에도 카드가 상태를 되찾게 한다."""
    user = current_user(x_session_token)
    from qai_utils.mail_store import is_expired, load_pending

    try:
        record = load_pending(pending_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="발송 대기 건을 찾을 수 없습니다.")

    if str(record.get("user_id") or "") != str(user["id"]):
        raise HTTPException(status_code=403, detail="본인이 준비한 메일만 볼 수 있습니다.")

    return JSONResponse({
        "pending_id": record.get("id"),
        "status": record.get("status"),
        "expired": is_expired(record) and record.get("status") == "pending",
        "subject": record.get("subject"),
        "sent_at": record.get("sent_at"),
        "mail_id": record.get("mail_id"),
        "error": record.get("error"),
    })


@app.post("/api/mail/{pending_id}/send")
def send_pending_mail(pending_id: str, x_session_token: Optional[str] = Header(default=None)):
    """준비된 메일을 **실제로** 발송한다. 여기가 유일한 발송 경로다.

    왜 툴이 아니라 여기인가
    ───────────────────────────────────────────────────────────────────────────
    메일 발송은 되돌릴 수 없다. MCP 툴에 confirm 인자를 두면 그 값을 채우는 건
    LLM 이라, 사용자가 확인했다는 보장이 없다. 이 경로는 **브라우저의 세션 토큰**을
    요구하므로 사람이 눌렀다는 사실이 인증으로 증명된다.

    ⚠️ 발신자는 저장된 값이 아니라 **지금 세션의 사용자**에서 다시 만든다.
       준비 단계에서 적어 둔 loginid 를 그대로 쓰면, 그 값이 어떤 경로로든 잘못
       들어갔을 때 남의 이름으로 나간다. 믿는 값을 한 겹 더 줄인다.
    """
    user = current_user(x_session_token)

    from qai_utils.mail_store import (
        claim_pending, is_expired, load_pending, release_pending, update_pending,
    )

    try:
        record = load_pending(pending_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="발송 대기 건을 찾을 수 없습니다.")

    # 소유자 확인 — 남이 준비한 메일을 누를 수 없다.
    if str(record.get("user_id") or "") != str(user["id"]):
        raise HTTPException(status_code=403, detail="본인이 준비한 메일만 보낼 수 있습니다.")

    # 이미 보낸 건 다시 보내지 않는다(두 번 눌림·새로고침 대비).
    if record.get("status") == "sent":
        return JSONResponse({
            "result": "already_sent",
            "mail_id": record.get("mail_id", ""),
            "sent_at": record.get("sent_at", ""),
        })

    if is_expired(record):
        update_pending(pending_id, status="expired")
        raise HTTPException(
            status_code=410,
            detail="준비한 지 오래되어 만료됐습니다. 메일을 다시 준비해 주세요.",
        )

    loginid = str(user.get("loginid") or "").strip()
    if not loginid:
        raise HTTPException(
            status_code=400,
            detail="로그인 계정에 Knox 아이디가 없어 발신자를 정할 수 없습니다.",
        )

    # ── 지금은 본인에게만 보낸다 ───────────────────────────────────────────
    # 준비 단계(qai_prepare_mail)에서 이미 본인으로 고정하지만, 여기서 **다시**
    # 본다. 대기 파일은 디스크에 있고 이 검사는 발송 직전이라, 예전 버전이 만든
    # 건이나 파일이 손대진 경우까지 여기서 걸린다. 제한을 풀 때는 준비 쪽과 이
    # 블록을 **함께** 푼다(한쪽만 풀면 준비는 되는데 여기서 막힌다).
    own = f"{loginid}@samsung.com".lower()
    others = sorted({
        str(r.get("emailAddress") or "").strip()
        for r in (record.get("recipients") or [])
        if str(r.get("emailAddress") or "").strip().lower() != own
    })
    if others or not record.get("recipients"):
        print(f"[mail] 본인 외 수신자 거절 pending={pending_id} 대상={others}", flush=True)
        raise HTTPException(
            status_code=403,
            detail="지금은 로그인한 본인에게만 보낼 수 있습니다"
                   + (f" (본인 외: {', '.join(others[:3])})" if others else ""),
        )

    # ⚠️ 여기부터는 **한 번만** 지나갈 수 있다. 위의 status 검사만으로는 탭 두 개가
    #    거의 동시에 누를 때 둘 다 통과한다(검사와 발송 사이에 틈이 있다).
    if not claim_pending(pending_id):
        raise HTTPException(
            status_code=409,
            detail="이미 발송이 진행 중입니다. 잠시 후 상태를 확인해 주세요.",
        )

    import tempfile
    from pathlib import Path as _Path

    from qai_utils.excel import NoTablesError, build_xlsx_file
    from qai_utils.mail_store import body_as_attachment, body_attachment_name, load_body

    try:
        body_html = load_body(str(record.get("body_id") or ""))
    except (FileNotFoundError, ValueError):
        # 발송 전이라 아무것도 안 나갔다 — 권리를 돌려줘 다시 시도할 수 있게 한다.
        release_pending(pending_id)
        raise HTTPException(status_code=404, detail="메일 본문을 찾을 수 없습니다.")

    # 첨부는 발송 직전에 만들고, 끝나면 지운다. 사내 데이터가 임시 파일로 남지
    # 않게 TemporaryDirectory 안에서만 존재한다(Knox 클라이언트가 경로를 받는다).
    try:
        with tempfile.TemporaryDirectory(prefix="qai_mail_") as tmp:
            # 본문 HTML 은 **항상** 첫 첨부로도 붙인다(mail_store "본문을 첨부로도
            # 붙이기"). 대기 건에 이름이 없으면(이 기능 이전에 준비된 건) 제목에서
            # 만든다 — 예전 건도 똑같이 붙어 나간다.
            body_name = str((record.get("body_attachment") or {}).get("filename") or "") \
                or body_attachment_name(str(record.get("subject") or ""))
            body_file = _Path(tmp) / _Path(body_name).name
            body_file.write_bytes(body_as_attachment(body_html, title=str(record.get("subject") or "")))
            paths: list[str] = [str(body_file)]
            # 본문과 별도로 붙이는 HTML 파일(대시보드 등) — 변환 없이 그대로.
            # 준비 단계(qai_prepare_mail)에서 이 대화 것인지·크기를 이미 확인했다.
            for att in record.get("html_attachments") or []:
                try:
                    html_doc = load_body(str(att.get("body_id") or ""))
                except (FileNotFoundError, ValueError):
                    raise HTTPException(
                        status_code=404,
                        detail=f"첨부할 HTML 을 찾을 수 없습니다: {att.get('filename') or att.get('body_id')}",
                    )
                html_name = _Path(str(att.get("filename") or "첨부.html")).name
                html_file = _Path(tmp) / html_name
                html_file.write_bytes(body_as_attachment(html_doc, title=_Path(html_name).stem))
                paths.append(str(html_file))
            for att in record.get("attachments") or []:
                rid = str(att.get("result_id") or "")
                src = _result_path(rid)                     # 형식 검증 + 존재 확인
                out = _Path(tmp) / str(att.get("filename") or f"{rid}.xlsx")
                # 화면 다운로드와 같은 경로 — 별도 프로세스에서 만든다(서버가 안 버벅인다).
                try:
                    build_xlsx_file([(rid, src)], out)
                except NoTablesError:
                    raise HTTPException(
                        status_code=409,
                        detail=f"첨부할 표가 비었습니다: {att.get('filename') or rid}",
                    )
                except Exception as e:                       # noqa: BLE001
                    # 아직 아무것도 안 보냈다 — HTTPException 으로 올려 발송 권리를 돌려준다.
                    raise HTTPException(status_code=500,
                                        detail=f"첨부 엑셀을 만들지 못했습니다({rid}): {e}")
                paths.append(str(out))

            from qai_utils.knox_mail_api import send_mail

            result = send_mail(
                subject=str(record.get("subject") or ""),
                contents=body_html,
                recipients=list(record.get("recipients") or []),
                user_id=loginid,
                sender_email=f"{loginid}@samsung.com",
                content_type="HTML",
                doc_secu_type=str(record.get("doc_secu_type") or "PERSONAL"),
                attachments=paths,
            )
    except HTTPException:
        # 첨부를 만들다 실패한 경우 — 아직 API 를 부르기 전이다.
        release_pending(pending_id)
        raise
    except (ValueError, FileNotFoundError) as e:
        # send_mail 이 인자를 검증하다 거절했다(제목 길이·수신자 형식 등).
        # HTTP 요청 전이므로 아무것도 안 나갔다 — 권리를 돌려준다.
        release_pending(pending_id)
        update_pending(pending_id, status="failed", error=f"{type(e).__name__}: {e}"[:500])
        print(f"[mail] 발송 전 검증 실패 pending={pending_id} {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=400, detail=f"메일 발송 실패: {e}")
    except Exception as e:
        # ⚠️ 여기서는 권리를 **돌려주지 않는다.** 연결이 끊긴 뒤라 요청이 Knox 에
        #    닿았는지 알 수 없다 — 풀어 주면 다시 눌러서 두 번 나갈 수 있다.
        #    다시 보내야 하면 메일을 새로 준비하는 쪽이 안전하다.
        update_pending(pending_id, status="failed", error=f"{type(e).__name__}: {e}"[:500])
        print(f"[mail] 발송 실패(전송 여부 불명) pending={pending_id} "
              f"{type(e).__name__}: {e}", flush=True)
        raise HTTPException(
            status_code=502,
            detail=f"메일 발송에 실패했습니다. 실제로 발송됐는지 확실하지 않으니 "
                   f"발신함을 확인해 주세요. ({e})",
        )

    if str(result.get("result", "")).lower() != "success":
        # 서버가 **응답으로** 거절했다 — 나가지 않은 것이 확실하므로 재시도를 허용한다.
        release_pending(pending_id)
        update_pending(pending_id, status="failed", error=json.dumps(result, ensure_ascii=False)[:500])
        detail = result.get("error_message") or result.get("result") or "알 수 없는 오류"
        print(f"[mail] 발송 거절 pending={pending_id} {result}", flush=True)
        raise HTTPException(status_code=502, detail=f"메일 발송 실패: {detail}")

    update_pending(
        pending_id,
        status="sent",
        sent_at=utc_now(),
        mail_id=str(result.get("mailId") or ""),
        sent_by=str(user["id"]),
        sender_email=f"{loginid}@samsung.com",
    )
    print(f"[mail] 발송 성공 pending={pending_id} sender={loginid} "
          f"수신 {len(record.get('recipients') or [])}명 "
          f"첨부 {len(record.get('attachments') or []) + 1}개(본문 HTML 포함)", flush=True)

    return JSONResponse({
        "result": "success",
        "mail_id": str(result.get("mailId") or ""),
        "sender": f"{loginid}@samsung.com",
    })


def _xlsx_response(results: list, basename: str, label: str, fmt: str = "auto"):
    """[(result_id, 경로 또는 None)] → 다운로드 응답. **별도 프로세스에서 만든다.**

    fmt="auto"(기본) — 큰 탭(QAI_XLSX_MAX_ROWS, 기본 5만 행 초과)이 없으면 xlsx 하나,
    있으면 xlsx(작은 탭)+CSV(큰 탭) zip. 무엇을 만들었는지에 따라 확장자·형식이 정해진다
    (qai_utils.excel.write_download). basename 은 확장자 없는 파일 이름.

    서버 안에서 만들면 그동안 화면 전체가 버벅였다(qai_utils/excel_worker.py 머리말).
    단계별 시간을 로그로 남긴다 — 줄 서서 기다린 시간(wait)·읽기·엑셀 쓰기.
    """
    import tempfile
    import time as _t
    from fastapi.responses import Response
    from qai_utils.excel import NoTablesError, build_xlsx_file

    # 통째로 읽기엔 큰 결과는 만들기 전에 거절한다 — 변환은 별도 프로세스지만 같은 컨테이너의
    # 메모리를 쓴다(qai_utils.common.result_load_block).
    from qai_utils.common import result_load_block
    for _rid, _p in results:
        _msg = result_load_block(_rid) if _p else None
        if _msg:
            raise HTTPException(status_code=413, detail=_msg)

    t0 = _t.monotonic()
    src_mb = sum(p.stat().st_size for _, p in results if p and p.exists()) / 1048576
    print(f"[excel] {label} 시작 결과 {len(results)}개 · 원본 {src_mb:.1f}MB", flush=True)
    with tempfile.TemporaryDirectory(prefix="qai_xlsx_") as tmp:
        out = Path(tmp) / "out.bin"
        try:
            info = build_xlsx_file(results, out, fmt=fmt)
        except NoTablesError:
            print(f"[excel] {label} — 받을 표 없음 {[r for r, _ in results]}", flush=True)
            raise HTTPException(status_code=404, detail="받을 표가 없습니다(파일이 지워졌거나 비었습니다).")
        except Exception as e:                                     # noqa: BLE001
            print(f"[excel] {label} 실패: {type(e).__name__}: {e}", flush=True)
            raise HTTPException(status_code=500, detail=f"엑셀을 만들지 못했습니다: {e}")
        data = out.read_bytes()
    print(f"[excel] {label} 완료 · {info.get('rows', 0):,}행 · 대기 {info.get('wait_s', 0)}s · "
          f"읽기 {info.get('read_s', 0)}s · 엑셀 {info.get('build_s', 0)}s · "
          f"합계 {_t.monotonic() - t0:.1f}s · 파일 {len(data) / 1048576:.1f}MB", flush=True)
    kind = info.get("kind") or ("zip" if fmt == "csvzip" else "xlsx")
    media = ("application/zip" if kind == "zip"
             else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return Response(
        content=data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{basename}.{kind}"'},
    )


@app.get("/api/result/{result_id}/excel")
def download_excel(result_id: str, x_session_token: Optional[str] = Header(default=None)):
    # ⚠️ 메일 첨부·전체 엑셀과 **같은 경로**(qai_utils.excel.build_xlsx_file)로 만든다.
    #    여러 곳에 같은 변환을 적어 두면 한쪽만 고쳐져 서로 다른 엑셀이 나간다.
    current_user(x_session_token)
    path = _result_path(result_id)
    return _xlsx_response([(result_id, path)], result_id, "카드 엑셀")


@app.get("/api/results/excel")
def download_excel_combined(ids: str = "", fmt: str = "auto",
                            x_session_token: Optional[str] = Header(default=None)):
    """답변 하나의 표 전부를 파일 하나로. ids=쉼표로 구분.

    fmt=auto    (기본) 큰 탭이 없으면 엑셀 하나, 있으면 엑셀+CSV zip — _xlsx_response 참고
    fmt=xlsx    엑셀 하나(카드마다 시트, 맨 앞에 목록)
    fmt=csvzip  zip 하나(탭마다 CSV, 맨 앞에 00_목록.csv) — 화면의 "전체 CSV" 버튼.
                수백만 행 결과는 엑셀로 수 분이 걸리고 시트 한도(104만 행)도 넘는다.
    qai_utils.excel.combine_result_tabs 참고. 개별 다운로드와 같은 경로로 만든다.
    """
    current_user(x_session_token)
    from qai_utils.excel import MAX_COMBINED_RESULTS

    if fmt not in ("auto", "xlsx", "csvzip"):
        raise HTTPException(status_code=400, detail="형식은 auto, xlsx, csvzip 중 하나입니다.")
    wanted: list[str] = []
    for rid in (ids or "").split(","):
        rid = rid.strip()
        if rid and rid not in wanted:
            wanted.append(rid)
    if not wanted:
        raise HTTPException(status_code=400, detail="받을 결과가 없습니다.")
    if len(wanted) > MAX_COMBINED_RESULTS:
        raise HTTPException(status_code=400,
                            detail=f"한 번에 {MAX_COMBINED_RESULTS}개 결과까지 받을 수 있습니다.")
    results = []
    for rid in wanted:
        if not _RESULT_ID_RE.fullmatch(rid) or ".." in rid:
            raise HTTPException(status_code=400, detail="Invalid result_id")
        path = RESULT_DIR / f"{rid}.json"
        results.append((rid, path if path.exists() else None))

    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    stamp = _dt.now(_tz(_td(hours=9))).strftime("%Y%m%d_%H%M")
    return _xlsx_response(results, f"{BRAND}_results_{stamp}", "전체 다운로드", fmt=fmt)


@app.get("/api/download")
def download_by_token(request: Request, t: str = "", fmt: str = ""):
    """토큰으로 결과를 받는다 — 로그인 없이. 밖으로 나가는 유일한 다운로드 경로다.

    왜 경로에 result_id 가 없나
    ───────────────────────────────────────────────────────────────────────────
    `/api/result/{id}/download?t=...` 처럼 두면 "토큰은 맞는데 경로만 바꿔치기"를
    막으려고 양쪽을 대조해야 한다. **무엇을 받을지는 토큰에만 적혀 있다** —
    대조할 것이 없으면 어긋날 일도 없다.

    왜 presigned 를 바로 주지 않고 302 를 거치나
    ───────────────────────────────────────────────────────────────────────────
    presigned 를 그대로 건네면 **수령이 감사에 안 남는다**(우리 서버를 안 지나므로).
    여기를 거치면 누가 언제 받아갔는지가 남고, 폐기도 우리가 쥔다. 대신 바이트는
    S3 에서 직접 나가므로 app_server 는 여전히 부하를 안 받는다.

    ⚠️ sync(`def`)로 둔다. boto3 는 블로킹이라 `async def` 로 두면 이벤트 루프를
       막고, 그러면 같은 프로세스의 MCP 툴 호출이 그동안 멈춘다.
    """
    client_ip = (request.client.host if (request and request.client) else "") or ""
    # 사람이 브라우저로 눌렀는지, 에이전트가 프로그램으로 받아가는지 가른다.
    # 둘에게 같은 것을 주면 한쪽은 반드시 이상해진다 — 사람에게 날것의 JSON 이
    # 보이거나, 에이전트가 HTML 을 받아 파싱에 실패하거나.
    html = "text/html" in (request.headers.get("accept") or "").lower()

    row = claim_download_token(t, client_ip=client_ip)
    if not row:
        # 만료·폐기·횟수초과·오타를 **구분해서 알려주지 않는다** — 구분해 주면
        # 유효한 토큰을 찾는 단서가 된다. 로그에는 남긴다.
        print(f"[download] 거절 ip={client_ip!r} token={_sha_head(t)}", flush=True)
        return _download_fail(html, 403, "유효하지 않거나 만료된 링크입니다.",
                              "링크가 만료됐거나 이미 취소됐습니다. 새로 요청해 주세요.")

    result_id = str(row.get("result_id") or "")
    # 형식은 **권한 경계가 아니다** — 쿼리로 바꿀 수 있게 둔다.
    #
    # ⚠️ 토큰에 적힌 fmt 와 쿼리로 받은 fmt 를 구분한다. 토큰의 값은 **발급할 때
    #    우리가 추측한 것**이지 사용자가 요청한 것이 아니다(발급 시점에는 표가 몇
    #    개인지 모른다). 그걸 근거로 거절하면 사용자는 자기가 고르지도 않은 형식
    #    때문에 막힌다 — 실제로 그렇게 됐다. 기본을 xlsx 로 바꾼 뒤에도 그 전에
    #    발급된 csv 토큰들이 계속 걸렸다.
    #    그래서 추측값일 때는 승격을 허용하고(strict=False), 사용자가 ?fmt= 로
    #    **명시**했을 때만 그대로 지킨다.
    explicit = bool((fmt or "").strip())
    fmt = (fmt or str(row.get("fmt") or "xlsx")).lower()
    # json = 저장된 원본 구조 그대로. 외부 Agent 가 받아 분석하는 형식이다
    # (xlsx 는 사람이 엑셀로 여는 용도 — s3_export._write_json 주석 참고).
    if fmt not in ("csv", "xlsx", "json"):
        return _download_fail(html, 400, "형식은 csv, xlsx, json 중 하나입니다.")
    try:
        target = _s3_export.export_url(result_id, fmt, strict=explicit)
    except FileNotFoundError:
        return _download_fail(html, 404, "결과 파일이 이미 정리됐습니다.",
                              "보관 기간이 지나 원본이 삭제됐습니다. 다시 조회해 주세요.")
    except ValueError as e:
        # 사용자가 ?fmt=csv 를 **명시**했는데 표가 여럿인 경우 등. 고칠 수 있는 오류다.
        return _download_fail(html, 400, str(e))
    except Exception as e:                                        # noqa: BLE001
        print(f"[download] 내보내기 실패 result_id={result_id!r}: {e!r}", flush=True)
        return _download_fail(html, 502, "파일을 준비하지 못했습니다.")

    record_tool_call(
        tool_name="download.redeemed", server="http",
        caller_kind=str(row.get("issued_via") or ""),
        caller_name=str(row.get("issued_to") or ""),
        loginid=str(row.get("issued_to") or ""),
        reference_id=row.get("reference_id"), thread_id=row.get("thread_id"),
        result_id=result_id, status="ok",
        detail=f"fmt={fmt} n={row.get('download_count')} ip={client_ip} "
               f"token={_sha_head(t)}",
    )

    # ⚠️ no-referrer 가 없으면 브라우저가 Referer 헤더에 **우리 URL(=토큰)** 을
    #    실어 S3 로 보낸다. 링크가 상대 로그에 평문으로 남는다.
    #
    # ⚠️ 성공 응답은 **반드시 302 다.** 안내 페이지를 끼우고 싶어지지만 넣으면 안 된다.
    #    지금 브라우저가 다운로드 후 탭을 알아서 닫아 주는 것은 "이 내비게이션이
    #    다운로드로 끝났고 띄울 문서가 없다" 고 판단하기 때문이다. HTML 을 주면
    #    진짜 문서가 렌더되어 탭이 남고, window.close() 는 사용자가 직접 연 탭에는
    #    막혀 있어 닫지도 못한다 — 지금보다 나빠진다.
    #    (실패 응답만 HTML 로 준다. 그쪽은 어차피 탭이 남으므로 날것의 JSON 보다 낫다.)
    return RedirectResponse(url=target, status_code=302,
                            headers={"Referrer-Policy": "no-referrer",
                                     "Cache-Control": "no-store"})
