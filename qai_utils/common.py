import asyncio
import contextvars
import json
import os
import time
import uuid
import pandas as pd
import numpy as np
import math
from datetime import datetime, timezone, timedelta
from pathlib import Path

RESULT_DIR = Path(__file__).resolve().parent.parent / "qai_result"
RESULT_DIR.mkdir(exist_ok=True)

from qai_utils.json_encoder import SafeEncoder


# ── 큰 결과가 서버 전체를 멈추지 않게 ─────────────────────────────────────────
#
# json.dumps / json.loads 는 C 로 돌면서 **GIL 을 놓지 않는다.** asyncio.to_thread 로
# 스레드에 넘겨도 그 사이 다른 스레드와 이벤트 루프가 전부 멈춘다 — 웹 요청도, 다른
# 사람의 스트리밍도, MCP 툴도. 실측(스레드에서 돌리는 동안 이벤트 루프가 멈춘 최장):
#
#     100만 행(156MB)   json.dumps 한 번에  3.1s   json.loads 4.9s
#     운영 로그         "event loop stalled ~4.36s" 가 GET /api/result 와 함께 찍혔다
#
# 그래서 두 가지를 한다.
#   · 쓸 때 행을 RESULT_WRITE_BATCH 개씩 나눠 인코딩한다 — 묶음 사이에 다른 스레드가
#     돈다. 파일 내용(JSON 의미)은 같다.
#   · 앞부분(RESULT_HEAD_ROWS 행 + 전체 행수)을 작은 파일로 따로 둔다. 카드 미리보기와
#     툴 응답 요약은 이것만 읽는다 — 결과 하나 띄우려고 수백 MB 를 파싱하지 않는다.
#     (예전엔 카드가 뜰 때마다 전체를 읽고 DataFrame 으로 올려 캐시에까지 넣었다.)
RESULT_HEAD_DIR = RESULT_DIR / "_head"      # retention 은 하위 폴더까지 쓸어낸다
RESULT_HEAD_ROWS = 200                     # app_server.PREVIEW_LIMIT 과 같다
RESULT_WRITE_BATCH = 2000


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, cls=SafeEncoder)


def _write_tabs_json(path: Path, tabs: list[dict]) -> None:
    """{"tabs": [...]} 를 행 묶음 단위로 나눠 쓴다. 다 쓴 뒤에 이름을 바꾼다 —
    쓰는 데 시간이 걸리므로 읽는 쪽이 반쯤 쓰인 파일을 보면 안 된다."""
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write('{"tabs": [')
        for i, tab in enumerate(tabs):
            if i:
                f.write(", ")
            if not isinstance(tab, dict) or "rows" not in tab:
                f.write(_dumps(tab))
                continue
            head = {k: v for k, v in tab.items() if k != "rows"}
            f.write(_dumps(head)[:-1])                  # 닫는 } 는 rows 뒤에
            f.write(', "rows": [' if head else '"rows": [')
            rows = tab.get("rows") or []
            for start in range(0, len(rows), RESULT_WRITE_BATCH):
                if start:
                    f.write(", ")
                f.write(_dumps(rows[start:start + RESULT_WRITE_BATCH])[1:-1])
            f.write("]}")
        f.write("]}")
    tmp.replace(path)


def _write_head(filename: str, tabs: list[dict]) -> None:
    heads = []
    for tab in tabs:
        if not isinstance(tab, dict):
            continue
        rows = tab.get("rows") or []
        item = {k: v for k, v in tab.items() if k != "rows"}
        item["rows"] = rows[:RESULT_HEAD_ROWS]
        item["total_rows"] = len(rows)
        heads.append(item)
    RESULT_HEAD_DIR.mkdir(exist_ok=True)
    path = RESULT_HEAD_DIR / f"{filename}.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(_dumps({"tabs": heads}), encoding="utf-8")
    tmp.replace(path)


async def save_result_async(tabs: list[dict], node: str = "tool") -> str:
    """async 툴은 이걸 쓴다 — save_result 를 스레드에서 돌린다.

    ⚠️ async 함수 안에서 save_result 를 **그냥** 부르면 쓰는 내내 이벤트 루프가 멈춘다.
       이벤트 루프 스레드가 직접 쓰고 있으니 나눠 쓰기도 소용없다 — 웹 요청·다른
       사람의 스트리밍·다른 툴이 전부 기다린다(100만 행이면 2~6초).
       tests/test_result_head.py 가 레포 전체에서 이 실수를 찾는다.
    """
    return await asyncio.to_thread(save_result, tabs, node)


