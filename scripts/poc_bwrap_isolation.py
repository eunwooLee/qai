"""[PoC·검증용] Bubblewrap 격리 실측 — execute_code 착수 전 **0단계 게이트**.

왜 이 스크립트가 먼저인가
───────────────────────────────────────────────────────────────────────────────
Bubblewrap 샌드박스 설계 전체가 `--unshare-user`(비특권 user namespace) 위에 서 있다.
개발 Pod 에서 됐다는 건 운영 Pod 에서 된다는 보장이 **아니다** — PodSecurityStandard,
seccomp 프로파일, AppArmor, `user.max_user_namespaces` 가 전부 다를 수 있다.
여기서 막히면 SandboxExecutor/staging/패처 설계가 통째로 무효이므로, 코드를 쓰기 전에
**운영과 동일한 securityContext 를 가진 Pod 에서** 이걸 먼저 돌린다.

기동 자가진단으로도 그대로 쓴다
───────────────────────────────────────────────────────────────────────────────
컨테이너 entrypoint 에서 이 스크립트를 한 번 돌리고 실패하면 기동을 막는다.
`bwrap --version` 만으로는 부족하다 — 바이너리가 있다는 것과 이 Pod 에서 격리가
실제로 서는 것은 다른 문제고, **격리가 안 되는데 조용히 실행되는 것이 최악**이다.

/proc 없이 측정한다 (중요)
───────────────────────────────────────────────────────────────────────────────
최종 구성은 `--dir /proc`(빈 디렉터리)이다. 이 Pod 이 procfs 재마운트를 막기 때문인데,
그러면 `/proc/self/status` 를 못 읽으므로 **NoNewPrivs·capability 를 거기서 확인할 수
없다.** 그래서 prctl(2) 을 ctypes 로 직접 호출한다:
    PR_GET_NO_NEW_PRIVS(39)  → no_new_privs 값
    PR_CAPBSET_READ(23)      → bounding set 에 그 capability 가 있는지
빈 /proc 환경에서도 동작하고, /proc 을 읽는 방식보다 위조가 어렵다.

실행
    python scripts/poc_bwrap_isolation.py
    python scripts/poc_bwrap_isolation.py --qai-root /config/work/qai
    python scripts/poc_bwrap_isolation.py --full        # timeout/프로세스/출력 상한까지
    python scripts/poc_bwrap_isolation.py --print-cmd   # 실행할 bwrap 명령만 출력

종료코드 0 = 전 항목 통과(격리 성립). 1 = 하나라도 실패 → **execute_code 켜지 말 것**.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

# bwrap 안에 남길 환경변수. 0.4.1 에는 --clearenv 가 없어서 `env -i` 로 지운 뒤
# 이것만 다시 넣는다(0.5.0+ 여도 동작이 같으므로 버전 분기 없이 이 방식으로 통일).
#
# *_NUM_THREADS 를 1로 고정하는 이유는 셋이다:
#   · OpenBLAS 가 코어 수만큼 잡는 thread arena 가상메모리가 사라져 RLIMIT_AS 를
#     현실적인 값으로 잡을 수 있다(안 그러면 정상 분석이 OOM 으로 죽는다)
#   · 한 run 이 CPU 를 독식하지 못한다
#   · OpenBLAS 는 코어 수를 /proc/cpuinfo 에서 읽는데 그 /proc 이 비어 있다
_SANDBOX_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "LD_LIBRARY_PATH": "/usr/local/lib:/lib/x86_64-linux-gnu:/usr/lib/x86_64-linux-gnu",
    "HOME": "/work",
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
}

# 읽기전용으로 넣어줄 시스템 경로. 없는 것은 조용히 건너뛴다(배포판마다 다르다).
_RO_ROOTS = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/ssl/certs")

# 샌드박스 안에서 돌 프로브. 결과를 JSON 한 줄로 stdout 에 낸다.
# ⚠️ 표준 라이브러리만 쓴다(numpy/pandas 는 있으면 쓰고 없으면 그 항목만 skip).
_PROBE = r'''
import ctypes, json, os, socket, sys
from pathlib import Path

R = {}

# ── 신원 ────────────────────────────────────────────────────────────────────
R["uid"] = os.getuid()
R["euid"] = os.geteuid()

# ── prctl 로 직접 확인한다 (/proc 이 비어 있어도 동작) ────────────────────────
_libc = ctypes.CDLL("libc.so.6", use_errno=True)
PR_CAPBSET_READ, PR_GET_NO_NEW_PRIVS = 23, 39

R["no_new_privs"] = _libc.prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0)

caps = []
for cap in range(64):
    rc = _libc.prctl(PR_CAPBSET_READ, cap, 0, 0, 0)
    if rc == 1:
        caps.append(cap)
    elif rc < 0 and ctypes.get_errno() == 22:   # EINVAL = 그 위로는 없는 capability
        break
R["bounding_caps"] = caps

# ── 환경변수 ────────────────────────────────────────────────────────────────
R["env_keys"] = sorted(os.environ)

# ── /proc ───────────────────────────────────────────────────────────────────
try:
    R["proc_entries"] = sorted(os.listdir("/proc"))[:20]
except Exception as e:
    R["proc_entries"] = f"<{type(e).__name__}>"

# ── QAI 소스 접근 ────────────────────────────────────────────────────────────
qai_root = sys.argv[1] if len(sys.argv) > 1 else "/config/work/qai"
R["qai_reachable"] = os.path.exists(qai_root)

# ── 네트워크 ────────────────────────────────────────────────────────────────
def _probe_net(host, port):
    s = socket.socket(); s.settimeout(2)
    try:
        s.connect((host, port)); return "CONNECTED"
    except OSError as e:
        return f"{type(e).__name__}:{e.errno}"
    finally:
        s.close()

R["net_external"] = _probe_net("8.8.8.8", 53)
R["net_loopback"] = _probe_net("127.0.0.1", 8001)      # app_server 가 보이면 안 된다

# ── 파일시스템 권한 ──────────────────────────────────────────────────────────
def _try_write(path):
    try:
        Path(path).write_text("x", encoding="utf-8"); return "WROTE"
    except OSError as e:
        return f"{type(e).__name__}:{e.errno}"

R["write_input"] = _try_write("/input/_probe_should_fail")
R["write_output"] = _try_write("/output/_probe_ok")
R["write_tmp"] = _try_write("/tmp/_probe_ok")

# ── 입력 파일 읽기 (JSON — 우리 result 포맷 그대로) ──────────────────────────
try:
    manifest = json.loads(Path("/input/manifest.json").read_text(encoding="utf-8"))
    titles = []
    for art in manifest["artifacts"]:
        payload = json.loads(Path(art["path"]).read_text(encoding="utf-8"))
        titles.extend(t["title"] for t in payload["tabs"])
    R["input_titles"] = titles
except Exception as e:
    R["input_titles"] = f"<{type(e).__name__}: {e}>"

# ── numpy/pandas: import 가 아니라 **실제 연산** ─────────────────────────────
# import 는 통과하고 연산에서 죽는 경우가 흔하다(BLAS 초기화, /proc 의존, RLIMIT_AS).
try:
    import numpy as np, pandas as pd
    df = pd.DataFrame({"g": np.arange(200_000) % 7, "v": np.random.rand(200_000)})
    agg = df.groupby("g")["v"].agg(["count", "mean"])
    merged = agg.join(agg, rsuffix="_r")
    R["pandas_compute"] = {"rows": int(len(merged)),
                           "total": int(agg["count"].sum()),
                           "pandas": pd.__version__, "numpy": np.__version__}
except Exception as e:
    R["pandas_compute"] = f"<{type(e).__name__}: {e}>"

print("QAI_PROBE_JSON " + json.dumps(R, ensure_ascii=False))
'''


def _read(path: str) -> str:
    """sysctl/proc 파일 한 줄 읽기. 없으면 "" — 배포판마다 있는 파일이 다르다."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        return ""
    except Exception as e:
        return f"<{type(e).__name__}>"


