"""NO_PROXY 해석을 **한 곳**에 모은다.

왜 우리가 직접 해석하나
───────────────────────────────────────────────────────────────────────────────
라이브러리가 알아서 해 줄 것 같지만, 표기 하나로 갈린다. 같은 뜻으로 쓰이는 세
표기 중 실제로 먹는 것이 도구마다 다르다:

    samsung.net   .samsung.net   *.samsung.net

  · requests : proxies= 를 명시로 넘기면 NO_PROXY 를 아예 보지 않는다.
               메일 게이트웨이가 그렇게 프록시로 나가 502 를 받았다(e81fe3e).
  · httpx    : 세 표기를 다르게 번역한다. 실측(httpx 0.28.1):

                   .samsung.net    → all://*.samsung.net    ✅ 우회됨
                   samsung.net     → all://*samsung.net     ✅ 우회됨
                   *.samsung.net   → all://**.samsung.net   ❌ 안 먹는다

               `*.도메인` 으로 적으면 **값이 맞는데도 프록시로 나간다.** 사내
               프록시는 외부 통신을 차단하므로 LLM 게이트웨이 호출이 차단 안내
               HTML 을 받고, openai SDK 는 그것을 403 으로 올린다:

                   PermissionDeniedError: <!DOCTYPE html ...>전사 차단...

               에러가 인증 문제처럼 보여서 토큰만 한참 의심하게 된다.

그래서 세 표기를 모두 받아 **우리가** 판정하고, 우회할 때는 라이브러리가 환경변수를
보지 못하게 한다(requests 는 trust_env=False, httpx 도 trust_env=False).

⚠️ 이 모듈은 표준 라이브러리만 import 한다 — llm_conn 처럼 무거운 의존성 없이
   import 되어야 하는 곳에서도 쓴다.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse


def no_proxy_value() -> str:
    """현재 프로세스의 NO_PROXY 값(대소문자 두 표기 모두 본다)."""
    return os.environ.get("NO_PROXY", "") or os.environ.get("no_proxy", "")


def should_bypass_proxy(url: str) -> bool:
    """이 주소가 NO_PROXY 에 매칭되면 True (프록시를 거치지 않아야 한다)."""
    no_proxy = no_proxy_value()
    if not no_proxy:
        return False

    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:                                             # noqa: BLE001
        return False
    if not host:
        return False

    return host_bypasses_proxy(host, no_proxy)


def host_bypasses_proxy(host: str, no_proxy: str | None = None) -> bool:
    """호스트 이름만으로 판정한다(주소 파싱이 이미 끝난 경우)."""
    if no_proxy is None:
        no_proxy = no_proxy_value()
    if not no_proxy:
        return False

    host = (host or "").strip().lower()
    if not host:
        return False

    for pattern in no_proxy.split(","):
        pattern = pattern.strip().lower()
        if not pattern:
            continue
        if pattern == "*":              # 전부 우회
            return True
        # 같은 뜻으로 쓰이는 세 표기를 모두 받는다:
        #   samsung.net / .samsung.net / *.samsung.net
        # 도구마다 관례가 달라서, 한 형태만 받으면 값을 제대로 넣고도 안 먹는다.
        p = pattern[2:] if pattern.startswith("*.") else pattern.lstrip(".")
        if not p:
            continue
        # 호스트 경계로만 비교한다 — "amsung.net" 같은 부분일치로 새면 안 된다.
        if host == p or host.endswith("." + p):
            return True
    return False
