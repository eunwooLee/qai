"""BigDataQuery 접속 — 로그인과 조회.

인증이 만료되면 스스로 다시 로그인한다
───────────────────────────────────────────────────────────────────────────────
예전엔 app_server 가 뜰 때 `bdq_login()` 을 **한 번만** 부르고 끝이었다. 그래서
토큰이 만료되면 그 뒤의 모든 조회가 이렇게 죽었고, 되살릴 길이 프로세스 재시작뿐이었다:

    Error: There is a problem with authentication. ...
    You have invalid token. Please login again using the login() function: HTTP Response Code : 400

운영 파드에는 셸이 없어서 배포 말고는 손쓸 방법이 없었다. 이제 조회가 저 오류로
실패하면 **한 번만** 다시 로그인하고 재시도한다.

왜 "호출마다 로그인" 이 아닌가
───────────────────────────────────────────────────────────────────────────────
`bdq.login()` 은 계정을 **표준입력으로** 받는다. 그래서 프로세스 전역인 `sys.stdin` 을
잠깐 바꿔치기하는데, 조회는 `asyncio.to_thread` 로 **동시에 여러 개** 돈다
(config.yaml: qaisql 5개, qai 10개 병렬). 호출마다 로그인하면 두 스레드가 같은
`sys.stdin` 을 서로 덮어써, 한쪽이 남의 스트림이나 이미 닫힌 스트림을 읽는다 —
간헐적으로만 터져 재현이 안 되는 종류의 버그가 된다.

그래서 (1) 평소엔 로그인하지 않고, (2) 만료를 감지했을 때만, (3) 락으로 한 번만 한다.
qai_store._run_with_retry 가 MySQL gone-away 에 하는 것과 같은 방식이다.
"""

import asyncio
import io
import os
import sys
import threading

import bigdataquery as bdq
from dotenv import load_dotenv

# 로그인 직렬화. bdq.login() 이 sys.stdin 을 건드리므로 동시에 둘이 들어가면 안 된다.
_login_lock = threading.Lock()

# 재로그인 '세대'. 동시에 5개가 만료를 감지해도 로그인은 한 번만 하게 해 준다 —
# 락을 잡고 보니 내가 본 세대와 다르면 이미 누가 새로 로그인한 것이라 그냥 나간다.
_login_seq = 0

# 이 문구들이 보이면 "토큰이 죽었다" 로 본다(실측 메시지에서 따왔다).
_AUTH_HINTS = ("invalid token", "login again", "problem with authentication")


def _looks_like_auth_error(value) -> bool:
    text = str(value or "").lower()
    return any(h in text for h in _AUTH_HINTS)


def bdq_login() -> None:
    """계정으로 로그인한다. 실패하면 예외를 그대로 올린다(부르는 쪽이 판단한다)."""
    global _login_seq
    with _login_lock:
        load_dotenv()
        account_info = io.StringIO(f'{os.getenv("KNOX_ID")}\n{os.getenv("KNOX_PASSWORD")}')
        saved = sys.stdin
        sys.stdin = account_info
        try:
            bdq.login()
        finally:
            # ⚠️ 예전 코드는 `sys.stdin = sys.stdin` 이었다 — 자기 자신을 대입하는
            #    문장이라 아무것도 되돌리지 않고, 닫힌 StringIO 가 그대로 남았다.
            #    지금은 stdin 을 읽는 곳이 없어 조용하지만, 읽는 순간 터진다.
            sys.stdin = saved if saved is not None else sys.__stdin__
            account_info.close()
        _login_seq += 1
        print("login done", flush=True)


def _relogin_if_stale(seen_seq: int) -> None:
    """만료를 감지한 스레드가 부른다. 내가 기다리는 동안 누가 이미 했으면 건너뛴다."""
    with _login_lock:
        already_done = _login_seq != seen_seq
    if already_done:
        print("[bdq] 다른 요청이 이미 재로그인함 — 건너뜀", flush=True)
        return
    print("[bdq] 인증 만료로 보임 — 다시 로그인한다", flush=True)
    bdq_login()


