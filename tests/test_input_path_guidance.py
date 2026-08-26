"""LLM 에게 알려주는 데이터 경로가 실행부와 맞는가.

왜 따로 시험하나
───────────────────────────────────────────────────────────────────────────────
격리를 켜면 스테이징 폴더는 샌드박스 안에 /input 으로 bind 되고, **호스트 경로는
아예 존재하지 않는다.** 그런데 LLM 에게 경로를 알려주는 쪽(플러그인의
pre_llm_call)은 실행부와 다른 코드다. 둘이 갈리면 이렇게 된다:

    격리 ✅  파일 접근 차단됨
    계산 ❌  manifest.json 을 못 찾아 execute_code 가 죽음

개발서버에서 격리를 켠 직후 정확히 이 일이 났다. 막는 것만 되고 계산이 깨지면
그것도 실패다 — 이 프로젝트에서 두 가지는 늘 같이 성립해야 한다.

여기서는 안내 문구를 실제로 만들어 보고, 감쌀 때와 안 감쌀 때 각각 맞는 경로가
들어가는지 본다. 판단은 sandbox_exec.will_wrap() 한 곳에 있어야 한다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_input_path_guidance.py
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from unittest import mock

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

from qai_utils import sandbox_exec as sx  # noqa: E402

PLUGIN = REPO_ROOT / ".hermes" / "plugins" / "qai-data-reference" / "__init__.py"


def _plugin():
    """플러그인을 모듈로 읽는다 — 패키지가 아니라 경로로 심겨 있다."""
    spec = importlib.util.spec_from_file_location("_qai_ref_plugin", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)          # type: ignore[union-attr]
    return module


REF = "sess-1+REF_20260826_000000_abcdefghij"


# ── will_wrap 이 wrap 과 같은 판단을 하는가 ──────────────────────────────────

def test_will_wrap_matches_wrap():
    """안내와 실행이 갈리면 안 된다 — 같은 조건에서 같은 답이 나와야 한다."""
    cases = [
        ("off", True), ("off", False),
        ("auto", True), ("auto", False),
        ("require", True),
    ]
    for policy, available in cases:
        with mock.patch.dict(os.environ, {sx.POLICY_ENV: policy}), \
             mock.patch.object(sx, "availability", lambda a=available: (a, "테스트")):
            predicted = sx.will_wrap()
            argv, _, _ = sx.wrap(["/usr/bin/python3", "/tmp/hs/script.py"], "/tmp/hs", {},
                                 tmpdir="/tmp/hs", task_id="t")
            actually_wrapped = argv[0] != "/usr/bin/python3"
        assert predicted == actually_wrapped, (
            f"policy={policy} available={available}: "
            f"will_wrap={predicted} 인데 실제로는 wrapped={actually_wrapped}")


def test_require_without_bwrap_is_treated_as_wrapping():
    """require + bwrap 없음 = 실행 자체가 막힌다. 경로 안내는 의미가 없다."""
    with mock.patch.dict(os.environ, {sx.POLICY_ENV: "require"}), \
         mock.patch.object(sx, "availability", lambda: (False, "없음")):
        assert sx.will_wrap() is True
        try:
            sx.wrap(["python", "/x/s.py"], "/x", {}, tmpdir="/x", task_id="t")
        except sx.SandboxUnavailable:
            pass
        else:
            raise AssertionError("require 인데 예외가 안 났다")


# ── 안내 문구가 맞는 경로를 담는가 ───────────────────────────────────────────

def test_guidance_points_at_input_when_sandboxed():
    """격리되면 /input 이어야 한다 — 호스트 경로는 샌드박스 안에 없다."""
    plugin = _plugin()
    if plugin._store_stage_dir_for is None:
        raise AssertionError("스테이징 모듈을 못 불러왔다 — 이 테스트가 무의미해진다")
    host = str(plugin._store_stage_dir_for(REF))

    with mock.patch.object(sx, "will_wrap", lambda: True):
        text = plugin._execute_code_context(REF)

    assert sx.INPUT_DIR in text, text[-800:]
    assert host not in text, f"호스트 경로가 남아 있다 — 샌드박스 안에는 없는 경로다: {host}"


def test_guidance_points_at_host_path_when_not_sandboxed():
    """격리를 안 하면(로컬 Windows·QAI_SANDBOX_EXEC=off) 호스트 경로가 맞다."""
    plugin = _plugin()
    host = str(plugin._store_stage_dir_for(REF))

    with mock.patch.object(sx, "will_wrap", lambda: False):
        text = plugin._execute_code_context(REF)

    assert host in text, text[-800:]


def test_guidance_prefers_the_env_var():
    """안내가 틀려도 코드가 스스로 맞는 곳을 보게 한다 — 이중 안전장치.

    자식 프로세스의 QAI_INPUT_DIR 이 그 시점의 정답이다(build_argv 가 넣는다).
    """
    plugin = _plugin()
    with mock.patch.object(sx, "will_wrap", lambda: True):
        text = plugin._execute_code_context(REF)
    assert "QAI_INPUT_DIR" in text, text[-800:]


def test_build_argv_sets_the_env_var_it_promises():
    """안내가 약속한 QAI_INPUT_DIR 을 실행부가 실제로 넣어야 한다."""
    import tempfile
    staging = tempfile.mkdtemp(prefix="qai-stage-test-")
    try:
        argv, _ = sx.build_argv(child_python=sys.executable, script_path="/tmp/x/s.py",
                                runner_dir="/tmp/x", staging_dir=staging, timeout_s=60)
    finally:
        os.rmdir(staging)
    assert f"QAI_INPUT_DIR={sx.INPUT_DIR}" in argv, [a for a in argv if "QAI_" in a]
    # 스테이징이 실제로 /input 으로 bind 되는지도 같이 본다 — 환경변수만 맞고
    # 마운트가 없으면 빈 디렉터리를 읽게 된다.
    assert sx.INPUT_DIR in argv, argv[-30:]


def test_no_staging_means_no_promise():
    """스테이징이 없으면 QAI_INPUT_DIR 도 없어야 한다 — 없는 곳을 가리키면 안 된다."""
    argv, _ = sx.build_argv(child_python=sys.executable, script_path="/tmp/x/s.py",
                            runner_dir="/tmp/x", staging_dir=None, timeout_s=60)
    assert not any(a.startswith("QAI_INPUT_DIR=") for a in argv), \
        [a for a in argv if "QAI_" in a]


# ── 격리가 깨졌을 때 execute_code 만 막는가 ──────────────────────────────────

def _gate(policy: str, isolated: bool, why: str = "테스트 사유"):
    """플러그인의 차단 판정을 격리 상태를 흉내내어 부른다."""
    plugin = _plugin()
    import qai_utils.patch_probe as pp
    with mock.patch.dict(os.environ, {sx.POLICY_ENV: policy}), \
         mock.patch.object(pp, "execute_code_isolation_status", lambda: (isolated, why)):
        return plugin._execute_code_isolation_block()


def test_broken_isolation_blocks_execute_code_under_require():
    """require + 격리 깨짐 = execute_code 만 막는다."""
    blocked = _gate("require", isolated=False, why="sandbox_exec: 패치가 없습니다")
    assert blocked is not None, "격리가 깨졌는데 통과시켰다"
    assert blocked["action"] == "block", blocked
    assert "sandbox_exec: 패치가 없습니다" in blocked["message"], blocked["message"]


def test_block_message_tells_the_llm_not_to_retry():
    """같은 호출을 반복하면 턴만 태운다 — 재시도 금지를 명시해야 한다."""
    blocked = _gate("require", isolated=False)
    assert blocked is not None
    assert "반복하지 마세요" in blocked["message"], blocked["message"]
    # 다른 기능은 살아 있다는 사실도 알려야 한다 — 아니면 LLM 이 전부 포기한다.
    assert "다른 기능은 정상" in blocked["message"], blocked["message"]


def test_healthy_isolation_does_not_block():
    """멀쩡한데 막으면 기능이 통째로 죽는다 — 그게 이 차단의 최악 실패다."""
    assert _gate("require", isolated=True) is None


def test_auto_and_off_never_block():
    """auto 는 '되면 하고 안 되면 만다', off 는 일부러 끈 것 — 둘 다 막지 않는다.

    로컬(Windows)에서 개발이 막히면 안 된다.
    """
    assert _gate("auto", isolated=False) is None
    assert _gate("off", isolated=False) is None


def test_gate_failure_does_not_block():
    """판정 자체가 터지면 막지 않는다 — 진단이 본 기능을 죽이면 안 된다."""
    plugin = _plugin()
    import qai_utils.patch_probe as pp

    def boom():
        raise RuntimeError("판정 실패")

    with mock.patch.dict(os.environ, {sx.POLICY_ENV: "require"}), \
         mock.patch.object(pp, "execute_code_isolation_status", boom):
        assert plugin._execute_code_isolation_block() is None


def test_isolation_status_is_not_optimistic_when_it_cannot_tell():
    """상태를 못 읽으면 '안전' 이라고 말하지 않는다 — 모르는 것은 괜찮은 것이 아니다."""
    import qai_utils.patch_probe as pp
    pp._status_cache = None
    with mock.patch.object(pp, "collect", lambda: (_ for _ in ()).throw(OSError("못 읽음"))):
        ok, why = pp.execute_code_isolation_status()
    pp._status_cache = None
    assert ok is False, why
    assert "확인하지 못했" in why, why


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
