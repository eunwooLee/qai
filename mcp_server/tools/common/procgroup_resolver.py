"""procgroup_resolver — 공법(process_id)·스텝(step_seq) → 공정(process_group_name).

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
사용자는 보통 셋 중 하나만 준다:

    "T1 공법 공정흐름도 보여줘"          → 공법만
    "AB1234 스텝 CPK 뽑아줘"             → 스텝만
    "LN0M 공정에서 grade A 뭐 있어"      → 공정 (이미 원하는 값)

그런데 조회 툴들이 실제로 받는 건 **공정**이다 — espec 의 `prcgroup`,
metro 의 `process_group_names`. 그 변환을 툴마다 각자 하면 규칙이 갈린다
(tabs=None 사고가 정확히 "같은 위험에 툴마다 다르게 대응"해서 났다).
그래서 규칙도 툴도 여기 한 곳에 둔다.

계층 (아래로 갈수록 위를 쓴다 — 다른 모듈은 필요한 층만 골라 쓰면 된다)
───────────────────────────────────────────────────────────────────────────────
    0 정규화     norm / step_prefix / as_list / split_prefixes
                 값의 표기를 통일한다. DB 도 표도 모른다.

    1 판정       resolve_in_table / known_process_groups / known_process_ids
                 **순수 함수** — DataFrame 을 받아 답을 낸다. DB 없이 테스트된다.

    2 기준표     load_table / clear_cache
                 DB 를 아는 **유일한** 층. 실패해도 예외 대신 빈 표를 준다.

    3 해석       resolve_process_group   규칙만 적용한 결과
                 resolve_with_context    + LLM 이 다음 행동을 정할 근거(annotate)
                 ← 다른 툴이 파이썬으로 부를 자리는 보통 여기다.

    4 MCP 계약   ResolveProcessGroupArgs / resolve_process_group_mcp / register
                 슬롯 정의와 JSON 직렬화. 반환이 JSON 문자열이라 툴→툴 호출도 된다.

다른 곳에서 부르는 법
───────────────────────────────────────────────────────────────────────────────
    from mcp_server.tools.common.procgroup_resolver import resolve_process_group
    groups = resolve_process_group(process_ids=["KKKI"])["process_group_names"]

    # 표를 직접 들고 있다면 DB 를 아예 안 거친다(계층 1).
    from mcp_server.tools.common.procgroup_resolver import resolve_in_table
    resolve_in_table(df, process_ids=["KKKI"])

`mcp_server/__init__.py` 는 fastmcp import 를 try/except 로 감싸므로, fastmcp 가
없는 체크아웃에서도 이 모듈만 import 하는 것은 안전하다(계층 0~3 은 pandas 만 쓴다).

왜 통째로 읽어 캐시하나
───────────────────────────────────────────────────────────────────────────────
행 수가 (공정 × 공법) 수준이라 작고, 기준정보라 자주 안 바뀐다. 툴 호출마다
SQL 을 던지는 것보다 한 번 읽어 메모리에서 푸는 편이 빠르고 단순하다.
그리고 step_prefixes 의 저장 형식이 나중에 바뀌어도 파싱만 고치면 된다.

⚠️ 예외를 밖으로 내보내지 않는다
───────────────────────────────────────────────────────────────────────────────
Hermes 는 툴이 던진 예외를 **MCP 서버 실패**로 세고, 3회 연속이면 서킷브레이커가
열려 그 서버의 모든 툴이 차단된다. 그래서 DB 가 죽어도 예외 대신 `reason`/
`unmatched` 를 담은 결과를 돌려준다(호출부가 판단한다).
(tools/__init__ 의 _guard 가 한 겹 더 있지만 거기 기대지 않는다 — 그건 버그를
가두는 장치지 정상 경로가 아니다.)
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any, Iterable

import pandas as pd
from pydantic import BaseModel, Field

# 스키마가 필요하면 여기만 바꾼다(예: "fqdb.procgroup_process_step_info").
#
#     process_group_name | process_id | step_prefixes
#     A                  | T1         | XX
#     A                  | T2         | XX        ← 공정이 같으면 접두사도 같다
#
# 즉 **공법 → 공정은 N:1**, 접두사는 공정당 하나다.
TABLE_NAME = "procgroup_process_step_info"

COL_GROUP = "process_group_name"
COL_PROCESS = "process_id"
COL_PREFIX = "step_prefixes"

# 기준정보라 자주 안 바뀐다. 바뀌어도 이 시간 안에 따라잡으면 충분하다.
TTL_SECONDS = 3600

_lock = threading.Lock()
_cache: tuple[float, pd.DataFrame] | None = None


# ── 계층 0: 정규화 ───────────────────────────────────────────────────────────

def as_list(value: Any) -> list[str]:
    """None / 문자열 / 리스트를 전부 '문자열 리스트' 하나로 만든다.

    문자열을 그대로 순회하면 글자 단위로 쪼개져 조용히 틀린 답이 나온다
    (line_converter 에서 실제로 났던 사고와 같은 종류).
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, Iterable):
        return [str(v) for v in value if v is not None and str(v).strip()]
    return [str(value)]


