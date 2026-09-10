"""배포된 것이 무엇인지 기동 로그로 알 수 있는가.

무엇을 막는가 — 실측 사고
───────────────────────────────────────────────────────────────────────────────
espec 에서 개발서버만 UnboundLocalError 가 났다. 로컬은 멀쩡했고 소스도 같았다.
원인을 좁히는 데 오래 걸린 이유는 하나였다 — **배포된 코드가 무엇인지 알 방법이
없었다.** 결국 트레이스백 줄번호를 커밋들과 대조해 역추적했다.

운영·개발 서버는 배포만 가능해 셸이 없다. 그러니 앱이 스스로 찍어야 한다.

⚠️ 배포 이미지에는 보통 .git 이 없다. commit 만 찍는 방식은 그 환경에서 아무것도
   못 알려주므로, **파일 해시**가 주된 신호여야 한다. 그리고 그 해시는
   `git hash-object` 와 같은 값이어야 로컬에서 바로 대조할 수 있다.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qai_utils import build_info

REPO = Path(__file__).resolve().parent.parent


def test_해시가_git_hash_object_와_같다():
    """다른 방식으로 내면 대조하려고 서버에서도 같은 스크립트를 돌려야 한다.

    같은 값이어야 로컬에서 `git hash-object <파일>` 한 줄로 비교가 끝난다.
    """
    for rel in ("AGENTS.md", "app_server.py"):
        path = REPO / rel
        ours = build_info.blob_hash(path)
        out = subprocess.run(["git", "hash-object", rel], cwd=str(REPO),
                             capture_output=True, text=True)
        if out.returncode != 0:
            continue                      # git 이 없는 환경 — 이 검사는 건너뛴다
        assert ours == out.stdout.strip(), (
            f"{rel}: git hash-object 와 값이 다르다 — 로컬에서 대조할 수 없다")


def test_감시_대상에_사고났던_파일이_있다():
    """espec 과 경계면 파일이 빠져 있으면 같은 사고를 또 못 잡는다."""
    watched = set(build_info.WATCHED)
    for must in ("app_server.py",
                 "mcp_server/tools/espec/espec_process_flow_pro_id.py",
                 ".hermes/plugins/quality_plugin/__init__.py"):
        assert must in watched, f"{must} 가 지문 대상에서 빠졌다"


def test_감시_대상이_실제로_존재한다():
    """오타나 이동으로 경로가 어긋나면 지문이 조용히 비어 버린다."""
    missing = [rel for rel in build_info.WATCHED if not (REPO / rel).is_file()]
    assert not missing, f"지문 대상 경로가 없다(오타·이동?): {missing}"


def test_git이_없어도_동작한다():
    """배포 이미지에는 .git 이 없다. 그때도 파일 해시는 나와야 한다."""
    orig = build_info._git
    build_info._git = lambda *a: ""        # git 없는 환경 흉내
    try:
        info = build_info.collect()
        assert info["commit"] == "-", "git 없을 때 commit 이 '-' 가 아니다"
        assert info["files"], "git 이 없다고 파일 해시까지 비었다 — 쓸모가 없다"
        assert info["dirty"] is None, "판단 불가를 False 로 단정하면 안 된다"
    finally:
        build_info._git = orig


def test_로그가_예외를_내지_않는다():
    """진단이 기동을 막으면 안 된다."""
    orig = build_info.WATCHED
    build_info.WATCHED = ("없는파일.py",)
    try:
        build_info.log_line()             # 예외가 나오면 여기서 실패
    finally:
        build_info.WATCHED = orig


def test_기동시_지문을_찍는다():
    """⚠️ 위치를 볼 때 **실제 import 문**을 찾는다.

    처음엔 `src.index("build_info")` 로 썼는데, 바로 위 주석에 파일명이 적혀 있어서
    호출부를 뒤로 옮겨도 주석이 먼저 잡혀 통과했다(변이시험으로 들켰다).
    "어딘가 언급됐다" 가 아니라 "여기서 실행된다" 를 봐야 한다.
    """
    src = (REPO / "app_server.py").read_text(encoding="utf-8")
    marker = "from qai_utils.build_info import log_line"
    assert marker in src, "app_server 가 기동 지문을 찍지 않는다"

    # MCP 서버 조립보다 **앞**이어야 한다 — 조립에서 터지면 지문을 못 본다.
    assert src.index(marker) < src.index("build_server()"), \
        "지문이 MCP 조립 뒤에 있다 — 조립이 실패하면 무엇이 도는지 알 수 없다"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:                                    # noqa: BLE001
            failed += 1
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