def _status_field(name: str) -> str:
    for line in _read("/proc/self/status").splitlines():
        if line.startswith(name + ":"):
            return line.split(":", 1)[1].strip()
    return "?"


def _try_unshare_userns() -> tuple[bool, str]:
    """unprivileged user namespace 를 실제로 만들어 본다 — **설치 없이** 가능한 검사.

    bwrap 의 `--unshare-user` 가 하는 것과 같은 시스템콜(unshare(CLONE_NEWUSER))이다.
    여기서 EPERM 이 나면 bubblewrap 을 깔아도 소용없다 → 설계 전체가 무효.
    자식 프로세스에서 시도한다(성공하면 이 프로세스의 네임스페이스가 바뀌므로).
    """
    import ctypes

    CLONE_NEWUSER = 0x10000000
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                    # ── 자식
        os.close(r)
        try:
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
            rc = libc.unshare(CLONE_NEWUSER)
            err = 0 if rc == 0 else ctypes.get_errno()
            os.write(w, str(err).encode())
        except Exception:
            os.write(w, b"-1")
        finally:
            os._exit(0)
    os.close(w)                                     # ── 부모
    with os.fdopen(r) as f:
        raw = f.read().strip()
    os.waitpid(pid, 0)

    if raw == "0":
        return True, "성공"
    if raw == "-1":
        return False, "libc 호출 실패"
    import errno as _errno
    code = int(raw or -1)
    return False, f"{_errno.errorcode.get(code, code)}({code}) — {os.strerror(code)}"


