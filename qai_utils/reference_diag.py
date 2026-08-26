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
import re
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
_LOG_NAME = "qai-data-reference.log"

# Hermes 가 MCP 툴 이름 앞에 붙이는 접두(`mcp__qai__`, `mcp__qaisql__` …).
# 훅 로그는 이 접두가 붙은 **등록명**을 남기고, meta 는 툴이 직접 넘긴
# **TOOL_NAME** 을 남긴다 — 둘을 맞대보려면 접두를 떼야 한다.
_MCP_PREFIX_RE = re.compile(r"^mcp__[a-z0-9]+__")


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


def _short_ref(value: Any, head: int = 10, tail: int = 12) -> str:
    """reference_id 전용 — **앞뒤를 같이** 보여준다.

    형식이 `{36자 session_id}+REF_{timestamp}_{random}` 이라 앞만 자르면 같은
    세션의 서로 다른 턴이 전부 똑같아 보인다(실제로 "왜 같은 게 두 개지?" 하는
    혼동이 있었다). 구분되는 정보는 뒤쪽 REF_ 부분에 있으므로 양쪽을 남긴다.
    """
    s = str(value or "")
    if len(s) <= head + tail + 1:
        return s
    return f"{s[:head]}…{s[-tail:]}({len(s)})"


def inspect_store() -> dict[str, Any]:
    """qai_reference/ 저장소를 본다 — **게이트웨이 파일시스템이 필요 없다**.

    로그는 게이트웨이 프로세스가 HERMES_HOME 아래에 쓰므로 컨테이너가 갈리면
    app_server 가 못 본다. 반면 이 저장소는 두 주체가 **각자** 쓰는데 파일이
    나뉜다 — 그래서 누가 살아 있는지 파일 종류만으로 판별된다:

        sessions/{session_id}.json   플러그인(pre_llm_call)이 쓴다
        {reference_id}_context.json  플러그인이 쓴다
        {reference_id}_meta.json     MCP 툴(finish_tool_execution)이 쓴다

    meta 는 있는데 sessions 가 없으면 **툴은 도는데 플러그인이 죽은 것**이다
    (예: reference_store 의 새 함수가 없어 import 단계에서 실패).
    """
    from mcp_server.tools.artifact.reference_store import get_reference_root

    root = get_reference_root()
    sessions = sorted((root / "sessions").glob("*.json")) if (root / "sessions").is_dir() else []
    contexts = sorted(root.glob("*_context.json"))
    metas = sorted(root.glob("*_meta.json"))

    # ⚠️ 정렬 기준은 **mtime** 이다. 예전엔 sorted(glob(...))[-5:] 였는데, glob 정렬은
    # 파일명(=reference_id) 알파벳 순이고 reference_id 앞머리는 난수 UUID 라
    # "recent_meta" 가 사실은 **무작위 5개**였다. 그러면 has_session_prefix 가
    # true/false 섞여 나올 때 "최근 것도 false 네?"로 오독하게 된다(실제로 그랬다).
    metas_by_time = sorted(metas, key=lambda p: p.stat().st_mtime, reverse=True)

    recent = []
    # 이름 → {count, last_seen}. last_seen(mtime)이 꼭 필요하다 — 이름을 고쳐도
    # **옛 meta 파일에는 옛 이름이 그대로 남으므로**, 개수만 보면 고친 뒤에도
    # 영원히 불일치로 뜬다. "언제 마지막으로 그 이름으로 기록됐나"가 있어야
    # 과거 잔재와 살아 있는 불일치를 구분할 수 있다(check_tool_names 참고).
    meta_tool_names: dict[str, dict[str, Any]] = {}
    for p in metas_by_time:
        rid = p.name[: -len("_meta.json")]
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
            executions = payload.get("executions", [])
        except Exception:
            executions = []
        # 이름 대조(collect 의 tool_name_check)는 **전체** meta 를 봐야 한다 —
        # 최근 5개만 보면 가끔 불리는 툴의 불일치를 놓친다.
        mtime = p.stat().st_mtime
        for e in executions:
            name = str(e.get("tool_name"))
            slot = meta_tool_names.setdefault(name, {"count": 0, "last_seen": 0.0})
            slot["count"] += 1
            slot["last_seen"] = max(float(slot["last_seen"]), mtime)
        if len(recent) < 5:
            recent.append({
                "reference_id": _short_ref(rid),
                # reference_id 는 "{session_id}+REF_..." 형태여야 한다. '+' 가 없으면
                # 플러그인이 발급한 값이 아니라 LLM 이 지어낸 것이다.
                "has_session_prefix": "+" in rid,
                "executions": len(executions),
                # 툴 이름은 식별자라 실어도 되지만 input_summary/title 은 조회 조건과
                # 데이터라 싣지 않는다.
                "tools": sorted({str(e.get("tool_name")) for e in executions}),
                "mtime": p.stat().st_mtime,
            })

    # qai_result 는 **모든** 툴이 쓴다 → 툴이 도는지 여부는 여기서 갈린다.
    results = inspect_results()
    tools_ran = bool(results.get("files"))
    # meta 는 finish_tool_execution 을 쓰는 툴만 남긴다. 어느 도메인이 그걸 쓰는지는
    # 체크아웃마다 다르므로(초기엔 lot 뿐이었지만 지금은 product 등도 쓴다) 도메인
    # 이름으로 추정하지 않고, meta 가 실제로 있는지만 본다.
    meta_capable_ran = bool(metas)

    if sessions:
        ok = True
        verdict = ("플러그인과 MCP 툴이 모두 저장소에 쓰고 있습니다." if metas else
                   "플러그인은 정상입니다(세션 인덱스 있음). QAI 툴 meta 는 아직 없습니다.")
    elif metas:
        ok = False
        verdict = ("⚠️ 툴 결과(meta)는 쌓이는데 세션 인덱스가 없습니다 — "
                   "플러그인이 안 돌았거나(로드 실패), 게이트웨이가 **다른 컨테이너**라 "
                   "자기 쪽 qai_reference 에 쓰고 있습니다.")
    elif tools_ran:
        ok = False
        verdict = ("⚠️ 툴은 돌았는데(qai_result 에 파일 있음) 세션 인덱스가 없습니다. "
                   "플러그인은 매 LLM 호출마다 세션 인덱스를 쓰므로, 질문을 했는데도 "
                   "0 이면 플러그인이 안 돌았거나 게이트웨이가 다른 컨테이너입니다. "
                   + ("" if meta_capable_ran else
                      "(meta_files 가 0인 건 정상일 수 있습니다 — meta 는 "
                      "finish_tool_execution 을 쓰는 툴만 남기므로, 그렇지 않은 "
                      "툴만 호출했다면 안 생깁니다.)"))
    else:
        ok = False
        verdict = "저장소가 비어 있습니다 — 배포 후 QAI 툴을 호출한 적이 없습니다."

    # 세션별 턴 수 — scope=session 재사용은 한 세션에 2턴 이상 쌓여야 의미가 있다.
    turns_per_session: dict[str, int] = {}
    for sp in sessions:
        try:
            payload = json.loads(sp.read_text(encoding="utf-8"))
            turns_per_session[_short(sp.stem, 12)] = len(payload.get("references", []))
        except Exception:
            turns_per_session[_short(sp.stem, 12)] = -1

    return {
        "ok": ok,
        "verdict": verdict,
        "results": results,
        "root": str(root),
        "turns_per_session": turns_per_session,
        "session_index_files": len(sessions),
        "context_files": len(contexts),
        "meta_files": len(metas),
        "recent_meta": recent,
        # collect() 가 훅 로그의 등록명과 맞대본다(check_tool_names 참고).
        "meta_tool_names": meta_tool_names,
    }


