"""/mcp 접근 통제 — 게이트웨이는 통과, 외부는 등록된 토큰만.

무엇이 위험한가
───────────────────────────────────────────────────────────────────────────────
그냥 인증을 걸면 **챗의 툴이 통째로 사라진다.** Hermes 게이트웨이는 기동할 때
config.yaml 의 URL 로 /mcp 에 붙는데, 그 시점엔 토큰을 실을 방법이 없다:

    게이트웨이 접속 → 거부 → 3회 재시도 후 parking(자동 재접속 없음)
    → 툴 목록 0개 → 챗은 뜨는데 조회·분석이 전부 없다 → 재배포 전까지 그대로

그래서 루프백은 통과시킨다. 인증 도입 전과 비교해 나빠지는 건 없다 — 전에는
루프백이든 외부든 전부 통과였다. 외부만 새로 막는 것이다.

여기서 지키는 것
  · 루프백은 토큰 없이 통과한다        ← 이게 깨지면 서비스가 멈춘다
  · 외부는 QAI_MCP_TOKENS 에 등록된 토큰만 통과
  · 프록시를 거친 요청은 루프백으로 보여도 토큰을 요구한다
  · 기본이 **켜짐**이다 (빠뜨리면 닫히는 쪽)
  · 비상 스위치로 끌 수 있다 (셸이 없어 손으로 못 고치므로)
  · 어떤 입력에도 예외를 던지지 않는다 — 500 도 게이트웨이엔 접속 실패다

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_mcp_auth.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils import mcp_auth as A  # noqa: E402


class _env:
    """환경변수를 잠깐 바꾼다."""

    def __init__(self, **kw):
        self.kw = kw

    def __enter__(self):
        self.saved = {k: os.environ.get(k) for k in self.kw}
        for k, v in self.kw.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _decide(host, headers=None):
    return A.decide(client_host=host, headers=headers or {})


# ── 게이트웨이가 살아야 한다 ─────────────────────────────────────────────────

def test_loopback_passes_without_token():
    """이게 깨지면 게이트웨이가 parking 되고 툴이 전부 사라진다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None):
        allowed, reason = _decide("127.0.0.1")
    assert allowed, reason


def test_ipv6_loopback_passes():
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None):
        assert _decide("::1")[0]
        assert _decide("::ffff:127.0.0.1")[0]


def test_trusted_hosts_are_configurable():
    """게이트웨이가 루프백이 아닌 경로로 붙는 배포를 위한 탈출구."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS="10.1.2.3, 127.0.0.1"):
        assert _decide("10.1.2.3")[0]
        assert _decide("127.0.0.1")[0]
        assert not _decide("10.9.9.9")[0]


# ── 외부는 막는다 ────────────────────────────────────────────────────────────

def test_external_without_token_is_denied():
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None):
        allowed, reason = _decide("10.0.0.5")
    assert not allowed
    assert "토큰" in reason, reason


def test_external_with_unregistered_token_is_denied():
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None,
              QAI_MCP_TOKENS="alice:real"):
        allowed, reason = _decide("10.0.0.5", {"Authorization": "Bearer fake"})
    assert not allowed
    assert "등록되지 않은" in reason, reason


def test_external_with_registered_token_passes():
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None,
              QAI_MCP_TOKENS="alice:real"):
        allowed, _ = _decide("10.0.0.5", {"Authorization": "Bearer real"})
    assert allowed


def test_unknown_client_host_is_denied():
    """프록시 뒤라 host 를 못 읽어도 조용히 통과시키지 않는다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None):
        assert not _decide(None)[0]


# ── 토큰을 어디서 읽나 ───────────────────────────────────────────────────────

def test_bearer_prefix_is_stripped():
    assert A.extract_token({"Authorization": "Bearer abc123"}) == "abc123"


def test_sso_headers_are_accepted():
    """사내 도구는 sso_token 이름에 익숙하다."""
    assert A.extract_token({"X-SSO-Token": "abc"}) == "abc"
    assert A.extract_token({"sso_token": "abc"}) == "abc"


def test_header_name_is_case_insensitive():
    assert A.extract_token({"AUTHORIZATION": "Bearer abc"}) == "abc"


