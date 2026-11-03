"""조회 행 수 상한 — bigdataquery 로 보내기 **전에** SQL 끝에 LIMIT 을 건다.

왜 SQL 에 거나
───────────────────────────────────────────────────────────────────────────────
bigdataquery 는 결과 전체를 한 번에 DataFrame 으로 돌려준다 — 받는 쪽에서 중간에 끊거나
나눠 받을 수 없다. 실측: 질문 하나가 1,600만 행(4GB)을 두 번 받아 와 저장 단계에서
48GB 를 다 먹고 서버가 죽었다(OOM). 그래서 실행 엔진(Impala)이 상한에서 멈추게
SQL 자체에 LIMIT 을 붙인다 — DB 부하·전송량·우리 메모리가 같이 준다.

어떻게 붙이나 (바깥쪽 질의만 본다)
───────────────────────────────────────────────────────────────────────────────
    바깥쪽에 LIMIT 없음          → 끝에 `LIMIT n` 을 붙인다(ORDER BY 순서는 그대로 지켜진다)
    바깥쪽 LIMIT 이 n 이하        → 그대로 둔다
    바깥쪽 LIMIT 이 n 보다 큼     → 그 숫자만 n 으로 낮춘다(OFFSET 은 그대로)
    끝의 ; · 주석                 → 걷어 내고 붙인다

괄호 안(서브쿼리·IN (...))·문자열·주석 안의 LIMIT 은 건드리지 않는다.
상한 초과 판정은 호출부가 한다 — 상한+1 로 걸어 두고 상한보다 많이 오면 "넘었다".
"""

from __future__ import annotations

import os
import re

# 화면·분석용 조회(query_quality_data) 상한. 6열 기준 100만 행이 수백 MB — 저장 때 메모리는
# 몇 GB 까지 오른다. 더 올리려면 결과 저장 방식(행마다 dict 인 JSON)부터 바꿔야 한다.
SQL_MAX_ROWS = max(1, int(os.environ.get("QAI_SQL_MAX_ROWS", "1000000") or "1000000"))
# 이력 데이터를 그대로 받아 계산하는 조회(지금은 CPK·PPK) 상한. 통계라 **자르지 않고** 넘으면
# 오류로 돌린다(잘린 데이터로 계산하면 그럴듯한 틀린 값이 나온다).
HISTORY_SQL_MAX_ROWS = max(1, int(os.environ.get("QAI_HISTORY_SQL_MAX_ROWS", "2000000") or "2000000"))

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUM = re.compile(r"\d+")


def _skip_ws_comments(sql: str, i: int) -> int:
    n = len(sql)
    while i < n:
        if sql[i].isspace():
            i += 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            break
    return i


def _top_level_tokens(sql: str):
    """(시작, 끝, 낱말) — 괄호 깊이 0 에 있는 낱말·숫자만. 문자열·주석·괄호 안은 건너뛴다."""
    i, n, depth = 0, len(sql), 0
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
        elif sql.startswith("--", i) or sql.startswith("/*", i):
            i = _skip_ws_comments(sql, i)
        elif c in "'\"`":
            j = i + 1
            while j < n:
                if sql[j] == "\\":
                    j += 2
                    continue
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:    # '' 이스케이프
                        j += 2
                        continue
                    break
                j += 1
            i = j + 1
        elif c == "(":
            depth += 1
            i += 1
        elif c == ")":
            depth = max(0, depth - 1)
            i += 1
        else:
            m = _WORD.match(sql, i) or _NUM.match(sql, i)
            if m:
                if depth == 0:
                    yield m.start(), m.end(), m.group(0)
                i = m.end()
            else:
                i += 1


def _code_end(sql: str) -> int:
    """주석·공백을 뺀 마지막 의미 있는 글자 바로 뒤 위치(문자열 안의 -- · /* 는 주석이 아니다)."""
    i, n, end = 0, len(sql), 0
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
        elif sql.startswith("--", i) or sql.startswith("/*", i):
            i = _skip_ws_comments(sql, i)
        elif c in "'\"`":
            j = i + 1
            while j < n:
                if sql[j] == "\\":
                    j += 2
                    continue
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            i = min(n, j + 1)
            end = i
        else:
            i += 1
            end = i
    return end


def _strip_tail(sql: str) -> str:
    """끝의 공백·; ·주석을 걷어 낸다(LIMIT 을 그 뒤에 붙이면 주석 안으로 들어가거나 ; 뒤로 간다)."""
    s = sql
    while True:
        t = s[:_code_end(s)]
        t = t.rstrip(";")
        if t == s:
            return s
        s = t


