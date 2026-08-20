"""qai-data-reference 플러그인이 제대로 동작하는지 로그로 확인한다 — 구조만 본다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
reference_id 소유권 검증 전체가 pre_tool_call 훅의 이 한 줄에 달려 있다:

    expected = _active_reference_by_session.get(kwargs.get("session_id"), "")

Hermes 가 훅에 session_id 를 넘기지 않으면 expected 가 항상 "" 이 되고, 그러면
`if expected and supplied != expected` 가 절대 참이 되지 않아 **LLM 이 남의
reference_id 를 넣어도 통과한다**. 남는 검사는 "reference_id 가 아예 없으면
block" 하나뿐이다.

답은 플러그인이 남기는 로그에 있는데, 운영 반영이 git → CI/CD 뿐이라 Pod 에서
파일을 못 본다(sandbox 진단과 같은 사정). 그래서 앱이 읽어서 요약해 준다.

⚠️ 사용자 질문과 툴 인자 **값은 절대 싣지 않는다**
───────────────────────────────────────────────────────────────────────────────
이 로그에는 user_message 전문과 args 전체가 그대로 들어 있다(=사내 데이터).
여기서 알아야 하는 건 "session_id 가 넘어오는가" 라는 **구조**이지 내용이 아니다.
그래서 키 이름·존재 여부·길이만 내보내고 값은 버린다. 유일한 예외는
reference_id 인데, 그건 비교가 목적이라 앞 12자만 남긴다.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
_LOG_NAME = "qai-data-reference.log"


def find_log() -> Path | None:
    """플러그인 로그 위치. HERMES_HOME 우선, 없으면 레포의 .hermes 를 본다."""
    candidates = []
    if os.getenv("HERMES_HOME"):
        candidates.append(Path(os.environ["HERMES_HOME"]) / "logs" / _LOG_NAME)
    candidates.append(REPO_ROOT / ".hermes" / "logs" / _LOG_NAME)
    return next((p for p in candidates if p.is_file()), None)


def _tail_lines(path: Path, limit: int, max_bytes: int = 4 * 1024 * 1024) -> list[str]:
    """파일 끝에서 limit 줄. 로그가 무한히 커지므로 뒤쪽 일부만 읽는다."""
    size = path.stat().st_size
    with path.open("rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
            f.readline()                    # 잘린 첫 줄 버림
        data = f.read()
    return data.decode("utf-8", "replace").splitlines()[-limit:]


def _short(value: Any, keep: int = 12) -> str:
    """reference_id 처럼 비교만 하면 되는 값은 앞부분만."""
    s = str(value or "")
    return f"{s[:keep]}…({len(s)})" if len(s) > keep else s


def collect(limit: int = 200) -> dict[str, Any]:
    """최근 로그를 구조만 요약한다. 값은 싣지 않는다(모듈 docstring 참고)."""
    path = find_log()
    if path is None:
        return {
            "ok": False,
            "error": "플러그인 로그를 찾지 못했습니다.",
            "looked_at": [str(REPO_ROOT / ".hermes" / "logs" / _LOG_NAME),
                          f"$HERMES_HOME/logs/{_LOG_NAME} (HERMES_HOME="
                          f"{os.getenv('HERMES_HOME') or '미설정'})"],
            "hint": ("게이트웨이와 app_server 가 다른 컨테이너면 이 경로로는 못 봅니다. "
                     "그 경우 게이트웨이 쪽 로그를 직접 확인해야 합니다."),
        }

    records = []
    broken = 0
    for line in _tail_lines(path, limit):
        try:
            records.append(json.loads(line))
        except Exception:
            broken += 1

    events = Counter(str(r.get("event")) for r in records)
    pre_tool = [r for r in records if r.get("event") == "PRE_TOOL"]

    # ── 핵심 판정 ────────────────────────────────────────────────────────────
    with_sid = [r for r in pre_tool if str(r.get("session_id") or "").strip()]
    verdict_ok = bool(pre_tool) and len(with_sid) == len(pre_tool)

    samples = []
    for r in pre_tool[-10:]:
        supplied = str(r.get("supplied_reference_id") or "")
        sid = str(r.get("session_id") or "")
        samples.append({
            "time": r.get("time"),
            "tool_name": r.get("tool_name"),          # 툴 이름은 값이 아니라 식별자
            "session_id": _short(sid),
            "session_id_present": bool(sid.strip()),
            "reference_id": _short(supplied),
            # supplied 의 접두(session_id)가 훅이 받은 session_id 와 맞는가 —
            # 값 비교 없이 소유권 일치 여부만 본다.
            "prefix_matches_session": bool(sid) and supplied.startswith(sid + "+"),
            "hook_kwargs_keys": sorted(r.get("kwargs_keys") or []),
        })

    return {
        "ok": verdict_ok,
        "verdict": (
            "session_id 가 훅에 전달됩니다 — reference_id 소유권 검증이 동작합니다."
            if verdict_ok else
            ("PRE_TOOL 기록이 없습니다 — 훅이 안 걸렸거나 아직 QAI 툴 호출이 없습니다."
             if not pre_tool else
             "⚠️ session_id 가 비어 있습니다 — expected 가 항상 '' 이 되어 "
             "다른 세션의 reference_id 를 넣어도 통과합니다.")
        ),
        "log_path": str(path),
        "log_size_bytes": path.stat().st_size,
        "scanned_records": len(records),
        "unparsable_lines": broken,
        "events": dict(events),
        "pre_tool_total": len(pre_tool),
        "pre_tool_with_session_id": len(with_sid),
        "tools_seen": dict(Counter(str(r.get("tool_name")) for r in pre_tool)),
        "samples": samples,
        "note": "사용자 질문과 툴 인자 값은 의도적으로 제외했습니다(구조만 확인).",
    }
