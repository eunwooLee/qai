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

셸이 없는 운영에서는 앱이 대신 검사한다
───────────────────────────────────────────────────────────────────────────────
운영 반영 경로가 **git → CI/CD 뿐**이면(kubectl exec/cp 불가) 이 스크립트를 손으로
돌릴 수 없다. 그래서 사전점검(--precheck) 로직은 qai_utils/sandbox_probe.py 에 두고
app_server 가 같은 것을 두 경로로 낸다 — 로직이 두 벌이면 "스크립트는 통과했는데
운영은 왜 다르지" 가 생긴다:

    기동 로그 한 줄            [sandbox] ✅ userns=성공 bwrap=없음 … → 격리 가능
    GET /api/diag/sandbox      같은 내용을 JSON 으로

실행
    python scripts/poc_bwrap_isolation.py --precheck    # 설치 없이 userns 만 확인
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

def _check():
    """전체 검증 로직은 qai_utils.sandbox_check 에 있다 — 엔드포인트도 같은 것을 쓴다."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qai_utils import sandbox_check
    return sandbox_check


def _probe():
    """검사 로직은 qai_utils.sandbox_probe 에 있다 — app_server 도 같은 것을 쓴다.

    운영 반영이 git → CI/CD 뿐이라 Pod 에서 이 스크립트를 손으로 못 돌린다.
    그래서 같은 검사를 app_server 가 기동 로그와 GET /api/diag/sandbox 로도 낸다.
    로직이 두 벌이면 "스크립트는 통과했는데 운영은 왜 다르지" 가 생기므로 한 곳에 둔다.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from qai_utils.sandbox_probe import collect
    return collect


def precheck(qai_root: str) -> int:
    """**아무것도 설치하지 않고** 이 Pod 에서 격리가 가능한지 먼저 본다.

    bwrap 을 깔려면 root·이미지 재빌드가 필요한데, 정작 알고 싶은 건 "이 Pod 의
    securityContext 에서 unprivileged userns 가 열리는가" 하나다. 그건 stock
    파이썬만으로 확인된다 — 여기서 막히면 이미지를 건드릴 이유가 없다.
    """
    r = _probe()(qai_root)
    k, p_, t = r["kernel"], r["process"], r["tools"]

    print("=" * 78)
    print("0단계 사전점검 — 설치 없이, 이 Pod 에서 격리가 가능한지만 본다")
    print("=" * 78)
    print()
    print("  커널·정책")
    print(f"    unprivileged_userns_clone : {k['unprivileged_userns_clone'] or '(파일 없음 — 이 커널은 무관)'}")
    print(f"    user.max_user_namespaces  : {k['max_user_namespaces']}")
    print(f"    Seccomp(0없음/2필터)      : {k['seccomp']}")
    print(f"    AppArmor                  : {k['apparmor'] or '(없음)'}")
    print("  현재 프로세스")
    print(f"    uid/euid                  : {p_['uid']}/{p_['euid']}")
    print(f"    NoNewPrivs                : {p_['no_new_privs']}")
    print(f"    CapEff                    : {p_['cap_eff']}")
    print("  도구")
    print(f"    bwrap                     : {t['bwrap'] or '없음 (아직 안 깔아도 된다)'}")
    print(f"    timeout/prlimit/setpriv   : {[n for n in ('timeout','prlimit','setpriv') if t[n]]}")
    print("  대상 경로")
    print(f"    {r['qai_root']['path']} 존재 : {r['qai_root']['exists']}")
    print()
    print("  ── 결정적 검사 ──────────────────────────────────────────────────")
    print(f"  {'✅' if r['userns_ok'] else '❌'}  unshare(CLONE_NEWUSER) : {r['userns_detail']}")
    print("      (bwrap --unshare-user 가 부르는 바로 그 시스템콜)")
    print()
    print("=" * 78)
    if not r["userns_ok"]:
        print("❌ 이 Pod 에서는 비특권 user namespace 를 만들 수 없습니다.")
        print("   bubblewrap 을 설치해도 동작하지 않습니다 — 이미지를 건드리기 전에")
        print("   운영팀과 아래를 확인하세요:")
        print("     · PodSecurityStandard / PSP 가 userns 를 막고 있는지")
        print("     · seccomp 프로파일이 unshare(2) 를 차단하는지 (위 Seccomp 값 참고)")
        print("     · sysctl kernel.unprivileged_userns_clone / user.max_user_namespaces")
        print("   막혀 있다면 execute_code 격리는 Runner Pod 분리(§14) 없이는 불가합니다.")
        return 1
    print("✅ 비특권 user namespace 생성 가능 — 설계가 성립할 수 있습니다.")
    if not t["bwrap"]:
        print("   다음: bubblewrap 을 설치한 뒤 전체 검사를 돌리세요.")
        print("     apt-get install -y --no-install-recommends bubblewrap libcap2")
        print(f"     python {Path(__file__).name} --qai-root {qai_root} --full")
    else:
        print(f"   다음: python {Path(__file__).name} --qai-root {qai_root} --full")
    return 0