def inspect_results() -> dict[str, Any]:
    """qai_result/ 를 본다 — "툴이 아예 안 도는가" 와 "meta 만 없는가" 를 가른다.

    save_result 는 **모든** MCP 툴이 쓰지만 finish_tool_execution(=meta 기록)은
    일부 툴만 쓴다(quality/* 는 쓰고 sql·espec 은 안 쓴다). 그래서 qai_reference
    가 비었다는 것만으로는 "툴이 안 돌았다" 인지 "meta 를 안 쓰는 툴만 돌았다"
    인지 알 수 없다.

    파일명 접두가 곧 도메인이다 — save_result(tabs, node="lot") → `lot_...json`.
    무엇이 돌았는지 이걸로 판별한다(파일 내용은 열지 않는다 — 조회 결과 실데이터다).
    """
    from qai_utils.common import RESULT_DIR

    if not RESULT_DIR.is_dir():
        return {"root": str(RESULT_DIR), "exists": False, "files": 0, "by_node": {}}

    files = list(RESULT_DIR.glob("*.json"))
    by_node = Counter(f.name.split("_", 1)[0] for f in files)
    latest = max((f.stat().st_mtime for f in files), default=None)
    return {
        "root": str(RESULT_DIR),
        "exists": True,
        "files": len(files),
        "by_node": dict(by_node),          # {"lot": 3, "sql": 12, "espec": 2}
        "latest_mtime": latest,
        "note": ("파일명 접두 = 툴 도메인(save_result 의 node). meta 는 "
                 "finish_tool_execution 을 쓰는 툴만 남기므로 여기 개수와 "
                 "meta_files 는 일치하지 않는 게 정상이다."),
    }


