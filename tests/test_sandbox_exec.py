"""execute_code 를 bubblewrap 으로 감싸기 — 갇히면서 계산은 되는가.

두 가지를 동시에 만족해야 한다. 하나만 되면 쓸모가 없다:

    격리   QAI 소스·네트워크·호스트 파일이 안 보인다
    기능   pandas 로 전수 계산이 된다

bwrap 이 없는 환경(로컬 Windows 등)에서는 실제 실행 검증을 건너뛰고 argv 조립과
정책 분기만 본다 — 그건 어디서든 돌아야 한다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_sandbox_exec.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils import exec_handoff, sandbox_exec as sx  # noqa: E402

# ⚠️ 여기서 확인하는 이유: 설치본(site-packages)이 남아 있으면 새 테스트 파일이
#    낡은 모듈을 시험하게 된다. 그러면 "고쳤는데 왜 계속 터지지" 로 시간을 버린다.
#    실제로 Windows 에서 os.geteuid AttributeError 가 그렇게 보였다.
_LOADED_FROM = Path(sx.__file__).resolve()
if REPO_ROOT not in _LOADED_FROM.parents:
    raise SystemExit(
        f"이 테스트는 레포의 qai_utils 를 시험해야 합니다.\n"
        f"  기대: {REPO_ROOT / 'qai_utils' / 'sandbox_exec.py'}\n"
        f"  실제: {_LOADED_FROM}\n"
        f"설치본이 잡히고 있습니다 — `pip uninstall qai` 하거나 그 사본을 지우세요.")

HAVE_BWRAP = sx.availability()[0]


def _stage(rows: int = 115) -> tuple[Path, Path, dict]:
    """Hermes 의 tmpdir 과 스테이징 디렉터리를 실제 모양대로 만든다."""
    import pandas as pd

    tmpdir = Path(tempfile.mkdtemp(prefix="hermes_sandbox_"))
    staging = Path(tempfile.mkdtemp(prefix="qai-stage-"))
    frame = pd.DataFrame([
        {"LOT_ID": f"{i:07d}", "itl_spec2": "UCL" if i % 4 == 0 else "LCL",
         "MEASURE_VALUE": 9.5 + i * 0.37} for i in range(rows)])
    (staging / "dataset_0.json").write_text(frame.to_json(orient="table"), encoding="utf-8")
    (staging / "manifest.json").write_text(json.dumps(
        {"artifacts": [{"path": "dataset_0.json", "rows": rows, "title": "SPC INTLK"}]}),
        encoding="utf-8")
    expected = {"rows": rows,
                "ucl": int((frame.itl_spec2 == "UCL").sum()),
                "mean": round(float(frame.MEASURE_VALUE.mean()), 3)}
    return tmpdir, staging, expected


def _run(tmpdir: Path, staging: Path, code: str) -> subprocess.CompletedProcess:
    (tmpdir / "script.py").write_text(code, encoding="utf-8")
    exec_handoff.clear()
    exec_handoff.set_staging_dir("task-test", str(staging))
    argv, cwd, env = sx.wrap([sys.executable, str(tmpdir / "script.py")], str(tmpdir), {},
                             tmpdir=str(tmpdir), task_id="task-test", timeout_s=60)
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=180)


def _cleanup(*paths: Path) -> None:
    for path in paths:
        shutil.rmtree(path, ignore_errors=True)


# ── argv·정책 (bwrap 없어도 돈다) ──────────────────────────────────────────────

def test_policy_reads_the_env():
    # ⚠️ 값은 ASCII 로 둔다. LANG 이 없는 컨테이너에서는 os.environ 이 ascii 로
    #    인코딩해 한글 값을 넣는 것 자체가 터진다 — 제품이 아니라 테스트가 죽는다.
    for value, expected in (("", "auto"), ("require", "require"), ("OFF", "off"),
                            ("nonsense", "auto")):
        with mock.patch.dict(os.environ, {sx.POLICY_ENV: value}):
            assert sx.policy() == expected, value


def test_off_returns_the_command_untouched():
    with mock.patch.dict(os.environ, {sx.POLICY_ENV: "off"}):
        argv, cwd, env = sx.wrap(["python", "/x/script.py"], "/x", {"A": "1"},
                                 tmpdir="/x", task_id="t")
    assert argv == ["python", "/x/script.py"] and cwd == "/x" and env == {"A": "1"}


def test_require_raises_when_unavailable():
    """개발·운영은 require 로 둔다 — 격리 없이 도는 것을 막는 마지막 방어선."""
    with mock.patch.dict(os.environ, {sx.POLICY_ENV: "require"}), \
         mock.patch.object(sx, "availability", lambda: (False, "없음")):
        try:
            sx.wrap(["python", "/x/s.py"], "/x", {}, tmpdir="/x", task_id="t")
        except sx.SandboxUnavailable as e:
            assert "require" in str(e), e
        else:
            raise AssertionError("require 인데 예외가 안 났다")


def test_auto_falls_back_when_unavailable():
    """로컬(Windows)에서 개발이 막히면 안 된다."""
    with mock.patch.dict(os.environ, {sx.POLICY_ENV: "auto"}), \
         mock.patch.object(sx, "availability", lambda: (False, "없음")):
        argv, _, _ = sx.wrap(["python", "/x/s.py"], "/x", {}, tmpdir="/x", task_id="t")
    assert argv == ["python", "/x/s.py"], argv


def test_availability_checks_every_command_argv_uses():
    """argv 가 부르는 외부 명령은 전부 가용성 검사에 들어 있어야 한다.

    하나라도 빠지면 기동 검사는 통과하고 **실행할 때** 알 수 없이 죽는다. 셸 없는
    서버에서는 그게 제일 나쁘다 — 원인을 볼 방법이 없다. 실제로 setpriv 가 빠져
    있었다(강등을 건너뛸 때도 --no-new-privs 용으로 항상 붙는데도).

    argv 를 직접 만들어 거기 든 명령으로 검사하므로, 나중에 명령을 하나 더
    끼워 넣으면 이 테스트가 그것도 잡는다.
    """
    def _argv(euid: int) -> list[str]:
        with mock.patch.object(os, "geteuid", lambda: euid, create=True), \
             mock.patch.object(sx, "_traversable_by_others", lambda p: True), \
             mock.patch.object(sx, "_python_binds", lambda p: ([], [])):
            argv, _ = sx.build_argv(child_python="/opt/py/bin/python3",
                                    script_path="/tmp/x/s.py", runner_dir="/tmp/x",
                                    staging_dir=None, timeout_s=60)
        return argv

    dropped, plain = _argv(0), _argv(1000)      # uid 강등하는 경로 / 안 하는 경로

    # bwrap 앞의 래퍼들만 본다 — 그 뒤는 bwrap 자신의 인자다.
    used = set()
    for argv in (dropped, plain):
        for token in argv[:argv.index("bwrap")]:
            if not token.startswith("-") and "=" not in token:
                used.add(token)
    used.add("env")                       # argv 에는 /usr/bin/env 절대경로로 들어간다
    used.discard("60")                    # timeout 인자

    # ⚠️ os.name 은 availability() 를 부르는 동안만 바꾼다. Windows 에서는 첫 줄이
    #    "리눅스 전용" 으로 즉시 반환해 명령 검사까지 가지도 않는다(그 자체는 옳다).
    #    그렇다고 전역으로 바꾸면 pathlib 이 WindowsPath 를 만들려다 죽으므로
    #    build_argv 바깥에서, 이 호출만 감싼다.
    for command in sorted(used):
        with mock.patch.object(sx.os, "name", "posix"), \
             mock.patch.object(sx.shutil, "which",
                               lambda name, _bad=command: None if name == _bad else "/usr/bin/" + name):
            ok, reason = sx.availability()
        assert not ok, f"{command} 가 없는데 availability() 가 통과시켰다"
        assert command in reason, f"{command} 가 없다는 사실이 이유에 안 나온다: {reason}"


def test_argv_never_mounts_the_qai_tree():
    """QAI 레포가 마운트 목록에 있으면 격리의 의미가 없다."""
    argv, _ = sx.build_argv(child_python=sys.executable, script_path="/tmp/x/script.py",
                            runner_dir="/tmp/x", staging_dir=None, timeout_s=60)
    qai_root = str(REPO_ROOT.resolve())
    mounted = [argv[i + 1] for i, a in enumerate(argv)
               if a in ("--ro-bind", "--bind") and i + 1 < len(argv)]
    leaked = [m for m in mounted if m == qai_root or m.startswith(qai_root + "/")]
    assert not leaked, f"QAI 소스가 마운트된다: {leaked}"


def test_argv_has_the_load_bearing_flags():
    argv, _ = sx.build_argv(child_python=sys.executable, script_path="/tmp/x/script.py",
                            runner_dir="/tmp/x", staging_dir=None, timeout_s=60)
    for flag in ("--unshare-net", "--cap-drop", "--die-with-parent", "--tmpfs"):
        assert flag in argv, flag
    # 0.4.1 에는 --clearenv 가 없어 env -i 로 비운다.
    assert "-i" in argv and "/usr/bin/env" in argv, argv


def test_setpriv_comes_before_prlimit():
    """순서가 뒤집히면 fork 가 0개부터 막힌다(실측: forked 0 of 200)."""
    with mock.patch.object(os, "geteuid", lambda: 0, create=True), \
         mock.patch.object(sx, "_traversable_by_others", lambda p: True), \
         mock.patch.dict(os.environ, {"QAI_SANDBOX_DROP_PRIVS": "1"}):
        argv, _ = sx.build_argv(child_python=sys.executable, script_path="/tmp/x/s.py",
                                runner_dir="/tmp/x", staging_dir=None, timeout_s=60)
    assert "setpriv" in argv and "prlimit" in argv, argv
    assert argv.index("setpriv") < argv.index("prlimit"), argv


def test_unreachable_python_path_skips_privilege_drop():
    """샌드박스 uid 가 지나갈 수 없는 경로가 있으면 강등을 포기하고 알린다.

    실측: site-packages 가 /root/.local/... 이면 nobody 가 /root(0700)에서 막혀
    bwrap 이 아예 못 뜬다. 그러면 코드 실행 자체가 불가능하므로, 나머지 격리를
    살리는 쪽을 택하되 조용히 넘어가지는 않는다.
    """
    with mock.patch.object(os, "geteuid", lambda: 0, create=True), \
         mock.patch.object(sx, "_traversable_by_others", lambda p: False), \
         mock.patch.object(sx, "_python_binds", lambda p: (["/root/.local/x"], [])):
        argv, warns = sx.build_argv(child_python=sys.executable, script_path="/tmp/x/s.py",
                                    runner_dir="/tmp/x", staging_dir=None, timeout_s=60)
    assert "--reuid=65534" not in " ".join(argv), argv
    assert any("uid 강등을 건너뜁니다" in w for w in warns), warns


def test_bound_paths_are_on_pythonpath():
    """HOME 을 /work 로 바꾸므로 site 모듈이 user site-packages 를 못 찾는다.

    실측: pandas 는 떴는데 그 의존성 dateutil 이 user site 에 있어 ImportError.
    bind 만으로는 부족하고 sys.path 에 들어가야 한다.

    ⚠️ 결과를 ':' 로 쪼개서 보면 안 된다. 샌드박스 **안**은 리눅스라 잇는 문자는
        ':' 가 맞지만, Windows 에서 시험하면 bind 경로 자체가 'C:\\...' 라 드라이브
        문자에서 두 동강 난다 — 제품이 아니라 검사 방식이 틀린 것이다. 여기서는
        "빠진 게 없나" 만 보고, 순서·구분자는 아래 테스트가 따로 못 박는다.
    """
    binds, _ = sx._python_binds(sys.executable)
    argv, _ = sx.build_argv(child_python=sys.executable, script_path="/tmp/x/s.py",
                            runner_dir="/tmp/x", staging_dir=None, timeout_s=60)
    entry = next(a for a in argv if a.startswith("PYTHONPATH="))
    value = entry.split("=", 1)[1]
    assert value.startswith(sx.RUNNER_DIR + ":"), value[:120]
    for path in binds:
        assert path in value, f"{path} 가 PYTHONPATH 에 없다: {value[:200]}"


def test_pythonpath_is_joined_with_colons():
    """구분자와 순서를 못 박는다 — os.pathsep 으로 되돌아가면 여기서 걸린다.

    실제 경로를 쓰면 OS 마다 모양이 달라 비교가 흔들리므로, 리눅스 모양의 가짜
    bind 를 넣어 어디서 돌리든 같은 답이 나오게 한다. RUNNER_DIR 이 맨 앞이어야
    script.py 가 hermes_tools 를 먼저 찾는다.

    ⚠️ os.pathsep 을 ';' 로 바꿔 두고 부른다. 리눅스에서는 os.pathsep 이 ':' 라,
        코드가 os.pathsep 으로 되돌아가도 결과가 같아 아무것도 못 잡는다(실제로
        되돌려 봤더니 그대로 통과했다). 이렇게 해야 어디서 돌리든 걸린다.
    """
    fake = ["/opt/py/lib/python3.11/site-packages", "/home/u/.local/lib/python3.11"]
    with mock.patch.object(sx, "_python_binds", lambda p: (list(fake), [])), \
         mock.patch.object(os, "pathsep", ";"):
        argv, _ = sx.build_argv(child_python="/opt/py/bin/python3",
                                script_path="/tmp/x/s.py", runner_dir="/tmp/x",
                                staging_dir=None, timeout_s=60)
    entry = next(a for a in argv if a.startswith("PYTHONPATH="))
    assert entry == "PYTHONPATH=" + ":".join([sx.RUNNER_DIR, *fake]), entry


# ── 핸드오프 ────────────────────────────────────────────────────────────────────

def test_handoff_round_trip():
    exec_handoff.clear()
    exec_handoff.set_staging_dir("t1", "/tmp/a")
    assert exec_handoff.peek("t1") == "/tmp/a"
    assert exec_handoff.pop_staging_dir("t1") == "/tmp/a"
    assert exec_handoff.pop_staging_dir("t1") is None, "두 번 나오면 안 된다"


def test_handoff_missing_is_not_an_error():
    """스테이징이 없어도 실행은 되어야 한다(QAI 와 무관한 execute_code 호출)."""
    exec_handoff.clear()
    assert exec_handoff.pop_staging_dir("없는키") is None


def test_handoff_does_not_grow_without_bound():
    exec_handoff.clear()
    for i in range(exec_handoff.MAX_ENTRIES * 3):
        exec_handoff.set_staging_dir(f"t{i}", f"/tmp/{i}")
    assert len(exec_handoff._PENDING) <= exec_handoff.MAX_ENTRIES


# ── 실제 실행 (bwrap 있을 때만) ────────────────────────────────────────────────

def test_isolated_run_blocks_and_computes():
    """격리와 계산이 **동시에** 성립하는가 — 이 단계의 존재 이유다."""
    if not HAVE_BWRAP:
        print("       (bwrap 없음 — 실행 검증 건너뜀)")
        return
    tmpdir, staging, expected = _stage()
    try:
        result = _run(tmpdir, staging, f'''
import json, os, socket, pandas as pd
base = os.environ["QAI_INPUT_DIR"]
mf = json.load(open(os.path.join(base, "manifest.json"), encoding="utf-8"))
df = pd.read_json(os.path.join(base, mf["artifacts"][0]["path"]), orient="table")
out = {{"rows": len(df), "ucl": int((df.itl_spec2 == "UCL").sum()),
       "mean": round(float(df.MEASURE_VALUE.mean()), 3),
       "lot_id": df.LOT_ID.iloc[1], "uid": os.getuid(),
       "runner_writable": os.access("/runner", os.W_OK)}}
try:
    os.listdir({str(REPO_ROOT)!r}); out["qai"] = "VISIBLE"
except Exception as e:
    out["qai"] = type(e).__name__
try:
    socket.create_connection(("1.1.1.1", 53), timeout=2); out["net"] = "OPEN"
except Exception as e:
    out["net"] = type(e).__name__
print(json.dumps(out))
''')
        assert result.returncode == 0, result.stderr[-800:]
        got = json.loads(result.stdout.strip().splitlines()[-1])

        # 계산 — 전수여야 한다
        assert got["rows"] == expected["rows"], got
        assert got["ucl"] == expected["ucl"], got
        assert got["mean"] == expected["mean"], got
        assert got["lot_id"] == "0000001", f"식별자의 앞 0 이 사라졌다: {got}"

        # 격리
        assert got["qai"] != "VISIBLE", f"QAI 소스가 보인다: {got}"
        assert got["net"] != "OPEN", f"네트워크가 열려 있다: {got}"
        assert got["runner_writable"] is False, got
    finally:
        _cleanup(tmpdir, staging)


def test_isolated_run_without_staging_still_works():
    """스테이징이 없어도 코드 자체는 돌아야 한다 — /input 만 없다."""
    if not HAVE_BWRAP:
        print("       (bwrap 없음 — 실행 검증 건너뜀)")
        return
    tmpdir = Path(tempfile.mkdtemp(prefix="hermes_sandbox_"))
    try:
        (tmpdir / "script.py").write_text("print('ok')", encoding="utf-8")
        exec_handoff.clear()
        argv, cwd, env = sx.wrap([sys.executable, str(tmpdir / "script.py")], str(tmpdir), {},
                                 tmpdir=str(tmpdir), task_id="none", timeout_s=30)
        result = subprocess.run(argv, cwd=cwd, env=env, capture_output=True,
                                text=True, timeout=90)
        assert result.returncode == 0, result.stderr[-500:]
        assert "ok" in result.stdout
    finally:
        _cleanup(tmpdir)


def main() -> int:
    print(f"  모듈:  {_LOADED_FROM}")
    print(f"  bwrap: {'있음' if HAVE_BWRAP else '없음 — 실행 검증은 건너뜁니다'}")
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
