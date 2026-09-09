"""지금 **무엇이** 돌고 있는지 한 줄로 남긴다.

왜 필요한가 — 실측 사고
───────────────────────────────────────────────────────────────────────────────
espec 에서 개발서버만 UnboundLocalError 가 났다. 로컬은 멀쩡했고, 소스도 나중에
보니 완전히 같았다. 원인을 좁히는 데 오래 걸린 이유는 하나였다 — **배포된 코드가
무엇인지 알 방법이 없었다.** 결국 트레이스백의 줄번호를 커밋들과 대조해
역추적해야 했다.

운영·개발 서버는 배포만 가능해 셸이 없다. `git rev-parse` 를 손으로 못 친다.
그러니 앱이 스스로 기동할 때 찍어야 한다. 이 한 줄이 있었다면 "옛 코드가 돌고
있다" 를 몇 초 만에 갈랐다.

무엇을 찍나
───────────────────────────────────────────────────────────────────────────────
    commit    git 이 있으면 HEAD. 없으면(배포 이미지에 .git 이 없는 경우) "-"
    files     **파일 내용 해시.** commit 보다 이게 결정적이다 — 배포 중 일부만
              덮였거나, 이미지에 옛 파일이 남았거나, 손으로 고친 경우 commit 은
              맞는데 파일이 다를 수 있다. git 없이도 동작한다.

git 이 없어도 쓸모 있어야 한다
───────────────────────────────────────────────────────────────────────────────
배포 이미지에는 보통 .git 이 없다. commit 만 찍는 방식은 그 환경에서 아무것도
못 알려준다. 그래서 파일 해시를 **주된 신호**로 삼는다 — 로컬에서
`git hash-object <파일>` 로 찍어 비교하면 같은 값이 나온다(같은 blob 해시 방식).
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# 여기 있는 파일이 다르면 동작이 달라진다 — "왜 서버만 다르지" 가 나올 자리들.
# 전부 넣으면 로그가 길어져 아무도 안 읽는다. 사고가 났던 곳과 경계면만 고른다.
WATCHED = (
    "app_server.py",
    "mcp_server/__init__.py",
    "mcp_server/tools/__init__.py",
    "mcp_server/tools/espec/espec_process_flow_pro_id.py",
    "mcp_server/tools/rag/search_documents.py",
    "mcp_server/tools/common/prepare_mail.py",
    "hermes_bridge/hermes_session_agent.py",
    ".hermes/plugins/quality_plugin/__init__.py",
    "AGENTS.md",
)


def _git(*args: str) -> str:
    """git 이 없거나 .git 이 없으면 빈 문자열. 예외를 내지 않는다."""
    try:
        out = subprocess.run(("git", *args), cwd=str(REPO_ROOT),
                             capture_output=True, text=True, timeout=3)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:                                             # noqa: BLE001
        return ""


def blob_hash(path: Path) -> str:
    """git 과 **같은 방식**으로 파일 해시를 낸다(git hash-object 호환).

    같은 값으로 나와야 로컬에서 `git hash-object <파일>` 을 쳐서 바로 대조할 수
    있다. 그냥 sha256 을 쓰면 비교하려고 서버에서도 같은 스크립트를 돌려야 한다.
    """
    data = path.read_bytes()
    h = hashlib.sha1()                       # noqa: S324 — git 형식이라 sha1 고정
    h.update(f"blob {len(data)}\0".encode())
    h.update(data)
    return h.hexdigest()


def collect() -> dict:
    """{commit, branch, dirty, files:{경로: 해시8}, missing:[...]}"""
    files, missing = {}, []
    for rel in WATCHED:
        p = REPO_ROOT / rel
        if not p.is_file():
            missing.append(rel)
            continue
        try:
            files[rel] = blob_hash(p)[:8]
        except Exception as e:                                    # noqa: BLE001
            files[rel] = f"?({type(e).__name__})"
    return {
        "commit": (_git("rev-parse", "--short", "HEAD") or "-"),
        "branch": (_git("rev-parse", "--abbrev-ref", "HEAD") or "-"),
        # 배포본에 손댄 흔적. git 이 없으면 판단 불가라 None 으로 둔다(False 가 아니다).
        "dirty": bool(_git("status", "--porcelain")) if _git("rev-parse", "--git-dir") else None,
        "root": str(REPO_ROOT),
        "pid": os.getpid(),
        "files": files,
        "missing": missing,
    }


def log_line() -> None:
    """기동 로그에 한 줄. **예외를 내지 않는다** — 진단이 기동을 막으면 안 된다."""
    try:
        info = collect()
        head = f"[BUILD] commit={info['commit']} branch={info['branch']}"
        if info["dirty"]:
            head += " dirty=yes"
        print(head, flush=True)
        # 파일 해시가 결정적 신호다. 로컬에서 `git hash-object <파일>` 과 대조한다.
        for rel, h in info["files"].items():
            print(f"[BUILD]   {h}  {rel}", flush=True)
        if info["missing"]:
            print(f"[BUILD] ⚠️ 없는 파일: {', '.join(info['missing'])}", flush=True)
    except Exception as e:                                        # noqa: BLE001
        print(f"[BUILD] 지문 수집 실패(무시): {type(e).__name__}: {e}", flush=True)