def check_tool_names(
    *, tools_seen: dict[str, int], meta_tool_names: dict[str, int]
) -> dict[str, Any]:
    """등록명(register 의 name=)과 기록명(finish_tool_execution 의 tool_name=)을 맞대본다.

    왜 이게 조용한 버그인가
    ───────────────────────────────────────────────────────────────────────────
    find_source_refs 는 tool_names 를 **정확히 문자열 비교**한다:

        if tool_name_set and str(execution.get("tool_name")) not in tool_name_set:

    LLM 이 아는 이름은 **등록명**(툴 목록에 그렇게 뜨니까)인데, meta 에 적히는 건
    **TOOL_NAME 상수**다. 둘이 갈리면 qai_find_sources(tool_names=[등록명]) 이
    데이터가 멀쩡히 있어도 **0건**을 돌려준다. 아무도 안 터지고 그냥 "이전 결과를
    못 찾네" 로만 보여서 추적이 어렵다 — LOT 툴에서 실제로 겪었다.

    판정
    ───────────────────────────────────────────────────────────────────────────
    · likely_mismatch — meta 이름이 등록명 목록에 없는데, 한쪽이 다른 쪽의 꼬리인
      등록명이 있다(예: `quality_product_product_info` ↔ `product_product_info`).
      접두만 다른 같은 툴이라는 뜻이라 신뢰도가 높다.
    · unmatched — 등록명 목록에 아예 없다. 로그 tail 안에서 그 툴이 안 불렸을 뿐일
      수 있어(과거 배포 포함) 참고용으로만 싣는다.

    ⚠️ 고친 뒤에도 뜨는 걸 어떻게 구분하나
    ───────────────────────────────────────────────────────────────────────────
    이름을 맞춰도 **옛 meta 파일에는 옛 이름이 그대로 남는다**. 그래서 개수만
    보면 고친 뒤에도 영원히 불일치로 뜬다. last_seen(그 이름으로 마지막 기록된
    시각)을 같이 보고, **올바른 이름이 더 최근에 기록됐으면** 과거 잔재로 보고
    resolved 로 뺀다. 즉 이 함수를 통과시키려면 고친 뒤 그 툴을 **한 번 더
    호출**해서 새 이름으로 meta 를 한 건 남기면 된다.

    로그 tail 에 등록명이 하나도 없으면 대조 자체가 불가능하므로 건너뛴다.
    """
    registered = {_MCP_PREFIX_RE.sub("", str(name)) for name in tools_seen}
    if not registered:
        return {"ok": True, "skipped": "훅 로그에 툴 호출이 없어 대조하지 않았습니다."}

    def _seen(name: str) -> tuple[int, float]:
        """meta_tool_names 값에서 (count, last_seen). 옛 형식(int)도 받는다."""
        slot = meta_tool_names.get(name)
        if isinstance(slot, dict):
            return int(slot.get("count", 0)), float(slot.get("last_seen", 0.0))
        return (int(slot or 0), 0.0)

    likely: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []
    unmatched: list[str] = []
    for meta_name in sorted(meta_tool_names):
        if not meta_name or meta_name in registered:
            continue
        # 접두/접미만 다른 짝을 찾는다(`quality_` 가 붙고 안 붙고의 차이가 실제 사례).
        near = [r for r in registered
                if r and (meta_name.endswith(r) or r.endswith(meta_name))]
        if not near:
            unmatched.append(meta_name)
            continue

        partner = sorted(near)[0]
        stale_count, stale_at = _seen(meta_name)
        _, fixed_at = _seen(partner)
        item = {
            "meta_tool_name": meta_name,
            "registered_name": partner,
            "stale_records": stale_count,
            "stale_last_seen": stale_at,
            "registered_last_seen": fixed_at,
        }
        # 올바른 이름으로 더 최근에 기록됐다 = 이미 고쳤고 옛 기록만 남은 것.
        (resolved if fixed_at > stale_at > 0 else likely).append(item)

    return {
        "ok": not likely,
        "verdict": (
            ("등록명과 기록명이 일치합니다."
             if not resolved else
             f"등록명과 기록명이 일치합니다(옛 이름 기록 {len(resolved)}건은 과거 잔재).")
            if not likely else
            "⚠️ 등록명과 기록명이 다른 툴이 있습니다 — qai_find_sources(tool_names=…) 가 "
            "이 툴의 이전 결과를 찾지 못합니다. TOOL_NAME 과 register(name=) 를 맞추세요. "
            "방금 고쳤다면 게이트웨이를 재기동하고 그 툴을 한 번 더 호출한 뒤 다시 보세요."
        ),
        "likely_mismatch": likely,
        "resolved_mismatch": resolved,
        "unmatched_meta_names": unmatched,
        "registered_names": sorted(registered),
    }


