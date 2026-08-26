"""apply_sandbox_toolgate 패처 — 샌드박스 내부 Tool 차단이 실제로 걸리는가.

왜 가짜 모듈을 만들어 시험하나
───────────────────────────────────────────────────────────────────────────────
패처의 대상은 site-packages 의 Hermes(`tools/code_execution_tool.py`)라 이 저장소
어디에도 없고, CI/개발 컨테이너에도 설치돼 있지 않다. 그렇다고 안 시험하면
"패턴이 안 맞아 조용히 미적용" 을 사장님 PC 에서야 알게 된다 — 그건 보안 통제가
안 걸린 채로 뜨는 것과 같다.

그래서 실제 소스에서 확인한 구조를 그대로 본뜬 fixture 를 만들고, 그걸 임시
`tools` 패키지로 심어 패처를 돌린다. fixture 는 Hermes v0.20.4 에서 실측한
다섯 지점을 모두 담는다(상수 / fail-open ×2 / 서버 측 강제 ×2).

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_sandbox_toolgate.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# 콘솔이 한글을 못 쓰는 환경(LANG 없는 컨테이너 등)에서 결과 출력 때문에
# 테스트가 죽지 않도록 먼저 안전하게 만든다 — 실패 여부는 종료코드로 남는다.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

REPO_ROOT = Path(__file__).resolve().parents[1]
PATCHER = REPO_ROOT / "patches" / "apply_sandbox_toolgate.py"

EXIT_OK, EXIT_NOT_APPLIED, EXIT_PATTERN, EXIT_VERIFY = 0, 1, 2, 3

# ── Hermes v0.20.4 의 실제 구조를 본뜬 fixture ────────────────────────────────
# 줄 배치·주석까지 실측대로 둔다. 패처는 줄번호가 아니라 본문 패턴으로 찾으므로
# 앞뒤에 다른 코드가 있어도 걸려야 한다(그걸 확인하려고 잡음을 섞어 둔다).
FIXTURE = '''"""가짜 code_execution_tool — 패처 시험용."""

import logging

logger = logging.getLogger(__name__)

SANDBOX_AVAILABLE = True

# The 7 tools allowed inside the sandbox. The intersection of this list
# and the session's enabled tools determines which stubs are generated.
SANDBOX_ALLOWED_TOOLS = frozenset([
    "web_search",
    "web_extract",
    "read_file",
    "write_file",
    "search_files",
    "patch",
    "terminal",
])

DEFAULT_TIMEOUT = 120
DEFAULT_MAX_TOOL_CALLS = 50


def generate_hermes_tools_module(enabled_tools, transport="uds"):
    """Only tools in both SANDBOX_ALLOWED_TOOLS and enabled_tools get stubs."""
    tools_to_generate = sorted(SANDBOX_ALLOWED_TOOLS & set(enabled_tools))
    return "\\n".join(f"def {name}(): ..." for name in tools_to_generate)


def _rpc_server_loop(tool_call_log, tool_call_counter, max_tool_calls,
                     allowed_tools, stop_event, rpc_token, task_id=None):
    """UDS transport."""
    from model_tools import handle_function_call
    while True:
        request = _recv()
        tool_name = request.get("tool")
        tool_args = request.get("args", {})

        # Enforce the allow-list
        if tool_name not in allowed_tools:
            available = ", ".join(sorted(allowed_tools))
            return {"error": f"not allowed. available: {available}"}

        result = handle_function_call(tool_name, tool_args, task_id=task_id)
        return result


def _rpc_file_loop(tool_call_log, tool_call_counter, max_tool_calls,
                   allowed_tools, stop_event, rpc_token, task_id=None):
    """File transport (remote backends)."""
    from model_tools import handle_function_call
    while True:
        request = _recv()
        tool_name = request.get("tool")
        tool_args = request.get("args", {})

        # Enforce allow-list
        if tool_name not in allowed_tools:
            available = ", ".join(sorted(allowed_tools))
            return {"error": f"not allowed. available: {available}"}

        tool_result = handle_function_call(tool_name, tool_args, task_id=task_id)
        return tool_result


def _execute_in_env(code, task_id=None, enabled_tools=None):
    """원격(컨테이너/SSH) 실행 경로."""
    _cfg = _load_config()
    timeout = _cfg.get("timeout", DEFAULT_TIMEOUT)
    max_tool_calls = _cfg.get("max_tool_calls", DEFAULT_MAX_TOOL_CALLS)

    session_tools = set(enabled_tools) if enabled_tools else set()
    sandbox_tools = frozenset(SANDBOX_ALLOWED_TOOLS & session_tools)
    if not sandbox_tools:
        sandbox_tools = SANDBOX_ALLOWED_TOOLS

    effective_task_id = task_id or "default"
    return sandbox_tools, effective_task_id


def execute_code_local(code, task_id=None, enabled_tools=None):
    """로컬 실행 경로.

    enabled_tools: Tool names enabled in the current session. The sandbox
                   gets the intersection with SANDBOX_ALLOWED_TOOLS.
    """
    _cfg = _load_config()
    max_tool_calls = _cfg.get("max_tool_calls", DEFAULT_MAX_TOOL_CALLS)

    # Determine which tools the sandbox can call
    session_tools = set(enabled_tools) if enabled_tools else set()
    sandbox_tools = frozenset(SANDBOX_ALLOWED_TOOLS & session_tools)

    if not sandbox_tools:
        sandbox_tools = SANDBOX_ALLOWED_TOOLS

    tools_src = generate_hermes_tools_module(list(sandbox_tools))
    return sandbox_tools, tools_src


def build_execute_code_schema(enabled_sandbox_tools=None, mode=None):
    if enabled_sandbox_tools is None:
        enabled_sandbox_tools = SANDBOX_ALLOWED_TOOLS
    return sorted(enabled_sandbox_tools)


def _load_config():
    return {}


def _recv():
    return {}
'''


class _FakeHermes:
    """임시 `tools` 패키지를 만들어 sys.path 에 심는다."""

    def __init__(self, fixture: str = FIXTURE):
        self.tmp = Path(tempfile.mkdtemp(prefix="qai-toolgate-"))
        pkg = self.tmp / "tools"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        self.target = pkg / "code_execution_tool.py"
        self.target.write_text(fixture, encoding="utf-8")

    def run(self, *args: str) -> subprocess.CompletedProcess:
        """패처를 별도 프로세스로 돌린다 — sys.path/import 캐시 오염을 피한다."""
        return subprocess.run(
            [sys.executable, str(PATCHER), *args],
            cwd=str(self.tmp), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            env={**_env(), "PYTHONPATH": str(self.tmp)},
        )

    def source(self) -> str:
        return self.target.read_text(encoding="utf-8")

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


def _env() -> dict:
    import os
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    # 패처는 stdout/stderr 를 UTF-8 로 맞춰 쓴다. 부모가 로케일(Windows=cp949)로
    # 읽으면 한글 출력에서 UnicodeDecodeError 가 나고 stdout 이 None 이 된다.
    # 양쪽을 UTF-8 로 못 박아 플랫폼에 관계없이 같은 바이트를 주고받게 한다.
    env["PYTHONIOENCODING"] = "utf-8"
    return env


# ── 적용 ────────────────────────────────────────────────────────────────────

def test_apply_empties_the_constant():
    env = _FakeHermes()
    try:
        result = env.run()
        assert result.returncode == EXIT_OK, result.stdout + result.stderr
        src = env.source()
        assert "SANDBOX_ALLOWED_TOOLS = frozenset()" in src, src[:400]
        # 7개가 목록으로 남아 있으면 안 된다(주석 속 설명은 허용).
        assert '"terminal",' not in src, "허용목록에 terminal 이 남아 있다"
        assert '"read_file",' not in src, "허용목록에 read_file 이 남아 있다"
    finally:
        env.cleanup()


def test_apply_removes_both_failopens():
    env = _FakeHermes()
    try:
        env.run()
        src = env.source()
        # ⚠️ 단순히 "sandbox_tools = SANDBOX_ALLOWED_TOOLS" 를 찾으면 안 된다 —
        #    build_execute_code_schema 의 `enabled_sandbox_tools = SANDBOX_ALLOWED_TOOLS`
        #    가 그 문자열을 부분 포함한다. 그 줄은 LLM 에게 보여줄 스키마용이라
        #    상수가 비면 자동으로 빈 목록이 되므로 일부러 남겨 둔다.
        #    fail-open 은 들여쓰기까지 포함해 정확히 본다.
        assert "\n        sandbox_tools = SANDBOX_ALLOWED_TOOLS" not in src, "fail-open 이 남았다"
        assert "if not sandbox_tools:" not in src, "fail-open 조건문이 남았다"
        # 교집합 계산 자체는 살아 있어야 한다(그게 없으면 로직이 깨진다).
        assert src.count("sandbox_tools = frozenset(SANDBOX_ALLOWED_TOOLS & session_tools)") == 2
    finally:
        env.cleanup()


def test_server_side_guards_are_untouched():
    """서버 측 allow-list 검사는 마지막 안전장치라 건드리면 안 된다.

    stub 을 안 만들어도 악성 코드가 RPC 소켓을 직접 두드릴 수 있는데, 이 두 검사가
    그 경로를 막는다. 패처가 실수로 지우면 직접 RPC 가 뚫린다.
    """
    env = _FakeHermes()
    try:
        env.run()
        assert env.source().count("if tool_name not in allowed_tools:") == 2
    finally:
        env.cleanup()


def test_patched_module_grants_nothing():
    """패치된 모듈을 실제로 import 해서 두 경로 모두 빈 집합인지 본다.

    문자열 검사보다 강한 증거다 — fail-open 을 지웠어도 다른 경로로 값이 새면
    여기서 잡힌다.
    """
    env = _FakeHermes()
    try:
        env.run()
        probe = (
            "import tools.code_execution_tool as m;"
            "a,_=m._execute_in_env('x');"
            "b,src=m.execute_code_local('x');"
            "print(sorted(a), sorted(b), repr(src), sorted(m.build_execute_code_schema()))"
        )
        out = subprocess.run([sys.executable, "-c", probe], cwd=str(env.tmp),
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace",
                             env={**_env(), "PYTHONPATH": str(env.tmp)})
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == "[] [] '' []", out.stdout
    finally:
        env.cleanup()


# ── 멱등성·되돌리기 ──────────────────────────────────────────────────────────

def test_apply_is_idempotent():
    env = _FakeHermes()
    try:
        env.run()
        once = env.source()
        second = env.run()
        assert second.returncode == EXIT_OK, second.stdout
        assert "이미 적용" in second.stdout, second.stdout
        assert env.source() == once, "두 번째 적용이 파일을 또 바꿨다"
    finally:
        env.cleanup()


def test_broken_state_is_repaired():
    """마커는 있는데 결과가 어긋났으면 되돌린 뒤 다시 적용해야 한다.

    마커 유무로만 "이미 적용" 을 판단하면 반쯤 적용된 상태가 영영 남는다.
    되돌리지 않고 재적용하면 fail-open 이 이미 지워져 있어 패턴 검증이 0곳으로
    실패한다 — 되돌리기가 함께 있어야 복구가 된다.
    """
    env = _FakeHermes()
    try:
        env.run()
        broken = env.source().replace("SANDBOX_ALLOWED_TOOLS = frozenset()",
                                      'SANDBOX_ALLOWED_TOOLS = frozenset(["terminal"])')
        env.target.write_text(broken, encoding="utf-8")
        assert env.run("--check").returncode == EXIT_NOT_APPLIED

        result = env.run()
        assert result.returncode == EXIT_OK, result.stdout + result.stderr
        assert "어긋났습니다" in result.stdout, result.stdout
        assert "SANDBOX_ALLOWED_TOOLS = frozenset()" in env.source()
        assert '"terminal",' not in env.source()
        assert env.run("--verify").returncode == EXIT_OK
    finally:
        env.cleanup()


def test_check_reports_state_without_changing():
    env = _FakeHermes()
    try:
        before = env.source()
        result = env.run("--check")
        assert result.returncode == EXIT_NOT_APPLIED, result.stdout
        assert env.source() == before, "--check 가 파일을 바꿨다"

        env.run()
        assert env.run("--check").returncode == EXIT_OK
    finally:
        env.cleanup()


def test_verify_checks_runtime_values():
    env = _FakeHermes()
    try:
        assert env.run("--verify").returncode == EXIT_NOT_APPLIED
        env.run()
        result = env.run("--verify")
        assert result.returncode == EXIT_OK, result.stdout + result.stderr
    finally:
        env.cleanup()


def test_revert_restores_the_original():
    env = _FakeHermes()
    try:
        before = env.source()
        env.run()
        assert env.source() != before
        assert env.run("--revert").returncode == EXIT_OK
        assert env.source() == before, "되돌린 파일이 원본과 다르다"
    finally:
        env.cleanup()


# ── 실패해야 하는 것 ─────────────────────────────────────────────────────────

def test_unknown_layout_fails_loudly():
    """패턴이 안 맞으면 **조용히 넘어가지 않고** 전용 exit code 로 실패한다.

    보안 통제라 "적용 안 됐는데 성공처럼 보이는" 게 제일 나쁘다. start-gateway 가
    이 코드를 보고 code_execution 을 끌 수 있어야 한다.
    """
    broken = FIXTURE.replace("if not sandbox_tools:", "if not sandbox_tools_renamed:")
    env = _FakeHermes(broken)
    try:
        before = env.source()
        result = env.run()
        assert result.returncode == EXIT_PATTERN, f"rc={result.returncode}\n{result.stdout}"
        assert env.source() == before, "패턴이 안 맞는데 파일을 건드렸다"
    finally:
        env.cleanup()


def test_partial_layout_does_not_half_apply():
    """fail-open 이 한 곳만 있으면(구조 변경) 아무것도 바꾸지 않는다."""
    half = FIXTURE.replace(
        """    if not sandbox_tools:
        sandbox_tools = SANDBOX_ALLOWED_TOOLS

    effective_task_id""",
        """    effective_task_id""")
    env = _FakeHermes(half)
    try:
        before = env.source()
        result = env.run()
        assert result.returncode == EXIT_PATTERN, f"rc={result.returncode}\n{result.stdout}"
        assert env.source() == before, "부분 적용이 일어났다"
    finally:
        env.cleanup()


def main() -> int:
    if not PATCHER.is_file():
        print(f"  ERROR 패처가 없습니다: {PATCHER}")
        return 1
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
            # ⚠️ 예상 못 한 예외는 **어디서** 났는지가 곧 원인이다. 종류와 메시지만
            #    찍으면 "AttributeError: module 'os' has no attribute 'geteuid'" 를
            #    보고도 어느 파일 몇 번째 줄인지 몰라 한참 헤맨다(실제로 그랬다).
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            # 첫 프레임은 항상 이 main() 의 fn() 호출이라 정보가 없다 — 뺀다.
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