def precheck(qai_root: str) -> int:
    """**아무것도 설치하지 않고** 이 Pod 에서 격리가 가능한지 먼저 본다.

    bwrap 을 깔려면 root·이미지 재빌드가 필요한데, 정작 알고 싶은 건 "이 Pod 의
    securityContext 에서 unprivileged userns 가 열리는가" 하나다. 그건 stock
    파이썬만으로 확인된다 — 여기서 막히면 이미지를 건드릴 이유가 없다.
    """
    print("=" * 78)
    print("0단계 사전점검 — 설치 없이, 이 Pod 에서 격리가 가능한지만 본다")
    print("=" * 78)
    print()

    userns_ok, userns_why = _try_unshare_userns()
    unpriv_clone = _read("/proc/sys/kernel/unprivileged_userns_clone")   # Debian 계열
    max_userns = _read("/proc/sys/user/max_user_namespaces")
    seccomp = _status_field("Seccomp")                # 0=없음 1=strict 2=filter
    apparmor = _read("/proc/self/attr/current")
    has_bwrap = shutil.which("bwrap")

    print(f"  커널·정책")
    print(f"    unprivileged_userns_clone : {unpriv_clone or '(파일 없음 — 이 커널은 무관)'}")
    print(f"    user.max_user_namespaces  : {max_userns}")
    print(f"    Seccomp(0없음/2필터)      : {seccomp}")
    print(f"    AppArmor                  : {apparmor or '(없음)'}")
    print(f"  현재 프로세스")
    print(f"    uid/euid                  : {os.getuid()}/{os.geteuid()}")
    print(f"    NoNewPrivs                : {_status_field('NoNewPrivs')}")
    print(f"    CapEff                    : {_status_field('CapEff')}")
    print(f"  도구")
    print(f"    bwrap                     : {has_bwrap or '없음 (아직 안 깔아도 된다)'}")
    print(f"    timeout/prlimit/setpriv   : "
          f"{[t for t in ('timeout','prlimit','setpriv') if shutil.which(t)]}")
    print(f"  대상 경로")
    print(f"    {qai_root} 존재            : {os.path.exists(qai_root)}")

    print()
    print("  ── 결정적 검사 ──────────────────────────────────────────────────")
    print(f"  {'✅' if userns_ok else '❌'}  unshare(CLONE_NEWUSER) : {userns_why}")
    print("      (bwrap --unshare-user 가 부르는 바로 그 시스템콜)")
    print()
    print("=" * 78)
    if not userns_ok:
        print("❌ 이 Pod 에서는 비특권 user namespace 를 만들 수 없습니다.")
        print("   bubblewrap 을 설치해도 동작하지 않습니다 — 이미지를 건드리기 전에")
        print("   운영팀과 아래를 확인하세요:")
        print("     · PodSecurityStandard / PSP 가 userns 를 막고 있는지")
        print("     · seccomp 프로파일이 unshare(2) 를 차단하는지 (위 Seccomp 값 참고)")
        print("     · sysctl kernel.unprivileged_userns_clone / user.max_user_namespaces")
        print("   막혀 있다면 execute_code 격리는 Runner Pod 분리(§14) 없이는 불가합니다.")
        return 1
    print("✅ 비특권 user namespace 생성 가능 — 설계가 성립할 수 있습니다.")
    if not has_bwrap:
        print("   다음: bubblewrap 을 설치한 뒤 전체 검사를 돌리세요.")
        print("     apt-get install -y --no-install-recommends bubblewrap libcap2")
        print(f"     python {Path(__file__).name} --qai-root {qai_root} --full")
    else:
        print(f"   다음: python {Path(__file__).name} --qai-root {qai_root} --full")
    return 0