def load_result_head(result_id: str) -> list[dict] | None:
    """결과의 앞부분만. 탭마다 rows(앞 RESULT_HEAD_ROWS 행)와 total_rows 가 있다.

    앞부분 파일이 없으면(이 기능 이전 결과, 또는 쓰다 실패) None — 호출부가 전체를 읽는다.
    """
    name = str(result_id or "").strip()
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    path = RESULT_HEAD_DIR / f"{name}.json"
    try:
        tabs = json.loads(path.read_text(encoding="utf-8")).get("tabs")
    except (OSError, ValueError):
        return None
    return tabs if isinstance(tabs, list) else None


# ── 결과 통째 읽기 상한 ─────────────────────────────────────────────────────────
# 결과 파일 **전체**를 메모리에 올리는 곳(표 탐색기·엑셀·analyze_result·execute_code
# 스테이징·크로스턴 재사용·S3 내보내기)은 이 판정을 먼저 거친다. 행마다 dict 로 풀리는
# JSON 은 파일 크기의 수 배를 먹는다 — 실측: 1,600만 행 결과를 다시 읽다 48GB 를 다 먹고
# 서버가 죽었다. 조회 쪽 상한(row_cap.SQL_MAX_ROWS)이 있어도 예전 결과·다른 경로를 막는다.
# 기본은 조회 상한(QAI_SQL_MAX_ROWS)과 같다 — 더 작으면 조회는 되는데 그 결과를 못 연다.
def _default_load_rows() -> str:
    try:
        from qai_utils.row_cap import SQL_MAX_ROWS
        return str(SQL_MAX_ROWS)
    except Exception:                                             # noqa: BLE001
        return "1000000"


RESULT_MAX_LOAD_ROWS = max(1, int(os.environ.get("QAI_RESULT_MAX_LOAD_ROWS") or _default_load_rows()))
RESULT_MAX_LOAD_MB = max(1, int(os.environ.get("QAI_RESULT_MAX_LOAD_MB", "1024") or "1024"))


class ResultTooLarge(Exception):
    """통째로 읽기엔 큰 결과. 메시지는 사람·LLM 이 읽을 안내문이다."""


def result_load_block(result_id: str, max_rows: int | None = None, max_mb: int | None = None) -> str | None:
    """통째로 읽으면 안 되는 결과면 안내문, 괜찮으면 None. **읽기 전에** 부른다(가볍다).

    앞부분 파일의 total_rows 로 행 수를 보고, 없으면(예전 결과) 파일 크기로 본다.

    max_rows / max_mb 를 주면 기본 상한(RESULT_MAX_LOAD_ROWS / RESULT_MAX_LOAD_MB) 대신
    그 값을 쓴다 — D16 소비자 툴별 로드 예외(row_cap_policy.yaml result_load_exceptions).
    예외 소비자는 소스 툴의 row_cap 값을 상한으로 받는다("조회가 됐으면 로드도 된다").
    """
    limit_rows = max(1, int(max_rows)) if max_rows else RESULT_MAX_LOAD_ROWS
    limit_mb = max(1, int(max_mb)) if max_mb else RESULT_MAX_LOAD_MB
    head = load_result_head(result_id)
    if head:
        total = 0
        for t in head:
            n = t.get("total_rows")
            total += n if isinstance(n, int) else len(t.get("rows") or [])
        if total > limit_rows:
            return (f"결과가 {total:,}행으로 커서 전체를 열 수 없습니다(상한 {limit_rows:,}행). "
                    "집계(GROUP BY)나 조건을 좁혀 다시 조회해 주세요.")
    try:
        size = (RESULT_DIR / f"{result_id}.json").stat().st_size
    except (OSError, ValueError):
        return None
    if size > limit_mb * 1024 * 1024:
        return (f"결과 파일이 {size / 1024 / 1024:,.0f}MB 로 커서 전체를 열 수 없습니다"
                f"(상한 {limit_mb:,}MB). 집계나 조건을 좁혀 다시 조회해 주세요.")
    return None


