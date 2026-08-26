"""apply_sandbox_exec 패처 — Popen 이 정말 감싼 argv 를 쓰는가.

왜 fixture 를 만들어 시험하나
───────────────────────────────────────────────────────────────────────────────
대상은 site-packages 의 Hermes(tools/code_execution_tool.py)라 이 저장소에도 CI 에도
없다. 안 시험하면 "패턴이 안 맞아 조용히 미적용" 을 사장님 PC 에서야 알게 되는데,
이건 보안 통제라 그게 곧 격리 없이 도는 상태다.

그래서 실측한 구조를 본뜬 fixture 를 임시 tools 패키지로 심어 패처를 돌리고,
**패치된 코드를 실제로 실행해서** 감싼 argv 가 Popen 에 들어가는지 확인한다.
문자열 검사만 하면 들여쓰기가 어긋나 SyntaxError 가 나도 통과한다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_sandbox_exec_patch.py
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
PATCHER = REPO_ROOT / "patches" / "apply_sandbox_exec.py"

EXIT_OK, EXIT_NOT_APPLIED, EXIT_PATTERN, EXIT_VERIFY = 0, 1, 2, 3

# fixture 가 os.path.join(tmpdir, "script.py") 를 쓰므로 구분자가 OS 마다 다르다.
# 기대값을 "/tmp/hs/script.py" 로 못 박으면 Windows 에서만 실패한다 — 제품 버그가
# 아니라 테스트 이식성 문제라, 같은 방식으로 만들어 비교한다.
UNWRAPPED = ["PYTHON", __import__("os").path.join("/tmp/hs", "script.py")]

# Hermes v0.20.4 의 Popen 블록을 실측대로 옮긴 것. 앞뒤에 다른 코드를 두어
# 패처가 줄번호가 아니라 본문으로 찾는지도 함께 본다.
FIXTURE = '''"""가짜 code_execution_tool — 패처 시험용."""

import os
import subprocess

DEFAULT_TIMEOUT = 120


def _get_execution_mode():
    return "strict"


def _resolve_child_python(mode):
    return "PYTHON"


def _resolve_child_cwd(mode, tmpdir, task_id=""):
    return tmpdir


def execute_code_local(code, task_id=None, enabled_tools=None, tmpdir="/tmp/hs",
                       timeout=DEFAULT_TIMEOUT, child_env=None):
    """로컬 실행 경로."""
    child_env = dict(child_env or {})
    child_env["TZ"] = "UTC"

    # 실제 Hermes 는 이 Popen 이 중첩 블록 안에 있어 들여쓰기가 8칸이다.
    if True:
        _mode = _get_execution_mode()
        _child_python = _resolve_child_python(_mode)
        _child_cwd = _resolve_child_cwd(_mode, tmpdir, task_id=task_id or "")
        _script_path = os.path.join(tmpdir, "script.py")

        proc = subprocess.Popen(
            [_child_python, _script_path],
            cwd=_child_cwd,
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            creationflags=0,
        )
        return proc
'''


# 같은 코드를 **4칸 들여쓰기**로 둔 변형. Hermes 가 블록 구조를 바꾸면 이렇게 된다.
FIXTURE_FLAT = FIXTURE.replace(
    "    # 실제 Hermes 는 이 Popen 이 중첩 블록 안에 있어 들여쓰기가 8칸이다.\n    if True:\n",
    "",
).replace("\n        ", "\n    ")


class _FakeHermes:
    def __init__(self, fixture: str = FIXTURE):
        self.tmp = Path(tempfile.mkdtemp(prefix="qai-execpatch-"))
        pkg = self.tmp / "tools"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        self.target = pkg / "code_execution_tool.py"
        self.target.write_text(fixture, encoding="utf-8")

    def run(self, *args: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
        import os as _os
        env = {k: v for k, v in _os.environ.items() if k != "PYTHONPATH"}
        # 레포도 함께 올린다 — 패치된 코드가 qai_utils 를 import 한다.
        env["PYTHONPATH"] = f"{self.tmp}{_os.pathsep}{REPO_ROOT}"
        env["PYTHONIOENCODING"] = "utf-8"
        env.update(extra_env or {})
        return subprocess.run([sys.executable, str(PATCHER), *args],
                              cwd=str(self.tmp), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env)

    def source(self) -> str:
        return self.target.read_text(encoding="utf-8")

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


def _exec_probe(env: _FakeHermes, extra_env: dict | None = None) -> str:
    """패치된 모듈을 **실제로 실행**해 Popen 에 들어간 argv 를 찍는다."""
    import os as _os

    probe = (
        "import subprocess, json\n"
        "seen = {}\n"
        "class FakeProc:\n"
        "    pass\n"
        "def fake_popen(argv, **kw):\n"
        "    seen['argv'] = list(argv); seen['cwd'] = kw.get('cwd')\n"
        "    return FakeProc()\n"
        "subprocess.Popen = fake_popen\n"
        "import tools.code_execution_tool as m\n"
        "m.execute_code_local('x', task_id='t', tmpdir='/tmp/hs')\n"
        "print(json.dumps(seen))\n"
    )
    run_env = {k: v for k, v in _os.environ.items() if k != "PYTHONPATH"}
    run_env["PYTHONPATH"] = f"{env.tmp}{_os.pathsep}{REPO_ROOT}"
    run_env["PYTHONIOENCODING"] = "utf-8"
    run_env.update(extra_env or {})
    out = subprocess.run([sys.executable, "-c", probe], cwd=str(env.tmp),
                         capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=run_env)
    if out.returncode != 0:
        raise AssertionError(f"패치된 모듈 실행 실패:\n{out.stderr[-900:]}")
    return out.stdout.strip().splitlines()[-1]


# ── 적용 ────────────────────────────────────────────────────────────────────

def test_apply_succeeds():
    env = _FakeHermes()
    try:
        result = env.run()
        assert result.returncode == EXIT_OK, result.stdout + result.stderr
        assert "_qai_argv," in env.source(), env.source()[-600:]
    finally:
        env.cleanup()


def test_patched_module_still_compiles():
    """들여쓰기가 어긋나면 여기서 걸린다 — 문자열 검사만으로는 못 잡는다."""
    import ast
    env = _FakeHermes()
    try:
        env.run()
        ast.parse(env.source())
    finally:
        env.cleanup()


def test_popen_receives_the_wrapped_argv():
    """실제로 실행해서 Popen 이 감싼 argv 를 받는지 본다."""
    import json
    if not _bwrap_available():
        print("       (bwrap 없음 — 감싸기 검증 건너뜀)")
        return
    env = _FakeHermes()
    try:
        env.run()
        seen = json.loads(_exec_probe(env, {"QAI_SANDBOX_EXEC": "auto"}))
        assert seen["argv"][0] != "PYTHON", f"감싸지지 않았다: {seen['argv'][:3]}"
        assert "bwrap" in seen["argv"], seen["argv"][:12]
        assert "--unshare-net" in seen["argv"], seen["argv"]
        # 바깥 cwd 는 확실히 존재하는 곳이어야 한다(안쪽은 --chdir 이 정한다).
        assert seen["cwd"] == "/", seen["cwd"]
    finally:
        env.cleanup()


def test_off_policy_leaves_the_command_alone():
    """QAI_SANDBOX_EXEC=off 면 원래 명령 그대로 — 임시 해제 경로."""
    import json
    env = _FakeHermes()
    try:
        env.run()
        seen = json.loads(_exec_probe(env, {"QAI_SANDBOX_EXEC": "off"}))
        assert seen["argv"] == UNWRAPPED, seen["argv"]
        assert seen["cwd"] == "/tmp/hs", seen["cwd"]
    finally:
        env.cleanup()


def test_baked_repo_path_works_without_pythonpath():
    """레포 경로를 패치에 박아 넣으므로 PYTHONPATH 에 없어도 격리가 걸린다.

    게이트웨이의 sys.path 가 배포마다 다른 것에 기대지 않는다 — 실제로 패처를
    독립 실행했을 때 qai_utils 를 못 찾아 --verify 가 죽은 적이 있다.
    """
    import json
    import os as _os
    if not _bwrap_available():
        print("       (bwrap 없음 — 감싸기 검증 건너뜀)")
        return
    env = _FakeHermes()
    try:
        env.run()
        probe_env = {k: v for k, v in _os.environ.items() if k != "PYTHONPATH"}
        probe_env["PYTHONPATH"] = str(env.tmp)          # 레포를 뺀다
        probe_env["PYTHONIOENCODING"] = "utf-8"
        probe_env["QAI_SANDBOX_EXEC"] = "auto"
        out = subprocess.run(
            [sys.executable, "-c",
             "import subprocess, json\n"
             "seen={}\n"
             "subprocess.Popen = lambda argv, **kw: seen.update(argv=list(argv)) or object()\n"
             "import tools.code_execution_tool as m\n"
             "m.execute_code_local('x', task_id='t', tmpdir='/tmp/hs')\n"
             "print(json.dumps(seen))\n"],
            cwd=str(env.tmp), capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=probe_env)
        assert out.returncode == 0, out.stderr[-600:]
        seen = json.loads(out.stdout.strip().splitlines()[-1])
        assert "bwrap" in seen["argv"], f"레포를 뺐더니 안 감싸졌다: {seen['argv'][:5]}"
    finally:
        env.cleanup()


def test_missing_repo_falls_back_to_unwrapped():
    """박아 넣은 경로가 사라지면(레포 삭제·이동) 격리는 못 하되 실행은 되어야 한다.

    임포트 실패로 execute_code 자체가 죽으면 안 된다 — 격리는 편의가 아니지만,
    그것 때문에 기능이 통째로 멈추는 것도 답이 아니다. 대신 기동 시 --verify 가
    경로 불일치를 잡아 배포에서 드러난다.
    """
    import json
    import os as _os
    env = _FakeHermes()
    try:
        env.run()
        # 박힌 경로를 없는 곳으로 바꿔 "레포가 사라진" 상태를 만든다.
        source = env.source().replace(repr(str(REPO_ROOT)), repr("/nonexistent/qai"))
        env.target.write_text(source, encoding="utf-8")

        probe_env = {k: v for k, v in _os.environ.items() if k != "PYTHONPATH"}
        probe_env["PYTHONPATH"] = str(env.tmp)
        probe_env["PYTHONIOENCODING"] = "utf-8"
        out = subprocess.run(
            [sys.executable, "-c",
             "import subprocess, json\n"
             "seen={}\n"
             "subprocess.Popen = lambda argv, **kw: seen.update(argv=list(argv)) or object()\n"
             "import tools.code_execution_tool as m\n"
             "m.execute_code_local('x', task_id='t', tmpdir='/tmp/hs')\n"
             "print(json.dumps(seen))\n"],
            cwd=str(env.tmp), capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=probe_env)
        assert out.returncode == 0, out.stderr[-600:]
        seen = json.loads(out.stdout.strip().splitlines()[-1])
        assert seen["argv"] == UNWRAPPED, seen["argv"]
    finally:
        env.cleanup()


def test_stale_patch_is_refreshed_automatically():
    """옛 버전 패치가 걸려 있으면 되돌린 뒤 다시 적용해야 한다.

    운영에서 실제로 교착이 났다 — 패치 본문에 레포 경로를 박는 변경을 했더니
    apply 는 마커만 보고 "이미 적용" 으로 넘어가고, --verify 는 "경로 불일치" 로
    막아서 어느 쪽으로도 못 나갔다. 마커 유무가 아니라 **내용이 지금 버전인가**로
    판정해야 한다.
    """
    env = _FakeHermes()
    try:
        env.run()
        # 레포 경로가 없던 옛 패치 모양으로 되돌린다.
        stale = env.source()
        marker_line = [l for l in stale.splitlines() if "_qai_sys.path.insert" in l]
        assert marker_line, "박힌 경로가 없다 — 테스트 전제가 깨졌다"
        stale = "\n".join(l for l in stale.splitlines()
                          if "_qai_sys" not in l and "레포 경로를 패치 시점에" not in l
                          and "않는다. 레포를 옮기면" not in l)
        env.target.write_text(stale, encoding="utf-8")
        assert "_qai_sys" not in env.source()

        result = env.run()
        assert result.returncode == EXIT_OK, result.stdout + result.stderr
        assert "낡았습니다" in result.stdout, result.stdout
        assert repr(str(REPO_ROOT)) in env.source(), "새로 적용되지 않았다"

        assert env.run("--verify").returncode == EXIT_OK, env.run("--verify").stdout
    finally:
        env.cleanup()


def test_check_reports_a_stale_patch():
    env = _FakeHermes()
    try:
        env.run()
        stale = env.source().replace(repr(str(REPO_ROOT)), repr("/old/path"))
        env.target.write_text(stale, encoding="utf-8")
        result = env.run("--check")
        assert result.returncode == EXIT_NOT_APPLIED, result.stdout
        assert "낡았습니다" in result.stdout, result.stdout
    finally:
        env.cleanup()


def test_verify_catches_a_moved_repo():
    """레포를 옮기면 박힌 경로가 낡는다 — --verify 가 잡아야 한다."""
    env = _FakeHermes()
    try:
        env.run()
        source = env.source().replace(repr(str(REPO_ROOT)), repr("/moved/qai"))
        env.target.write_text(source, encoding="utf-8")
        result = env.run("--verify")
        assert result.returncode == EXIT_VERIFY, f"rc={result.returncode}\n{result.stdout}"
        assert "레포 경로가 지금 위치와 다릅니다" in result.stdout, result.stdout
    finally:
        env.cleanup()


# ── 멱등·되돌리기·실패 ────────────────────────────────────────────────────────

def test_apply_is_idempotent():
    env = _FakeHermes()
    try:
        env.run()
        once = env.source()
        again = env.run()
        assert again.returncode == EXIT_OK and "이미 적용" in again.stdout, again.stdout
        assert env.source() == once
    finally:
        env.cleanup()


def test_revert_restores_the_original():
    env = _FakeHermes()
    try:
        before = env.source()
        env.run()
        assert env.source() != before
        assert env.run("--revert").returncode == EXIT_OK
        assert env.source() == before
    finally:
        env.cleanup()


def test_unknown_layout_fails_loudly():
    """패턴이 안 맞으면 조용히 넘어가지 않는다 — start-gateway 가 기동을 멈춘다."""
    broken = FIXTURE.replace("[_child_python, _script_path],", "[_child_python, _other],")
    env = _FakeHermes(broken)
    try:
        before = env.source()
        result = env.run()
        assert result.returncode == EXIT_PATTERN, f"rc={result.returncode}\n{result.stdout}"
        assert env.source() == before, "패턴이 안 맞는데 파일을 건드렸다"
    finally:
        env.cleanup()


def test_pattern_survives_a_different_indent():
    """들여쓰기가 바뀌어도 붙어야 한다.

    이 Popen 은 중첩 블록 안이라 지금 8칸인데, Hermes 가 블록 구조를 바꾸면
    칸수가 달라진다. 그때 "패턴 없음" 으로 실패하면 보안 패치가 안 걸린 채
    배포가 막힌다 — 들여쓰기를 고정하지 않는 이유다.
    """
    import ast
    ast.parse(FIXTURE_FLAT)          # 변형 자체가 성한지 먼저 본다
    env = _FakeHermes(FIXTURE_FLAT)
    try:
        result = env.run()
        assert result.returncode == EXIT_OK, result.stdout
        ast.parse(env.source())      # 감싼 뒤에도 문법이 성해야 한다
        assert "_qai_argv," in env.source()
    finally:
        env.cleanup()


def test_backup_name_differs_from_toolgate():
    """대상 파일이 toolgate 패치와 같다 — 백업이 서로 덮어쓰면 revert 가 망가진다."""
    source = PATCHER.read_text(encoding="utf-8")
    assert ".py.sandboxexec.orig" in source, "백업 이름이 toolgate 와 겹친다"


def _bwrap_available() -> bool:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from qai_utils import sandbox_exec
    return sandbox_exec.availability()[0]


def test_verify_separates_patch_health_from_bwrap_availability():
    """--verify 는 "패치가 걸렸나" 만 판정한다 — bwrap 유무로 실패하면 안 된다.

    둘은 다른 질문이고 고치는 방법도 다르다(패처·레포 경로 / bubblewrap 설치).
    섞어 놓으면 기동 스크립트가 "패치를 적용하지 못했습니다" 를 띄우는데 **패치는
    멀쩡한** 상황이 나온다 — 사실이 아닌 말을 하니 원인을 엉뚱한 데서 찾게 된다.
    로컬 Windows 는 bwrap 이 없는 게 정상인데 매번 그 경고가 떴다.

    게다가 지금은 그 상태가 처리된 상태다: require 이면 플러그인 훅이 execute_code
    하나만 막고 나머지는 정상 동작한다. 실패가 아니라 정보다.
    """
    env = _FakeHermes()
    try:
        env.run()
        for policy in ("require", "auto", "off"):
            # bwrap 이 없는 상태를 만든다(Windows 와 같은 상황).
            # PATH 를 비워 bwrap 을 못 찾게 한다 — 없는 상태를 흉내내는 게 아니라
            # 실제로 shutil.which 가 못 찾는 상태를 만든다(sys.executable 은 절대경로).
            result = env.run("--verify", extra_env={"QAI_SANDBOX_EXEC": policy, "PATH": ""})
            assert result.returncode == EXIT_OK, (
                f"policy={policy} 에서 --verify 가 실패했다 — 패치는 멀쩡한데:\n"
                + (result.stdout or "") + (result.stderr or ""))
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