def norm(value: Any) -> str:
    """비교용 표기 통일. 위층·툴 계층이 **모두 이걸 쓴다** — 규칙이 갈리면 끝이다."""
    return str(value).strip().upper()


def step_prefix(step_seq: Any) -> str:
    """스텝명에서 앞 2자리를 뽑는다. 2자리가 안 되면 빈 문자열.

    validate_process_line_match 의 `pid[:2].upper()` 와 같은 규약이다.
    """
    s = norm(step_seq)
    return s[:2] if len(s) >= 2 else ""


def split_prefixes(raw: Any) -> list[str]:
    """step_prefixes 한 칸을 접두사 목록으로.

    지금은 한 행에 하나('XX')지만 컬럼명이 복수형이라, 나중에 'AB,CD' 로 바뀌어도
    조용히 빗나가지 않도록 구분자를 미리 받아 둔다(비용이 두 줄이다).
    """
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return []
    text = str(raw).strip().strip('[]"\'')
    if not text:
        return []
    parts = [p.strip().strip('"\'') for p in text.replace(";", ",").replace("|", ",").split(",")]
    return [norm(p)[:2] for p in parts if p.strip()]


# ── 계층 1: 판정 (순수 함수 — DB 를 모른다) ─────────────────────────────────

def _unique_norm(table: pd.DataFrame | None, column: str) -> list[str]:
    """한 컬럼의 값을 정규화해 순서 유지·중복 제거로 모은다. 없으면 빈 목록."""
    if table is None or table.empty or column not in table.columns:
        return []
    out: list[str] = []
    for value in table[column]:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            continue
        text = norm(value)
        if text and text not in out:
            out.append(text)
    return out


def resolve_in_table(
    table: pd.DataFrame,
    *,
    process_ids: Any = None,
    step_seqs: Any = None,
) -> dict[str, Any]:
    """기준표에서 공정을 찾는다. DataFrame 을 받으므로 DB 없이 테스트된다.

    반환:
        {
          "process_group_names": [...],   # 찾은 공정 전부(순서 유지, 중복 제거)
          "matched":   {입력값: [공정...]},  # 무엇이 무엇에 걸렸는지
          "unmatched": [...],             # 못 찾은 입력 — 조용히 버리지 않는다
        }

    ⚠️ 하나로 안 좁혀져도 **전부 돌려준다**. 임의로 하나를 고르면 틀렸을 때
       조용히 틀린다 — 좁힐지 되물을지는 호출부(또는 LLM)가 정한다.
    """
    out: dict[str, Any] = {"process_group_names": [], "matched": {}, "unmatched": []}

    wanted_pids = as_list(process_ids)
    wanted_steps = as_list(step_seqs)
    if not wanted_pids and not wanted_steps:
        return out

    if table is None or table.empty:
        out["unmatched"] = [*wanted_pids, *wanted_steps]
        return out

    missing_cols = [c for c in (COL_GROUP, COL_PROCESS, COL_PREFIX)
                    if c not in table.columns]
    if missing_cols:
        out["unmatched"] = [*wanted_pids, *wanted_steps]
        out["reason"] = f"기준표에 컬럼이 없습니다: {missing_cols}"
        return out

    # 공법 → 공정, 접두사 → 공정 색인을 한 번에 만든다.
    by_process: dict[str, list[str]] = {}
    by_prefix: dict[str, list[str]] = {}
    for row in table.itertuples(index=False):
        group = norm(getattr(row, COL_GROUP, ""))
        if not group:
            continue
        pid = norm(getattr(row, COL_PROCESS, ""))
        if pid:
            by_process.setdefault(pid, [])
            if group not in by_process[pid]:
                by_process[pid].append(group)
        for pre in split_prefixes(getattr(row, COL_PREFIX, None)):
            by_prefix.setdefault(pre, [])
            if group not in by_prefix[pre]:
                by_prefix[pre].append(group)

    found: list[str] = []

    def _take(key: str, index: dict[str, list[str]], original: str) -> None:
        groups = index.get(key)
        if not groups:
            out["unmatched"].append(original)
            return
        out["matched"][original] = list(groups)
        for g in groups:
            if g not in found:
                found.append(g)

    for pid in wanted_pids:
        _take(norm(pid), by_process, pid)

    for step in wanted_steps:
        pre = step_prefix(step)
        if not pre:
            out["unmatched"].append(step)
            continue
        _take(pre, by_prefix, step)

    out["process_group_names"] = found
    return out


