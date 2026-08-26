"""[패치] Hermes execute_code: 자식 프로세스를 bubblewrap 으로 감싼다.

무엇을 고치나
───────────────────────────────────────────────────────────────────────────────
apply_sandbox_toolgate.py 로 샌드박스가 부를 수 있는 Hermes 내부 툴은 0개가 됐다.
그런데 자식은 여전히 **평범한 파이썬 프로세스**라 표준 라이브러리로 뭐든 한다 —
실제로 에이전트가 os.listdir 로 사내 소스(_espec_utils.py 포함)를 훑는 것이
확인됐다. 툴 게이트는 RPC 터널을 막았지, 파이썬 자체의 파일 접근은 못 막는다.

    toolgate  Hermes RPC 툴(terminal/read_file/web_*)   → 닫힘
    이 패치    파이썬 파일 접근·네트워크·프로세스 권한   → 닫는다

바꾸는 지점은 한 곳뿐이다 — 실행 직전의 Popen 인자:

    proc = subprocess.Popen(
        [_child_python, _script_path],     ← 이 argv 를 감싼 것으로 바꾼다
        cwd=_child_cwd, env=child_env, ...

감싼 뒤에는 이렇게 된다:

    timeout → setpriv(uid 강등) → prlimit → bwrap(--unshare-net, --cap-drop ALL,
    --ro-bind …) → env -i → python /runner/script.py

조립·정책은 qai_utils/sandbox_exec.py 가 하고, 이 패치는 **호출 한 줄만** 끼워
넣는다. 로직을 site-packages 안에 넣지 않는 이유는 유지보수다 — Hermes 를
업그레이드하면 이 파일은 덮어써지지만, 레포의 sandbox_exec.py 는 그대로 남는다.

스테이징 디렉터리는 어떻게 아나
───────────────────────────────────────────────────────────────────────────────
실행기는 reference_id 를 모르고 task_id 만 안다. 그래서 플러그인 훅이 스테이징
직후 qai_utils.exec_handoff 에 task_id → 경로를 넣어두고, wrap() 이 그걸 꺼내
/input 으로 bind 한다. 둘은 같은 프로세스(게이트웨이)라 dict 하나면 된다.

⚠️ 이 패치는 보안 통제다 — 실패하면 조용히 넘어가면 안 된다
───────────────────────────────────────────────────────────────────────────────
apply_mcp_parallel.py 는 실패해도 게이트웨이를 띄운다(느려질 뿐이다). 이 패치는
안 걸리면 **격리 없이 임의 코드가 돈다.** start-gateway.ps1 은 exit code 를 보고
기동을 멈춘다(apply_sandbox_toolgate.py 와 같은 정책).

다만 패치가 걸려도 격리가 **켜지는지**는 QAI_SANDBOX_EXEC 가 정한다:

    (미설정) auto   bwrap 이 있으면 쓰고, 없으면 경고 후 그대로 실행 ← 로컬 Windows
    require         없으면 실행 거부                                  ← 개발/운영
    off             감싸지 않는다

사용법
───────────────────────────────────────────────────────────────────────────────
    python patches/apply_sandbox_exec.py            # 적용
    python patches/apply_sandbox_exec.py --check    # 적용 상태만 확인
    python patches/apply_sandbox_exec.py --verify   # import 해서 실제로 확인
    python patches/apply_sandbox_exec.py --revert   # .orig 백업으로 되돌리기

exit code: 0 성공/이미적용, 1 미적용(--check), 2 패턴 불일치, 3 검증 실패
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

# ⚠️ Windows 콘솔은 기본이 cp949 라 ✓ · — 같은 문자를 못 써서 **패처가 죽는다**:
#        UnicodeEncodeError: 'cp949' codec can't encode character '\u2713'
#    start-gateway.ps1 은 PYTHONUTF8=1 을 켜서 넘어갔지만, 직접 실행하면 터진다.
#    출력이 본 기능을 죽이면 안 되므로 인코딩을 먼저 안전하게 만든다.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        try:
            _stream.reconfigure(errors="replace")   # 인코딩은 그대로, 못 쓰는 글자만 대체
        except Exception:
            pass


MARKER = "[QAI 패치] 자식 프로세스를 bubblewrap 으로 감싼다"

EXIT_OK, EXIT_NOT_APPLIED, EXIT_PATTERN, EXIT_VERIFY = 0, 1, 2, 3

# ⚠️ 스크립트를 경로로 실행하면 sys.path[0] 은 **이 파일이 있는 patches/** 가 된다
#    (cwd 가 아니다). 그래서 레포 루트의 qai_utils 를 못 찾아 --verify 가 이렇게 죽었다:
#        ModuleNotFoundError: No module named 'qai_utils'
#    게이트웨이 런타임은 레포 루트가 이미 sys.path 에 있어(플러그인이 mcp_server 를
#    import 한다) 문제가 없었는데, 이 스크립트만 컨텍스트가 달랐던 것이다.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _locate() -> Path:
    """설치된 Hermes 의 tools/code_execution_tool.py 를 찾는다."""
    try:
        import tools  # Hermes 가 심는 top-level 패키지
    except Exception as e:  # pragma: no cover
        raise SystemExit(f"❌ Hermes 의 'tools' 패키지를 못 찾습니다: {e!r}\n"
                         f"   hermes-agent 가 설치된 환경에서 실행하세요.")
    path = Path(tools.__file__).resolve().parent / "code_execution_tool.py"
    if not path.is_file():
        raise SystemExit(f"❌ {path} 가 없습니다.")
    return path


# ── 치환 규칙 ────────────────────────────────────────────────────────────────
# 줄번호가 아니라 본문 패턴으로 찾는다 — 마이너 버전 차이에 덜 민감하다.
#
# ⚠️ 들여쓰기를 고정하지 않는다. 이 Popen 은 중첩 블록 안에 있어 현재 8칸인데,
#    Hermes 가 블록 구조를 바꾸면(with 하나 늘거나 줄면) 칸수가 달라진다. 그때
#    "패턴 없음" 으로 실패하면 보안 패치가 안 걸린 채 배포가 막히므로, 들여쓰기는
#    잡아내서 그대로 되쓴다.
_PATTERN = re.compile(
    r"^(?P<indent>[ \t]*)proc = subprocess\.Popen\(\n"
    r"(?P=indent)[ \t]+\[_child_python, _script_path\],\n",
    re.MULTILINE,
)

_BODY = """{i}# """ + MARKER + """
{i}# QAI 레포는 마운트 목록에 없어 "안 보이는" 게 아니라 **없다**. 데이터는
{i}# 훅이 미리 꺼내 둔 스테이징 디렉터리를 /input 으로 읽기전용 bind 해 넣는다.
{i}# 조립·정책은 레포의 qai_utils/sandbox_exec.py 가 한다(여기엔 호출만 둔다 —
{i}# 이 파일은 Hermes 업그레이드로 덮어써지지만 레포 코드는 남는다).
{i}_qai_argv = [_child_python, _script_path]
{i}try:
{i}    # 레포 경로를 패치 시점에 박아 넣는다 — 게이트웨이의 sys.path 에 기대지
{i}    # 않는다. 레포를 옮기면 이 경로가 낡는데, 패처가 기동 때마다 도니 다시 맞는다.
{i}    import sys as _qai_sys
{i}    if {repo!r} not in _qai_sys.path:
{i}        _qai_sys.path.insert(0, {repo!r})
{i}    from qai_utils.sandbox_exec import wrap as _qai_sandbox_wrap
{i}except ImportError:
{i}    # QAI 레포가 sys.path 에 없는 배포 — 격리 없이 그대로 실행한다.
{i}    # (SandboxUnavailable 은 잡지 않는다: QAI_SANDBOX_EXEC=require 인데
{i}    #  bwrap 이 없다는 뜻이고, 그건 시끄럽게 실패해야 한다.)
{i}    pass
{i}else:
{i}    _qai_argv, _child_cwd, child_env = _qai_sandbox_wrap(
{i}        _qai_argv, _child_cwd, child_env,
{i}        tmpdir=tmpdir, task_id=task_id or "", timeout_s=timeout)