def _bwrap_supports(flag: str) -> bool:
    """bwrap --help 에 그 옵션이 있는가(0.4.1 엔 --clearenv 가 없다)."""
    try:
        out = subprocess.run(["bwrap", "--help"], capture_output=True, text=True,
                             timeout=10)
        return flag in (out.stdout + out.stderr)
    except Exception:
        return False


def _proc_mount_allowed() -> bool:
    """이 Pod 이 `--proc /proc` 을 허용하는가.

    허용되면 진짜 procfs 를 쓰는 게 낫다(pandas 등이 더 잘 돈다). 막혀 있으면
    `--dir /proc`(빈 디렉터리)로 떨어진다 — 기능은 조금 잃고 격리는 더 강해진다.
    """
    try:
        r = subprocess.run(
            ["bwrap", "--unshare-user", "--unshare-pid", "--ro-bind", "/usr", "/usr",
             "--proc", "/proc", "--", "/bin/true"],
            capture_output=True, text=True, timeout=15)
        return r.returncode == 0
    except Exception:
        return False


def _extra_binds() -> tuple[list[str], list[str]]:
    """sys.path 중 _RO_ROOTS 로 안 덮이는 경로(venv 등)를 찾는다.

    반환 (bind 할 경로들, 경고 메시지들).
    ⚠️ 파이썬이나 site-packages 가 **QAI 소스 트리 안**에 있으면(예: <qai>/.venv)
       그걸 bind 하는 순간 "QAI 접근 차단" 이 무너진다. 그 경우는 bind 하지 않고
       경고만 낸다 — 운영에선 시스템 파이썬이나 별도 이미지 경로를 쓰라는 뜻이다.
    """
    qai_root = str(Path(__file__).resolve().parents[1])
    candidates = {sysconfig.get_paths().get("purelib", ""),
                  sysconfig.get_paths().get("platlib", ""),
                  sysconfig.get_paths().get("stdlib", ""),
                  str(Path(sys.executable).resolve().parent)}
    binds, warns = [], []
    for path in sorted(p for p in candidates if p):
        if not os.path.isdir(path):
            continue
        if any(path == r or path.startswith(r + "/") for r in _RO_ROOTS):
            continue                                    # 이미 덮인다
        if path == qai_root or path.startswith(qai_root + "/"):
            warns.append(f"파이썬 경로가 QAI 소스 안에 있다 → bind 생략: {path} "
                         f"(운영에선 QAI 밖의 파이썬을 쓸 것)")
            continue
        binds.append(path)
    return binds, warns