def _execute_code_report(records: list[dict[str, Any]]) -> dict[str, Any]:
    """execute_code 훅에 실려 온 식별자를 요약한다 — 스테이징 경로 키를 정하려고.

    스테이징 디렉터리를 무엇으로 구분할지가 4단계 설계의 첫 갈래다:
      · session_id 가 없으면   → 활성 reference_id 를 못 찾는다(신뢰 경로가 끊긴다)
      · tool_call_id 가 없으면 → 한 턴에 execute_code 가 여러 번 불릴 때 서로 덮어쓴다
                                 (analyze_result 가 1ms 간격으로 두 번 불린 실측이 있다)

    값 자체는 싣지 않는다(있음/없음과 개수만) — 이 로그에는 사내 데이터가 섞인다.
    """
    calls = [r for r in records if r.get("event") == "PRE_TOOL_EXEC_CODE"]
    if not calls:
        return {
            "seen": 0,
            "verdict": ("execute_code 호출 기록이 없습니다 — 아직 안 불렸거나, "
                        "플러그인이 4a 분기 없이 도는 옛 버전입니다."),
        }

    def _present(field: str) -> int:
        return sum(1 for r in calls if str(r.get(field) or "").strip())

    have_session = _present("session_id")
    have_call_id = _present("tool_call_id")
    have_active = sum(1 for r in calls if r.get("has_active_reference"))

    missing = []
    if have_session < len(calls):
        missing.append("session_id")
    if have_call_id < len(calls):
        missing.append("tool_call_id")

    return {
        "seen": len(calls),
        "with_session_id": have_session,
        "with_tool_call_id": have_call_id,
        "with_active_reference": have_active,
        # 한 turn_id 안에서 execute_code 가 몇 번 불렸나 — 2 이상이면 병렬 호출이
        # 실재한다는 뜻이라 경로 키에 tool_call_id 가 반드시 필요하다.
        "max_calls_per_turn": max(
            Counter(str(r.get("turn_id") or "") for r in calls).values()),
        "arg_keys_seen": sorted({k for r in calls for k in (r.get("arg_keys") or [])}),
        "kwargs_keys_seen": sorted({k for r in calls for k in (r.get("kwargs_keys") or [])}),
        "verdict": (
            "스테이징 경로 키로 session_id + tool_call_id 를 쓸 수 있습니다."
            if not missing else
            f"⚠️ 일부 호출에 {', '.join(missing)} 가 없습니다 — 경로 키를 다시 잡아야 합니다."
        ),
        "note": ("active_reference 가 0이면 그 턴에 QAI 툴이 없었다는 뜻일 수 있습니다"
                 "(pre_llm_call 이 먼저 돌아야 활성 reference 가 생깁니다)."),
    }