def ensure_loadable(result_id: str, max_rows: int | None = None, max_mb: int | None = None) -> None:
    """통째로 읽기엔 크면 ResultTooLarge.

    max_rows / max_mb 는 D16 소비자 툴별 로드 예외 상한(None이면 기본 게이트).
    """
    msg = result_load_block(result_id, max_rows=max_rows, max_mb=max_mb)
    if msg:
        print(f"[result] 통째 읽기 거절 result_id={result_id}: {msg}", flush=True)
        raise ResultTooLarge(msg)


def release_memory() -> None:
    """큰 작업 뒤 파이썬이 쥐고 있는 메모리를 운영체제에 돌려준다. **절대 안 터진다.**

    파이썬은 해제한 메모리를 바로 돌려주지 않고 쥐고 있는 경우가 많다 — 특히 작은 객체
    (행마다 dict)를 수천만 개 만들었다 버리면. 실측: 1,600만 행 결과를 저장한 뒤에도
    11.7GB 가 남아 있었고, 그 위에 다음 작업이 또 올라와 OOM 이 났다.
    glibc 의 malloc_trim(0) 이 빈 영역을 실제로 반납한다(리눅스 서버 전용, 없으면 건너뜀).
    """
    try:
        import gc
        gc.collect()
    except Exception:                                             # noqa: BLE001
        pass
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:                                             # noqa: BLE001
        pass


def trim_memory() -> None:
    """해제된 빈 영역만 운영체제에 돌려준다(malloc_trim). **gc 를 돌리지 않는다** — 자주
    불러도 된다. ctypes 호출은 GIL 을 놓으므로 도는 동안 다른 스레드·이벤트 루프가 안 멈춘다.
    (release_memory 의 gc.collect 는 객체가 많으면 수백 ms 동안 GIL 을 쥐어 서버 전체가 선다.)"""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:                                             # noqa: BLE001
        pass


_trim_lock = __import__("threading").Lock()
_trim_last = [0.0]
TRIM_MIN_INTERVAL_SEC = 10.0


def trim_memory_soon() -> None:
    """툴 호출이 끝날 때마다 부른다 — 스레드에서 trim_memory, 10초에 한 번까지만.

    반납이 SQL 저장 뒤에만 있어서, 다른 툴(로컬 툴·analyze_result·엑셀·스테이징)이 찍은
    피크는 그 높이에 그대로 남았다 — 메모리가 계단식으로 오르는 모양. **절대 안 터진다.**
    """
    try:
        import threading
        now = time.monotonic()
        with _trim_lock:
            if now - _trim_last[0] < TRIM_MIN_INTERVAL_SEC:
                return
            _trim_last[0] = now
        threading.Thread(target=trim_memory, name="qai-trim", daemon=True).start()
    except Exception:                                             # noqa: BLE001
        pass


def tune_malloc() -> str:
    """glibc 메모리 할당 설정 — 서버가 뜰 때 **한 번**, 되도록 일찍 부른다. 결과 한 줄을 돌려준다.

    왜 — 스레드(asyncio.to_thread·스레드풀)마다 glibc 아레나가 따로 생겨(최대 코어×8) 각자
    빈 영역을 쥔다. 해제한 메모리가 운영체제로 안 돌아가 계단식으로 오르는 전형적인 원인이다
    → M_ARENA_MAX=2 (환경변수 MALLOC_ARENA_MAX=2 와 같다 — 시작 스크립트를 안 고쳐도 된다).

    실측(4코어, 스레드 6개로 큰 표를 만들고 버리기 3바퀴): 남는 메모리 +336MB → +83~128MB,
    malloc_trim 까지 하면 +67~89MB. pandas 계산 속도는 그대로였다.

    mmap 임계값 고정(M_MMAP_THRESHOLD)은 **기본으로 켜지 않는다.** 1MB 로 고정하면 남는 메모리는
    조금 더 줄지만(+67MB) pandas 계산이 35% 느려졌다(큰 임시 배열마다 mmap/munmap·페이지 폴트).
    필요하면 QAI_MALLOC_MMAP_MB=1 처럼 켠다. QAI_MALLOC_TUNE=0 이면 아무것도 안 한다.
    이미 MALLOC_ARENA_MAX 환경변수를 줬으면 그 값을 둔다. 리눅스(glibc) 전용.
    """
    if str(os.environ.get("QAI_MALLOC_TUNE", "1")).strip() in ("0", "false", "no"):
        return "malloc tune: off(QAI_MALLOC_TUNE=0)"
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
    except Exception:                                             # noqa: BLE001
        return "malloc tune: skip(glibc 아님 — 리눅스 운영 서버에서만 적용된다)"
    done = []
    M_MMAP_THRESHOLD, M_ARENA_MAX = -3, -8
    if "MALLOC_ARENA_MAX" not in os.environ and libc.mallopt(M_ARENA_MAX, 2):
        done.append("arena_max=2")
    try:
        mmap_mb = float(os.environ.get("QAI_MALLOC_MMAP_MB", "0") or "0")
    except ValueError:
        mmap_mb = 0.0
    if mmap_mb > 0 and "MALLOC_MMAP_THRESHOLD_" not in os.environ \
            and libc.mallopt(M_MMAP_THRESHOLD, int(mmap_mb * 1024 * 1024)):
        done.append(f"mmap_threshold={mmap_mb:g}MB")
    return f"malloc tune: {', '.join(done) or '변경 없음(환경변수로 지정됨)'}"