def _fetch(sql_query: str, convert_type: bool):
    mode_flag = os.getenv("stage", "dev")
    if mode_flag == "dev":
        return bdq.getData(sql_query, convert_type=convert_type)
    return bdq.getData(sql_query, convert_type=convert_type, user_name="fqa1")


async def bdq_getData(sql_query, convert_type=False, max_rows=None):
    """조회. 인증 만료로 실패하면 한 번만 다시 로그인하고 재시도한다.

    행 수 상한(qai_utils/row_cap.py) — SQL 에 LIMIT(상한+1) 을 걸어 보낸다.
        max_rows 생략(None)  기본 상한(QAI_SQL_MAX_ROWS). 넘으면 앞부분만 쓰고
                             **이번 툴 호출에 잘림을 기록**한다 — 공통 래퍼가 툴 응답에
                             row_cap_warning 을 붙이고 화면에 안내 띠를 띄운다.
                             (툴 코드를 고치지 않아도 잘림이 사용자에게 보인다)
        max_rows=N           호출부가 직접 정한 상한. 넘으면 앞 N행 + df.attrs["row_capped"]
                             만 남기고 기록하지 않는다 — 알리는 건 호출부 몫(SQL 툴·CPK).
        max_rows=0           상한 없음(꼭 필요할 때만).
    ⚠️ 상한이 없던 시절, 질문 하나가 1,600만 행(4GB)을 받아 서버가 OOM 으로 죽었다.

    ⚠️ 재시도는 **1회뿐**이다. 자격증명 자체가 틀린 경우 무한히 돌지 않게.
    ⚠️ 라이브러리가 오류를 예외로 던지는지 출력만 하고 None 을 주는지가 확실하지
       않아 **둘 다** 본다. None 은 인증이 아닌 이유로도 나올 수 있지만, 그때는
       재시도 한 번이 헛돌 뿐이라 손해가 재시도 1회로 묶인다.
    """
    print("Bigdataquery mode : ", os.getenv("stage", "dev"))
    from qai_utils import row_cap
    policy_cap = row_cap.get_policy_cap()
    if policy_cap is not None:
        # 정책 우선: 외부 YAML 에서 지정한 per-tool cap. max_rows 인자보다 우선.
        cap = policy_cap
        implicit = True  # 정책 cap 도 잘림 시 경고 표시 (note_capped 발화)
    else:
        implicit = max_rows is None
        cap = row_cap.SQL_MAX_ROWS if implicit else int(max_rows or 0)
    if cap > 0:
        sql_query = row_cap.apply_row_cap(sql_query, cap + 1)
    df = await _get_with_relogin(sql_query, convert_type)
    if cap > 0 and df is not None and len(df) > cap:
        # 넘친 건 마지막 1행뿐이다 — .copy() 로 통째 복사하지 않는다(100만 행이면 잠깐 두 벌).
        # 행 범위 슬라이스는 같은 메모리를 가리키는 뷰다. 뒤에서 열을 고쳐도 경고가 안 나게
        # "사본의 일부" 표시를 지운다(pandas 2. pandas 3 은 Copy-on-Write 라 원래 없다).
        df = df.iloc[:cap]
        if hasattr(df, "_is_copy"):
            df._is_copy = None
        df.attrs["row_capped"] = cap
        print(f"[bdq] 행 수 상한 {cap:,} 초과 — 앞부분만 사용"
              f"{'(기본 상한 — 툴 응답·화면에 잘림 표시)' if implicit else ''}", flush=True)
        if implicit:
            row_cap.note_capped(cap)
    return df


async def _get_with_relogin(sql_query, convert_type):
    seen_seq = _login_seq
    stale_reason = ""

    try:
        df = await asyncio.to_thread(_fetch, sql_query, convert_type)
        if df is None:
            stale_reason = "결과가 None"
    except Exception as e:                                        # noqa: BLE001
        if not _looks_like_auth_error(e):
            raise                       # 인증 문제가 아니면 그대로 올린다
        stale_reason = f"{type(e).__name__}: {e}"[:200]

    if not stale_reason:
        return df

    print(f"[bdq] 조회 실패({stale_reason}) — 재로그인 후 한 번 더 시도", flush=True)
    await asyncio.to_thread(_relogin_if_stale, seen_seq)
    return await asyncio.to_thread(_fetch, sql_query, convert_type)
