"""운영 서버만 "로그인 중입니다..." 에서 멈추던 문제 — SSO 재검증이 영원히 기다리지 않는가.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
운영 서버에서 주기적으로 화면이 "로그인 중입니다..." 만 무한히 돌았고, 재시작하면
살아났다. 그동안 MCP 는 멀쩡했다.

/api/me 가 페이지를 열 때마다 SSO 서버에 재검증을 묻는데, 그 요청에 **시간 제한이
없었다.** SSO 나 사내 프록시가 잠깐 답을 안 주면 요청이 영원히 기다리며 FastAPI 작업
스레드(기본 40개)를 하나씩 물었고, 40개가 다 차면 동기 엔드포인트 전부(/api/config
포함)가 멈췄다. MCP 는 비동기·별도 스레드라 멀쩡했고, 프로세스가 살아 있어 Docker
재시작 정책에도 안 걸렸다. 붙잡힌 요청은 끝나지 않으므로 SSO 가 금방 돌아와도
재시작 전까지 풀리지 않았다. 로컬에서 안 났던 건 혼자 써서 40개까지 안 쌓이고,
사내 프록시를 거치지 않기 때문이다.

여기서 확인하는 것
    · 답을 안 주는 서버에서 정해진 시간 안에 포기하는가   ← 이게 멈춤의 원인이었다
    · "모른다"(연결 실패·시간 초과·프록시 차단 HTML·5xx)와
      "권한 없음"(SSO 가 N 이라고 답함)을 구분하는가
    · 모르면 세션을 유지하고 로그를 남기는가              ← 단체 로그아웃을 막는다
    · 권한 없음이면 예전처럼 로그아웃시키는가              ← 보안은 그대로
    · 레포 어디에도 시간 제한 없는 외부 HTTP 호출이 없는가 ← 같은 사고의 재발 방지

app_server 는 SQLAlchemy 등을 끌어와 이 환경에서 import 할 수 없으므로, 해당 함수의
**소스 그대로**를 떼어 내 실행한다(고친 코드와 시험하는 코드가 같다).

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_sso_reverify.py
"""

from __future__ import annotations

import ast
import http.server
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

REPO_ROOT = Path(__file__).resolve().parents[1]
APP = REPO_ROOT / "app_server.py"


def _extract(names: set[str], extra: dict) -> dict:
    """app_server.py 에서 이름이 맞는 함수·상수만 떼어 실행한다."""
    tree = ast.parse(APP.read_text(encoding="utf-8"))
    keep = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            node.decorator_list = []
            keep.append(node)
        elif isinstance(node, ast.Assign) and any(getattr(t, "id", "") in names for t in node.targets):
            keep.append(node)
    # print 는 이 함수들 안에서만 갈아 끼운다. redirect_stdout 은 **프로세스 전체**의
    # 출력을 바꿔서, 멈춘 스레드 안에서 쓰면 다른 테스트의 결과 줄까지 삼킨다.
    printed: list[str] = []
    ns = {"print": lambda *a, **k: printed.append(" ".join(str(x) for x in a)),
          "_printed": printed, **extra}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(APP), "exec"), ns)
    return ns


def _verifier(url: str, timeout: Optional[float] = None) -> dict:
    import requests
    ns = _extract({"_verify_sso_token", "SSO_VERIFY_TIMEOUT"},
                  {"requests": requests, "json": json, "urlencode": urlencode, "Optional": Optional})
    ns["SSO_VERIFY_URL"] = url
    if timeout is not None:
        ns["SSO_VERIFY_TIMEOUT"] = timeout     # 시험 시간을 줄이려고만 바꾼다
    return ns


class _Fake(http.server.BaseHTTPRequestHandler):
    ANSWERS = {
        "y": (200, "application/json", json.dumps({"permission": "Y"})),
        "n": (200, "application/json", json.dumps({"permission": "N", "reason": "퇴사"})),
        "html": (403, "text/html", "<html>전사 차단</html>"),       # 사내 프록시 차단 화면
        "err": (502, "text/plain", "bad gateway"),
    }

    def log_message(self, *a):
        pass

    def do_POST(self):
        code, ctype, body = self.ANSWERS[self.path.split("/")[1].split("?")[0]]
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))


def _serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ── 재검증 함수 ──────────────────────────────────────────────────────────────

