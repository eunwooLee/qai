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
    return bdq.getData(sql_query, convert_type=convert_type, user_name="f1")


async def bdq_getData(sql_query, convert_type=False, max_rows=None):
    """조회. 인증 만료로 실패하면 한 번만 다시 로그인하고 재시도한다.

    max_rows 를 주면 SQL 에 LIMIT(max_rows+1) 을 걸어 보낸다(qai_utils/row_cap.py).
    max_rows 보다 많이 오면 앞 max_rows 행만 돌려주고 `df.attrs["row_capped"] = max_rows`
    를 남긴다 — 잘렸는지는 호출부가 이 표시로 판단한다(자를지·오류로 돌릴지).

    ⚠️ 재시도는 **1회뿐**이다. 자격증명 자체가 틀린 경우 무한히 돌지 않게.
    ⚠️ 라이브러리가 오류를 예외로 던지는지 출력만 하고 None 을 주는지가 확실하지
       않아 **둘 다** 본다. None 은 인증이 아닌 이유로도 나올 수 있지만, 그때는
       재시도 한 번이 헛돌 뿐이라 손해가 재시도 1회로 묶인다.
    """
    print("Bigdataquery mode : ", os.getenv("stage", "dev"))
    if max_rows:
        from qai_utils.row_cap import apply_row_cap
        sql_query = apply_row_cap(sql_query, int(max_rows) + 1)
    df = await _get_with_relogin(sql_query, convert_type)
    if max_rows and df is not None and len(df) > int(max_rows):
        df = df.iloc[: int(max_rows)].copy()
        df.attrs["row_capped"] = int(max_rows)
        print(f"[bdq] 행 수 상한 {int(max_rows):,} 초과 — 앞부분만 사용", flush=True)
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