def known_process_groups(table: pd.DataFrame | None = None) -> list[str]:
    """기준표에 있는 **공정** 이름 전부.

    왜 필요한가 — 사용자가 이미 공정을 준 경우("LN0M 공정에서 …")를 알아보기 위해서다.
    `resolve_in_table()` 은 공법·스텝만 찾으므로 공정을 그대로 주면 unmatched 로
    떨어지는데, 그걸 "없는 값"으로 읽으면 오답이 나간다. 그 구분을 여기서 만든다.
    """
    return _unique_norm(table if table is not None else load_table(), COL_GROUP)


def known_process_ids(table: pd.DataFrame | None = None) -> list[str]:
    """기준표에 있는 **공법** 이름 전부.

    왜 필요한가 — 공법도 접두사도 2자리라, 공법을 step_seqs 로 잘못 넣으면
    `step_prefix()` 를 그대로 통과해 **우연히 다른 공정에 걸릴 수 있다**. 그때
    조용히 틀리지 않도록 호출부가 "이 값은 공법이기도 하다"고 경고할 수 있어야 한다.
    """
    return _unique_norm(table if table is not None else load_table(), COL_PROCESS)


# ── 계층 2: 기준표 (DB 를 아는 유일한 층) ───────────────────────────────────

def load_table(force: bool = False) -> pd.DataFrame:
    """기준표를 통째로 읽어 캐시한다. 실패하면 빈 DataFrame(예외 없음).

    캐시를 미리 데우고 싶은 호출부(서버 기동 훅 등)가 직접 부를 수 있게 공개한다.
    """
    global _cache
    now = time.time()
    with _lock:
        if not force and _cache is not None and now - _cache[0] <= TTL_SECONDS:
            return _cache[1]

    try:
        from db_connect import read_table
        frame = read_table(
            f"select {COL_GROUP}, {COL_PROCESS}, {COL_PREFIX} from {TABLE_NAME}")
        if frame is None:
            frame = pd.DataFrame()
    except Exception as e:
        print(f"[procgroup] 기준표 조회 실패(무시): {e!r}", flush=True)
        # 실패를 캐시하지 않는다 — 다음 호출에서 다시 시도해야 한다.
        return pd.DataFrame()

    with _lock:
        _cache = (now, frame)
    return frame


def clear_cache() -> None:
    """테스트·수동 갱신용."""
    global _cache
    with _lock:
        _cache = None


# ── 계층 3: 해석 (다른 툴이 파이썬으로 부르는 자리) ─────────────────────────