def apply_row_cap(sql: str, limit: int) -> str:
    """바깥쪽 질의에 LIMIT limit 을 건다(이미 더 작으면 그대로)."""
    if not sql or limit <= 0:
        return sql
    body = _strip_tail(sql)
    toks = list(_top_level_tokens(body))
    for k in range(len(toks) - 1, -1, -1):
        s, e, w = toks[k]
        if w.upper() != "LIMIT":
            continue
        if k + 1 < len(toks) and toks[k + 1][2].isdigit():
            ns, ne, num = toks[k + 1]
            if int(num) <= limit:
                return body
            return body[:ns] + str(limit) + body[ne:]
        break           # LIMIT 뒤가 숫자가 아니다(변수 등) — 건드리지 않고 바깥에 하나 더 씌운다
    else:
        return f"{body}\nLIMIT {limit}"
    return f"SELECT * FROM (\n{body}\n) _qai_capped\nLIMIT {limit}"


# ── 잘림 기록 — 툴 코드를 고치지 않고 "이번 호출에서 잘렸다" 를 알리는 길 ─────────────
#
# 로컬 툴들은 bdq_getData(query) 를 상한 없이 부르고, 잘렸는지 따질 코드가 없다. 그래서
# bdq_getData 가 **기본 상한**으로 잘랐을 때 여기에 적어 두고, 모든 MCP 툴이 지나는
# 공통 래퍼(mcp_server/tools/__init__.py 의 _guard)가 툴이 끝날 때 읽어
#   · 툴 응답 맨 앞에 row_cap_warning 을 붙이고(외부 클라이언트·LLM 이 읽는다)
#   · 웹 대화면 답변 위에 안내 띠(notice 카드)를 띄운다(LLM 과 무관하게 항상 보인다).
# contextvar 라 호출(요청)마다 따로 쌓인다. 목록 객체를 공유하므로 툴 안에서 띄운
# 태스크·스레드에서 적어도 같은 호출의 목록에 들어간다.
import contextvars

_CAPTURE: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "qai_row_cap_events", default=None)


def begin_capture():
    """툴 호출 시작 — 이 호출의 잘림 목록을 연다. 돌려준 토큰을 end_capture 에 넘긴다."""
    return _CAPTURE.set([])


def end_capture(token) -> list[int]:
    """툴 호출 끝 — 이 호출에서 잘린 상한 값들(없으면 빈 목록)."""
    events = list(_CAPTURE.get() or [])
    try:
        _CAPTURE.reset(token)
    except Exception:                                             # noqa: BLE001
        pass
    return events


def note_capped(cap: int) -> None:
    """bdq_getData 가 기본 상한으로 잘랐을 때 부른다. 툴 호출 밖이면 아무것도 안 한다."""
    events = _CAPTURE.get()
    if events is not None:
        events.append(int(cap))


# ── 정책 기반 per-tool cap (외부 YAML 에서 관리) ───────────────────────────────
# _guard 가 툴 이름으로 row_cap_policy.get_cap() 을 조회해 contextvar 에 설정한다.
# bdq_getData 가 이 값을 읽어 cap 으로 사용한다. None 이면 기존 로직(max_rows or 1M).
_POLICY_CAP: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "qai_policy_cap", default=None,
)


def set_policy_cap(cap: int | None):
    """_guard 가 툴 호출 시작에 부른다. 돌려준 토큰을 reset_policy_cap 에 넘긴다."""
    return _POLICY_CAP.set(cap)


def reset_policy_cap(token) -> None:
    """_guard 가 툴 호출 끝에 부른다."""
    try:
        _POLICY_CAP.reset(token)
    except Exception:                                             # noqa: BLE001
        pass


def get_policy_cap() -> int | None:
    """bdq_getData 가 부른다. None 이면 정책 미적용, int 면 그 값을 cap 으로 쓴다."""
    return _POLICY_CAP.get()


def warning_text(cap: int) -> str:
    """잘렸을 때 응답·화면 띠·답변에 그대로 쓰는 문구 — 한 곳에서만 만든다. **두 줄**이다
    (화면 띠는 줄바꿈을 살려 두 줄로 보인다. AGENTS.md 도 이 두 줄을 답변 첫머리에 쓴다)."""
    return (f"조회 데이터가 {cap:,}행을 넘어 앞 {cap:,}행만 사용했습니다.\n"
            "전체가 필요하면 기간·조건을 좁히거나 집계해서 다시 조회하세요.")
