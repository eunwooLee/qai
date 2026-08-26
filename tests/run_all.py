"""테스트 전부 돌리고 한 장으로 요약한다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
테스트 파일이 열두 개다. 하나씩 부르면 어디까지 봤는지 헷갈리고, Windows 에서는
`for` 반복문 한 줄로 돌리기도 마땅치 않다. "지금 전부 통과하나?" 한 질문에
한 번에 답하는 것이 목적이다.

인코딩을 여기서 못 박는다
───────────────────────────────────────────────────────────────────────────────
자식 프로세스는 결과를 한글로 찍는다. Windows 콘솔은 cp949 라 부모가 로케일로
디코딩하면 UnicodeDecodeError 가 나고, 그러면 **테스트가 아니라 러너가** 죽는다
(실제로 그 버그를 한 번 겪었다). 양쪽을 UTF-8 로 고정한다.

실행
───────────────────────────────────────────────────────────────────────────────
    python tests/run_all.py            # 요약만
    python tests/run_all.py -v         # 실패한 파일의 출력도 전부
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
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
TESTS = sorted((REPO_ROOT / "tests").glob("test_*.py"))
_SCORE = re.compile(r"^\d+/\d+ ")


def _git_state() -> str:
    """어느 커밋을 시험하고 있나 + 손댄 파일이 있나.

    왜 찍나: "고쳤는데 왜 그대로 터지지" 로 한나절을 버린 적이 있다. 원인은
    작업트리가 커밋과 달랐던 것인데, 테스트 출력만 봐서는 알 방법이 없었다.
    실패를 읽기 전에 **무엇을 시험한 것인지**부터 보이게 한다.
    """
    def _git(*args: str) -> str:
        try:
            out = subprocess.run(["git", *args], cwd=str(REPO_ROOT),
                                 capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=10)
        except Exception:
            return ""
        return out.stdout.strip() if out.returncode == 0 else ""

    head = _git("rev-parse", "--short", "HEAD")
    if not head:
        return "(git 정보 없음)"
    branch = _git("rev-parse", "--abbrev-ref", "HEAD") or "?"
    subject = _git("log", "-1", "--format=%s")
    state = f"{head} ({branch})  {subject[:50]}"

    dirty = [line for line in _git("status", "--porcelain").splitlines() if line.strip()]
    tracked = [line for line in dirty if not line.startswith("??")]
    if tracked:
        # ⚠️ line[3:] 로 자르면 안 된다 — _git 이 stdout 을 strip 해서 첫 줄만
        #    앞 공백이 사라지고, 그 줄의 파일명 첫 글자가 잘린다(실제로 그랬다).
        names = ", ".join(line.strip().split(" ", 1)[-1].strip() for line in tracked[:4])
        more = f" 외 {len(tracked) - 4}개" if len(tracked) > 4 else ""
        state += f"\n        ⚠️ 커밋과 다른 파일 {len(tracked)}개: {names}{more}"
        state += "\n           → 지금 도는 것은 커밋된 코드가 아닙니다."
    return state


def _run(path: Path) -> tuple[int, str, float]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    # 레포 루트를 올려 둔다 — 어디서 부르든 qai_utils 를 찾게.
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    started = time.monotonic()
    out = subprocess.run([sys.executable, str(path)], cwd=str(REPO_ROOT),
                         capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=env)
    text = (out.stdout or "") + (out.stderr or "")
    return out.returncode, text, time.monotonic() - started


def main() -> int:
    verbose = "-v" in sys.argv or "--verbose" in sys.argv
    if not TESTS:
        print("테스트 파일이 없습니다.")
        return 1

    print(f"파이썬: {sys.version.split()[0]}  ({sys.executable})")
    print(f"레포:   {REPO_ROOT}")
    print(f"커밋:   {_git_state()}")
    print(f"파일:   {len(TESTS)}개\n")

    failures: list[tuple[Path, str]] = []
    for path in TESTS:
        code, text, seconds = _run(path)
        # 각 테스트 파일은 "n/m 통과" 를 찍는다. ⚠️ "마지막 비어있지 않은 줄" 로
        # 잡으면 안 된다 — stdout 뒤에 stderr 가 붙어서, 경고를 남기는 테스트는
        # 요약칸에 그 경고가 통째로 들어온다(실제로 그렇게 나왔다).
        tail = next((line.strip() for line in reversed(text.splitlines())
                     if _SCORE.match(line.strip())), "(요약 줄 없음)")
        mark = "ok  " if code == 0 else "FAIL"
        print(f"  {mark}  {path.name:<34} {tail:<14} {seconds:5.1f}s")
        if code != 0:
            failures.append((path, text))

    print()
    if not failures:
        print(f"✅ {len(TESTS)}개 파일 전부 통과")
        return 0

    print(f"❌ {len(failures)}개 파일 실패\n")
    for path, text in failures:
        print("─" * 78)
        print(f"  {path.name}")
        print("─" * 78)
        # 요약만 볼 때도 원인은 보여야 한다 — 실패/에러 줄과 그 다음 줄들.
        lines = text.splitlines()
        if verbose:
            shown = lines
        else:
            shown = [line for i, line in enumerate(lines)
                     if line.lstrip().startswith(("FAIL", "ERROR"))
                     or (i and lines[i - 1].lstrip().startswith(("FAIL", "ERROR")))]
            shown = shown or lines[-25:]
        for line in shown:
            print(line)
        print()
    if not verbose:
        print("전체 출력을 보려면:  python tests/run_all.py -v")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
