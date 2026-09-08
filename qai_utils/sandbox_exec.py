"""execute_code 의 자식 프로세스를 bubblewrap 으로 감싼다.

무엇을 막는가
───────────────────────────────────────────────────────────────────────────────
3단계(patches/apply_sandbox_toolgate.py)로 샌드박스 코드가 부를 수 있는 Hermes 내부
툴은 0개가 됐다. 그런데 자식은 여전히 **평범한 파이썬 프로세스**라 표준 라이브러리로
뭐든 한다 — 실제로 에이전트가 os.listdir 로 사내 소스(_espec_utils.py 포함)를 훑는
것이 확인됐다. 툴 게이트는 RPC 터널을 막았지, 파이썬 자체의 파일 접근을 막지 않는다.

    3단계  Hermes RPC 툴(terminal/read_file/web_*)   → 닫힘
    5단계  파이썬 파일 접근·네트워크·프로세스 권한    → 여기서 닫는다

어떻게
───────────────────────────────────────────────────────────────────────────────
bwrap 은 명령 앞에 붙이는 프로그램이다. 자식이 보는 파일시스템을 **우리가 넣어준
것만** 있는 세상으로 바꾼다. QAI 레포는 마운트 목록에 아예 없으므로 "안 보이는" 게
아니라 "없다".

    /runner   실행할 코드(script.py, hermes_tools.py)   읽기전용
    /input    스테이징한 데이터                          읽기전용
    /output   계산 결과를 내보내는 곳                    읽기쓰기 ← 유일한 쓰기 통로
    /work     빈 tmpfs (CWD, HOME)
    /tmp      빈 tmpfs  ← Linux 는 RPC 소켓이 여기 있어 같이 사라진다
    /usr /lib …  파이썬 런타임                           읽기전용

argv 구성은 qai_utils/sandbox_check.build_argv 와 같은 규약이다. 그쪽은 0단계에서
운영 환경 16/16 로 검증된 것이고, 순서에 실측으로 얻은 이유가 붙어 있어 그대로 쓴다
(특히 setpriv 를 prlimit **앞**에 두는 것 — RLIMIT_NPROC 은 root 에게 적용되지
않아서, uid 를 먼저 떨어뜨리지 않으면 nproc 한도가 조용히 무시된다).

정책 — QAI_SANDBOX_EXEC
───────────────────────────────────────────────────────────────────────────────
    (미설정) auto   bwrap 이 있으면 쓰고, 없으면 경고만 남기고 그대로 실행
    require         없으면 **실행을 거부**한다
    off             감싸지 않는다

로컬은 Windows 라 bwrap 이 아예 없다(리눅스 커널 기능이라 포팅 불가). auto 면 로컬
개발이 막히지 않고, 개발/운영 서버에는 require 를 박아 격리 없이는 안 돌게 한다.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

# 하드코딩을 피한다 — 0단계에서 검증된 값이 sandbox_check 에 있고, 두 벌로 두면
# 한쪽만 고쳐지는 사고가 난다.
from qai_utils.sandbox_check import (
    _RO_ROOTS,
    _SANDBOX_ENV,
    _SANDBOX_GID,
    _SANDBOX_UID,
)

POLICY_ENV = "QAI_SANDBOX_EXEC"

# 자원 상한. sandbox_check 의 기본값과 같은 뜻이다.
MAX_PROCS = int(os.getenv("QAI_SANDBOX_MAX_PROCS", "256"))
MAX_FILES = int(os.getenv("QAI_SANDBOX_MAX_FILES", "256"))
MAX_FSIZE = int(os.getenv("QAI_SANDBOX_MAX_FSIZE", str(256 * 1024 * 1024)))

# 샌드박스 안 경로(고정). 코드가 이 이름으로 데이터를 찾는다.
RUNNER_DIR = "/runner"
INPUT_DIR = "/input"
OUTPUT_DIR = "/output"
WORK_DIR = "/work"


class SandboxUnavailable(RuntimeError):
    """require 정책인데 bwrap 을 쓸 수 없을 때."""


def policy() -> str:
    value = str(os.getenv(POLICY_ENV, "") or "auto").strip().lower()
    return value if value in {"auto", "require", "off"} else "auto"


def will_wrap() -> bool:
    """지금 execute_code 를 부르면 감싸지는가 — wrap() 과 **같은 판단**.

    스테이징 데이터가 보이는 경로가 여기에 달려 있다:
        감싼다   → 샌드박스 안의 /input (호스트 경로는 아예 없다)
        안 감싼다 → 호스트의 스테이징 폴더

    LLM 에게 경로를 알려주는 쪽(플러그인의 pre_llm_call)이 이걸 잘못 고르면,
    코드가 없는 경로를 읽고 FileNotFoundError 로 죽는다 — 실제로 개발서버에서
    격리를 켠 직후 그 일이 났다(manifest.json 을 못 찾았다). 그래서 판단을
    여기 한 곳에 두고 wrap() 과 안내가 갈리지 않게 한다.

    require 인데 bwrap 이 없으면 wrap() 이 예외를 던져 실행 자체가 안 되므로,
    경로 안내는 의미가 없다 — 그 경우는 True 로 둔다(안내가 아니라 실행이
    막히는 게 맞다).
    """
    if policy() == "off":
        return False
    return availability()[0] or policy() == "require"


def availability() -> tuple[bool, str]:
    """(쓸 수 있는가, 이유). 이유는 로그·에러 메시지에 그대로 쓴다."""
    if os.name != "posix":
        return False, "bubblewrap 은 리눅스 전용입니다(현재 OS: %s)." % os.name
    if not shutil.which("bwrap"):
        return False, "bwrap 이 설치돼 있지 않습니다(apt install bubblewrap)."
    # ⚠️ setpriv 를 빼먹으면 안 된다 — build_argv 는 uid 를 떨어뜨리든 아니든
    #    **항상** setpriv 를 쓴다(강등을 건너뛸 때도 --no-new-privs 용으로 붙는다).
    #    없으면 기동 검사는 통과하고 정작 실행할 때 알 수 없는 에러가 나는데,
    #    셸 없는 서버에서는 그게 제일 나쁜 실패 방식이다. require 로 두면
    #    이 검사가 기동을 멈춰 배포에서 바로 드러난다.
    for tool in ("timeout", "prlimit", "setpriv", "env"):
        if not shutil.which(tool):
            return False, f"{tool} 을 찾을 수 없습니다(coreutils/util-linux 필요)."
    return True, "bwrap 사용 가능"


def _qai_root() -> str:
    return str(Path(__file__).resolve().parents[1])


@lru_cache(maxsize=8)
def _child_sys_path(child_python: str) -> tuple[str, ...]:
    """자식 파이썬에게 **직접 물어본** sys.path.

    ⚠️ sysconfig.get_paths() 로는 부족하다. 실측에서 pandas 는 dist-packages 에
       있는데 그 의존성인 dateutil 이 **user site-packages**(~/.local/...)에 있어서,
       sysconfig 만 보고 bind 했더니 샌드박스 안에서 이렇게 죽었다:

           ImportError: Unable to import required dependency dateutil.

       user site / conda / venv / dist-packages 조합은 배포마다 다르므로, 추측하지
       말고 그 인터프리터가 실제로 어디를 보는지 물어본다. 인터프리터당 한 번만
       돌면 되므로 캐시한다.
    """
    try:
        out = subprocess.run(
            [child_python, "-c", "import sys, json; print(json.dumps(sys.path))"],
            capture_output=True, text=True, timeout=20, check=True)
        return tuple(json.loads(out.stdout))
    except Exception:
        # 물어보지 못하면 현재 프로세스 기준으로 대신한다(대개 같은 환경이다).
        return tuple(sys.path)


def _python_binds(child_python: str) -> tuple[list[str], list[str]]:
    """자식 파이썬이 돌려면 넣어줘야 하는 경로들. 반환 (bind 목록, 경고들).

    ⚠️ 파이썬이 **QAI 소스 트리 안**에 있으면(예: <qai>/.venv) bind 하는 순간
       "QAI 접근 차단" 이 통째로 무너진다. 그 경우는 bind 하지 않고 경고만 낸다 —
       그러면 자식이 아예 못 뜨므로 배포에서 바로 드러난다(조용히 뚫리는 것보다 낫다).
       sandbox_check._extra_binds 와 같은 규칙이다.
    """
    qai_root = _qai_root()
    binds: list[str] = []
    warns: list[str] = []

    candidates = [str(Path(child_python).resolve().parent.parent)]   # venv/conda prefix
    candidates += list(_child_sys_path(child_python))

    seen: set[str] = set()
    for raw in candidates:
        if not raw:
            continue
        try:
            path = str(Path(raw).resolve())
        except Exception:
            continue
        if path in seen or not os.path.isdir(path):
            continue
        seen.add(path)
        if any(path == root or path.startswith(root + "/") for root in _RO_ROOTS):
            continue                                   # 이미 _RO_ROOTS 로 덮인다
        # ⚠️ 우리가 tmpfs 로 덮을 자리는 bind 해봐야 소용없다 — 나중에 오는
        #    --tmpfs 가 가려서 그 모듈이 샌드박스 안에서 사라진다. 조용히 사라지면
        #    ImportError 원인을 찾기 어려우니 아예 후보에서 뺀다.
        if any(path == shadow or path.startswith(shadow + "/")
               for shadow in ("/tmp", WORK_DIR, RUNNER_DIR, INPUT_DIR, OUTPUT_DIR)):
            warns.append(f"tmpfs 로 덮이는 자리라 bind 하지 않습니다: {path} "
                         f"(이 경로의 모듈은 샌드박스 안에서 import 되지 않습니다)")
            continue
        if path == qai_root or path.startswith(qai_root + "/"):
            warns.append(f"파이썬 경로가 QAI 소스 안에 있어 bind 를 생략했습니다: {path} "
                         f"(QAI 밖의 파이썬을 쓰세요)")
            continue
        binds.append(path)

    # 상위 경로가 이미 들어갔으면 하위는 뺀다 — bwrap 인자만 길어진다.
    binds.sort()
    trimmed: list[str] = []
    for path in binds:
        if not any(path.startswith(kept + "/") for kept in trimmed):
            trimmed.append(path)
    return trimmed, warns


def _traversable_by_others(path: str) -> bool:
    """샌드박스 uid(우리 소유도 그룹도 아닌 uid)가 이 경로까지 지나갈 수 있는가.

    조상 디렉터리마다 other-execute 비트가 있어야 한다. 소유자·그룹 권한은 볼 필요가
    없다 — 65534 는 어느 쪽에도 해당하지 않는다.
    """
    try:
        current = Path(path).resolve()
    except Exception:
        return False
    for ancestor in [current, *current.parents]:
        try:
            if not (os.stat(ancestor).st_mode & 0o001):
                return False
        except OSError:
            return False
        if str(ancestor) == "/":
            break
    return True


def _open_for_sandbox_uid(path: str) -> None:
    """샌드박스 uid 가 **읽을 수는 있게** 권한을 연다(쓰기는 여전히 막힌다).

    ⚠️ bwrap 이 --ro-bind 해줘도 커널의 권한 검사는 그대로다. Hermes 의 tmpdir 은
       tempfile.mkdtemp 라 0700/root 이고, 스테이징도 임시 디렉터리를 rename 해서
       만들므로 0700 이다. 그 상태로 nobody 로 떨어지면 **디렉터리 진입부터 막힌다**:

           /usr/bin/python3: can't open file '/runner/script.py': [Errno 13]

       읽기 전용으로 넣어줄 것이므로 여는 것은 안전하다 — 어차피 --ro-bind 라
       샌드박스 안에서는 못 쓴다. 실패는 무시한다(권한이 없으면 어차피 우리 것이
       아니고, 그 경우 자식이 못 떠서 배포에서 바로 드러난다).
    """
    try:
        os.chmod(path, 0o755)
    except OSError:
        return
    for root, dirs, files in os.walk(path):
        for name in dirs:
            try:
                os.chmod(os.path.join(root, name), 0o755)
            except OSError:
                pass
        for name in files:
            try:
                os.chmod(os.path.join(root, name), 0o444)
            except OSError:
                pass


def _drop_privs_decision(binds: list[str]) -> tuple[bool, list[str]]:
    """setpriv 로 uid 를 **실제로** 떨어뜨릴 것인가. 반환 (drop, 경고들).

    build_argv 와 wrap 이 **같은 답**을 봐야 한다 — /output 의 권한을 어떻게 열지가
    여기에 달려 있기 때문이다(_open_for_sandbox_write 참고). 두 곳에서 따로 판단하면
    엇갈리는 순간 코드가 결과를 못 쓰고 EACCES 로 죽는다.
    """
    # os.geteuid 는 Windows 에 없다. 거기서는 argv 를 만들 일이 없지만(availability 가
    # 먼저 막는다) 검토·테스트용으로 부를 수 있어야 하므로 크래시하지 않게 둔다.
    drop = getattr(os, "geteuid", lambda: -1)() == 0   # 이미 비특권이면 setuid 자체가 불가
    warns: list[str] = []

    # ⚠️ uid 를 떨어뜨리면 그 uid 로 bind 경로를 **지나갈 수 있어야** 한다.
    #    실측: site-packages 가 /root/.local/... 에 있으면 nobody 는 /root(0700)에서
    #    막혀 bwrap 이 아예 못 뜬다 —
    #        bwrap: Can't find source path /root/.local/...: Permission denied
    #    그러면 코드 실행 자체가 불가능하므로, 강등을 포기하고 나머지 격리는 살린다.
    #    잃는 것은 RLIMIT_NPROC(fork 폭탄 제한)뿐이고 — 그건 root 에게 적용되지
    #    않는다 — 파일시스템·네트워크·capability 격리는 그대로다. 조용히 넘기지 않고
    #    경고를 남긴다: 파이썬을 모두가 읽을 수 있는 경로에 두면 강등까지 회복된다.
    if drop and os.getenv("QAI_SANDBOX_DROP_PRIVS", "1").strip() != "0":
        blocked = [path for path in binds if not _traversable_by_others(path)]
        if blocked:
            drop = False
            warns.append(
                "uid 강등을 건너뜁니다 — 샌드박스 uid 가 지나갈 수 없는 파이썬 경로가 "
                f"있습니다: {blocked[0]} (fork 제한만 약해지고 파일·네트워크 격리는 유지). "
                "파이썬을 /usr 처럼 공용 경로에 두면 해소됩니다.")
    elif drop:
        drop = False
        warns.append("QAI_SANDBOX_DROP_PRIVS=0 — uid 강등을 건너뜁니다.")
    return drop, warns


def _open_for_sandbox_write(path: str, *, drop_privs: bool) -> None:
    """샌드박스가 **쓸 수 있게** 권한을 연다 — /output 전용(root 로 돌 때만 부른다).

    _open_for_sandbox_uid 와 방향이 반대다(그쪽은 0444 로 잠근다).

    ⚠️ 소유자를 언제 바꾸느냐가 전부다 — 반대로 하면 조용히 EACCES 가 난다
    ───────────────────────────────────────────────────────────────────────────
    bwrap 은 --unshare-user 로 유저네임스페이스를 만들고, **바깥의 실제 uid** 를
    안쪽 65534 로 매핑한다. 그래서 "안쪽에서 내 것으로 보이는 파일" 은 바깥에서
    실제 uid 가 소유한 파일이다.

        강등한다(setpriv --reuid=65534)  바깥 uid = 65534
            → 65534 소유로 chown 해야 안쪽에서 소유자가 된다.
        강등 안 한다(root 그대로)         바깥 uid = 0
            → **chown 하면 안 된다.** 0 이 매핑되는데 파일 주인을 65534 로 바꾸면
              그 uid 는 매핑 밖이라 안쪽에서 소유자가 아닌 게 되고, other 비트
              (0755 → r-x)로 떨어져 쓰기가 막힌다. 실측:
                  PermissionError: [Errno 13] '/output/결과.csv'
              root 소유 그대로 두면 소유자 비트(rwx)가 그대로 먹는다.

    chmod 가 실패하면 마지막 수단으로 0777 을 시도한다 — 이 폴더에는 우리가 방금
    만든 빈 디렉터리밖에 없어 노출될 내용이 없다.
    """
    if drop_privs:
        try:
            os.chown(path, _SANDBOX_UID, _SANDBOX_GID)
            os.chmod(path, 0o755)
            return
        except (PermissionError, OSError):
            pass
        try:
            os.chmod(path, 0o777)
        except OSError:
            pass
        return
    try:
        os.chmod(path, 0o755)          # 소유자(root)가 쓴다 — 소유권은 건드리지 않는다
    except OSError:
        pass


def build_argv(*, child_python: str, script_path: str, runner_dir: str,
               staging_dir: str | None, timeout_s: int,
               output_dir: str | None = None) -> tuple[list[str], list[str]]:
    """감쌀 명령 전체를 만든다. 반환 (argv, 경고들).

    순서에 이유가 있다(sandbox_check.build_argv 참고):
      timeout → setpriv(uid 강등) → prlimit → bwrap → env -i → python
    setpriv 가 prlimit 뒤로 가면 uid 전환 시점에 이미 한도가 걸려 fork 가 0개부터
    막힌다(실측: forked 0 of 200).
    """
    binds, warns = _python_binds(child_python)
    drop, drop_warns = _drop_privs_decision(binds)
    warns += drop_warns

    argv = ["timeout", "--kill-after=5", str(int(timeout_s))]
    if drop:
        argv += ["setpriv", f"--reuid={_SANDBOX_UID}", f"--regid={_SANDBOX_GID}",
                 "--clear-groups", "--no-new-privs"]
    argv += ["prlimit", f"--nproc={MAX_PROCS}", f"--nofile={MAX_FILES}",
             f"--fsize={MAX_FSIZE}"]
    if not drop:
        # capability 조작까지 setpriv 에 맡기면 빈 /proc 환경에서 실패한다
        # → cap 은 bwrap 의 --cap-drop 이 맡는다.
        argv += ["setpriv", "--no-new-privs"]

    argv += [
        "bwrap",
        "--unshare-user", "--unshare-pid", "--unshare-net",
        "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
        "--die-with-parent", "--new-session", "--cap-drop", "ALL",
        "--uid", str(_SANDBOX_UID), "--gid", str(_SANDBOX_GID),
    ]
    for root in _RO_ROOTS:
        if os.path.exists(root):
            argv += ["--ro-bind", root, root]
    for path in binds:
        argv += ["--ro-bind", path, path]

    argv += [
        "--dir", "/proc",           # /proc 은 안 마운트한다 — 호스트 정보 노출을 줄인다
        "--dev", "/dev",
        "--tmpfs", "/tmp",          # Linux RPC 소켓이 여기 있어 같이 사라진다
        "--tmpfs", WORK_DIR,
        "--ro-bind", runner_dir, RUNNER_DIR,
    ]
    if staging_dir and os.path.isdir(staging_dir):
        argv += ["--ro-bind", staging_dir, INPUT_DIR]
    # ⚠️ 여기가 샌드박스에서 **쓸 수 있는 유일한 호스트 경로**다(나머지는 ro-bind
    #    아니면 tmpfs). 그래서 이 안의 내용은 전부 샌드박스가 정한 것이고, 회수하는
    #    쪽(qai_utils/exec_output.py)이 링크·특수파일·크기를 의심하며 읽는다.
    if output_dir and os.path.isdir(output_dir):
        argv += ["--bind", output_dir, OUTPUT_DIR]
    argv += ["--chdir", WORK_DIR]

    # 0.4.1 에는 --clearenv 가 없다 → env -i 로 비우고 필요한 것만 되넣는다.
    # 이때 HERMES_RPC_SOCKET/HERMES_RPC_TOKEN 도 함께 사라진다(3단계의 심층 방어).
    child_env = dict(_SANDBOX_ENV)
    # ⚠️ bind 한 경로를 PYTHONPATH 에 **명시**해야 한다. HOME 을 /work 로 바꾸므로
    #    site 모듈이 user site-packages 를 /work/.local/... 로 계산해 실제 경로를
    #    쳐다보지 않는다. 실측에서 pandas 는 뜨는데 그 의존성 dateutil 이 user site 에
    #    있어 ImportError 가 났다 — bind 는 돼 있었는데 sys.path 에 없던 것이다.
    #    RUNNER_DIR 이 앞이라 script.py 가 hermes_tools 를 먼저 찾는다.
    # ⚠️ 구분자는 os.pathsep 이 아니라 ':' 다. 샌드박스 **안**은 항상 리눅스이므로,
    #    Windows 에서 argv 를 만들면(테스트·검토) ';' 가 들어가 잘못된다.
    child_env["PYTHONPATH"] = ":".join([RUNNER_DIR, *binds])
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"  # /runner 는 읽기전용이라 .pyc 를 못 쓴다
    if staging_dir:
        child_env["QAI_INPUT_DIR"] = INPUT_DIR
    if output_dir and os.path.isdir(output_dir):
        child_env["QAI_OUTPUT_DIR"] = OUTPUT_DIR

    argv += ["/usr/bin/env", "-i"]
    argv += [f"{key}={value}" for key, value in child_env.items()]
    argv += [child_python, os.path.join(RUNNER_DIR, os.path.basename(script_path))]
    return argv, warns


def wrap(argv: list[str], cwd: str | None, env: dict, *,
         tmpdir: str, task_id: str = "", timeout_s: int = 120):
    """실행기의 Popen 인자를 감싼 것으로 바꾼다. 반환 (argv, cwd, env).

    감싸지 않기로 하면 받은 것을 그대로 돌려준다 — 호출부는 분기를 몰라도 된다.
    """
    from qai_utils.exec_handoff import get_output_dir

    # ⚠️ **지우지 않고** 꺼낸다 — 수거(transform_tool_result)가 아직 이 경로를
    #    봐야 한다. pop 이면 여기서 사라져 결과를 영영 못 찾는다.
    output_dir = get_output_dir(task_id)
    if output_dir and not os.path.isdir(output_dir):
        output_dir = None

    def _with_output(base_env: dict) -> dict:
        """감싸지 않는 경로 — 안쪽/바깥쪽 경로가 같으므로 호스트 경로를 그대로 준다.

        환경변수를 여기서도 넣어 주는 이유: 코드가 보는 값이 격리 여부와 상관없이
        항상 맞아야 한다. 안내문(플러그인)이 will_wrap() 으로 고르는 경로와 실제
        환경변수가 갈리면 코드가 없는 폴더에 결과를 쓰고 조용히 사라진다.
        """
        if not output_dir:
            return base_env
        merged = dict(base_env or {})
        merged["QAI_OUTPUT_DIR"] = output_dir
        return merged

    mode = policy()
    if mode == "off":
        return argv, cwd, _with_output(env)

    ok, reason = availability()
    if not ok:
        if mode == "require":
            raise SandboxUnavailable(
                f"{POLICY_ENV}=require 인데 샌드박스를 쓸 수 없습니다: {reason}")
        print(f"[qai-sandbox] ⚠️ 격리 없이 실행합니다 — {reason}", file=sys.stderr, flush=True)
        return argv, cwd, _with_output(env)

    # argv 는 [python, script] 형태다(code_execution_tool 의 Popen 참고).
    child_python, script_path = argv[0], argv[-1]

    from qai_utils.exec_handoff import pop_staging_dir
    staging_dir = pop_staging_dir(task_id)

    # uid 를 떨어뜨리는 경우에만 필요하다 — 그대로 root 로 돌면 원래 읽힌다.
    if getattr(os, "geteuid", lambda: -1)() == 0:
        _open_for_sandbox_uid(tmpdir)
        if staging_dir and os.path.isdir(staging_dir):
            _open_for_sandbox_uid(staging_dir)
        if output_dir:
            # ⚠️ 읽기용(_open_for_sandbox_uid)을 쓰면 0444 로 잠가서 정작 결과를
            #    못 쓴다. /output 만 방향이 반대다. 그리고 강등 여부에 따라 여는
            #    방법이 갈리므로 build_argv 와 **같은 판단**을 써야 한다.
            _open_for_sandbox_write(
                output_dir,
                drop_privs=_drop_privs_decision(_python_binds(child_python)[0])[0])

    wrapped, warns = build_argv(
        child_python=child_python, script_path=script_path, runner_dir=tmpdir,
        staging_dir=staging_dir, timeout_s=timeout_s, output_dir=output_dir)
    for warn in warns:
        print(f"[qai-sandbox] ⚠️ {warn}", file=sys.stderr, flush=True)

    # bwrap 자신은 바깥에서 돈다 — cwd 는 확실히 존재하는 곳으로 두고, 안쪽 CWD 는
    # --chdir 이 정한다. env 도 env -i 가 비우므로 최소만 넘긴다.
    outer_env = {"PATH": os.getenv("PATH", "/usr/local/bin:/usr/bin:/bin")}
    return wrapped, "/", outer_env