def test_no_token_returns_blank():
    assert A.extract_token({}) == ""
    assert A.extract_token(None) == ""
    assert A.extract_token({"Authorization": "   "}) == ""


# ── 스위치 ───────────────────────────────────────────────────────────────────

def test_default_is_on():
    """빠뜨리면 닫히는 쪽. env 를 안 넣었다고 열리면 안 된다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None):
        assert A.auth_enabled()
        assert not _decide("10.0.0.5")[0]


def test_kill_switch_opens_everything():
    """운영·개발은 배포만 가능하다 — 인증 때문에 툴이 사라지면 손으로 못 고친다."""
    for value in ("off", "0", "false", "no", "OFF"):
        with _env(QAI_MCP_AUTH=value, QAI_MCP_TRUSTED_HOSTS=None):
            allowed, reason = _decide("10.0.0.5")
            assert allowed, f"{value}: {reason}"


def test_garbage_switch_value_keeps_auth_on():
    with _env(QAI_MCP_AUTH="아무말", QAI_MCP_TRUSTED_HOSTS=None):
        assert A.auth_enabled()


# ── 터지지 않는다 ────────────────────────────────────────────────────────────

def test_weird_input_does_not_raise():
    """여기서 예외가 나가면 /mcp 가 500 이 되고, 게이트웨이는 그것도
    접속 실패로 세어 parking 한다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None,
              QAI_MCP_TOKENS="alice:ab12"):
        for headers in ({}, None, {"Authorization": ""},
                        {"Authorization": "Bearer"}, {"Authorization": "한글"},
                        {"X-Forwarded-For": None}):
            allowed, reason = A.decide(client_host="10.0.0.5", headers=headers)
            assert not allowed, f"{headers} 가 통과했다: {reason}"


# ── 프록시 뒤에서 루프백 위장 ───────────────────────────────────────────────

def test_proxied_request_does_not_get_loopback_bypass():
    """프론트(vite/nginx)가 /mcp 를 넘기면 client host 가 127.0.0.1 이 된다.
    그대로 통과시키면 **외부 요청이 인증을 통째로 건너뛴다.**"""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None, QAI_MCP_TOKENS=None):
        allowed, reason = _decide(
            "127.0.0.1", {"X-Forwarded-For": "10.9.9.9"})
    assert not allowed, f"프록시 경유가 루프백으로 통과했다: {reason}"


def test_proxied_request_with_valid_token_passes():
    """막는 게 목적이 아니라 **토큰을 요구하는 것**이 목적이다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None,
              QAI_MCP_TOKENS="alice:tok1"):
        allowed, _ = _decide("127.0.0.1",
                             {"X-Forwarded-For": "10.9.9.9",
                              "Authorization": "Bearer tok1"})
    assert allowed


def test_gateway_direct_call_still_passes():
    """게이트웨이는 프록시를 안 거친다 — 이게 깨지면 툴이 전부 사라진다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None, QAI_MCP_TOKENS=None):
        assert _decide("127.0.0.1", {"User-Agent": "hermes"})[0]


def test_other_proxy_headers_are_recognized():
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None, QAI_MCP_TOKENS=None):
        for header in ("X-Real-IP", "Forwarded", "X-Forwarded-Host"):
            assert not _decide("127.0.0.1", {header: "10.9.9.9"})[0], header


def test_blank_proxy_header_is_ignored():
    """빈 값이면 프록시를 거친 게 아니다 — 게이트웨이를 막으면 안 된다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None, QAI_MCP_TOKENS=None):
        assert _decide("127.0.0.1", {"X-Forwarded-For": "   "})[0]


# ── 정적 토큰 (MCP 클라이언트 설정에 박는 값) ───────────────────────────────

def test_service_token_passes():
    """MCP 클라이언트 설정에 고정해 둘 수 있는 유일한 값이다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None,
              QAI_MCP_TOKENS="alice:ab12cd34"):
        allowed, reason = _decide(
            "10.0.0.5", {"Authorization": "Bearer ab12cd34"})
    assert allowed, reason
    assert reason == "service-token:alice", reason