def main(argv_in: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Bubblewrap 격리 실측 (execute_code 0단계 게이트)")
    ap.add_argument("--qai-root", default=os.getenv("QAI_ROOT"),
                    help="샌드박스에서 안 보여야 하는 QAI 소스 경로(기본: 레포 루트 자동 계산)")
    ap.add_argument("--timeout", type=int, default=int(os.getenv("QAI_SANDBOX_TIMEOUT_SECONDS", "30")))
    ap.add_argument("--max-procs", type=int, default=int(os.getenv("QAI_SANDBOX_MAX_PROCESSES", "256")))
    ap.add_argument("--max-files", type=int, default=int(os.getenv("QAI_SANDBOX_MAX_OPEN_FILES", "128")))
    ap.add_argument("--max-file-bytes", type=int, default=int(os.getenv("QAI_SANDBOX_MAX_FILE_BYTES", "52428800")))
    ap.add_argument("--full", action="store_true", help="timeout/프로세스/출력 상한까지 확인")
    ap.add_argument("--print-cmd", action="store_true", help="실행할 bwrap 명령만 출력하고 끝")
    ap.add_argument("--precheck", action="store_true",
                    help="설치 없이 userns 가능 여부만 확인(운영 Pod 에서 이것부터)")
    ap.add_argument("--json", action="store_true", help="결과를 JSON 으로(엔드포인트와 같은 형태)")
    args = ap.parse_args(argv_in[1:])

    if args.precheck:
        return precheck(args.qai_root or _probe()()["qai_root"]["path"])

    sc = _check()
    if args.print_cmd:
        # 실제로 실행할 명령을 그대로 보여준다 — 검증한 것과 실행할 것이 갈리면 안 되므로
        # run_full 과 같은 build_argv 를 쓴다.
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            code, inp, out = sc._stage(Path(td))
            print(" \\\n  ".join(sc.build_argv(
                code_file=code, input_dir=inp, output_dir=out,
                qai_root=args.qai_root or sc.REPO_ROOT,
                use_real_proc=sc._proc_mount_allowed(), timeout_s=args.timeout,
                max_procs=args.max_procs, max_files=args.max_files,
                max_bytes=args.max_file_bytes)))
        return 0

    print("=" * 78)
    print("Bubblewrap 격리 실측 — execute_code 0단계 게이트")
    print("=" * 78)

    report = sc.run_full(args.qai_root, include_scenarios=args.full,
                         timeout_s=args.timeout, max_procs=args.max_procs,
                         max_files=args.max_files, max_bytes=args.max_file_bytes)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    if "environment" in report:
        env = report["environment"]
        print(f"\n  {env['bwrap_version']}")
        print(f"  --clearenv 지원 : {env['clearenv_supported']}  (없으면 env -i 로 대체 — 동작 동일)")
        print(f"  --proc 마운트   : {'허용' if env['proc_mount_allowed'] else '차단 → --dir /proc(빈 디렉터리) 사용'}")
        print(f"  python          : {env['python']}")
        print(f"  QAI 소스        : {env['qai_root']}")
        for w in env["warnings"]:
            print(f"  ⚠️  {w}")

    if not report["checks"]:
        print(f"\n❌ {report.get('error', '알 수 없는 실패')}")
        for key in ("hint", "stdout", "stderr"):
            if report.get(key):
                print(f"\n--- {key} ---\n{report[key]}")
        return 1

    print()
    width = max(len(c["name"]) for c in report["checks"])
    for c in report["checks"]:
        print(f"  {'✅' if c['pass'] else '❌'}  {c['name'].ljust(width)}   {c['observed']}")

    print("\n" + "=" * 78)
    print(("✅ " if report["ok"] else "❌ ") + report["verdict"])
    for name in report["failed"]:
        print(f"     · {name}")
    if report["ok"]:
        print("   (다음: 결과 소유권 메타 → staging 엔드포인트 → Hermes 패처)")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
