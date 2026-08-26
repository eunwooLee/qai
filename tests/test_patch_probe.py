"""/api/diag/patches — 배포된 컨테이너에서 패치 상태를 제대로 읽는가.

이게 왜 시험할 값어치가 있나
───────────────────────────────────────────────────────────────────────────────
운영·개발 서버는 배포만 가능하다(셸 없음). 그래서 "패치가 걸렸나" 를 알 수 있는
경로가 이 엔드포인트 **하나뿐**이다. 이게 틀리면 두 방향 모두 최악이다:

    거짓 ok      격리 없이 도는데 걸렸다고 믿는다 — 조용한 무방비
    거짓 문제    멀쩡한데 배포를 되돌린다

그래서 패치 전/후 소스를 실제로 만들어 판정을 확인한다. 패처 테스트의 fixture 를
그대로 빌려 쓴다 — 같은 소스를 보고 패처와 진단이 다른 말을 하면 안 된다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_patch_probe.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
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
if str(REPO_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tests"))

from qai_utils.patch_probe import TOOLS_DIR_ENV                # noqa: E402
from test_sandbox_toolgate import FIXTURE as TOOLGATE_FIXTURE  # noqa: E402
from test_sandbox_exec_patch import FIXTURE as EXEC_FIXTURE    # noqa: E402


def _fake_tools(exec_src: str, mcp_src: str = "nothing here\n") -> Path:
    """실제 배포 모양대로 `tools` 패키지를 만든다."""
    tmp = Path(tempfile.mkdtemp(prefix="qai-probe-"))
    pkg = tmp / "tools"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "code_execution_tool.py").write_text(exec_src, encoding="utf-8")
    (pkg / "mcp_tool.py").write_text(mcp_src, encoding="utf-8")
    return tmp


def _patched(tmp: Path, patcher: str) -> None:
    """진짜 패처를 돌려 패치된 소스를 만든다 — 손으로 흉내내면 실제와 어긋난다."""
    import os
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = f"{tmp}{os.pathsep}{REPO_ROOT}"
    env["PYTHONIOENCODING"] = "utf-8"
    out = subprocess.run([sys.executable, str(REPO_ROOT / "patches" / patcher)],
                         cwd=str(tmp), capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=env)
    assert out.returncode == 0, f"{patcher} 적용 실패:\n{out.stdout}{out.stderr}"


def _collect(tmp: Path, tools_dir: str | None = None) -> dict:
    """가짜 tools 를 보게 하고 진단을 돌린다 — 별도 프로세스라 import 오염이 없다."""
    import json
    import os
    code = ("import json, sys\n"
            f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
            "from qai_utils.patch_probe import collect\n"
            "print(json.dumps(collect(), ensure_ascii=False))\n")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(tmp)
    env["PYTHONIOENCODING"] = "utf-8"
    env["QAI_SANDBOX_EXEC"] = "require"      # auto 경고를 판정에서 빼기 위해
    # ⚠️ PYTHONPATH 로 가짜 tools 를 앞세우는 것만으로는 부족하다. Hermes 가 진짜로
    #    깔린 개발 PC 에서는 user site-packages 의 것이 잡혀 **실제 설치본**을 검사해
    #    버린다(사장님 Windows 에서 그렇게 나왔다). 검사 대상을 명시한다.
    env[TOOLS_DIR_ENV] = tools_dir or str(tmp / "tools")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(tmp),
                         capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=env)
    assert out.returncode == 0, out.stderr[-800:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def _find(report: dict, name: str) -> dict:
    return next(p for p in report["patches"] if p["name"] == name)


def _patch_problems(report: dict) -> list[str]:
    """패치와 무관한 문제(bwrap 없음 등)를 뺀 나머지.

    ⚠️ 여기서 report["ok"] 를 그대로 보면 안 된다. bwrap 이 없는 개발 PC(Windows)
        에서는 패치가 다 걸려도 ok 가 false 다 — 그건 사실이고 판정으로도 맞지만,
        "패처가 제대로 걸렸나" 를 보는 테스트는 그것 때문에 실패하면 안 된다.
    """
    return [p for p in report["problems"] if not p.startswith("[bwrap]")]


# ── 패치 안 된 상태 ──────────────────────────────────────────────────────────

def test_unpatched_is_not_ok():
    """제일 중요한 케이스 — 무방비인데 ok 를 내면 진단이 있으나 마나다."""
    tmp = _fake_tools(TOOLGATE_FIXTURE)
    try:
        report = _collect(tmp)
        assert report["ok"] is False, report["verdict"]
        assert _find(report, "sandbox_toolgate")["state"] == "missing", report
        assert _find(report, "sandbox_exec")["state"] == "missing", report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_problems_say_what_is_wrong():
    """셸이 없으니 problems 문구가 유일한 안내다 — 비어 있으면 안 된다."""
    tmp = _fake_tools(TOOLGATE_FIXTURE)
    try:
        report = _collect(tmp)
        assert report["problems"], report
        joined = " ".join(report["problems"])
        assert "sandbox_toolgate" in joined and "sandbox_exec" in joined, joined
        assert all(len(p) > 20 for p in report["problems"]), report["problems"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── 패치된 상태 ──────────────────────────────────────────────────────────────

def test_toolgate_applied_is_seen():
    tmp = _fake_tools(TOOLGATE_FIXTURE)
    try:
        _patched(tmp, "apply_sandbox_toolgate.py")
        report = _collect(tmp)
        gate = _find(report, "sandbox_toolgate")
        assert gate["state"] == "ok", gate
        assert gate["server_side_guards"] == 2, gate
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_sandbox_exec_applied_is_seen():
    tmp = _fake_tools(EXEC_FIXTURE)
    try:
        _patched(tmp, "apply_sandbox_exec.py")
        report = _collect(tmp)
        exec_patch = _find(report, "sandbox_exec")
        assert exec_patch["state"] == "ok", exec_patch
        assert exec_patch["repo_root"] == str(REPO_ROOT), exec_patch
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_both_applied_reports_ok():
    """둘 다 걸린 정상 배포 — 여기서 ok 가 안 나오면 멀쩡한 걸 되돌리게 된다."""
    # 두 패치의 대상이 같은 파일이라 실제 배포에서도 겹쳐 적용된다.
    merged = TOOLGATE_FIXTURE.rstrip() + "\n\n" + EXEC_FIXTURE.split('"""', 2)[2]
    tmp = _fake_tools(merged)
    try:
        _patched(tmp, "apply_sandbox_toolgate.py")
        _patched(tmp, "apply_sandbox_exec.py")
        report = _collect(tmp)
        assert _find(report, "sandbox_toolgate")["state"] == "ok", report
        assert _find(report, "sandbox_exec")["state"] == "ok", report
        # mcp_parallel(성능)은 없지만 판정에는 안 들어간다.
        assert _find(report, "mcp_parallel")["state"] == "missing", report
        assert _patch_problems(report) == [], report["problems"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── 조용히 깨지는 경우들 ─────────────────────────────────────────────────────

def test_moved_repo_is_caught_as_stale():
    """레포 경로가 낡으면 import 가 실패해 **격리 없이** 돈다 — 가장 조용한 실패."""
    tmp = _fake_tools(EXEC_FIXTURE)
    try:
        _patched(tmp, "apply_sandbox_exec.py")
        target = tmp / "tools" / "code_execution_tool.py"
        target.write_text(
            target.read_text(encoding="utf-8").replace(
                repr(str(REPO_ROOT)), repr("/somewhere/else")),
            encoding="utf-8")
        report = _collect(tmp)
        exec_patch = _find(report, "sandbox_exec")
        assert exec_patch["state"] == "stale", exec_patch
        assert report["ok"] is False, report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_reverted_constant_is_caught():
    """누가 상수만 되돌려 놓은 반쯤 적용 상태."""
    tmp = _fake_tools(TOOLGATE_FIXTURE)
    try:
        _patched(tmp, "apply_sandbox_toolgate.py")
        target = tmp / "tools" / "code_execution_tool.py"
        target.write_text(
            target.read_text(encoding="utf-8").replace(
                "SANDBOX_ALLOWED_TOOLS = frozenset()",
                'SANDBOX_ALLOWED_TOOLS = frozenset(["terminal"])'),
            encoding="utf-8")
        report = _collect(tmp)
        assert _find(report, "sandbox_toolgate")["state"] == "broken", report
        assert report["ok"] is False, report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_missing_server_side_guard_warns():
    """서버 측 allow-list 는 RPC 소켓을 직접 두드리는 경로를 막는 마지막 방어선."""
    tmp = _fake_tools(TOOLGATE_FIXTURE)
    try:
        _patched(tmp, "apply_sandbox_toolgate.py")
        target = tmp / "tools" / "code_execution_tool.py"
        source = target.read_text(encoding="utf-8")
        target.write_text(source.replace("if tool_name not in allowed_tools:",
                                         "if False:", 1), encoding="utf-8")
        report = _collect(tmp)
        gate = _find(report, "sandbox_toolgate")
        assert gate["server_side_guards"] == 1, gate
        assert gate.get("warnings"), gate
        assert report["ok"] is False, report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_no_hermes_says_so():
    """Hermes 자체가 없는 것과 패치가 없는 것은 고치는 방법이 다르다.

    ⚠️ 빈 디렉터리를 PYTHONPATH 로 앞세우는 것만으로는 이 상황을 못 만든다 —
        Hermes 가 진짜로 깔린 개발 PC 에서는 그게 잡혀 실제 설치본을 검사한다.
        검사 대상을 없는 경로로 지정해 "없는 상태" 를 확실히 만든다.
    """
    tmp = Path(tempfile.mkdtemp(prefix="qai-probe-empty-"))
    try:
        report = _collect(tmp, tools_dir=str(tmp / "nowhere"))
        assert report["target"] is None, report["target"]
        assert any("설치돼 있지 않습니다" in p for p in report["problems"]), report
        assert report["ok"] is False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── 정책·bwrap ──────────────────────────────────────────────────────────────

def test_auto_policy_is_flagged():
    """auto 는 bwrap 이 깨지면 조용히 격리 없이 돈다 — 확인 후 require 로 가야 한다."""
    import json
    import os
    tmp = _fake_tools(TOOLGATE_FIXTURE)
    try:
        code = ("import json, sys\n"
                f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
                "from qai_utils.patch_probe import collect\n"
                "print(json.dumps(collect(), ensure_ascii=False))\n")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env.update(PYTHONPATH=str(tmp), PYTHONIOENCODING="utf-8",
                   QAI_SANDBOX_EXEC="auto")
        out = subprocess.run([sys.executable, "-c", code], cwd=str(tmp),
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace", env=env)
        report = json.loads(out.stdout.strip().splitlines()[-1])
        assert report["runtime"]["policy"] == "auto", report["runtime"]
        assert any("auto" in p for p in report["problems"]), report["problems"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_probe_does_not_touch_our_streams():
    """패처는 import 되며 sys.stdout 을 reconfigure 한다 — 서버 스트림이 바뀌면 안 된다."""
    from qai_utils import patch_probe
    before = (sys.stdout, sys.stderr)
    patch_probe._load_patcher("apply_sandbox_toolgate")
    assert (sys.stdout, sys.stderr) == before, "진단이 서버 스트림을 바꿔치기했다"


def test_probe_reuses_patcher_constants():
    """상수를 복사해 두면 패처를 고쳤을 때 진단만 낡는다 — 실제로 읽는지 본다."""
    from qai_utils import patch_probe
    module = patch_probe._load_patcher("apply_sandbox_toolgate")
    assert module is not None, "패처를 못 읽었다"
    assert module.MARKER, module
    assert "if not sandbox_tools:" in module._FAILOPEN_OLD, module._FAILOPEN_OLD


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