def test_service_token_name_appears_for_audit():
    """정적 토큰의 약점은 '누가 썼는지 모름' 이다 — 이름이 로그에 남아야 한다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None,
              QAI_MCP_TOKENS="ci-bot:xyz789"):
        _, reason = _decide("10.0.0.5", {"X-SSO-Token": "xyz789"})
    assert "ci-bot" in reason, reason


def test_bare_token_without_name_still_works():
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None,
              QAI_MCP_TOKENS="plaintoken123"):
        allowed, reason = _decide("10.0.0.5", {"Authorization": "Bearer plaintoken123"})
    assert allowed
    assert "plaintoken123" not in reason, f"전체 토큰이 로그에 샌다: {reason}"


def test_wrong_service_token_is_denied():
    """등록 목록에 없으면 그대로 거부다 — 다른 폴백 경로는 없다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None,
              QAI_MCP_TOKENS="alice:ab12"):
        allowed, reason = _decide(
            "10.0.0.5", {"Authorization": "Bearer 다른토큰"})
    assert not allowed, reason


def test_no_service_tokens_configured_is_safe():
    """env 를 안 넣었다고 아무나 통과하면 안 된다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None, QAI_MCP_TOKENS=None):
        assert not _decide("10.0.0.5", {"Authorization": "Bearer 아무거나"})[0]


def test_empty_token_never_matches():
    with _env(QAI_MCP_TOKENS="alice:ab12"):
        assert A.match_service_token("") is None


def test_non_ascii_token_does_not_raise():
    """hmac.compare_digest 는 non-ASCII **문자열**에 TypeError 를 던진다.
    여기서 터지면 /mcp 가 500 이 되고 게이트웨이가 parking 한다."""
    with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=None,
              QAI_MCP_TOKENS="alice:ab12"):
        allowed, reason = _decide(
            "10.0.0.5", {"Authorization": "Bearer 한글토큰"})
    assert not allowed
    assert "TypeError" not in reason, reason


def test_blank_trusted_hosts_falls_back_to_default():
    """env 를 빈 값으로 두는 실수가 게이트웨이를 막으면 안 된다.

    빈 문자열뿐 아니라 쉼표만 남은 값(",", " , ")도 같다 — 배포 템플릿에서
    목록을 비우면 이런 모양이 되기 쉽다.
    """
    for blank in ("   ", ",", " , ", ",,"):
        with _env(QAI_MCP_AUTH=None, QAI_MCP_TRUSTED_HOSTS=blank):
            assert _decide("127.0.0.1")[0], f"{blank!r} 에서 루프백이 막혔다"


# ── 배선 ─────────────────────────────────────────────────────────────────────

def test_app_server_wires_the_middleware():
    """모듈만 있고 app_server 가 안 부르면 아무 일도 안 일어난다."""
    source = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    assert "mcp_auth" in source, "app_server 가 mcp_auth 를 안 쓴다"
    assert "_mcp_access_control" in source, "미들웨어가 없다"
    block = source.split("_mcp_access_control", 1)[1][:900]
    assert "_mcp_auth.decide" in block, "미들웨어가 판정 함수를 안 부른다"
    assert "_verify_sso_token" not in block, \
        "SSO 경로는 제거됐다 — 다시 들어오면 안 된다"


def test_middleware_covers_both_mcp_paths():
    source = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    assert '"/mcp", "/mcp-sql"' in source, "SQL 서버 경로가 빠졌다"


def test_denial_uses_403_not_401():
    """401 을 주면 MCP 클라이언트가 규격대로 OAuth 협상을 시작한다.
    우리는 OAuth 를 안 쓰므로 그 경로는 404 로 끝나고, 사용자에게는
    '토큰이 틀렸다' 대신 이런 게 보인다(Roo Code 실측):

        HTTP 404: Invalid OAuth error response: SyntaxError: ...

    403 이면 협상 없이 우리 메시지가 그대로 표시된다.
    """
    source = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    block = source.split("_mcp_access_control", 1)[1][:1500]
    code = "\n".join(line.split("#", 1)[0] for line in block.splitlines())
    assert "status_code=403" in code, "거부에 403 을 쓰지 않는다"
    assert "status_code=401" not in code, "401 은 OAuth 협상을 유발한다"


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