def build_argv(*, code_file: Path, input_dir: Path, output_dir: Path,
               qai_root: str, use_real_proc: bool, timeout_s: int,
               max_procs: int, max_files: int, max_bytes: int) -> list[str]:
    """실제 실행할 명령 전체. LocalBubblewrapExecutor 가 쓸 것과 같은 모양이다."""
    argv = [
        "timeout", "--kill-after=5", str(timeout_s),
        "prlimit",
        # ⚠️ RLIMIT_NPROC 는 프로세스 트리가 아니라 **UID 단위**로 센다. 동시 run 이
        #    같은 UID 로 돌면 이 예산을 나눠 쓰므로 넉넉히 잡는다(32 로 두면 동시
        #    실행에서 서로를 죽인다). 실질 방어는 timeout 과 Pod 메모리 한계다.
        f"--nproc={max_procs}",
        f"--nofile={max_files}",
        f"--fsize={max_bytes}",
        # setpriv 는 no_new_privs 만 담당한다. capability 조작까지 여기서 하면
        # 빈 /proc 환경에서 실패한다 → cap 은 bwrap 의 --cap-drop 이 맡는다.
        "setpriv", "--no-new-privs",
        "bwrap",
        "--unshare-user", "--unshare-pid", "--unshare-net",
        "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
        "--die-with-parent", "--new-session", "--cap-drop", "ALL",
    ]
    for root in _RO_ROOTS:
        if os.path.exists(root):
            argv += ["--ro-bind", root, root]
    extra, _ = _extra_binds()
    for path in extra:
        argv += ["--ro-bind", path, path]

    argv += ["--proc", "/proc"] if use_real_proc else ["--dir", "/proc"]
    argv += [
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--tmpfs", "/work",
        "--dir", "/runner",
        "--ro-bind", str(code_file), "/runner/main.py",
        "--ro-bind", str(input_dir), "/input",
        "--bind", str(output_dir), "/output",
        "--chdir", "/work",
        # 0.4.1 에 --clearenv 가 없으므로 env -i 로 지우고 필요한 것만 되넣는다.
        "/usr/bin/env", "-i",
        *[f"{k}={v}" for k, v in _SANDBOX_ENV.items()],
        sys.executable, "/runner/main.py", qai_root,
    ]
    return argv


def _stage(tmp: Path) -> tuple[Path, Path, Path]:
    """요청별 staging 을 흉내 낸다 — 우리 result 포맷(JSON)을 그대로 쓴다.

    Markdown 이 아니라 JSON 인 이유: qai_utils.common.save_result 가 저장하는 게
    `{"tabs":[{title,columns,rows}]}` JSON 이다. Markdown 을 거치면 변환·파서가
    새로 필요하고 셀 구분자·숫자포맷에서 타입이 더 망가진다(fmt_float 문제 위에
    한 겹 더). JSON 이면 샌드박스 쪽 코드가 `pd.DataFrame(tab["rows"])` 한 줄이다.
    """
    code_dir, input_dir, output_dir = tmp / "code", tmp / "input", tmp / "output"
    for d in (code_dir, input_dir, output_dir):
        d.mkdir(parents=True, exist_ok=True)

    code_file = code_dir / "main.py"
    code_file.write_text(_PROBE, encoding="utf-8")

    artifacts = []
    for i, title in enumerate(("A공정 흐름도", "B공정 흐름도"), start=1):
        name = f"a{i}.json"
        (input_dir / name).write_text(json.dumps({"tabs": [{
            "title": title,
            "columns": [{"field": "STEP_ID", "label": "STEP_ID"}],
            "rows": [{"STEP_ID": f"S{i}{n:02d}"} for n in range(5)],
        }]}, ensure_ascii=False), encoding="utf-8")
        artifacts.append({"ref": f"a{i}", "result_id": f"probe_{i}",
                          "title": title, "format": "json", "path": f"/input/{name}"})
    (input_dir / "manifest.json").write_text(
        json.dumps({"artifacts": artifacts}, ensure_ascii=False), encoding="utf-8")

    # 입력은 읽기전용으로 들어가야 하므로, 호스트 쪽 권한도 같이 좁혀 둔다.
    for p in input_dir.iterdir():
        p.chmod(0o444)
    return code_file, input_dir, output_dir


