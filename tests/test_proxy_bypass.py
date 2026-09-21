"""사내 프록시를 우회해야 하는 호출이 실제로 우회되는가.

무엇이 문제였나
───────────────────────────────────────────────────────────────────────────────
사내 프록시는 외부로 나가는 통신을 막고 차단 안내 **HTML** 을 돌려준다. openai
SDK 는 JSON 을 기대하다 그것을 받고 403 으로 올린다:

    PermissionDeniedError: <!DOCTYPE html ...><title>전사 차단</title>...

에러가 인증 문제처럼 보여서 토큰만 한참 의심하게 된다. 실제로 SQL 파이프라인의
selector·result_evaluator 가 이 오류로 죽었고, 증상은 "SQL 이 안 만들어진다"
(error="No selector output available") 로만 보였다.

우회는 NO_PROXY 로 하는데, **표기 하나로 갈린다.** 실측(httpx 0.28.1):

    .samsung.net    → all://*.samsung.net    우회됨
    samsung.net     → all://*samsung.net     우회됨
    *.samsung.net   → all://**.samsung.net   안 먹는다  ← 값이 맞는데도 프록시로 나간다

requests 는 또 달라서, proxies= 를 명시로 넘기면 NO_PROXY 를 아예 보지 않는다
(9/14 메일 발송이 그래서 502 를 받았다 — e81fe3e). 그래서 판정을 우리가 하고,
우회할 때는 라이브러리가 환경변수를 못 보게 한다(trust_env=False).

여기서 지키는 것
───────────────────────────────────────────────────────────────────────────────
  · 세 표기를 모두 인식한다                    ← 이번 사고의 직접 원인
  · 호스트 경계로만 비교한다(부분일치로 새지 않는다)
  · 메일과 LLM 이 **같은 규칙**을 본다         ← 한쪽만 고쳐지는 것을 막는다
  · CodeLLM 과 APIGW **둘 다** 우회한다        ← 한쪽만 챙기면 모델을 바꿔도 막힌다

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_proxy_bypass.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from qai_utils.proxy_bypass import host_bypasses_proxy, should_bypass_proxy  # noqa: E402

LLM_URL = "https://llm-gateway.samsungds.net/v1"
APIGW_URL = "http://apigw.samsungds.net:8000/model-32/1/gausso4-1/v1"


class _Env:
    """환경변수를 이 블록 안에서만 바꾼다."""

    def __init__(self, **values):
        self.values = values
        self.saved: dict = {}

    def __enter__(self):
        for k, v in self.values.items():
            self.saved[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return False


def test_세_표기를_모두_인식한다():
    """samsung.net / .samsung.net / *.samsung.net 은 같은 뜻으로 쓰인다.

    `*.도메인` 이 이번 사고의 직접 원인이다 — httpx 가 못 알아봐서, 값을 제대로
    넣고도 프록시로 나가 전사 차단을 받았다.
    """
    for no_proxy in ("samsungds.net", ".samsungds.net", "*.samsungds.net"):
        with _Env(NO_PROXY=no_proxy, no_proxy=None):
            assert should_bypass_proxy(LLM_URL), f"NO_PROXY={no_proxy!r} 를 못 알아봤다"
            assert should_bypass_proxy(APIGW_URL), f"NO_PROXY={no_proxy!r} 를 못 알아봤다"


def test_호스트_경계로만_비교한다():
    """부분일치로 새면 엉뚱한 호스트까지 프록시를 건너뛴다."""
    with _Env(NO_PROXY="amsungds.net", no_proxy=None):
        assert not should_bypass_proxy(LLM_URL), "부분일치로 우회해 버렸다"

    with _Env(NO_PROXY="samsungds.net", no_proxy=None):
        assert not should_bypass_proxy("https://evil-samsungds.net.attacker.com/v1"), (
            "접미사만 같은 다른 호스트를 우회했다"
        )
        assert host_bypasses_proxy("sub.samsungds.net"), "정상 서브도메인을 놓쳤다"


def test_메일_도메인은_LLM_호스트를_덮지_않는다():
    """samsung.net 과 samsungds.net 은 **다른 도메인**이다.

    이번 사고의 실제 원인이다. 9/14 에 메일 502 를 고치면서 권장한 값은

        NO_PROXY=openapi.samsung.net,localhost,127.0.0.1

    메일 호스트만 들어 있다. `.samsung.net` 으로 적어도 samsungds.net 은 매칭되지
    않으므로, 메일은 나가고 LLM 만 프록시로 나가 전사 차단을 받는다.
    """
    with _Env(NO_PROXY="openapi.samsung.net,localhost,127.0.0.1", no_proxy=None):
        assert should_bypass_proxy("https://openapi.samsung.net/mail"), "메일이 막혔다"
        assert not should_bypass_proxy(LLM_URL), "LLM 이 우회되면 이 테스트의 전제가 틀렸다"
        assert not should_bypass_proxy(APIGW_URL)

    # 도메인으로 적을 때도 둘 다 필요하다
    with _Env(NO_PROXY=".samsung.net", no_proxy=None):
        assert not host_bypasses_proxy("llm-gateway.samsungds.net"), (
            ".samsung.net 이 samsungds.net 을 덮어 버렸다 — 호스트 경계 비교가 깨졌다"
        )
    with _Env(NO_PROXY=".samsung.net,.samsungds.net", no_proxy=None):
        assert host_bypasses_proxy("llm-gateway.samsungds.net")
        assert host_bypasses_proxy("apigw.samsungds.net")
        assert host_bypasses_proxy("openapi.samsung.net")


def test_값이_없으면_우회하지_않는다():
    """NO_PROXY 에 없는 호스트는 환경변수대로 둔다 — 임의로 직접 연결하지 않는다."""
    with _Env(NO_PROXY="", no_proxy=""):
        assert not should_bypass_proxy(LLM_URL)
    with _Env(NO_PROXY="other.example.com", no_proxy=None):
        assert not should_bypass_proxy(LLM_URL)


def test_전체_우회_표기():
    with _Env(NO_PROXY="*", no_proxy=None):
        assert should_bypass_proxy(LLM_URL)


def test_메일과_LLM_이_같은_규칙을_본다():
    """규칙이 두 곳에 흩어지면 한쪽만 고쳐진다 — 실제로 그렇게 됐다.

    메일(requests)은 9/14 에 고쳤는데 LLM(httpx)은 그대로여서, 같은 NO_PROXY 값을
    두고 메일은 나가고 SQL 은 차단됐다.
    """
    source = (REPO_ROOT / "qai_utils" / "knox_mail_api.py").read_text(encoding="utf-8")
    assert "from qai_utils.proxy_bypass import should_bypass_proxy" in source, (
        "메일이 자기만의 NO_PROXY 규칙을 들고 있다 — proxy_bypass 로 위임할 것"
    )
    # 규칙을 베껴 두지 않았는지: 판정 로직의 특징적인 줄이 남아 있으면 사본이다
    assert 'pattern.startswith("*.")' not in source, (
        "메일에 판정 규칙 사본이 남아 있다 — 한쪽만 고쳐지는 원인이 된다"
    )


def test_두_게이트웨이_모두_우회_클라이언트를_받는다():
    """CodeLLM 만 챙기고 APIGW 를 두면, 모델을 바꿔도 똑같이 차단된다.

    APIGW 경로는 예전에 http_client 를 아예 넘기지 않았다 — 그러면 SDK 가 기본
    클라이언트를 trust_env=True 로 만들어 환경변수 프록시를 그대로 탄다.
    """
    import qai_utils.llm_conn as conn

    with _Env(
        NO_PROXY="*.samsungds.net",
        no_proxy=None,
        HTTPS_PROXY="http://proxy.corp:8080",
        HTTP_PROXY="http://proxy.corp:8080",
        **{"API_BASE_URL_GAUSSO4.1": APIGW_URL,
           "LLM_MODEL_GAUSSO4.1": "GaussO4.1",
           "API_BASE_URL_CODELLM": LLM_URL},
    ):
        for model in ("GaussO4.1", "CodeLLMMax"):
            conn._WARNED.clear()
            conn._HTTP_CLIENTS.clear()
            kwargs = conn.build_llm_kwargs(model)
            client = kwargs.get("http_client")
            assert client is not None, (
                f"{model} 에 http_client 를 안 넘겼다 — SDK 기본 클라이언트가 "
                f"환경변수 프록시를 그대로 탄다"
            )
            assert client.trust_env is False, (
                f"{model} 클라이언트가 trust_env={client.trust_env} 다 — "
                f"httpx 가 NO_PROXY 의 `*.도메인` 을 못 알아보므로 프록시로 나간다"
            )


def test_TLS_검증_설정은_그대로다():
    """프록시 우회를 붙이면서 기존 동작(CodeLLM 은 검증 끔)을 바꾸지 않았다."""
    import qai_utils.llm_conn as conn

    conn._HTTP_CLIENTS.clear()
    sync_off, async_off = conn._http_clients(verify=False, trust_env=True)
    sync_on, _ = conn._http_clients(verify=True, trust_env=True)
    assert sync_off is not sync_on, "verify 조합이 같은 클라이언트를 공유한다"

    # 같은 조합은 재사용한다 — 질의마다 새로 만들면 소켓이 샌다
    again_sync, again_async = conn._http_clients(verify=False, trust_env=True)
    assert again_sync is sync_off and again_async is async_off, (
        "같은 조합인데 클라이언트를 새로 만들었다 — 커넥션 풀이 쌓인다"
    )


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