{i}proc = subprocess.Popen(
{i}    _qai_argv,
"""


def _is_current(source: str) -> bool:
    """걸려 있는 패치가 **지금 버전**인가.

    마커만 보면 안 된다 — 패치 본문이 바뀌어도 마커는 그대로라 "이미 적용" 으로
    넘어가고, 그러면 낡은 패치가 영영 남는다. 지금은 레포 경로를 박아 넣으므로
    그 값이 현재 위치와 같은지로 판정한다(레포를 옮겨도 이걸로 잡힌다).
    """
    return repr(str(REPO_ROOT)) in source


def _verify_runtime() -> int:
    """실제로 import 해서 배선을 확인한다 — 소스 문자열 검사보다 강한 증거.

    ⚠️ 여기서 답하는 질문은 **"패치가 제대로 걸렸나"** 하나다.
        "지금 격리가 실제로 켜지나" 는 다른 질문이고, 고치는 방법도 다르다
        (전자는 패처·레포 경로, 후자는 bwrap 설치·securityContext).

        예전엔 둘을 섞어서, require 인데 bwrap 이 없으면 검증 실패로 처리했다.
        그러면 기동 스크립트가 "샌드박스 격리 패치를 적용하지 못했습니다" 를 띄우는데
        **패치는 멀쩡하다** — 사실이 아닌 말을 하는 셈이라 원인을 엉뚱한 데서 찾게 된다.
        (로컬 Windows 는 bwrap 이 없는 게 정상인데 매번 이 경고가 떴다.)

        게다가 지금은 그 상태가 **처리된 상태**다: require 이면 플러그인 훅이
        execute_code 하나만 막고 나머지는 정상 동작한다. 실패가 아니라 정보다.
    """
    try:
        import tools.code_execution_tool as module
    except Exception as e:
        print(f"❌ import 실패: {e!r}")
        return EXIT_VERIFY

    source = Path(module.__file__).read_text(encoding="utf-8")
    if MARKER not in source:
        print("❌ 패치 흔적이 없습니다.")
        return EXIT_VERIFY
    if "_qai_argv," not in source:
        print("❌ Popen 이 감싼 argv 를 쓰고 있지 않습니다.")
        return EXIT_VERIFY
    print("   ✓ Popen 이 감싼 argv 를 사용")

    # 박아 넣은 레포 경로가 지금 위치와 같은지 — 레포를 옮기면 낡는다.
    if repr(str(REPO_ROOT)) not in source:
        print(f"❌ 패치에 박힌 레포 경로가 지금 위치와 다릅니다: {REPO_ROOT}")
        print("   --revert 후 다시 적용하세요(레포를 옮겼다면 이 상태가 됩니다).")
        return EXIT_VERIFY
    print(f"   ✓ 레포 경로 일치: {REPO_ROOT}")

    try:
        from qai_utils import sandbox_exec
    except Exception as e:
        print(f"⚠️ qai_utils.sandbox_exec 를 못 불러옵니다: {e!r}")
        print("   패치는 걸렸지만 격리는 동작하지 않습니다(QAI 레포가 sys.path 에 있어야 합니다).")
        return EXIT_VERIFY

    print("   ✓ 패치 정상")

    # ── 여기부터는 정보다. 패치 성패와 무관하므로 exit code 를 바꾸지 않는다.
    ok, reason = sandbox_exec.availability()
    policy = sandbox_exec.policy()
    print(f"   · 정책 {policy} / {reason}")
    if ok:
        print("   · 격리가 켜집니다.")
    elif policy == "require":
        print("   · bwrap 이 없어 execute_code 는 차단됩니다(나머지 기능은 정상).")
        print("     로컬 Windows 라면 정상입니다. 서버라면 bubblewrap 을 설치하세요.")
    else:
        print(f"   ⚠️ 격리 **없이** 실행됩니다(정책 {policy}).")
        print("     개발/운영에서는 QAI_SANDBOX_EXEC=require 로 두세요.")
    return EXIT_OK


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="적용 여부만 확인(변경 없음)")
    ap.add_argument("--verify", action="store_true", help="import 해서 배선까지 확인")
    ap.add_argument("--revert", action="store_true", help=".orig 백업으로 되돌린다")
    args = ap.parse_args()

    path = _locate()
    # toolgate 패치와 대상 파일이 같다 — 백업 이름을 나눠 서로 덮어쓰지 않게 한다.
    backup = path.with_suffix(".py.sandboxexec.orig")
    print(f"대상: {path}")

    if args.revert:
        if not backup.is_file():
            print("❌ 백업이 없습니다 — 되돌릴 수 없습니다.")
            return EXIT_NOT_APPLIED
        if MARKER not in path.read_text(encoding="utf-8"):
            print("❌ 현재 파일에 패치 흔적이 없습니다 — 되돌릴 게 없습니다.")
            print("   (재설치/업그레이드했다면 백업은 옛 버전이라 위험합니다.)")
            return EXIT_NOT_APPLIED
        shutil.copy2(backup, path)
        print(f"✅ 복구: {backup} → {path}")
        print("⚠️ 되돌린 상태에서는 execute_code 가 격리 없이 실행됩니다.")
        return EXIT_OK

    source = path.read_text(encoding="utf-8")
    applied = MARKER in source
    current = applied and _is_current(source)

    if args.verify:
        if not applied:
            print("❌ 아직 적용되지 않았습니다.")
            return EXIT_NOT_APPLIED
        return _verify_runtime()

    if current:
        print("✅ 이미 적용돼 있습니다 (변경 없음).")
        return EXIT_OK
    if args.check:
        print("❌ 아직 적용되지 않았습니다." if not applied else
              "❌ 적용돼 있지만 내용이 낡았습니다(레포 경로 불일치).")
        return EXIT_NOT_APPLIED

    if applied:
        # ⚠️ 마커만 보고 "이미 적용" 으로 넘기면, 패치 **내용**이 바뀌었을 때
        #    영원히 낡은 채로 남는다. 실제로 레포 경로를 박아 넣는 변경을 했더니
        #    apply 는 "이미 적용" 이라 넘어가고 --verify 는 "경로 불일치" 로 막아
        #    교착이 됐다. 낡았으면 백업으로 되돌린 뒤 새로 적용한다.
        print("   패치가 낡았습니다(레포 경로 불일치) — 되돌린 뒤 다시 적용합니다.")
        if not backup.is_file():
            print("❌ 백업이 없어 되돌릴 수 없습니다.")
            print("   pip install --force-reinstall hermes-agent 로 원본을 되살린 뒤 다시 실행하세요.")
            return EXIT_PATTERN
        shutil.copy2(backup, path)
        source = path.read_text(encoding="utf-8")

    matches = list(_PATTERN.finditer(source))
    if len(matches) != 1:
        print(f"❌ Popen 패턴이 {len(matches)}곳에서 발견됨(1곳이어야 함).")
        print("   Hermes 버전이 다를 수 있습니다. 원본을 확인하고 이 스크립트를 갱신하세요.")
        return EXIT_PATTERN

    indent = matches[0].group("indent")
    replacement = _BODY.replace("{i}", indent).replace("{repo!r}", repr(str(REPO_ROOT)))

    shutil.copy2(path, backup)
    print(f"   백업: {backup}")
    path.write_text(source[:matches[0].start()] + replacement + source[matches[0].end():],
                    encoding="utf-8")
    print("   ✓ Popen argv 를 sandbox_exec.wrap() 으로 감쌈")

    print("\n✅ 적용 완료. 게이트웨이를 재시작하세요.")
    print("   개발/운영에서는 QAI_SANDBOX_EXEC=require 로 두어 격리 없이 못 돌게 하세요.")
    print("   확인: 챗에서 execute_code 로 아래를 돌려 차단되면 성공입니다.")
    print("       import os; print(os.listdir('.'))   # /work 만 보여야 한다")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