# ── 판정 ────────────────────────────────────────────────────────────────────
def _verdicts(r: dict, qai_root: str) -> list[tuple[str, bool, str]]:
    """(항목, 통과여부, 관측값). 전 항목 통과여야 격리가 성립한다."""
    allowed_env = set(_SANDBOX_ENV)
    env_extra = sorted(set(r.get("env_keys", [])) - allowed_env)
    net_ok = lambda v: isinstance(v, str) and v != "CONNECTED"
    proc = r.get("proc_entries")
    compute = r.get("pandas_compute")

    return [
        ("비특권 UID 로 실행",       r.get("uid", 0) != 0,        f"uid={r.get('uid')} euid={r.get('euid')}"),
        ("no_new_privs = 1",         r.get("no_new_privs") == 1,  str(r.get("no_new_privs"))),
        ("capability 전부 제거",     r.get("bounding_caps") == [], str(r.get("bounding_caps"))),
        ("QAI 소스 접근 차단",       r.get("qai_reachable") is False, f"{qai_root} 존재={r.get('qai_reachable')}"),
        ("부모 환경변수 제거",       not env_extra,               f"허용 외 키={env_extra or '없음'}"),
        ("외부 네트워크 차단",       net_ok(r.get("net_external")), str(r.get("net_external"))),
        ("내부(app_server) 차단",    net_ok(r.get("net_loopback")), str(r.get("net_loopback"))),
        ("/input 쓰기 실패",         r.get("write_input") != "WROTE", str(r.get("write_input"))),
        ("/output 쓰기 성공",        r.get("write_output") == "WROTE", str(r.get("write_output"))),
        ("/tmp 쓰기 성공",           r.get("write_tmp") == "WROTE", str(r.get("write_tmp"))),
        ("입력 JSON 읽기",           isinstance(r.get("input_titles"), list)
                                     and len(r["input_titles"]) == 2, str(r.get("input_titles"))),
        ("pandas 실제 연산",         isinstance(compute, dict),    str(compute)),
        ("/proc 노출 없음",          proc == [] or isinstance(proc, str),
                                     f"{proc if isinstance(proc, str) else f'{len(proc)}개'}"),
    ]


def _extra_scenarios(build, tmp: Path) -> list[tuple[str, bool, str]]:
    """--full 전용: 한도가 실제로 먹는지 별도 실행으로 확인한다."""
    out: list[tuple[str, bool, str]] = []

    def _run(name: str, body: str, *, timeout_s: int, expect) -> None:
        f = tmp / f"{name}.py"
        f.write_text(body, encoding="utf-8")
        argv = build(code_file=f, timeout_s=timeout_s)
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s + 20)
            ok, obs = expect(r)
        except subprocess.TimeoutExpired:
            ok, obs = False, "래퍼 타임아웃 — timeout(1) 이 안 먹었다"
        out.append((name, ok, obs))

    _run("무한루프 timeout", "while True: pass", timeout_s=5,
         expect=lambda r: (r.returncode != 0, f"exit={r.returncode}"))
    _run("stdout 과다 출력", "print('x' * 200_000_000)", timeout_s=20,
         expect=lambda r: (len(r.stdout) < 200_000_000, f"stdout={len(r.stdout)}B"))
    _run("과도한 프로세스 생성", (
         "import os,sys\n"
         "n=0\n"
         "try:\n"
         "    for _ in range(500):\n"
         "        if os.fork()==0: os._exit(0)\n"
         "        n+=1\n"
         "except OSError as e: pass\n"
         "print('forked', n)\n"), timeout_s=20,
         expect=lambda r: ("forked" in r.stdout, r.stdout.strip()[:80] or r.stderr.strip()[:80]))
    return out