def test_gives_up_on_a_server_that_never_answers():
    """연결만 받고 영원히 답하지 않는 서버 — 프록시가 매달리는 상황 그대로다."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    held: list = []
    threading.Thread(target=lambda: held.append(sock.accept()), daemon=True).start()
    ns = _verifier(f"http://127.0.0.1:{sock.getsockname()[1]}/verify", timeout=1)
    out: dict = {}
    worker = threading.Thread(target=lambda: out.setdefault("r", ns["_verify_sso_token"]("tok")),
                              daemon=True)
    started = time.time()
    worker.start()
    worker.join(8)
    sock.close()
    assert not worker.is_alive(), "답 없는 서버를 계속 기다린다 — 스레드가 묶여 화면이 멈춘다"
    assert out["r"][0] is None, f"답을 못 들었는데 {out['r'][0]!r} 로 판정했다"
    assert time.time() - started < 5, "시간 제한보다 훨씬 오래 걸렸다"


def test_timeout_is_set_and_small():
    ns = _verifier("http://x")
    assert 1 <= ns["SSO_VERIFY_TIMEOUT"] <= 10, f"시간 제한이 이상하다: {ns['SSO_VERIFY_TIMEOUT']}"


def test_distinguishes_unknown_from_denied():
    srv = _serve()
    try:
        for kind, want in (("y", "Y"), ("n", "N"), ("html", None), ("err", None)):
            ns = _verifier(f"http://127.0.0.1:{srv.server_port}/{kind}")
            got = ns["_verify_sso_token"]("tok")[0]
            assert got == want, f"{kind}: {got!r} — 기대 {want!r}"
    finally:
        srv.shutdown()


def test_connection_refused_is_unknown():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()                                   # 닫힌 포트 = 죽은 서버
    ns = _verifier(f"http://127.0.0.1:{port}/verify")
    assert ns["_verify_sso_token"]("tok")[0] is None


# ── /api/me ─────────────────────────────────────────────────────────────────

def _me(answer):
    from fastapi import Header, HTTPException
    deleted: list = []
    ns = _extract({"me"}, {
        "Optional": Optional, "Header": Header, "HTTPException": HTTPException,
        "current_user": lambda t: {"id": "u1", "loginid": "eunwooo.lee", "sso_token": "tok"},
        "_verify_sso_token": lambda tok: (answer, "시험"),
        "delete_session": lambda t: deleted.append(t),
        "list_threads": lambda uid, days=None: [{"id": "t1"}],
        "_thread_page": lambda u, tid: {"id": tid},
        "create_thread": lambda uid, **k: {"id": "new"},
        "_ui": lambda u: {}, "_threads_truncated": lambda u, t: False,
        "THREAD_WINDOW_DAYS": 7,
    })
    status = 200
    try:
        ns["me"]("session-token")
    except HTTPException as e:
        status = e.status_code
    return status, deleted, "\n".join(ns["_printed"])


def test_unknown_keeps_the_session_and_logs():
    try:
        status, deleted, log = _me(None)
    except ImportError:
        print("        (fastapi 없음 — 건너뜀)")
        return
    assert status == 200 and not deleted, "SSO 가 답을 안 줬다고 로그아웃시켰다 — 단체 로그아웃이 된다"
    assert "[SSO] 재검증 건너뜀" in log, f"건너뛴 사실을 안 남겼다: {log!r}"


def test_denied_still_logs_out():
    try:
        status, deleted, _ = _me("N")
    except ImportError:
        print("        (fastapi 없음 — 건너뜀)")
        return
    assert status == 403 and deleted == ["session-token"], "권한 없음인데 통과시켰다"


def test_allowed_passes_quietly():
    try:
        status, deleted, log = _me("Y")
    except ImportError:
        print("        (fastapi 없음 — 건너뜀)")
        return
    assert status == 200 and not deleted and "[SSO]" not in log


# ── 재발 방지 ────────────────────────────────────────────────────────────────

_SKIP = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build", "frontend", "tests"}
_METHODS = {"get", "post", "put", "delete", "patch", "request", "head"}


def test_no_outbound_http_call_without_timeout():
    """requests/httpx 호출은 timeout 을 넘기거나(**kwargs 로 넘기는 래퍼 포함) 해야 한다.

    시간 제한 없는 호출 하나가 동기 엔드포인트의 작업 스레드를 영원히 물 수 있다.
    """
    bad = []
    for path in REPO_ROOT.rglob("*.py"):
        rel = path.relative_to(REPO_ROOT)
        if any(part in _SKIP for part in rel.parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in _METHODS and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("requests", "httpx")):
                keys = {k.arg for k in node.keywords}
                if "timeout" not in keys and None not in keys:
                    bad.append(f"{rel}:{node.lineno} {node.func.value.id}.{node.func.attr}")
    assert not bad, "timeout 없는 외부 HTTP 호출:\n          " + "\n          ".join(bad)


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:
            failed += 1
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
