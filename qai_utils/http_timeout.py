"""requests 의 기본 시간 제한 — "영원히 기다리는" 외부 호출을 없앤다.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
requests 는 timeout 을 안 주면 **영원히** 기다린다. 상대(SSO·espec·RAG …)나 사내
프록시가 연결만 받아 놓고 답을 안 주면 그 호출은 끝나지 않고, 호출한 스레드를
붙잡는다. 실제로 이것 때문에 운영 서버가 멈췄다:

  · /api/me 의 SSO 재검증 → FastAPI 작업 스레드 40개가 다 묶여 화면이 "로그인 중"
    에서 멈췄다(app_server._verify_sso_token 주석).
  · MCP 툴(espec·excursion 등)은 asyncio.to_thread 로 부르므로, 같은 일이 생기면
    MCP 툴 전체가 쓰는 스레드 묶음이 묶인다. Hermes 는 600초에 호출을 끊지만
    **서버 안의 스레드는 그 뒤로도 계속 기다린다.**

호출마다 timeout 을 챙기는 게 원칙이고 tests/test_sso_reverify.py 가 그걸 검사한다.
하지만 사내 모듈은 이 저장소 밖에 있고 앞으로도 계속 들어온다(quality/__init__ 의
_PENDING). 그래서 프로세스 전체에 **안전망**을 하나 깐다.

어떻게
───────────────────────────────────────────────────────────────────────────────
requests.get/post/request 는 어떻게 import 해서 쓰든 결국 `Session.request` 를
지나간다. 거기 하나를 감싸서 **timeout 이 없는 호출에만** 기본값을 넣는다.

    timeout 을 직접 준 호출        그 값 그대로(예: SSO 5초, espec 300초)
    안 준 호출 / timeout=None     (연결 QAI_HTTP_CONNECT_TIMEOUT, 응답 QAI_HTTP_DEFAULT_TIMEOUT)

기본값이 넉넉한 이유: 이건 "느리면 끊는" 장치가 아니라 **"영원히는 안 기다리게"**
하는 장치다. 정상적으로 가장 오래 걸리는 호출보다 길어야 한다 — SQL 조회는 Hermes
가 1000초까지 기다려 주고, 그 라이브러리가 내부에서 requests 를 쓰는지 여기서는 알
수 없다. 그래서 응답 대기 기본값을 900초로 둔다. 빨리 끊어야 하는 호출(SSO 처럼
화면 요청 경로에 있는 것)은 각자 짧은 timeout 을 직접 준다.

기본값이 쓰인 호출은 **호스트별로 처음 한 번** 로그를 남긴다 — 운영에서 아직
timeout 이 빠진 호출이 어디로 가는지 찾는 단서다.

    QAI_HTTP_DEFAULT_TIMEOUT=0    안전망을 끈다(설치하지 않는다)

실행 확인
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_http_timeout.py
"""

from __future__ import annotations

import os
import threading
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

ENV_READ = "QAI_HTTP_DEFAULT_TIMEOUT"
ENV_CONNECT = "QAI_HTTP_CONNECT_TIMEOUT"
DEFAULT_READ = 900.0
DEFAULT_CONNECT = 10.0

# Session.request(self, method, url, params, data, headers, cookies, files, auth, timeout, ...)
# 에서 method·url 다음 여섯 번째(0부터 6) 위치 인자가 timeout 이다.
_TIMEOUT_POS = 6

_lock = threading.Lock()
_original: Optional[Callable] = None
_logged_hosts: set[str] = set()
_log: Callable[[str], None] = lambda line: print(line, flush=True)


def _env_seconds(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def limits() -> tuple[float, float]:
    """(연결, 응답 대기) 초."""
    return _env_seconds(ENV_CONNECT, DEFAULT_CONNECT), _env_seconds(ENV_READ, DEFAULT_READ)


def installed() -> bool:
    return _original is not None


def install() -> bool:
    """requests 에 기본 시간 제한을 건다. 여러 번 불러도 한 번만 감싼다. 걸었으면 True."""
    global _original
    connect, read = limits()
    if read <= 0:
        _log(f"[http] 기본 시간 제한 꺼짐({ENV_READ}=0) — timeout 없는 호출은 영원히 기다릴 수 있다")
        return False
    try:
        import requests
    except ImportError:
        return False
    with _lock:
        if _original is not None:
            return True
        original = requests.Session.request

        def request(self, method, url, *args, **kwargs):
            # timeout 을 위치 인자로 넘긴 드문 경우는 손대지 않는다.
            if len(args) <= _TIMEOUT_POS and kwargs.get("timeout") is None:
                kwargs["timeout"] = (connect, read)
                _note(method, url)
            return original(self, method, url, *args, **kwargs)

        request.__wrapped__ = original           # type: ignore[attr-defined]
        request._qai_default_timeout = (connect, read)  # type: ignore[attr-defined]
        requests.Session.request = request
        _original = original
    _log(f"[http] requests 기본 시간 제한: 연결 {connect:g}s / 응답 {read:g}s "
         f"(timeout 을 직접 준 호출은 그 값을 쓴다)")
    return True


def uninstall() -> None:
    """테스트용 — 원래대로 돌린다."""
    global _original
    with _lock:
        if _original is None:
            return
        import requests
        requests.Session.request = _original
        _original = None
        _logged_hosts.clear()


def _note(method: Any, url: Any) -> None:
    """기본값이 쓰인 호출을 호스트별로 처음 한 번만 남긴다."""
    try:
        host = urlsplit(str(url)).netloc or str(url)[:60]
    except Exception:                                             # noqa: BLE001
        host = "?"
    with _lock:
        if host in _logged_hosts:
            return
        _logged_hosts.add(host)
    _log(f"[http] timeout 없는 호출에 기본값 적용: {str(method).upper()} {host} "
         f"(이 호스트는 처음 한 번만 남긴다 — 호출하는 코드에 timeout 을 넣는 것이 원칙)")
