"""이 컨테이너에서 코드 격리(bubblewrap)가 가능한지 검사한다 — 순수 조회, 부작용 없음.

왜 모듈로 빼는가
───────────────────────────────────────────────────────────────────────────────
운영 반영 경로가 **git → CI/CD 뿐**이라 Pod 안에서 스크립트를 손으로 돌릴 수 없다
(kubectl exec/cp 불가). 그래서 같은 로직을 두 곳에서 쓴다:

    scripts/poc_bwrap_isolation.py --precheck   개발 PC / 셸이 있는 곳
    GET /api/diag/sandbox                       운영 — 브라우저로 결과 확인
    app_server 기동 로그 한 줄                  운영 — 로그로도 확인

무엇을 보는가
───────────────────────────────────────────────────────────────────────────────
핵심은 **unshare(CLONE_NEWUSER) 한 방**이다. bubblewrap 의 `--unshare-user` 가
부르는 바로 그 시스템콜이라, 여기서 EPERM 이면 bubblewrap 을 설치해도 소용없다
— 이미지를 건드리기 전에 그 사실을 알 수 있다.

나머지(sysctl·seccomp·AppArmor·capability)는 **막혔을 때 왜 막혔는지**를 운영팀에
그대로 전달하기 위한 정보다. 판정 자체는 unshare 결과만으로 한다.

⚠️ 표준 라이브러리만 쓴다. 이 파일이 무거워지면 스크립트를 단독 파일로 옮길 수
   없게 되고(셸 있는 환경에서 파일 하나만 복사하는 경로가 막힌다), 기동 경로에
   새 의존성이 끼는 것도 곤란하다.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

CLONE_NEWUSER = 0x10000000

# QAI 소스 루트 — 샌드박스에서 **안 보여야 하는** 경로.
# qai_utils/sandbox_probe.py → parents[1] = 레포 루트. 하드코딩하지 않는 이유:
# 실측에서 /config/work/qai 로 넣었다가 exists=false 가 나왔다(운영은 /project 였다).
# 없는 경로를 "차단됨" 으로 확인해봐야 아무 의미가 없으므로, 실제 위치를 계산한다.
# RESULT_DIR(qai_utils/common.py) 이 쓰는 것과 같은 규칙이다.
REPO_ROOT = str(Path(__file__).resolve().parents[1])


def _read(path: str) -> str:
    """sysctl/proc 파일 한 줄 읽기. 없으면 "" — 배포판마다 있는 파일이 다르다."""
    try:
        # /proc/self/attr/current 는 NUL 로 끝난다 — JSON 에 "kernel" 로 새어나간다.
        return (Path(path).read_text(encoding="utf-8", errors="replace")
                .replace("\x00", "").strip())
    except FileNotFoundError:
        return ""
    except Exception as e:
        return f"<{type(e).__name__}>"


def _status_field(name: str) -> str:
    for line in _read("/proc/self/status").splitlines():
        if line.startswith(name + ":"):
            return line.split(":", 1)[1].strip()
    return "?"


def _posix_ok() -> bool:
    """이 검사가 의미 있는 플랫폼인가.

    개발 PC 는 Windows 다. os.getuid/geteuid/fork 가 아예 없어서 그대로 부르면
    AttributeError 가 난다(기동 로그에 실제로 찍혔다). 리눅스 컨테이너 격리를
    보는 검사이므로 Windows 에서는 '해당 없음' 이 정답이지 오류가 아니다.
    """
    return hasattr(os, "getuid") and hasattr(os, "fork")


def try_unshare_userns() -> tuple[bool, str]:
    """비특권 user namespace 를 실제로 만들어 본다 — **설치 없이** 가능한 검사.

    성공하면 호출한 프로세스의 네임스페이스가 바뀌므로 **자식에서** 시도하고
    결과만 파이프로 받는다(app_server 기동 중에도, 요청 처리 중에도 안전해야 한다).

    ⚠️ libc 는 **fork 전에** 부모에서 연다. uvicorn 은 멀티스레드이고, 스레드가
       있는 프로세스에서 fork 하면 자식은 호출 스레드 하나만 물려받는다 — 다른
       스레드가 쥐고 있던 락(import 락, ctypes 캐시 락)이 영원히 잠긴 채로 넘어와
       자식이 CDLL 을 열다 멈출 수 있다. 부모에서 미리 열어두면 자식은 이미
       로드된 핸들로 syscall 만 부르면 된다.
    """
    if not _posix_ok():
        return False, f"{sys.platform} — 리눅스 전용 검사(해당 없음)"

    import ctypes
    import errno as _errno

    libc = ctypes.CDLL("libc.so.6", use_errno=True)   # fork 전에 로드
    libc.unshare.argtypes = [ctypes.c_int]

    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                    # ── 자식
        try:
            os.close(r)
            rc = libc.unshare(CLONE_NEWUSER)
            os.write(w, str(0 if rc == 0 else ctypes.get_errno()).encode())
        except BaseException:
            try:
                os.write(w, b"-1")
            except BaseException:
                pass
        finally:
            os._exit(0)                             # 반드시 즉시 종료(atexit 금지)

    os.close(w)                                     # ── 부모
    with os.fdopen(r) as f:
        raw = f.read().strip()
    os.waitpid(pid, 0)

    if raw == "0":
        return True, "성공"
    if raw in ("", "-1"):
        return False, "libc 호출 실패"
    code = int(raw)
    return False, f"{_errno.errorcode.get(code, code)}({code}) — {os.strerror(code)}"


def collect(qai_root: str | None = None) -> dict[str, Any]:
    """검사 결과를 구조화해 돌려준다. 예외를 던지지 않는다(기동 경로에서 불린다).

    qai_root 를 안 주면 이 파일 기준으로 계산한 레포 루트를 쓴다(REPO_ROOT).
    """
    qai_root = qai_root or REPO_ROOT
    posix = _posix_ok()
    try:
        userns_ok, userns_detail = try_unshare_userns()
    except Exception as e:                          # fork 조차 막힌 환경
        userns_ok, userns_detail = False, f"{type(e).__name__}: {e}"

    tools = {name: shutil.which(name) for name in
             ("bwrap", "timeout", "prlimit", "setpriv")}

    return {
        # ── 판정 ────────────────────────────────────────────────────────────
        "userns_ok": userns_ok,
        "userns_detail": userns_detail,
        "platform": sys.platform,
        "applicable": posix,
        "verdict": ("격리 가능" if userns_ok else
                    (f"{sys.platform} 에서는 확인할 수 없음 — 운영(리눅스)에서 보세요"
                     if not posix else "격리 불가 — bubblewrap 을 깔아도 안 됨")),
        "next_step": (
            ("이미지에 bubblewrap 추가 후 --full 검사"
             if not tools["bwrap"] else "--full 검사 실행")
            if userns_ok else
            ("리눅스에서 실행하세요 — 개발 PC(Windows)에서는 판정할 수 없습니다"
             if not posix else
             "운영팀 확인 필요 — PodSecurityStandard/seccomp/sysctl")
        ),
        # ── 막혔을 때 원인 추적용 ────────────────────────────────────────────
        "kernel": {
            "unprivileged_userns_clone": _read("/proc/sys/kernel/unprivileged_userns_clone"),
            "max_user_namespaces": _read("/proc/sys/user/max_user_namespaces"),
            "seccomp": _status_field("Seccomp"),      # 0=없음 1=strict 2=filter
            "apparmor": _read("/proc/self/attr/current"),
        },
        "process": {
            "uid": os.getuid() if hasattr(os, "getuid") else None,
            "euid": os.geteuid() if hasattr(os, "geteuid") else None,
            "no_new_privs": _status_field("NoNewPrivs"),
            "cap_eff": _status_field("CapEff"),
        },
        "tools": tools,
        "qai_root": {"path": qai_root, "exists": os.path.exists(qai_root)},
    }


def one_line(report: dict[str, Any] | None = None) -> str:
    """기동 로그용 한 줄 요약. 개발 PC 에서는 짧게 — 볼 게 없다."""
    r = report or collect()
    if not r.get("applicable", True):
        return f"[sandbox] ➖ {r['platform']} — 리눅스 전용 검사(개발 PC 에서는 해당 없음)"
    icon = "✅" if r["userns_ok"] else "❌"
    return (f"[sandbox] {icon} userns={r['userns_detail']} "
            f"bwrap={'있음' if r['tools']['bwrap'] else '없음'} "
            f"uid={r['process']['uid']} seccomp={r['kernel']['seccomp']} "
            f"→ {r['verdict']}")