def resolve_process_group(
    *,
    process_ids: Any = None,
    step_seqs: Any = None,
    table: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """공법 또는 스텝으로 공정(process_group_name)을 찾는다 — 규칙만 적용한 결과.

        >>> resolve_process_group(process_ids=["T1", "T2"])
        {"process_group_names": ["A"], "matched": {"T1": ["A"], "T2": ["A"]},
         "unmatched": []}

        >>> resolve_process_group(step_seqs=["XX1234"])
        {"process_group_names": ["A"], "matched": {"XX1234": ["A"]}, "unmatched": []}

    둘 다 주면 합집합을 돌려준다. 문자열 하나든 리스트든 받는다.
    table 을 주면 그것을 쓴다(테스트용) — 안 주면 캐시된 기준표를 읽는다.

    ⚠️ 예외를 던지지 않는다. DB 가 죽어도 unmatched 에 담아 돌려준다 —
       모듈 상단의 서킷브레이커 설명 참고.
    """
    frame = table if table is not None else load_table()
    return resolve_in_table(frame, process_ids=process_ids, step_seqs=step_seqs)


def annotate(
    result: dict,
    *,
    process_ids: list[str],
    step_seqs: list[str],
    groups: list[str],
    pids: list[str],
) -> dict:
    """규칙 결과에 '다음 행동을 정할 근거'를 붙인다. 순수 함수라 DB 없이 테스트된다.

    아래 층은 규칙만 안다(무엇이 무엇에 걸렸는가). 여기서 더하는 건 세 가지다:

      matched_as   무엇으로 **해석**했는지 — 슬롯을 잘못 골랐을 때 눈에 보이게
      ambiguous    하나로 안 좁혀진 입력 — 임의로 고르면 조용히 틀린다
      warnings     조용히 틀릴 수 있는 자리(아래)

    ⚠️ warnings 의 실제 위험: 공법도 2자리, 접두사도 2자리라 공법을 step_seqs 에
       넣으면 `step_prefix()` 를 그대로 통과해 **우연히 다른 공정에 걸릴 수 있다**.
       그때는 unmatched 로도 안 떨어지므로 여기서 짚지 않으면 아무도 못 본다.
    """
    matched: dict = dict(result.get("matched") or {})
    found: list[str] = list(result.get("process_group_names") or [])
    unmatched: list[str] = list(result.get("unmatched") or [])

    matched_as: dict[str, str] = {}
    warnings: list[str] = []

    for value in process_ids:
        if value in matched:
            matched_as[value] = "process_id"

    for value in step_seqs:
        if value in matched:
            matched_as[value] = "step_prefix"
            if norm(value) in pids:
                warnings.append(
                    f"'{value}' 는 스텝으로 받아 앞 2자리로 찾았지만 공법 목록에도 있는 값입니다. "
                    f"공법이었다면 process_ids 로 다시 호출하세요."
                )

    # 이미 공정을 준 경우 — 아래 층은 공법·스텝만 찾으므로 unmatched 로 떨어진다.
    # 그대로 두면 LLM 이 "그런 공정이 없다"로 읽어 오답을 낸다.
    already: dict[str, str] = {}
    still_unmatched: list[str] = []
    for value in unmatched:
        group = norm(value)
        if group in groups:
            already[value] = group
            matched_as[value] = "process_group"
            matched[value] = [group]
            if group not in found:
                found.append(group)
        else:
            still_unmatched.append(value)

    ambiguous = {k: v for k, v in matched.items() if len(v) > 1}

    out: dict = {
        "process_group_names": found,
        "matched": matched,
        "matched_as": matched_as,
        "unmatched": still_unmatched,
    }
    if ambiguous:
        out["ambiguous"] = ambiguous
    if already:
        out["already_process_group"] = already
    if warnings:
        out["warnings"] = warnings
    if "reason" in result:
        out["reason"] = result["reason"]
    out["usage"] = _usage(found, still_unmatched, ambiguous)
    return out


def _usage(found: list[str], unmatched: list[str], ambiguous: dict) -> str:
    """LLM 에게 다음 행동을 말해 준다.

    빈 결과를 그냥 돌려주면 LLM 이 "데이터가 없나 보다" 로 읽고 원래 값을 그대로
    다음 툴에 밀어넣는다 — 그게 바로 이 모듈이 막으려는 상황이다. 그래서 못 찾았을 때
    **무엇을 하지 말아야 하는지**까지 적는다.
    """
    if not found:
        return (
            "공정을 찾지 못했습니다. 입력이 공법인지 스텝인지 다시 확인해 알맞은 슬롯으로 "
            "재호출하거나, 사용자에게 공정을 물어보세요. "
            "찾지 못한 값을 그대로 다른 도구의 공정 인자에 넣지 마세요 — 그 도구는 "
            "'없는 값' 에러를 낼 뿐 원인을 알려주지 않습니다."
        )
    parts = [
        "process_group_names 를 espec_process_flow_pro_id 의 prcgroup, "
        "extract_cpk_ppk 의 process_group_names 같은 공정 인자에 넣으세요."
    ]
    if len(found) > 1:
        parts.append(
            "공정이 여러 개입니다. prcgroup 처럼 하나만 받는 인자라면 공정마다 따로 호출하거나 "
            "사용자에게 어느 공정인지 되물으세요 — 임의로 하나만 고르지 마세요."
        )
    if ambiguous:
        parts.append(
            f"다음 입력은 공정이 하나로 좁혀지지 않았습니다: {list(ambiguous)}."
        )
    if unmatched:
        parts.append(
            f"다음 입력은 기준표에 없습니다: {unmatched}. 결과에서 빠졌다는 점을 사용자에게 알리세요."
        )
    return " ".join(parts)


def resolve_with_context(
    process_ids: list[str],
    step_seqs: list[str],
    table: pd.DataFrame | None = None,
) -> dict:
    """규칙 + 주석까지 붙인 결과. **동기**라 호출부가 스레드로 돌린다.

    다른 툴이 파이썬으로 부를 때도 보통 이걸 쓰면 된다 — 공정만 필요하면
    `resolve_process_group()`, 왜 그렇게 해석했는지까지 필요하면 이쪽이다.

    table 을 주면 그것을 쓴다(테스트용) — 안 주면 캐시된 기준표를 읽는다.
    """
    result = resolve_process_group(
        process_ids=process_ids, step_seqs=step_seqs, table=table
    )
    return annotate(
        result,
        process_ids=process_ids,
        step_seqs=step_seqs,
        groups=known_process_groups(table),
        pids=known_process_ids(table),
    )


# ── 계층 4: MCP 툴 계약 ─────────────────────────────────────────────────────
#
# 왜 reference_id 를 안 받나 — 표를 만들지도, 저장하지도 않는다(result_id 없음).
# 크로스턴에 등록할 data_ref 가 없으므로 reference_id 도 필요 없다. qai_calculator
# 와 같은 최소 형태다(필수 인자가 적을수록 LLM 이 호출에 실패할 여지도 준다).
#
# 왜 스레드로 도나 — 캐시가 비어 있으면 기준표를 한 번 읽는다(동기 DB 호출).
# 이벤트루프에서 그대로 돌리면 그동안 다른 툴 응답이 밀린다. TTL 안에서는
# 메모리 조회라 사실상 공짜다.

TOOL_NAME = "resolve_process_group"
TOOL_DISPLAY_NAME = "공법·스텝 → 공정"

# LLM 이 읽는 문구 — 이 툴을 고를지 판단하는 근거다(위 docstring 들은 개발자용).
TOOL_DESCRIPTION = (
    "공법(process_id) 또는 스텝(step_seq)을 공정(process_group_name)으로 바꾼다. "
    "**언제 부르나** — 둘 중 하나일 때만 부른다: "
    "(1) 사용자가 '~공법', '~스텝' 이라고 **명시**했을 때, "
    "(2) 공정을 받는 도구(espec_process_flow_pro_id 등)가 그 값을 못 찾겠다며 "
    "이 도구를 쓰라고 응답했을 때. "
    "예: 'KKKI 공법의 공정흐름도 보여줘' → 이 도구로 KKKI 의 공정을 찾는다. "
    "⚠️ 사용자가 그냥 코드만 말했다면(예: 'LN0PM 공정흐름도') **부르지 마세요.** "
    "대부분 이미 공정이고, 값만 봐서는 공정인지 공법인지 알 수 없다. "
    "그 도구를 먼저 부르면 되고, 아니면 그 도구가 알려준다 — 한 번 더 왕복하는 것보다 낫다. "
    "기준표(공정·공법·스텝접두사)만 본다 — 수율·CPK 같은 측정 데이터는 여기 없다."
)


class ResolveProcessGroupArgs(BaseModel):
    # 슬롯을 나눠 두는 이유: 공법('T1')과 스텝접두사('XX')는 둘 다 짧은 영숫자라
    # 값만 보고는 구분할 수 없다. 사용자가 "~공법"/"~스텝" 이라고 말해 주므로
    # 그 판단은 LLM 이 하고, 표 조회는 코드가 결정론적으로 한다.
    process_ids: list[str] = Field(
        default_factory=list,
        description=(
            "공법(process_id) 목록. 사용자가 '~공법' 이라고 말한 값을 그대로 넣는다. "
            "예: ['KKKI'], ['T1','T2']."
        ),
    )
    step_seqs: list[str] = Field(
        default_factory=list,
        description=(
            "스텝(step_seq) 목록. 앞 2자리로 공정을 찾으므로 스텝명을 자르지 말고 그대로 넣는다. "
            "예: ['AB1234']."
        ),
    )


async def resolve_process_group_mcp(args: ResolveProcessGroupArgs) -> str:
    """공법·스텝 → 공정. 반환은 JSON 문자열(다른 툴이 import 해 부를 수 있다).

    ⚠️ 툴 → 툴 호출 시 _cancel.cancellable 로 다시 감싸지 말 것 — tools/__init__ 참고.
    """
    if not args.process_ids and not args.step_seqs:
        return json.dumps({
            "error": "process_ids 또는 step_seqs 중 하나는 있어야 합니다.",
            "retry": "사용자가 말한 공법을 process_ids 에, 스텝을 step_seqs 에 넣어 다시 호출하세요.",
        }, ensure_ascii=False)

    out = await asyncio.to_thread(
        resolve_with_context, list(args.process_ids), list(args.step_seqs)
    )
    return json.dumps(out, ensure_ascii=False)


def register(server) -> None:
    server.tool(
        resolve_process_group_mcp,
        name=TOOL_NAME,
        tags={"common", "reference"},
        description=TOOL_DESCRIPTION,
        annotations={
            "title": TOOL_DISPLAY_NAME,
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    )