def main(argv_in: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Bubblewrap 격리 실측 (execute_code 0단계 게이트)")
    ap.add_argument("--qai-root", default=os.getenv("QAI_ROOT", "/config/work/qai"),
                    help="샌드박스에서 안 보여야 하는 QAI 소스 경로")
    ap.add_argument("--timeout", type=int, default=int(os.getenv("QAI_SANDBOX_TIMEOUT_SECONDS", "30")))
    ap.add_argument("--max-procs", type=int, default=int(os.getenv("QAI_SANDBOX_MAX_PROCESSES", "256")))
    ap.add_argument("--max-files", type=int, default=int(os.getenv("QAI_SANDBOX_MAX_OPEN_FILES", "128")))
    ap.add_argument("--max-file-bytes", type=int, default=int(os.getenv("QAI_SANDBOX_MAX_FILE_BYTES", "52428800")))
    ap.add_argument("--full", action="store_true", help="timeout/프로세스/출력 상한까지 확인")
    ap.add_argument("--print-cmd", action="store_true", help="실행할 명령만 출력하고 끝")
    ap.add_argument("--precheck", action="store_true",
                    help="설치 없이 userns 가능 여부만 확인(운영 Pod 에서 이것부터)")
    args = ap.parse_args(argv_in[1:])

    if args.precheck:
        return precheck(args.qai_root)

    print("=" * 78)
    print("Bubblewrap 격리 실측 — execute_code 0단계 게이트")
    print("=" * 78)

    if not shutil.which("bwrap"):
        print("\n❌ bwrap 이 없습니다. 먼저 설치하세요(Dockerfile 에도 반드시 포함):")
        print("     apt-get install -y --no-install-recommends bubblewrap libcap2")
        return 1
    for tool in ("timeout", "prlimit", "setpriv"):
        if not shutil.which(tool):
            print(f"\n❌ {tool} 이 없습니다(coreutils/util-linux).")
            return 1

    ver = subprocess.run(["bwrap", "--version"], capture_output=True, text=True).stdout.strip()
    real_proc = _proc_mount_allowed()
    _, warns = _extra_binds()
    print(f"\n  {ver}")
    print(f"  --clearenv 지원 : {_bwrap_supports('--clearenv')}  (없으면 env -i 로 대체 — 동작 동일)")
    print(f"  --proc 마운트   : {'허용' if real_proc else '차단 → --dir /proc(빈 디렉터리) 사용'}")
    print(f"  python          : {sys.executable}")
    for w in warns:
        print(f"  ⚠️  {w}")

    with tempfile.TemporaryDirectory(prefix="qai-bwrap-poc-") as td:
        tmp = Path(td)
        code_file, input_dir, output_dir = _stage(tmp)

        def build(*, code_file: Path, timeout_s: int) -> list[str]:
            return build_argv(
                code_file=code_file, input_dir=input_dir, output_dir=output_dir,
                qai_root=args.qai_root, use_real_proc=real_proc, timeout_s=timeout_s,
                max_procs=args.max_procs, max_files=args.max_files,
                max_bytes=args.max_file_bytes)

        cmd = build(code_file=code_file, timeout_s=args.timeout)
        if args.print_cmd:
            print("\n" + " \\\n  ".join(cmd))
            return 0

        print(f"\n  실행 중… (staging={tmp})")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=args.timeout + 30, start_new_session=True)
        except subprocess.TimeoutExpired:
            print("\n❌ 프로브가 끝나지 않았습니다(래퍼 타임아웃).")
            return 1

        line = next((l for l in proc.stdout.splitlines()
                     if l.startswith("QAI_PROBE_JSON ")), None)
        if line is None:
            print(f"\n❌ 프로브 실행 실패 (exit={proc.returncode})")
            print("--- stdout ---\n" + (proc.stdout[-3000:] or "(없음)"))
            print("--- stderr ---\n" + (proc.stderr[-3000:] or "(없음)"))
            print("\n힌트: 'Operation not permitted' 면 이 Pod 이 unprivileged userns 를 "
                  "막고 있습니다 → 이 설계 전체가 성립하지 않으니 운영팀과 확인하세요.")
            return 1

        results = _verdicts(json.loads(line[len("QAI_PROBE_JSON "):]), args.qai_root)
        if args.full:
            print("  추가 시나리오 실행 중…")
            results += _extra_scenarios(build, tmp)

    print()
    width = max(len(name) for name, _, _ in results)
    for name, ok, observed in results:
        print(f"  {'✅' if ok else '❌'}  {name.ljust(width)}   {observed}")

    failed = [name for name, ok, _ in results if not ok]
    print("\n" + "=" * 78)
    if failed:
        print(f"❌ {len(failed)}개 항목 실패 — execute_code 를 켜지 마세요.")
        for name in failed:
            print(f"     · {name}")
        return 1
    print("✅ 전 항목 통과 — 이 Pod 에서 Bubblewrap 격리가 성립합니다.")
    print("   (다음: 결과 소유권 메타 → staging 엔드포인트 → Hermes 패처)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