def collect(limit: int = 200) -> dict[str, Any]:
    """최근 로그를 구조만 요약한다. 값은 싣지 않는다(모듈 docstring 참고)."""
    # 저장소 검사는 로그 유무와 무관하게 항상 한다 — 게이트웨이 컨테이너가
    # 갈려서 로그를 못 볼 때 유일하게 남는 증거다.
    try:
        store = inspect_store()
    except Exception as e:
        store = {"ok": False, "error": f"{type(e).__name__}: {e}"}

    path = find_log()
    if path is None:
        return {
            "ok": False,
            "error": "플러그인 로그를 찾지 못했습니다(게이트웨이 컨테이너가 다를 수 있습니다).",
            "looked_at": [str(REPO_ROOT / ".hermes" / "logs" / _LOG_NAME),
                          f"$HERMES_HOME/logs/{_LOG_NAME} (HERMES_HOME="
                          f"{os.getenv('HERMES_HOME') or '미설정'})"],
            "hint": "아래 store 로 판단하세요 — 로그 없이도 플러그인 생사를 알 수 있습니다.",
            "store": store,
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
    tools_seen = dict(Counter(str(r.get("tool_name")) for r in pre_tool))

    # QAI 가 아닌 툴(플랫폼 기본 툴 등)은 훅이 통과시키지만 이름은 남긴다.
    # "에이전트가 대체 무엇으로 그걸 했나" 에 답하는 유일한 자리다 — 예를 들어
    # 파일 목록을 훑어 온 것이 execute_code 였는지 별도의 terminal 툴이었는지는
    # 막을 방법이 전혀 다르므로, 가리지 못하면 대응도 못 한다.
    other_tools = dict(Counter(
        str(r.get("tool_name")) for r in records if r.get("event") == "PRE_TOOL_OTHER"))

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
            "reference_id": _short_ref(supplied),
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
        "tools_seen": tools_seen,
        "non_qai_tools_seen": other_tools,
        "samples": samples,
        # [4a] execute_code 스테이징 설계용 — 훅에 어떤 식별자가 오는지 본다.
        "execute_code": _execute_code_report(records),
        "tool_name_check": check_tool_names(
            tools_seen=tools_seen,
            meta_tool_names=dict(store.get("meta_tool_names") or {}),
        ),
        "store": store,
        "note": "사용자 질문과 툴 인자 값은 의도적으로 제외했습니다(구조만 확인).",
    }
