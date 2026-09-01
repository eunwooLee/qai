"""공법(process_id) · 스텝(step_seq) → 공정(process_group_name) 해석.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
사용자는 보통 셋 중 하나만 준다:

    "T1 공법 공정흐름도 보여줘"          → 공법만
    "AB1234 스텝 CPK 뽑아줘"             → 스텝만
    "LN0M 공정에서 grade A 뭐 있어"      → 공정 (이미 원하는 값)

그런데 조회 툴들이 실제로 필요로 하는 건 **공정(process_group_name)** 인 경우가
많다. 그 변환을 툴마다 각자 하면 규칙이 갈린다 — 오늘 tabs=None 사고가 정확히
"같은 위험에 툴마다 다르게 대응" 해서 났다. 그래서 여기 한 곳에 둔다.

기준표
───────────────────────────────────────────────────────────────────────────────
    procgroup_process_step_info
        process_group_name   공정
        process_id           공법
        step_prefixes        스텝 앞 2자리

    process_group_name | process_id | step_prefixes
    A                  | T1         | xx
    A                  | T2         | xx        ← 공정이 같으면 접두사도 같다

즉 **공법 → 공정은 N:1**, 접두사는 공정당 하나다.

왜 통째로 읽어 캐시하나
───────────────────────────────────────────────────────────────────────────────
행 수가 (공정 × 공법) 수준이라 작고, 기준정보라 자주 안 바뀐다. 툴 호출마다
SQL 을 던지는 것보다 한 번 읽어 메모리에서 푸는 편이 빠르고 단순하다.
그리고 step_prefixes 의 저장 형식이 나중에 바뀌어도 파싱만 고치면 된다.

왜 DB 읽기와 판정을 나눴나
───────────────────────────────────────────────────────────────────────────────
`_resolve()` 는 DataFrame 을 받는 **순수 함수**라 DB 없이 테스트된다. `_load()`
만 DB 를 안다. 사내 DB 가 없는 체크아웃(CI·개발 컨테이너)에서도 규칙을 검증할 수
있어야 규칙이 조용히 깨지지 않는다.

⚠️ 예외를 밖으로 내보내지 않는다
───────────────────────────────────────────────────────────────────────────────
Hermes 는 툴이 던진 예외를 **MCP 서버 실패**로 세고, 3회 연속이면 서킷브레이커가
열려 그 서버의 모든 툴이 차단된다. 이 함수는 툴 안에서 불리므로 DB 가 죽어도
예외 대신 `reason` 을 담은 결과를 돌려준다(호출부가 판단한다).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Iterable

import pandas as pd

# 스키마가 필요하면 여기만 바꾼다(예: "fqdb.procgroup_process_step_info").
TABLE = "procgroup_process_step_info"

COL_GROUP = "process_group_name"
COL_PROCESS = "process_id"
COL_PREFIX = "step_prefixes"

# 기준정보라 자주 안 바뀐다. 바뀌어도 이 시간 안에 따라잡으면 충분하다.
TTL_SECONDS = 3600

_lock = threading.Lock()
_cache: tuple[float, pd.DataFrame] | None = None


# ── 정규화 ───────────────────────────────────────────────────────────────────

def _as_list(value: Any) -> list[str]:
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


def _norm(value: Any) -> str:
    return str(value).strip().upper()


# 툴 계층도 같은 규칙으로 비교해야 한다 — 규칙이 갈리면 이 모듈의 존재 이유가 없어진다.
norm = _norm


def step_prefix(step_seq: Any) -> str:
    """스텝명에서 앞 2자리를 뽑는다. 2자리가 안 되면 빈 문자열.

    validate_process_line_match 의 `pid[:2].upper()` 와 같은 규약이다.
    """
    s = _norm(step_seq)
    return s[:2] if len(s) >= 2 else ""


def _split_prefixes(raw: Any) -> list[str]:
    """step_prefixes 한 칸을 접두사 목록으로.

    지금은 한 행에 하나('xx')지만 컬럼명이 복수형이라, 나중에 'AB,CD' 로 바뀌어도
    조용히 빗나가지 않도록 구분자를 미리 받아 둔다(비용이 두 줄이다).
    """
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return []
    text = str(raw).strip().strip('[]"\'')
    if not text:
        return []
    parts = [p.strip().strip('"\'') for p in text.replace(";", ",").replace("|", ",").split(",")]
    return [_norm(p)[:2] for p in parts if p.strip()]


# ── 판정 (순수 함수 — DB 를 모른다) ──────────────────────────────────────────

def _resolve(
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

    wanted_pids = _as_list(process_ids)
    wanted_steps = _as_list(step_seqs)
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
        group = _norm(getattr(row, COL_GROUP, ""))
        if not group:
            continue
        pid = _norm(getattr(row, COL_PROCESS, ""))
        if pid:
            by_process.setdefault(pid, [])
            if group not in by_process[pid]:
                by_process[pid].append(group)
        for pre in _split_prefixes(getattr(row, COL_PREFIX, None)):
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
        _take(_norm(pid), by_process, pid)

    for step in wanted_steps:
        pre = step_prefix(step)
        if not pre:
            out["unmatched"].append(step)
            continue
        _take(pre, by_prefix, step)

    out["process_group_names"] = found
    return out


# ── DB 읽기 ──────────────────────────────────────────────────────────────────

def _load(force: bool = False) -> pd.DataFrame:
    """기준표를 통째로 읽어 캐시한다. 실패하면 빈 DataFrame(예외 없음)."""
    global _cache
    now = time.time()
    with _lock:
        if not force and _cache is not None and now - _cache[0] <= TTL_SECONDS:
            return _cache[1]

    try:
        from db_connect import read_table
        frame = read_table(
            f"select {COL_GROUP}, {COL_PROCESS}, {COL_PREFIX} from {TABLE}")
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


# ── 공개 API ─────────────────────────────────────────────────────────────────

def _unique_norm(table: pd.DataFrame | None, column: str) -> list[str]:
    """한 컬럼의 값을 정규화해 순서 유지·중복 제거로 모은다. 없으면 빈 목록."""
    if table is None or table.empty or column not in table.columns:
        return []
    out: list[str] = []
    for value in table[column]:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            continue
        text = _norm(value)
        if text and text not in out:
            out.append(text)
    return out


def known_process_groups(table: pd.DataFrame | None = None) -> list[str]:
    """기준표에 있는 **공정** 이름 전부.

    왜 필요한가 — 사용자가 이미 공정을 준 경우("LN0M 공정에서 …")를 알아보기 위해서다.
    `resolve_process_group()` 은 공법·스텝만 찾으므로 공정을 그대로 주면 unmatched 로
    떨어지는데, 그걸 "없는 값"으로 읽으면 오답이 나간다. 그 구분을 여기서 만든다.
    """
    return _unique_norm(table if table is not None else _load(), COL_GROUP)


def known_process_ids(table: pd.DataFrame | None = None) -> list[str]:
    """기준표에 있는 **공법** 이름 전부.

    왜 필요한가 — 공법도 접두사도 2자리라, 공법을 step_seqs 로 잘못 넣으면
    `step_prefix()` 를 그대로 통과해 **우연히 다른 공정에 걸릴 수 있다**. 그때
    조용히 틀리지 않도록 호출부가 "이 값은 공법이기도 하다"고 경고할 수 있어야 한다.
    """
    return _unique_norm(table if table is not None else _load(), COL_PROCESS)


def resolve_process_group(
    *,
    process_ids: Any = None,
    step_seqs: Any = None,
    table: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """공법 또는 스텝으로 공정(process_group_name)을 찾는다.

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
    frame = table if table is not None else _load()
    return _resolve(frame, process_ids=process_ids, step_seqs=step_seqs)
