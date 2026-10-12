"""requests 기본 시간 제한(안전망) — 영원히 기다리는 호출이 없어지는가.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
timeout 없는 외부 호출 하나가 스레드를 영원히 물어 운영 서버가 멈췄다. 호출마다
timeout 을 챙기는 게 원칙이지만, 사내 모듈은 이 저장소 밖에 있어 다 볼 수 없다.
그래서 app_server 가 뜰 때 requests 전체에 기본값을 건다(qai_utils/http_timeout.py).

여기서 확인하는 것
    · timeout 없는 호출이 기본값으로 끝나는가          ← 안전망의 존재 이유
    · 직접 준 timeout 은 그대로 쓰는가                  ← SSO 5초·espec 300초를 덮으면 안 된다
    · timeout=None 도 "없음" 으로 보는가                ← None 은 "영원히" 라는 뜻이다
    · 설치 전에 import 해 둔 requests.post 도 걸리는가  ← 사내 모듈이 먼저 import 할 수 있다
    · 두 번 설치해도 한 번만 감싸는가 / 끌 수 있는가
    · 기본값이 쓰이면 호스트별로 한 번 로그를 남기는가  ← 빠진 호출을 운영에서 찾는 단서
    · app_server 가 MCP·사내 모듈보다 먼저 설치하는가

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_http_timeout.py
"""

from __future__ import annotations

import ast
import os
import socket
import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import requests  # noqa: E402
from requests import post as early_post  # noqa: E402  — 설치 "전에" 잡아 둔 참조

from qai_utils import http_timeout as ht  # noqa: E402


class _Silent:
    """연결만 받고 영원히 답하지 않는 서버 — 매달리는 프록시 그대로다."""

    def __enter__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.held: list = []
        self._stop = False

        def accept():
            while not self._stop:
                try:
                    self.held.append(self.sock.accept())
                except OSError:
                    return
        threading.Thread(target=accept, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}/x"
        return self

    def __exit__(self, *exc):
        self._stop = True
        self.sock.close()
        for conn, _ in self.held:
            conn.close()


class _Installed:
    """환경변수를 정하고 설치했다가, 끝나면 원래대로."""

    def __init__(self, **env):
        self.env = env
        self.logs: list[str] = []

    def __enter__(self):
        self.saved = {k: os.environ.get(k) for k in (ht.ENV_READ, ht.ENV_CONNECT)}
        for k in (ht.ENV_READ, ht.ENV_CONNECT):
            os.environ.pop(k, None)
        os.environ.update(self.env)
        ht.uninstall()
        self.saved_log = ht._log
        ht._log = self.logs.append
        self.result = ht.install()
        return self

    def __exit__(self, *exc):
        ht.uninstall()
        ht._log = self.saved_log
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _elapsed_until_timeout(call) -> float:
    started = time.time()
    try:
        call()
    except requests.exceptions.Timeout:
        return time.time() - started
    raise AssertionError("시간 초과가 나지 않았다")


def _bounded(call, limit: float = 8.0):
    """호출이 limit 안에 끝나는지 — 안 끝나면 그 자체가 실패(영원히 기다림)."""
    out: dict = {}

    def run():
        try:
            out["t"] = _elapsed_until_timeout(call)
        except BaseException as e:                               # noqa: BLE001
            out["e"] = e
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(limit)
    assert not worker.is_alive(), "안 끝난다 — 영원히 기다리고 있다"
    if "e" in out:
        raise out["e"]
    return out["t"]


def test_untimed_call_ends_at_the_default():
    with _Silent() as srv, _Installed(**{ht.ENV_READ: "0.5"}):
        took = _bounded(lambda: requests.get(srv.url))
        assert took < 3, f"기본값(0.5초)보다 훨씬 오래 걸렸다: {took:.1f}s"


def test_explicit_timeout_is_kept():
    with _Silent() as srv, _Installed(**{ht.ENV_READ: "60"}):
        took = _bounded(lambda: requests.post(srv.url, timeout=0.5))
        assert took < 3, f"직접 준 0.5초를 무시하고 기본값(60초)을 썼다: {took:.1f}s"


def test_timeout_none_counts_as_missing():
    with _Silent() as srv, _Installed(**{ht.ENV_READ: "0.5"}):
        _bounded(lambda: requests.get(srv.url, timeout=None))


def test_reference_taken_before_install_is_covered():
    with _Silent() as srv, _Installed(**{ht.ENV_READ: "0.5"}):
        _bounded(lambda: early_post(srv.url))


def test_session_objects_are_covered():
    with _Silent() as srv, _Installed(**{ht.ENV_READ: "0.5"}):
        with requests.Session() as s:
            _bounded(lambda: s.get(srv.url))


def test_install_twice_wraps_once():
    with _Installed(**{ht.ENV_READ: "30"}) as inst:
        first = requests.Session.request
        assert ht.install() is True
        assert requests.Session.request is first, "두 번 감쌌다"
        assert inst.result and ht.installed()
    assert not hasattr(requests.Session.request, "_qai_default_timeout"), "원래대로 안 돌아갔다"


def test_zero_disables():
    with _Installed(**{ht.ENV_READ: "0"}) as inst:
        assert inst.result is False and not ht.installed()
        assert not hasattr(requests.Session.request, "_qai_default_timeout")
        assert any("꺼짐" in line for line in inst.logs), "끈 사실을 안 남겼다"


def test_logs_once_per_host_and_quiet_when_timed():
    with _Silent() as srv, _Installed(**{ht.ENV_READ: "0.3"}) as inst:
        for _ in range(3):
            _bounded(lambda: requests.get(srv.url))
        _bounded(lambda: requests.get(srv.url, timeout=0.3))
        hits = [line for line in inst.logs if "기본값 적용" in line]
        assert len(hits) == 1, f"호스트당 한 번이 아니다: {hits}"
        assert srv.url.split("/")[2] in hits[0]


def test_app_server_installs_before_mcp_and_internal_modules():
    src = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    install_line = dotenv_line = None
    first_heavy = None
    for node in tree.body:
        text = ast.get_source_segment(src, node) or ""
        if dotenv_line is None and text.strip() == "load_dotenv()":
            dotenv_line = node.lineno
        if install_line is None and "_http_timeout.install()" in text:
            install_line = node.lineno
        if first_heavy is None and isinstance(node, (ast.Import, ast.ImportFrom)):
            mod = getattr(node, "module", "") or ""
            if mod.startswith(("mcp_server", "hermes_bridge", "bigdataquery_func")):
                first_heavy = node.lineno
    assert install_line, "app_server 가 안전망을 설치하지 않는다"
    assert dotenv_line and dotenv_line < install_line, ".env 를 읽기 전에 설치한다 — 설정이 안 먹는다"
    assert first_heavy and install_line < first_heavy, \
        f"MCP·사내 모듈(줄 {first_heavy})이 설치(줄 {install_line})보다 먼저 올라온다"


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
