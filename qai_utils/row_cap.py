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