def save_result(tabs: list[dict], node: str = "tool", rid: str | None = None) -> str:
    """tabs를 qai_result/{node}_{timestamp}_{uuid}.json에 저장하고 파일명(확장자 제외) 반환.

    rid 를 주면 uuid 자리에 그 값을 쓴다 — 같은 내용을 같은 이름으로 다시 찾기 위해서다
    (스킬 표: qai_utils/pasted_table.save_skill_table). 보통은 비워 둔다.
    """
    rid = rid or str(uuid.uuid4())
    KST = timezone(timedelta(hours=9))
    ts  = datetime.now(KST).strftime("%Y%m%d_%H%M%S")
    filename = f"{node}_{ts}_{rid}"
    _write_tabs_json(RESULT_DIR / f"{filename}.json", tabs)
    try:
        _write_head(filename, tabs)
    except Exception as e:                                        # noqa: BLE001
        # 앞부분 파일은 빠르게 띄우기 위한 것뿐이다 — 없으면 전체를 읽는다.
        print(f"[result] 앞부분 파일 저장 실패(무시) {filename}: {e!r}", flush=True)
    return filename


# 측정값 계열 컬럼 — 소수 자릿수를 6자리로 맞춰 보여주는 대상.
# ⚠️ 프론트(App.jsx 의 SPEC_FIELD_RE)와 **같은 규칙**이어야 화면 표기가 어긋나지 않는다.
_SPEC_EXACT = ("ucl", "lcl", "usl", "lsl", "target")


def is_spec_column(name) -> bool:
    n = str(name).lower()
    return ("spec" in n) or ("value" in n) or (n in _SPEC_EXACT)


def fmt_float(x):
    """측정값을 6자리로 **반올림한다. 문자열로 만들지 않는다.**

    예전엔 `f"{round(f,6):.6f}"` 로 문자열을 만들었는데, 이 값이 그대로
    qai_result 에 저장되고 load_data_refs 가 다시 DataFrame 으로 복원하면서
    숫자 컬럼이 통째로 object dtype 이 됐다. 그러면 비교가 **사전순**이 된다:

        [9.5, 10.2, 100.0] 을 저장 → "9.500000", "10.200000", "100.000000"
        max()            → "9.500000"   (기대 100.0)
        mean()           → TypeError
        UCL(11.0) 초과행 → S01(9.5)     (실제는 S03=100.0)

    마지막이 특히 위험하다 — **건수는 맞는데 지목하는 행이 틀린다**. 크로스턴
    비교(load_data_refs)가 켜진 뒤로는 이 경로를 매번 밟는다.

    자릿수 표기는 저장이 아니라 **표시**의 책임이다 → 프론트 valueForField 가
    같은 컬럼 규칙으로 toFixed(6) 을 건다(화면 결과는 종전과 동일).
    """
    try:
        if pd.isna(x):
            return None
        f = float(x)
        if math.isinf(f):
            return None
        return round(f, 6)
    except (TypeError, ValueError):
        return x


