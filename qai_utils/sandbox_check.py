"""Bubblewrap 격리 **전체 검증** — 실제로 샌드박스를 띄워 모든 항목을 확인한다.

sandbox_probe(사전점검)와 나눈 이유
───────────────────────────────────────────────────────────────────────────────
probe 는 unshare 한 방이라 가볍고 app_server **기동 경로**에서 불린다. 이 모듈은
bwrap 프로세스를 실제로 띄우고 수 초가 걸리므로 기동에 끼면 안 된다 —
진단 요청(GET /api/diag/sandbox/full)과 스크립트에서만 지연 import 한다.

왜 엔드포인트로도 열어야 하는가
───────────────────────────────────────────────────────────────────────────────
운영 반영이 git → CI/CD 뿐이라 Pod 에 셸이 없다. 그러면 이 검증을 돌릴 방법이
엔드포인트 말고 없는데, 검증 없이 execute_code 를 켜는 쪽이 훨씬 나쁘다.
**격리 도입 여부가 결정되면 이 모듈과 엔드포인트는 지운다.**

⚠️ 표준 라이브러리만 쓴다(운영 기동 경로와 같은 제약).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path
from typing import Any, Callable

from .sandbox_probe import REPO_ROOT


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

# stdout/stderr 수집 상한. **rlimit 으로는 못 막는다** — `--fsize` 는 파일 쓰기
# 상한이라 파이프에는 안 걸린다. 실측에서 샌드박스가 200MB 를 뿜었고 그대로
# 통과했다(qai-data 운영 Pod, scenarios=true).
#
# 값의 근거는 "LLM 컨텍스트" 다. stdout 은 툴 반환값으로 모델에게 간다:
#     64KB  ≈ 16k 토큰   ← 해석에 쓸 만한 최대치
#      1MB  ≈ 250k 토큰  ← GPT 안(§10)의 값. 한 방에 컨텍스트가 날아간다
#    200MB  ≈ 5천만 토큰 ← 지금 상태
# 큰 결과는 stdout 이 아니라 /output 파일로 내보내야 한다.
MAX_OUTPUT_BYTES = int(os.getenv("QAI_SANDBOX_MAX_OUTPUT_BYTES", str(64 * 1024)))

# 샌드박스 안에서 쓸 uid/gid. nobody(65534) — 바깥 uid 와 무관하게 고정한다.
# 운영 컨테이너가 root 로 도는 것이 실측으로 확인돼서(cap_eff=Docker 기본셋,
# seccomp 없음) 매핑을 명시하지 않으면 샌드박스 안에서도 root 가 된다.
_SANDBOX_UID = 65534
_SANDBOX_GID = 65534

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
               max_procs: int, max_files: int, max_bytes: int,
               drop_privs: bool = True) -> list[str]:
    """실제 실행할 명령 전체. LocalBubblewrapExecutor 가 쓸 것과 같은 모양이다."""
    # ── 왜 setpriv 로 uid 를 먼저 떨어뜨리는가 ────────────────────────────────
    # RLIMIT_NPROC 은 **root 에게 적용되지 않는다**. 커널 copy_process 는
    # `real_cred->user != INIT_USER` 일 때만 한도를 검사하므로, 컨테이너가 root 로
    # 돌면 prlimit --nproc 을 걸어도 그냥 무시된다. 운영 실측이 정확히 그랬다:
    #     root  + --nproc=50 → forked 200 of 200 errno 0   (제한 무시)
    #     nobody+ --nproc=50 → forked  49 of 200 errno 11  (제한 동작)
    # bwrap 의 --uid 는 **네임스페이스 안쪽** uid 만 바꾸고 커널이 보는 실제 uid
    # (kuid)는 그대로 0 이라, 그것만으로는 이 면제를 못 벗어난다.
    #
    # 순서도 중요하다 — setpriv 를 prlimit **앞**에 둔다. 뒤에 두면 uid 전환 시점에
    # 이미 한도가 걸려 있어 fork 가 0개부터 막힌다(실측: forked 0 of 200).
    drop = drop_privs and os.geteuid() == 0      # 이미 비특권이면 setuid 자체가 불가
    argv = ["timeout", "--kill-after=5", str(timeout_s)]
    if drop:
        argv += ["setpriv", f"--reuid={_SANDBOX_UID}", f"--regid={_SANDBOX_GID}",
                 "--clear-groups", "--no-new-privs"]
    argv += [
        "prlimit",
        # ⚠️ RLIMIT_NPROC 는 프로세스 트리가 아니라 **UID 단위**로 센다. 동시 run 이
        #    같은 UID 로 돌면 이 예산을 나눠 쓰므로 넉넉히 잡는다(32 로 두면 동시
        #    실행에서 서로를 죽인다).
        f"--nproc={max_procs}",
        f"--nofile={max_files}",
        f"--fsize={max_bytes}",
    ]
    if not drop:
        # capability 조작까지 setpriv 에 맡기면 빈 /proc 환경에서 실패한다
        # → cap 은 bwrap 의 --cap-drop 이 맡는다.
        argv += ["setpriv", "--no-new-privs"]
    argv += [
        "bwrap",
        "--unshare-user", "--unshare-pid", "--unshare-net",
        "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
        "--die-with-parent", "--new-session", "--cap-drop", "ALL",
        # ⚠️ --unshare-user 는 기본적으로 **바깥 uid 를 그대로** 안쪽에 매핑한다.
        #    운영 컨테이너가 root(uid 0)로 도는 것이 실측으로 확인됐으므로, 이걸
        #    안 주면 샌드박스 안에서도 uid 0 이 된다. 네임스페이스 안의 root 라
        #    호스트 권한은 없지만(cap 은 --cap-drop ALL 로 비운다), 굳이 root 로
        #    둘 이유가 없고 파일 권한 판정도 흐려진다(DAC_OVERRIDE 없이도 root 는
        #    소유 파일에 관대하다 → "/input 쓰기 실패" 검증이 약해진다).
        #    비특권 프로세스도 자기 uid 를 임의의 안쪽 uid 하나로 매핑할 수 있으므로
        #    이 옵션은 root 든 아니든 동일하게 동작한다.
        "--uid", str(_SANDBOX_UID), "--gid", str(_SANDBOX_GID),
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

    # ── 샌드박스 uid 가 접근할 수 있게 권한을 맞춘다 ──────────────────────────
    # tempfile.TemporaryDirectory 는 0700 으로 만든다. root 로 만든 뒤 nobody 로
    # 떨어져 실행하면 **디렉터리 진입부터 막힌다**(EACCES). bwrap 이 bind 해줘도
    # 커널의 권한 검사는 그대로다.
    tmp.chmod(0o755)
    for d in (code_dir, input_dir):
        d.chmod(0o755)
    code_file.chmod(0o444)
    # /output 만 쓰기 가능해야 한다. root 면 chown 이 깔끔하고(다른 uid 는 여전히
    # 못 쓴다), 아니면 0777 로 연다.
    try:
        os.chown(output_dir, _SANDBOX_UID, _SANDBOX_GID)
        output_dir.chmod(0o755)
    except (PermissionError, OSError):
        output_dir.chmod(0o777)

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
        # 바깥이 root 여도 안쪽은 _SANDBOX_UID 여야 한다(--uid 매핑이 먹었는지 확인).
        ("비특권 UID 로 실행",       r.get("uid") == _SANDBOX_UID,
                                     f"uid={r.get('uid')} euid={r.get('euid')} (기대 {_SANDBOX_UID})"),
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


_FORK_BOMB = """\
import os
# ⚠️ 자식을 **살려 둔 채로** 늘려야 RLIMIT_NPROC 이 걸린다. 예전 버전은 자식이
#    os._exit(0) 로 즉시 죽어 동시 개수가 1을 안 넘었고, 그래서 500번 fork 가
#    전부 성공하는데도 "통과" 로 나왔다(무엇도 검증하지 못하는 테스트였다).
attempts, forked = 400, 0
r, w = os.pipe()
try:
    for _ in range(attempts):
        if os.fork() == 0:
            os.close(w)
            os.read(r, 1)          # 부모가 w 를 닫을 때까지 살아 있는다
            os._exit(0)
        forked += 1