def _clean_records(df: pd.DataFrame, mask: list | tuple = ()) -> list[dict]:
    """DataFrame → 저장용 행 목록(inf·NaN → None, 측정값 컬럼은 6자리 반올림).
    mask 에 든 컬럼은 값을 PRP_MASK 로 바꾼다(PRP 권한 없음 — _prp_mask_cols). 원본 df 는
    건드리지 않는다(툴이 저장 뒤에도 df 를 계속 쓸 수 있다)."""
    clean = df.replace({float('inf'): None, float('-inf'): None}).where(df.notna(), None)
    for c in clean.columns:
        if is_spec_column(c):
            clean[c] = clean[c].apply(fmt_float)
    records = clean.to_dict(orient="records")
    if mask:
        for r in records:
            for c in mask:
                r[c] = PRP_MASK
    return records


def _to_tabs_sync(summary: dict[str, pd.DataFrame]) -> list[dict]:
    tabs = []
    for title, df in summary.items():
        if df is None or df.empty:
            continue
        # PRP 권한이 없는 사람이면 공정 설명 컬럼을 가린다. 누가 불렀는지는 _guard 가
        # 호출마다 걸어 두는 대화 ID(contextvar)로 찾는다 — thread_id 를 인자로 받지 않는다.
        mask = _prp_mask_cols(df.columns)
        tabs.append({
            "title":   title,
            "columns": [{"field": str(c), "label": str(c)} for c in df.columns],
            "rows":    _clean_records(df, mask),
        })
    return tabs


# ── 조회 권한(PRP) ─────────────────────────────────────────────────────────────
#
# 공정흐름도는 PRP_ALL 권한자(team_common.espec_prp_role)만 본다. 판정은 _espec_utils 의
# full_prp_check(sabun). 사번은 **LLM 이 넣은 값으로 정하지 않는다** — 호출자에서 찾는다:
#   웹(내부)     reference_id → thread_id → 대화 소유자의 사번(SSO 때 저장된 app_users.sabun)
#   외부(개인토큰) 토큰 → loginid → app_users.sabun
# 사번을 못 찾으면(공용 토큰 등) 권한 없음으로 막는다.
NO_PRP_MESSAGE = "공정흐름도 조회 권한(PRP 권한)이 없습니다."
_PRP_CACHE_SEC = 600          # 권한자 목록 쿼리를 호출마다 치지 않게 사번별로 10분 기억
_prp_cache: dict[str, tuple[float, bool]] = {}

# PRP 권한이 없으면 결과 표에서 가리는 컬럼(대소문자 무시)과 대신 넣는 값.
PRP_MASK_COLUMNS = frozenset({"step_desc", "stepdesc", "lot_transn_desc"})
PRP_MASK = "********"

# 지금 돌고 있는 툴 호출의 대화 ID. mcp_server/tools/__init__.py 의 _guard 가 호출마다
# 걸고 푼다 — 그래서 툴·저장 함수마다 thread_id 를 인자로 넘기지 않아도 된다.
# asyncio.to_thread 는 컨텍스트를 복사하므로 _to_tabs → _to_tabs_sync 스레드까지 따라간다.
#   None  툴 호출 밖(테스트·스크립트) — 가리지 않는다
#   ""    툴 호출인데 대화를 모름(외부 호출은 토큰의 loginid 로 찾는다)
_CALL_THREAD: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "qai_call_thread", default=None)


def set_call_thread(thread_id: str | None):
    """_guard 가 툴 호출 시작에 부른다. 돌려준 토큰을 reset_call_thread 에 넘긴다."""
    return _CALL_THREAD.set("" if thread_id is None else str(thread_id))


def reset_call_thread(token) -> None:
    try:
        _CALL_THREAD.reset(token)
    except Exception:                                             # noqa: BLE001
        pass


def _prp_mask_cols(columns) -> list:
    """가려야 할 컬럼 목록. 가릴 컬럼이 없거나 권한이 있으면 [] (권한 조회도 안 한다).

    권한 확인이 실패하면 **가린다** — 사번을 못 찾으면 막는 공정흐름도와 같은 쪽으로
    (권한 없는 사람에게 보이는 것보다, 권한자가 잠깐 못 보는 쪽이 낫다).
    """
    cols = [c for c in columns if str(c).strip().lower() in PRP_MASK_COLUMNS]
    if not cols:
        return []
    thread_id = _CALL_THREAD.get()
    if thread_id is None:
        return []
    try:
        sabun = _caller_sabun(thread_id)
        if sabun and _has_prp(sabun):
            return []
        print(f"[prp] 권한 없음 — 컬럼 가림 {cols} sabun={sabun or '(못 찾음)'} "
              f"thread={thread_id!r}", flush=True)
    except Exception as e:                                        # noqa: BLE001
        print(f"[prp] ⚠️ 권한 확인 실패 — 컬럼 가림 {cols} thread={thread_id!r}: {e!r}",
              flush=True)
    return cols