except OSError as e:
    err = e.errno
else:
    err = 0
os.close(w)                        # 자식 일괄 종료
print("forked", forked, "of", attempts, "errno", err)
"""


def _run_capped(argv: list[str], *, timeout_s: int, max_output: int
                ) -> tuple[int | None, str, str, bool]:
    """출력을 max_output 바이트에서 자르며 실행한다.

    왜 subprocess.run(capture_output=True) 를 안 쓰는가
    ───────────────────────────────────────────────────────────────────────────
    그건 나오는 대로 전부 메모리에 담는다. 실측에서 샌드박스가 200MB 를 뿜었고
    그대로 통과했다 — `--fsize` 는 **파일 쓰기** 상한이라 파이프에는 안 걸리고,
    stdout 을 막는 장치가 어디에도 없었다. 이건 두 곳에서 터진다:
      · stdout 은 LLM 컨텍스트로 간다(200MB ≈ 5천만 토큰)
      · 그 전에 app_server 가 200MB 를 버퍼링한다(OOM)
    그래서 rlimit 에 기대지 않고 **읽는 쪽에서 잘라야** 한다.

    스레드 두 개로 stdout/stderr 를 동시에 읽는다 — 한쪽만 읽으면 다른 파이프
    버퍼가 차서 자식이 write 에서 멈춘다(고전적 교착).
    """
    import threading

    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)
    captured: dict[str, bytes] = {}
    over = {"hit": False}

    def _drain(key: str, stream) -> None:
        buf, total = bytearray(), 0
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if len(buf) < max_output:
                    buf += chunk[:max_output - len(buf)]
                else:
                    over["hit"] = True          # 계속 읽어 자식이 막히지 않게 한다
        except Exception:
            pass
        finally:
            captured[key] = bytes(buf)
            if total > max_output:
                over["hit"] = True

    threads = [threading.Thread(target=_drain, args=(k, s), daemon=True)
               for k, s in (("out", proc.stdout), ("err", proc.stderr))]
    for t in threads:
        t.start()
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, 15)                 # start_new_session → 프로세스 그룹 통째로
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, 9)
    for t in threads:
        t.join(timeout=5)

    dec = lambda b: b.decode("utf-8", "replace")
    return proc.returncode, dec(captured.get("out", b"")), dec(captured.get("err", b"")), over["hit"]


def _extra_scenarios(build, tmp: Path, max_output: int) -> list[tuple[str, bool, str]]:
    """--full 전용: 한도가 실제로 먹는지 별도 실행으로 확인한다."""
    out: list[tuple[str, bool, str]] = []

    def _run(name: str, body: str, *, timeout_s: int, expect) -> None:
        f = tmp / f"{name}.py"
        f.write_text(body, encoding="utf-8")
        rc, so, se, truncated = _run_capped(build(code_file=f, timeout_s=timeout_s),
                                            timeout_s=timeout_s + 20, max_output=max_output)
        out.append((name, *expect(rc, so, se, truncated)))

    _run("무한루프 timeout", "while True: pass", timeout_s=5,
         expect=lambda rc, so, se, tr: (rc not in (0, None), f"exit={rc}"))

    _run("stdout 과다 출력", "print('x' * 200_000_000)", timeout_s=20,
         expect=lambda rc, so, se, tr: (
             tr and len(so) <= max_output,
             f"수집 {len(so)}B (상한 {max_output}B), 잘림={tr}"))

    _run("과도한 프로세스 생성", _FORK_BOMB, timeout_s=20, expect=_fork_verdict)
    return out


def _fork_verdict(rc, so: str, se: str, truncated: bool) -> tuple[bool, str]:
    """RLIMIT_NPROC 이 실제로 걸렸는가 — 시도한 만큼 다 만들어졌으면 실패다."""
    import re
    m = re.search(r"forked (\d+) of (\d+) errno (\d+)", so)
    if not m:
        return False, (so.strip() or se.strip() or f"출력 없음(exit={rc})")[:120]
    forked, attempts, err = (int(x) for x in m.groups())
    detail = f"{forked}/{attempts} 생성 후 errno={err}"
    if forked < attempts:
        return True, detail + " (제한 동작)"
    return False, detail + " — 제한이 걸리지 않았다(prlimit --nproc 확인 필요)"




def run_full(qai_root: str | None = None, *, include_scenarios: bool = False,
             timeout_s: int = 30, max_procs: int = 256, max_files: int = 128,
             max_bytes: int = 52428800, max_output: int = MAX_OUTPUT_BYTES,
             drop_privs: bool = True) -> dict[str, Any]:
    """실제로 샌드박스를 띄워 검증하고 결과를 구조화해 돌려준다.

    예외를 던지지 않는다 — 진단 엔드포인트에서 불리므로 실패도 데이터여야 한다.
    """
    qai_root = qai_root or REPO_ROOT

    missing = [t for t in ("bwrap", "timeout", "prlimit", "setpriv") if not shutil.which(t)]
    if missing:
        return {
            "ok": False,
            "error": f"필요한 도구 없음: {', '.join(missing)}",
            "hint": ("이미지에 추가하세요: apt-get install -y --no-install-recommends "
                     "bubblewrap libcap2"),
            "checks": [],
        }

    version = subprocess.run(["bwrap", "--version"], capture_output=True,
                             text=True).stdout.strip()
    real_proc = _proc_mount_allowed()
    _, warnings = _extra_binds()

    with tempfile.TemporaryDirectory(prefix="qai-bwrap-diag-") as td:
        tmp = Path(td)
        code_file, input_dir, output_dir = _stage(tmp)

        def build(*, code_file: Path, timeout_s: int) -> list[str]:
            return build_argv(
                code_file=code_file, input_dir=input_dir, output_dir=output_dir,
                qai_root=qai_root, use_real_proc=real_proc, timeout_s=timeout_s,
                max_procs=max_procs, max_files=max_files, max_bytes=max_bytes,
                drop_privs=drop_privs)

        cmd = build(code_file=code_file, timeout_s=timeout_s)
        # 본 실행도 상한을 건다 — 실행기가 쓸 것과 같은 경로여야 한다.
        rc, stdout, stderr, _ = _run_capped(cmd, timeout_s=timeout_s + 30,
                                            max_output=max_output)

        line = next((l for l in stdout.splitlines()
                     if l.startswith("QAI_PROBE_JSON ")), None)
        if line is None:
            return {
                "ok": False,
                "error": f"프로브 실행 실패 (exit={rc})",
                "hint": ("'Operation not permitted' 면 이 Pod 이 unprivileged userns 를 "
                         "막고 있습니다 — 설계가 성립하지 않으니 운영팀과 확인하세요."),
                "stdout": stdout[-3000:], "stderr": stderr[-3000:],
                "command": cmd, "checks": [],
            }

        results = _verdicts(json.loads(line[len("QAI_PROBE_JSON "):]), qai_root)
        if include_scenarios:
            results += _extra_scenarios(build, tmp, max_output)

    checks = [{"name": n, "pass": bool(ok), "observed": obs} for n, ok, obs in results]
    failed = [c["name"] for c in checks if not c["pass"]]
    return {
        "ok": not failed,
        "verdict": ("전 항목 통과 — 이 Pod 에서 Bubblewrap 격리가 성립합니다."
                    if not failed else
                    f"{len(failed)}개 항목 실패 — execute_code 를 켜지 마세요."),
        "failed": failed,
        "checks": checks,
        "environment": {
            "bwrap_version": version,
            "clearenv_supported": _bwrap_supports("--clearenv"),
            "proc_mount_allowed": real_proc,
            "python": sys.executable,
            "qai_root": qai_root,
            "outer_uid": os.geteuid(),
            "drop_privs": drop_privs and os.geteuid() == 0,
            "max_output_bytes": max_output,
            "warnings": warnings,
        },
        "command": cmd,
    }