def full_prp_check(sabun):
    from db_connect import read_table
    full_prp_user_list = read_table("select distinct user_empno from team_common.espec_prp_role epr where role_id like 'ROLE_%%_PRP_ALL'")
    if sabun in list(full_prp_user_list.user_empno) :
        return True
    else :
        return False


def _caller_sabun(thread_id: str) -> str:
    """이 호출을 한 사람의 사번. 못 찾으면 "". DB 오류는 그대로 올린다.

        외부(개인 토큰)로 직접 호출      토큰 이름(loginid) → app_users.sabun
        웹 대화                          대화 주인(chat_threads) → sabun
        외부 CLI 위임(hermes_ask, ext-…)  게이트웨이가 부르므로 호출자는 '게이트웨이' 다 —
                                         세션 주인(ext_sessions, hermes_ask 를 부른 토큰)의 sabun
    """
    from qai_store import (EXT_SESSION_PREFIX, get_ext_session_owner, get_thread_owner,
                           get_user_by_loginid)
    from qai_utils import mcp_caller
    caller = mcp_caller.get_caller()
    if caller.kind == "external":
        row = get_user_by_loginid(caller.name) if caller.name else None
    elif thread_id and thread_id.startswith(EXT_SESSION_PREFIX):
        row = get_ext_session_owner(thread_id)
    else:
        row = get_thread_owner(thread_id) if thread_id else None
    return str((row or {}).get("sabun") or "").strip()


def _has_prp(sabun: str) -> bool:
    now = time.monotonic()
    hit = _prp_cache.get(sabun)
    if hit and now - hit[0] < _PRP_CACHE_SEC:
        return hit[1]
    ok = bool(full_prp_check(sabun))
    _prp_cache[sabun] = (now, ok)
    return ok


async def _prp_denied(thread_id: str) -> dict | None:
    """권한이 없으면 응답 dict, 있으면 None. 확인 자체가 실패하면 그 오류를 그대로 알린다
    (권한 없음으로 뭉개면 권한자가 "권한이 없다" 는 틀린 안내를 받는다)."""
    try:
        sabun = await asyncio.to_thread(_caller_sabun, thread_id)
        ok = bool(sabun) and await asyncio.to_thread(_has_prp, sabun)
    except Exception as e:                                        # noqa: BLE001
        print(f"[espec] ⚠️ PRP 권한 확인 실패 thread={thread_id!r}: {e!r}", flush=True)
        return {"error": f"공정흐름도 조회 권한을 확인하지 못했습니다({type(e).__name__}: {e})",
                "retry": "권한 확인 중 서버 오류입니다. 인자를 바꿔 다시 부르지 말고 사용자에게 "
                         "오류를 그대로 알리세요."}
    if ok:
        return None
    print(f"[espec] PRP 권한 없음 — 막음 sabun={sabun or '(못 찾음)'} thread={thread_id!r}",
          flush=True)
    return {"error": NO_PRP_MESSAGE,
            "retry": "권한 문제라 인자를 바꿔도 결과는 같습니다. 다시 부르지 말고 이 문구를 "
                     "사용자에게 그대로 전하세요."}


def save_df_result(summary: dict[str, pd.DataFrame], node: str = "tool") -> str:
    """DataFrame 들을 **행 dict 목록을 통째로 만들지 않고** 저장한다. 파일은
    save_result(_to_tabs_sync(summary)) 와 같다(tests/test_result_head.py 가 비교한다).

    왜 — _to_tabs_sync 는 표 전체를 사본 두 벌(replace·where) + 행마다 dict 인 목록으로
    한꺼번에 만든다. 실측(50만 행×20열): df 356MB 위에 400MB 가 더 올라갔다. 여기서는
    RESULT_WRITE_BATCH 행씩 잘라 변환하고 바로 써서, 늘어나는 양이 한 묶음 크기로 묶인다.
    """
    frames = [(t, df) for t, df in summary.items() if df is not None and not df.empty]
    rid = str(uuid.uuid4())
    KST = timezone(timedelta(hours=9))
    ts = datetime.now(KST).strftime("%Y%m%d_%H%M%S")
    filename = f"{node}_{ts}_{rid}"
    path = RESULT_DIR / f"{filename}.json"
    tmp = path.with_name(path.name + ".tmp")
    heads = []
    with tmp.open("w", encoding="utf-8") as f:
        f.write('{"tabs": [')
        for i, (title, df) in enumerate(frames):
            if i:
                f.write(", ")
            columns = [{"field": str(c), "label": str(c)} for c in df.columns]
            f.write(_dumps({"title": title, "columns": columns})[:-1])
            f.write(', "rows": [')
            head_rows: list = []
            mask = _prp_mask_cols(df.columns)           # _to_tabs_sync 와 같은 가림
            for start in range(0, len(df), RESULT_WRITE_BATCH):
                rows = _clean_records(df.iloc[start:start + RESULT_WRITE_BATCH], mask)
                if len(head_rows) < RESULT_HEAD_ROWS:
                    head_rows.extend(rows[:RESULT_HEAD_ROWS - len(head_rows)])
                if start:
                    f.write(", ")
                f.write(_dumps(rows)[1:-1])
            f.write("]}")
            heads.append({"title": title, "columns": columns,
                          "rows": head_rows, "total_rows": int(len(df))})
        f.write("]}")
    tmp.replace(path)
    try:
        RESULT_HEAD_DIR.mkdir(exist_ok=True)
        hp = RESULT_HEAD_DIR / f"{filename}.json"
        htmp = hp.with_name(hp.name + ".tmp")
        htmp.write_text(_dumps({"tabs": heads}), encoding="utf-8")
        htmp.replace(hp)
    except Exception as e:                                        # noqa: BLE001
        print(f"[result] 앞부분 파일 저장 실패(무시) {filename}: {e!r}", flush=True)
    return filename


async def _to_tabs(summary: dict[str, pd.DataFrame]) -> list[dict]:
    # pandas 변환은 순수 동기 CPU 작업이라 결과가 크면 이벤트 루프를 오래 막는다.
    # 스레드로 offload해 동시 요청(SSE 스트림)이 멈추지 않게 한다.
    return await asyncio.to_thread(_to_tabs_sync, summary)


def _tabs_sample(tabs: list[dict], n: int = 15) -> list[dict]:
    """tabs(전체) → LLM에 넣어도 되는 크기. 표당 앞 n행만 남긴다.

    툴 반환값에 tabs를 통째로 실으면 수천 행이 컨텍스트를 다 먹어 답변이 밀려난다.
    전체 데이터는 save_result가 파일(result_id)에 남기므로, 에이전트에는 해석에
    필요한 만큼(앞 n행)과 전체 행수(row_count)만 준다 — 더 필요하면 analyze_result.

    columns는 field 이름만 남긴다(label은 field와 같은 값이라 두 벌 보낼 이유가 없다).

    ⚠️ 잘렸다는 사실을 **응답 안에서** 말해 준다
    ───────────────────────────────────────────────────────────────────────────
    row_count 만 실어도 정보로는 충분하지만, 운영에서 그걸로는 부족한 게 확인됐다:
    115행짜리 결과에서 LLM 이 앞 20행만 보고 "UCL 초과는 2건" 이라고 답했다.
    숫자는 옆에 있었는데도 잘린 줄 모른 것이다.

    지침을 시스템 컨텍스트에만 두면 정작 **답을 만드는 순간**(툴 결과를 읽을 때)
    눈에 안 띈다. 그래서 잘린 표에는 데이터 바로 옆에 경고를 붙인다.
    """
    limit = max(0, int(n))
    out: list[dict] = []
    for tab in tabs or []:
        rows = tab.get("rows") or []
        # 앞부분 파일(load_result_head)에서 온 탭은 rows 가 잘려 있고 전체 행수는
        # total_rows 에 있다.
        total = tab.get("total_rows")
        total = total if isinstance(total, int) and total >= len(rows) else len(rows)
        sample, cut = _clip_rows(rows[:limit])
        item = {
            "title":     tab.get("title"),
            "columns":   [str(c.get("field")) for c in (tab.get("columns") or [])],
            "row_count": total,
            "rows":      sample,
        }
        if total > limit:
            item["truncated"] = True
            item["warning"] = _truncation_hint(total, limit)
        if cut:
            item["cells_truncated"] = cut
            item["cell_warning"] = (f"긴 셀 {cut}개를 앞 {SAMPLE_CELL_MAX_CHARS}자만 보여 줬다. "
                                    "셀 전체 내용이 필요하면 analyze_result/execute_code 로 원본을 읽는다.")
        out.append(item)
    return out


# 표본 셀 하나의 최대 글자 수. 행 수만 줄여서는 부족했다 — 셀에 HTML·문서 원문이 통째로
# 든 표(실측: "공정 사고 LIST", 20행에 26MB)는 표본만으로 LLM 컨텍스트(input 76만 토큰)와
# 답변 저장(53MB)을 터뜨렸다. 전체 내용은 결과 파일에 그대로 있다(엑셀·analyze_result).
SAMPLE_CELL_MAX_CHARS = int(os.environ.get("QAI_SAMPLE_CELL_CHARS", "500"))


def _clip_cell(v, limit: int | None = None):
    """(값, 잘렸나). 숫자·날짜 등은 그대로, 긴 문자열(과 dict/list)만 자른다."""
    limit = SAMPLE_CELL_MAX_CHARS if limit is None else limit
    if isinstance(v, (dict, list)):
        s = json.dumps(v, ensure_ascii=False, default=str)
        if len(s) <= limit:
            return v, False
        v = s
    if isinstance(v, str) and len(v) > limit:
        return f"{v[:limit]}…(셀 {len(v):,}자 중 앞 {limit:,}자)", True
    return v, False


def _clip_rows(rows: list, limit: int | None = None) -> tuple[list, int]:
    """행들의 긴 셀을 자른 **사본**과 자른 셀 수. 원본 행은 건드리지 않는다."""
    out, cut = [], 0
    for r in rows:
        if not isinstance(r, dict):
            out.append(r)
            continue
        nr = {}
        for k, v in r.items():
            nv, c = _clip_cell(v, limit)
            nr[k] = nv
            cut += c
        out.append(nr)
    return out, cut


def _truncation_hint(total: int, limit: int) -> str:
    """잘렸을 때 **무엇을 하라고** 할지는 호출자에 따라 다르다.

    예전엔 누구에게나 "execute_code 로 스테이징된 전체 파일을 읽어라" 라고 했다.
    그건 우리 게이트웨이 안에서만 참이다 — 외부 MCP 클라이언트에는 execute_code 도
    QAI_EXECUTE_CODE_DATA 도 없다. 그래서 외부 에이전트는 없는 도구를 찾다가
    **포기하고 샘플로 답했다**(실측: "I don't have execute_code tool available").

    지금은 갈라서 말한다. 외부에는 같은 응답에 실려 나가는 download_data_url 을
    가리킨다 — 그쪽이 그 환경에서 실제로 할 수 있는 유일한 길이다.
    """
    head = (f"⚠️ 전체 {total}행 중 앞 {limit}행만 실었습니다. "
            "이 샘플로 개수를 세거나 조건에 맞는 행을 찾지 마세요 — 틀립니다. ")
    try:
        from qai_utils import mcp_caller
        if mcp_caller.is_external():
            return head + (
                "전수 계산·필터링·집계·비교가 필요하면 **이 응답의 download_data_url 을 "
                "받아서** 하세요. 사용자에게 받아 보라고 미루지 마세요:\n"
                "  curl -sL '<download_data_url>' -o qai_result.json\n"
                "  doc = json.load(open('qai_result.json', encoding='utf-8'))\n"
                "  df = pd.DataFrame(doc['tabs'][0]['rows'])"
            )
    except Exception:                                             # noqa: BLE001
        pass                    # 판정 불가 = 내부로 본다(mcp_caller 의 닫히는 기본값)
    return head + ("전수 계산·필터링·집계·비교는 execute_code 로 스테이징된 전체 파일을 "
                   "읽어서 하세요(QAI_EXECUTE_CODE_DATA 참고).")
