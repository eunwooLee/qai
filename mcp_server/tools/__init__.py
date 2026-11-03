"""WAVE MCP 툴 — 도메인별 패키지로 나눠 관리한다.

구조
───────────────────────────────────────────────────────────────────────────────
    mcp_server/
      __init__.py        서버 조립(build_server/build_app/lifespan)
      _shared.py         공용 헬퍼(아티팩트 되쏘기, ref 생성·역추적)
      _cancel.py         정지 신호(턴 단위)
      tools/
        __init__.py      ← 여기. register_all()/register_sql() 이 도메인을 모아 등록
        common/          범용(계산기, analyze_result)     → /mcp
        quality/         품질 업무(lot/ … 하위 도메인)      → /mcp
        espec/           E-SPEC 공정흐름도                  → /mcp
        sql/             SQL 파이프라인(query_quality_data) → /mcp-sql (별도 서버)
        artifact/        reference/data_ref 저장소(툴 아님)

등록 대상이 서버 두 개로 갈린 이유는 mcp_server/__init__.py 상단 참고
(요약: Hermes 는 MCP 서버당 동시성 예산이 하나라, 느린 SQL 과 빠른 조회를
같은 서버에 두면 빠른 쪽이 느린 쪽 뒤에서 기다린다).

도메인 하나 = 패키지 하나, 규약은 `register(server)` 하나뿐이다. 파일이든 폴더든
그 함수만 있으면 되므로, 툴이 하나일 땐 모듈로 두다가 커지면 폴더로 승격하면 된다
(예: common.py → common/{calculator,analyze_result}.py).

툴 작성 규약 — 함수는 **모듈 레벨**, 등록은 파일 맨 아래
───────────────────────────────────────────────────────────────────────────────
    _DESCRIPTION = "..."                      # LLM 이 읽는다(툴 선택 근거)

    async def my_tool(arg: Annotated[...]) -> str:
        \"\"\"개발자용 구현 메모.\"\"\"
        ...

    def register(server) -> None:
        server.tool(_cancel.cancellable(my_tool), name="my_tool",
                    tags={...}, description=_DESCRIPTION)

`@server.tool` 데코레이터를 쓰지 않는 이유는 하나다 — 그 데코레이터는 server 인스턴스가
필요하고, server 는 register() 안에만 있으므로 **툴 함수가 register() 안에 갇힌다.**
그러면 모듈 밖에서 import 할 수 없어 두 가지가 막힌다:

  · 툴 → 툴 호출. 예를 들어 lot 툴이 common 의 analyze_result 를 부르려면 함수 참조가
    필요한데, 중첩돼 있으면 얻을 방법이 없다(로직을 밖으로 빼고 툴은 껍데기로 두는
    우회책은 시그니처가 두 곳에 생겨 스키마가 어긋난다 — 옛 schemas.py 문제의 재발).
  · 유닛테스트. 서버를 흉내 내 데코레이터를 가로채야 했다.

부수적으로 description 이 docstring 에서 분리돼, docstring 을 개발자용으로 쓸 수 있다
(같은 자리에 LLM 과 개발자 두 독자가 겹치지 않는다).

⚠️ 툴 → 툴 호출 시 안쪽 함수를 _cancel.cancellable 로 다시 감싸지 말 것.
   바깥 툴이 이미 감싸져 있어 정지 신호가 안쪽 await 까지 전달된다.
   반환은 JSON 문자열이므로 받는 쪽에서 json.loads 한 번 하면 된다.

툴 이름에 네임스페이스를 붙이지 않는 이유
───────────────────────────────────────────────────────────────────────────────
fastmcp 의 `mount(sub, namespace="sql")` 를 쓰면 툴 이름이 `sql_query_quality_data`
가 되고, Hermes 가 다시 `mcp__qai__` 를 붙여 **`mcp__qai__sql_query_quality_data`**
가 된다. 접두사가 3중이라 길기만 하고 LLM 입장에서 얻는 게 없다.
→ **코드는 폴더로 나누고, 툴 이름은 평평하게** 둔다(`mcp__qai__query_quality_data`).
   논리적 묶음이 필요하면 이름 대신 `tags` 로 표시한다(이름 불변, 필터링 가능).

나중에 도메인별로 **서버 자체를 분리**(예: SQL 전용 서버를 별도 배포)하고 싶어지면
그때 mount/namespace 로 올리면 된다 — 지금 구조에서 패키지만 떼면 되도록 register()
시그니처를 통일해 뒀다.

툴 예외는 **서버 장애가 아니다** — 등록 경계에서 값으로 바꾼다
───────────────────────────────────────────────────────────────────────────────
Hermes 는 툴이 던진 예외(fastmcp 가 isError 로 감싼 결과)를 **MCP 서버 실패**로
센다. 3번 연속이면 서킷브레이커가 열려 그 서버의 **모든 툴**이 차단된다:

    "MCP server 'qai' is unreachable after 3 consecutive failures.
     Auto-retry available in ~57s."

실제로 서버는 멀쩡했다(그때 app_server 로그는 `POST /mcp 200 OK`). 툴 하나의
버그가 서버 전체 장애로 승격된 것이다. 실측 사고 둘:

    line_converter.validate_process_line_match  process_ids=None → TypeError
    reference_store._build_outputs              tabs=None        → TypeError

게다가 "인자를 고쳐서 다시 부르라"는 **정상 안내조차 raise 로 하면** 같은 일이
난다 — LLM 이 안내대로 재시도하다 3회를 채운다.

사고의 뿌리는 방어가 **툴마다 제각각**이었다는 것이다. 같은 위험(tabs=None)에
espec 은 조기반환, lot 은 계약통일, sql 은 try/except 로 각자 다르게 대응했고
metro 는 아무것도 안 했다. 중앙에 답이 없으니 각자 발명했고, 하나가 빠뜨렸다.

그래서 여기서 한 겹 두른다. 툴이 무엇을 던지든 **정상 결과(JSON 문자열)** 로
바꿔 돌려주므로 Hermes 의 실패 카운터가 안 올라간다. 폭발 반경이 "그 호출 하나"
로 줄고, 등록 경로가 _register 하나뿐이라 **앞으로 추가될 툴에도 자동 적용**된다.

⚠️ 이건 버그를 **고치는** 게 아니라 **가두는** 것이다. 그래서 조용하면 안 된다:
   · traceback 전문을 stdout 에 남긴다(게이트웨이 쪽만 조용해질 뿐 우리 로그는 아니다)
   · 결과에 `"bug": true` 를 실어 "데이터가 없는 것"과 "코드가 터진 것"을 가른다.
     안 그러면 LLM 이 버그를 "그런 데이터가 없나 보다" 로 읽고 오답을 낸다.

⚠️ 취소는 삼키지 않는다. asyncio.CancelledError 는 BaseException 이라 아래
   except Exception 에 안 걸리고, ToolCancelled 는 안쪽 _cancel.cancellable 이
   이미 정상 결과로 바꾼 뒤라 여기까지 오지 않는다(순서: 가드(cancellable(fn))).
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import os
import re
import time
import traceback
from collections import OrderedDict


def _log_trapped(tool_name: str, exc: BaseException) -> None:
    """가둔 예외를 로그에 남긴다. **여기서 어떤 예외도 밖으로 안 나간다.**

    왜 한 줄로 모으나
    ───────────────────────────────────────────────────────────────────────────
    원래는 traceback.print_exc()(stderr, flush 없음) 와 요약 print(stdout,
    flush 있음)로 나뉘어 있었다. 스트림이 다르고 flush 정책이 달라
    · stderr 가 버퍼링되면 traceback 이 안 보이거나 한참 뒤에 나오고
    · 첫 줄이 인코딩으로 터지면 요약 줄까지 안 찍힌다
    실제로 "예전엔 터미널에 에러가 보였는데 지금은 안 보인다" 는 얘기가 나왔다.
    stdout 한 곳에 flush 로 모은다.

    왜 실패를 삼키나
    ───────────────────────────────────────────────────────────────────────────
    이 함수가 터지면 그 예외가 가드의 except 블록을 뚫고 나가 **가드 자체가
    무력화**된다. 로깅이 본 기능을 깨뜨리면 안 된다. 그래서 인코딩 문제(cp949
    콘솔 등)까지 대비해 ASCII 폴백을 둔다.
    """
    try:
        print(f"[MCP] ⚠️ 툴 예외를 가둠: {tool_name} — "
              f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}", flush=True)
        return
    except Exception:
        pass
    try:
        safe = f"[MCP] tool exception trapped: {tool_name} ({type(exc).__name__})"
        print(safe.encode("ascii", "replace").decode("ascii"), flush=True)
    except Exception:
        pass                            # 로그조차 못 남겨도 가드는 계속 산다


def _bug_result(tool_name: str, exc: BaseException) -> str:
    """툴이 던진 예외를 **정상 결과**로 바꾼다(서킷브레이커를 안 건드리게).

    LLM 에게 주는 메시지가 중요하다 — "결과가 없다" 로 읽히면 사용자에게 오답이
    나간다. 코드 결함임을 명시하고, 같은 인자로 재시도하지 말라고 못 박는다.
    """
    _log_trapped(tool_name, exc)
    return json.dumps({
        "error": f"{type(exc).__name__}: {exc}",
        "tool": tool_name,
        "bug": True,
        "retry": "같은 인자로 다시 호출하지 마세요. 데이터가 없는 것이 아니라 "
                 "도구 코드에 결함이 있습니다. 사용자에게 이 도구가 실패했음을 "
                 "알리고 다른 방법을 쓰거나 질문을 바꿔 주세요.",
    }, ensure_ascii=False)


def _declared_return(fn) -> str:
    """선언된 반환형 이름. "str" | "dict" | "" (모르면 빈 문자열).

    ⚠️ 애노테이션을 **문자열과 타입 객체 둘 다** 받아야 한다. 이 저장소의 툴 모듈은
       전부 `from __future__ import annotations` 를 쓰므로 런타임에는 애노테이션이
       타입이 아니라 문자열 'str' 로 남는다. 타입 객체하고만 비교하면 아래 보정이
       **통째로 죽은 코드**가 된다 — 아무 일도 안 하면서 있는 것처럼 보인다.
    """
    want = getattr(fn, "__annotations__", {}).get("return")
    name = want.strip() if isinstance(want, str) else getattr(want, "__name__", "")
    # "dict[str, Any]" / "Dict[str, Any]" 도 dict 로 본다.
    base = name.split("[", 1)[0].strip().lower()
    return base if base in ("str", "dict") else ""


def _coerce_result(fn, tool_name: str, result, *, warn: bool = True):
    """반환값을 **선언된 반환형**에 맞춘다. 안 맞으면 서버 전체가 차단된다.

    왜 필요한가 (실측 사고)
    ───────────────────────────────────────────────────────────────────────────
    아래 가드는 툴 **안에서 던진** 예외만 잡는다. 그런데 툴이 정상 반환한 뒤
    fastmcp 가 반환값을 애노테이션에서 만든 출력 스키마로 검증하는데, 여기서
    어긋나면 **가드 바깥에서** 실패한다. 그 실패는 Hermes 에게 MCP 서버 실패로
    세어지고 3번이면 서킷브레이커가 열려 그 서버의 **모든 툴**이 막힌다.

    한 줄 실수로 이렇게 된다 — 조기반환 하나만 형을 다르게 쓰는 것:

        async def get_spc_grade_item(...) -> dict:
            if 잘못된_인자:
                return json.dumps({"error": ...})   # ← str. 나머지는 dict
            ...

    본문은 늘 잘 돌다가 **인자가 틀렸을 때만** 터지니 더 늦게 발견된다.

    무엇을 맞추나
    ───────────────────────────────────────────────────────────────────────────
    이 저장소의 툴은 전부 `-> str` + json.dumps 규약이다. 하지만 다른 곳에서
    옮겨온 툴이 `-> dict` 인 경우가 있어 양쪽을 다 받는다. 선언과 반환이 어긋나면
    맞춰 주되, **조용히 넘기지 않는다** — 고쳐야 할 실수지 정상 상태가 아니다.

    ⚠️ 짐작해서 바꾸지 않는다. str↔dict 처럼 뜻이 분명한 경우만 손대고 나머지는
       그대로 둔다. 여기서 과하게 고치면 진짜 문제를 가려 버린다.
    """
    want = _declared_return(fn)

    if want == "str" and not isinstance(result, str):
        if isinstance(result, (dict, list)):
            if warn:
                _warn_mismatch(tool_name, "str", type(result).__name__)
            return json.dumps(result, ensure_ascii=False)
    elif want == "dict" and isinstance(result, str):
        try:
            parsed = json.loads(result)
        except Exception:                                         # noqa: BLE001
            return result                     # JSON 이 아니면 우리가 판단할 근거가 없다
        if isinstance(parsed, dict):
            if warn:
                _warn_mismatch(tool_name, "dict", "str")
            return parsed

    return result


def _warn_mismatch(tool_name: str, want: str, got: str) -> None:
    try:
        print(f"[MCP] ⚠️ 반환형 불일치: {tool_name} 는 {want} 를 선언했는데 {got} 를 돌려줬다. "
              f"여기서 맞춰 보내지만 **툴 코드를 고칠 것** — 선언과 반환을 같은 형으로 "
              f"통일하세요(이 저장소 규약은 `-> str` + json.dumps).", flush=True)
    except Exception:                                             # noqa: BLE001
        pass                                  # 로그가 본 기능을 깨뜨리면 안 된다


_warned: set[str] = set()


def _warn_once(key: str, message: str) -> None:
    """같은 경고를 한 번만 찍는다 — 툴 호출마다 나오면 로그가 묻힌다."""
    if key not in _warned:
        _warned.add(key)
        print(message, flush=True)


def _download_ttl() -> int:
    """다운로드 토큰 수명(초). 잘못된 값이 링크를 통째로 없애지 않게 기본으로 떨어진다."""
    try:
        return max(60, int((os.getenv("QAI_DOWNLOAD_TTL") or "3600").strip()))
    except ValueError:
        _warn_once("ttl", "[audit] ⚠️ QAI_DOWNLOAD_TTL 값이 숫자가 아니다 — 3600 을 쓴다")
        return 3600


_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")

# 신원 해석 결과 캐시 — 같은 대화에서 툴이 여러 번 불리므로 매번 조회할 필요가 없다.
_identity_cache: "OrderedDict[str, tuple]" = OrderedDict()
_IDENTITY_MAX = 500


def _identity(caller, thread_id: str) -> tuple:
    """(user_id, loginid) 를 돌려준다. 못 찾으면 (None, "").

    처음엔 여기서 조회하지 않고 thread_id 만 남긴 뒤 조회할 때 join 하려 했다.
    툴마다 SELECT 를 하나 더 때리지 않으려던 것인데, **그 판단이 틀렸다**:

      · 툴 호출은 초~분 단위라 인덱스 조회 한 번은 비용이 아니다.
      · 감사 테이블은 **그 자체로 읽혀야** 한다. DB 클라이언트로 열었을 때
        user_id 가 비어 있으면 join 을 아는 사람만 읽을 수 있는 이력이 된다.

    내부   thread_id → chat_threads 소유자(= 그 대화를 만든 로그인 계정)
    외부   MCP 토큰 이름을 loginid 로 보고 app_users 를 **찾기만** 한다.
           없으면 user_id 는 비지만 loginid 는 남는다 — 토큰 이름이 사람
           이름이면(권장) 웹 로그인과 같은 계정으로 이어진다.
    """
    key = f"{caller.kind}|{caller.name}|{thread_id}"
    hit = _identity_cache.get(key)
    if hit is not None:
        return hit

    user_id, loginid = None, ""
    try:
        if caller.kind == "external" and caller.name:
            from qai_store import get_user_by_loginid
            loginid = caller.name
            row = get_user_by_loginid(loginid)
            if row:
                user_id = str(row.get("id") or "") or None
        elif thread_id:
            from qai_store import get_thread_owner
            row = get_thread_owner(thread_id)
            if row:
                user_id = str(row.get("user_id") or "") or None
                loginid = str(row.get("loginid") or "")
    except Exception as e:                                        # noqa: BLE001
        _say(f"[audit] ⚠️ 신원 해석 실패 kind={caller.kind} thread={thread_id!r}: {e!r}",
              flush=True)
        return (None, caller.name if caller.kind == "external" else "")

    _identity_cache[key] = (user_id, loginid)
    while len(_identity_cache) > _IDENTITY_MAX:
        _identity_cache.popitem(last=False)
    return (user_id, loginid)


def _external_reference_id(caller_name: str) -> str:
    """외부 호출자용 reference_id 를 만들어 준다.

    왜 필요한가
    ───────────────────────────────────────────────────────────────────────────
    툴 5개가 `if not reference_id: return {"error": "reference_id 가 필요합니다."}`
    로 막는다. 그 가드는 **내부 사고**를 막으려고 넣은 것이다 — 값이 없으면 수십 초
    걸린 조회가 정상 수행되고 파일까지 저장되지만 카드만 조용히 사라진다.

    그런데 외부 클라이언트에는 애초에 카드가 없고, 값을 얻을 방법도 없다.
    `QAI_REFERENCE_CONTEXT` 는 우리 게이트웨이 플러그인(qai-data-reference)이
    주입하는 것이라 그쪽 에이전트에는 존재하지 않는다. 그래서 에러 메시지가
    시키는 대로 할 수가 없고, 툴이 **영영 안 돌아간다**(실측).

    툴마다 가드를 고치지 않는 이유는 이 파일이 이미 여러 번 말한 것과 같다 —
    다섯 군데를 손으로 고치면 다음에 추가되는 툴에서 또 빠진다. 등록 경로가
    하나뿐이니 여기서 채워 준다.

    왜 호출자당 **하나로 고정**하나
    ───────────────────────────────────────────────────────────────────────────
    호출마다 새로 만들면 query → analyze_result 같은 연쇄에서 앞 결과를 못 찾는다
    (find_source_refs 가 reference 단위로 뒤진다). 토큰 이름에 묶어 두면 그 클라이언트의
    호출들이 한 묶음이 되고, 이는 "토큰 이름 = 신원" 이라는 외부 스코프 원칙과도 같다.
    """
    slug = _SAFE_NAME.sub("_", caller_name or "anon")[:40]
    return f"ext-{slug}+EXT"


def _say(*args, **kwargs) -> None:
    """except 블록 안에서 쓰는 print. 로그를 찍다 터지면(cp949 콘솔의 한글 등) 그 예외가
    가드 밖으로 새어 **가드가 무력화**된다 — 로그는 못 남겨도 가드는 살아야 한다."""
    try:
        print(*args, **kwargs)
    except Exception:                                             # noqa: BLE001
        pass


def _thread_of(reference_id: str) -> str:
    """reference_id → thread_id. 플러그인이 `{session_id}+{난수}` 로 만든다.

    session_id 는 곧 FastAPI 의 thread_id 다(hermes_session_agent 가 그렇게 넘긴다).
    이걸로 감사 이력이 대화·사용자까지 이어진다.
    """
    return str(reference_id or "").split("+", 1)[0].strip()


# 호출 입력을 이력·로그에 남길 때 빼는 인자 — 상관키라 "무엇을 물었나" 와 무관하다.
_INPUT_SKIP = ("reference_id", "thread_id", "supersedes")


def _input_text(kwargs: dict) -> str:
    """무엇을 물었나 — question 인자가 있으면 그것, 없으면 나머지 인자를 짧은 JSON 으로."""
    q = kwargs.get("question")
    if isinstance(q, str) and q.strip():
        return q.strip()
    rest = {k: v for k, v in kwargs.items() if k not in _INPUT_SKIP and v not in (None, "", [], {})}
    if not rest:
        return ""
    try:
        return json.dumps(rest, ensure_ascii=False, default=str)
    except Exception:                                             # noqa: BLE001
        return str(rest)


def _attach_row_cap(out, cap: int):
    """툴 응답 **맨 앞**에 row_cap_warning 을 붙인다. 선언된 반환형(dict/str)은 그대로 둔다.

    bdq_getData 가 기본 상한으로 잘랐을 때만 온다(qai_utils/row_cap.py) — 툴 코드는
    잘렸는지 모르므로 여기서 대신 알린다. 맨 앞에 두는 이유: LLM 이 응답을 읽을 때
    가장 먼저 보게 하려고. JSON 이 아닌 문자열 응답이면 첫 줄에 붙인다.
    """
    from qai_utils.row_cap import warning_text
    msg = warning_text(cap)
    if isinstance(out, dict):
        return {"row_cap_warning": msg, **out}
    if isinstance(out, str):
        try:
            data = json.loads(out)
        except Exception:                                         # noqa: BLE001
            data = None
        if isinstance(data, dict):
            return json.dumps({"row_cap_warning": msg, **data}, ensure_ascii=False, default=str)
        return f"[row_cap_warning] {msg}\n{out}"
    return out


def _start(name: str, server: str, kwargs: dict) -> str | None:
    """호출 시작 — 로그 한 줄 + 이력에 'running' 으로 먼저 기록. **절대 안 터진다.**

    끝날 때만 남기면, 호출이 서버를 죽였을 때 누가 무엇을 물었는지 아무것도 안 남는다
    (실측: 1,600만 행 조회로 OOM — 로그에도 DB 에도 호출자가 없었다).
    """
    try:
        from qai_utils import mcp_caller
        from qai_store import start_tool_call

        reference_id = str(kwargs.get("reference_id") or "")
        thread_id = str(kwargs.get("thread_id") or "") or _thread_of(reference_id)
        caller = mcp_caller.get_caller()
        question = _input_text(kwargs)
        print(f"[MCP][시작] tool={name} server={server} caller={caller.label} "
              f"input={question[:120]!r}", flush=True)
        user_id, loginid = _identity(caller, thread_id)
        return start_tool_call(
            tool_name=name, server=server,
            caller_kind=caller.kind, caller_name=caller.name,
            user_id=user_id, loginid=loginid,
            reference_id=reference_id or None, thread_id=thread_id or None,
            question=question,
        )
    except Exception as e:                                        # noqa: BLE001
        _say(f"[audit] ⚠️ 시작 기록 실패 tool={name!r}: {e!r}", flush=True)
        return None


def _observe(name: str, server: str, kwargs: dict, result, started: float, status: str,
             call_id: str | None = None):
    """감사 이력 한 줄 + (외부 호출이면) 다운로드 링크 주입. **절대 안 터진다.**

    왜 여기인가 — `_GuardedServer` 가 모든 툴을 여기로 통과시킨다. 툴마다 손으로
    붙이면 누군가는 빠뜨린다(이 파일 위쪽의 metro 사례). 앞으로 추가될 툴도
    자동으로 포함된다.

    왜 외부에만 링크를 다나 — 내부(웹)에 달면 그 URL 이 LLM 컨텍스트로 들어가
    모델이 답변에 적는다. 화면엔 이미 카드의 다운로드 버튼이 있어서 중복이고,
    **웹 화면을 그대로 두는 것이 이번 변경의 전제**다(qai_utils/mcp_caller.py).
    """
    try:
        from qai_utils import mcp_caller
        from qai_store import create_download_token, record_tool_call

        reference_id = str(kwargs.get("reference_id") or "")
        thread_id = str(kwargs.get("thread_id") or "") or _thread_of(reference_id)
        caller = mcp_caller.get_caller()

        # 결과에서 result_id 를 꺼낸다 — "누가 어떤 데이터를 봤나" 가 감사의 핵심이다.
        payload, was_str = result, isinstance(result, str)
        if was_str:
            try:
                payload = json.loads(result)
            except Exception:                                     # noqa: BLE001
                payload = None                    # JSON 이 아닌 툴도 있다(그대로 둔다)
        result_id = ""
        if isinstance(payload, dict):
            result_id = str(payload.get("result_id") or "")

        # ── 외부 호출에만 다운로드 링크를 단다 ──────────────────────────────
        #
        # ⚠️ 여기서 빠지는 길이 넷인데 예전엔 셋이 **조용했다.** 외부 에이전트에는
        #    표 카드가 없어 링크가 데이터를 받는 유일한 통로인데, 안 와도 이유를 알
        #    방법이 없었다("붙였는데 링크를 안 준다"). 각 갈림길에 한 번씩 남긴다.
        #    설정 전체를 한 번에 보려면 /api/diag/external-link.
        if isinstance(payload, dict) and caller.kind != "external":
            # internal(웹)은 카드에 다운로드 버튼이 있으니 정상이다. unknown 만 짚는다 —
            # QAI_MCP_AUTH 를 끄면 **모든** 호출이 auth-disabled → unknown 이 되어
            # 외부 클라이언트도 링크를 못 받는다(mcp_caller.from_decision 주석).
            if caller.kind == "unknown" and result_id:
                _warn_once("caller_unknown",
                           f"[audit] ⚠️ 호출자 신원 unknown(reason={caller.reason!r}) — "
                           "다운로드 링크를 싣지 않는다. QAI_MCP_AUTH 를 껐다면 외부 "
                           "클라이언트도 링크를 못 받는다(auth-disabled 는 외부로 치지 않는다)")

        if result_id and caller.kind == "external" and isinstance(payload, dict):
            base = (os.getenv("QAI_PUBLIC_BASE_URL") or "").rstrip("/")
            try:
                from qai_utils import s3_export
                if not base:
                    # 상대 URL 을 주면 외부 에이전트가 쓸 수 없다 — 없는 것만 못하다.
                    # 조용히 빼지 않고 로그로 알린다(설정 누락의 유일한 단서).
                    _warn_once("base_url",
                               "[audit] ⚠️ QAI_PUBLIC_BASE_URL 미설정 — 다운로드 링크를 "
                               "싣지 않는다(외부 클라이언트가 쓸 수 없는 상대경로가 된다)")
                elif not s3_export.enabled():
                    # 예전엔 이 갈림길이 통째로 조용했다 — S3 설정 하나만 빠져도
                    # 링크가 사라지는데 로그가 없었다.
                    _warn_once("s3_off",
                               "[audit] ⚠️ S3 내보내기 설정이 비어 다운로드 링크를 싣지 "
                               f"않는다 — 누락: {', '.join(s3_export.missing_config())}")
                elif s3_export.enabled():
                    # xlsx 가 기본이다 — 화면 다운로드도 메일 첨부도 전부 xlsx 라
                    # 여기만 csv 로 두면 같은 결과가 경로에 따라 다른 형식으로 나간다.
                    # 게다가 표가 여러 개인 결과가 흔한데 csv 는 그걸 못 담는다
                    # (실측: 표 2개짜리 결과에서 첫 클릭이 에러로 끝났다).
                    # 표 하나짜리 대용량은 받는 쪽에서 &fmt=csv 로 고를 수 있다.
                    fmt = "xlsx"
                    raw = create_download_token(
                        result_id=result_id, fmt=fmt,
                        issued_to=caller.name, issued_via=caller.kind,
                        reference_id=reference_id or None,
                        thread_id=thread_id or None,
                        ttl_seconds=_download_ttl(),
                    )
                    # URL 을 **세 개** 준다. 토큰은 하나고 fmt 만 다르다 —
                    # 발급은 한 번뿐이고, 업로드는 실제로 받아 간 형식만 일어난다.
                    #   download_url       사람용. 클릭하면 엑셀로 받아진다.
                    #   download_data_url  Agent 용. 원본 구조 그대로(json).
                    #   download_csv_url   사람용. 사용자가 CSV 를 원할 때.
                    #                      표가 하나일 때만 받아진다 — 여럿이면 첫 표만
                    #                      나가고 나머지가 조용히 사라지므로 서버가
                    #                      "xlsx 로 요청하세요" 오류를 돌려준다
                    #                      (s3_export._write_csv).
                    # 완성된 URL 을 각각 주는 이유: "뒤에 &fmt=json 을 붙이세요" 라고
                    # 시키면 모델이 틀린다. 붙일 것 없이 그대로 쓰게 한다.
                    base_url = f"{base}/api/download?t={raw}"
                    payload["download_url"] = base_url
                    payload["download_data_url"] = f"{base_url}&fmt=json"
                    payload["download_csv_url"] = f"{base_url}&fmt=csv"
                    payload["download_format"] = fmt
                    # ⚠️ 안내를 **응답에 실어 보낸다.** 링크를 넣어 주기만 해서는
                    #    모델이 답변에 안 옮긴다(실측: 사용자가 "링크 줘" 라고 따로
                    #    물어야 나왔다). 외부 클라이언트의 프롬프트는 우리가 못
                    #    고치므로, 모델에게 닿는 유일한 자리가 툴 응답 안이다.
                    #
                    # ⚠️ curl 에 **-L 이 없으면 안 받아진다.** /api/download 는 토큰을
                    #    확인한 뒤 S3 presigned URL 로 302 를 보낸다(app_server 의
                    #    "성공 응답은 반드시 302" 주석). -L 을 빼면 302 본문만 받는다.
                    payload["download_note"] = (
                        "표는 요약만 실려 있습니다. **전체 데이터가 필요하면 직접 받아서 "
                        "분석하세요** — 사용자에게 받아 보라고 미루지 마세요.\n"
                        "  curl -sL '<download_data_url>' -o qai_result.json\n"
                        "  import json, pandas as pd\n"
                        "  doc = json.load(open('qai_result.json', encoding='utf-8'))\n"
                        "  df = pd.DataFrame(doc['tabs'][0]['rows'])   # 표가 여럿이면 tabs 를 훑어 고른다\n"
                        "(-L 은 필수입니다. 이 주소는 S3 로 302 리다이렉트됩니다.)\n"
                        "사용자에게 파일을 건네야 할 때만 download_url 을 안내하세요 "
                        "— 그쪽은 엑셀로 받아집니다. 사용자가 CSV 를 원하면 "
                        "download_csv_url 을 안내하세요(표가 하나일 때만 받아집니다 — "
                        "여럿이면 download_url 의 엑셀로)."
                    )
                    result = json.dumps(payload, ensure_ascii=False) if was_str else payload
                    record_tool_call(
                        tool_name="download.issued", server=server,
                        caller_kind=caller.kind, caller_name=caller.name,
                        loginid=caller.name, reference_id=reference_id or None,
                        thread_id=thread_id or None, result_id=result_id,
                        detail=f"fmt={fmt}",
                    )
            except Exception as e:                                # noqa: BLE001
                # 링크를 못 달아도 조회 결과는 그대로 나가야 한다.
                _say(f"[audit] ⚠️ 다운로드 링크 발급 실패 tool={name!r}: {e!r}", flush=True)

        user_id, loginid = _identity(caller, thread_id)
        record_tool_call(
            tool_name=name, server=server,
            caller_kind=caller.kind, caller_name=caller.name,
            user_id=user_id, loginid=loginid,
            reference_id=reference_id or None, thread_id=thread_id or None,
            result_id=result_id or None, status=status,
            duration_ms=int((time.monotonic() - started) * 1000),
            result_chars=len(result) if isinstance(result, str) else 0,
            call_id=call_id, question=_input_text(kwargs),
        )
    except Exception as e:                                        # noqa: BLE001
        # 감사가 툴을 죽이면 안 된다. 다만 **조용히** 죽어도 안 된다 — 이력이
        # 안 쌓이고 있는데 아무도 모르는 상태를 막으려고 로그는 남긴다.
        _say(f"[audit] ⚠️ 관측 실패 tool={name!r}: {e!r}", flush=True)
    return result


def _trim_memory_soon() -> None:
    try:
        from qai_utils.common import trim_memory_soon
        trim_memory_soon()
    except Exception:                                             # noqa: BLE001
        pass


def _call_thread(kwargs: dict) -> str:
    """이 툴 호출의 대화 ID — thread_id 인자가 있으면 그것, 없으면 reference_id 앞부분."""
    return str(kwargs.get("thread_id") or "") or _thread_of(str(kwargs.get("reference_id") or ""))


def _policy_cap_of(name: str) -> int | None:
    """row_cap_policy.yaml 의 이 툴 상한. 읽다가 실패하면(YAML 오타·검사 오류 등) None —
    기본 상한으로 돌게 하고 로그만 남긴다. 정책 파일 하나가 틀렸다고 모든 툴 호출이
    가드 밖에서 터지면 안 된다(이 조회는 툴 실행 try 밖에 있다)."""
    try:
        from qai_utils import row_cap_policy
        return row_cap_policy.get_cap(name)
    except Exception as e:                                        # noqa: BLE001
        _say(f"[MCP] ⚠️ 행 수 상한 정책 읽기 실패 — 기본 상한 사용 tool={name!r}: {e!r}", flush=True)
        return None


def _guard(fn, tool_name: str | None = None, server: str = ""):
    """툴 하나에 예외 장벽을 두른다. 동기·비동기 둘 다 받는다.

    ⚠️ 동기 분기를 빠뜨리면 qai_calculator 가 무방비가 된다(그 툴만 `def` 다).

    functools.wraps 가 __wrapped__ 를 남기므로 inspect.signature 가 원본
    시그니처를 따라가 fastmcp 의 JSON Schema 자동 생성이 그대로 동작한다
    (_cancel.cancellable 이 같은 방식으로 이미 검증됨).

    관측(_observe)도 여기서 한다 — 등록 경로가 하나뿐이라 빠뜨릴 수 없다.
    """
    name = tool_name or getattr(fn, "__name__", "?")

    # 이 툴이 reference_id 를 받는지 **등록 시점에 한 번** 본다. 안 받는 툴
    # (qai_calculator, procgroup_resolver 등)에 넣으면 TypeError 가 난다.
    # functools.wraps 가 __wrapped__ 를 남기므로 signature 는 원본을 따라간다.
    try:
        _takes_ref = "reference_id" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        _takes_ref = False

    def _fill(kwargs: dict) -> None:
        """외부 호출인데 reference_id 가 비었으면 채운다. 내부는 손대지 않는다."""
        if not _takes_ref or kwargs.get("reference_id"):
            return
        try:
            from qai_utils import mcp_caller
            caller = mcp_caller.get_caller()
            if caller.kind == "external":
                kwargs["reference_id"] = _external_reference_id(caller.name)
        except Exception as e:                                    # noqa: BLE001
            _say(f"[audit] ⚠️ reference_id 보완 실패 tool={name!r}: {e!r}", flush=True)

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def async_wrapper(*args, **kwargs):
            started, status = time.monotonic(), "ok"
            _fill(kwargs)
            # 시작 기록 — 동기 DB INSERT 라 스레드로(이벤트루프를 막지 않게).
            try:
                call_id = await asyncio.to_thread(_start, name, server, kwargs)
            except Exception:                                     # noqa: BLE001
                call_id = None
            # 이 호출에서 bigdataquery 가 기본 상한으로 잘랐는지 모은다(qai_utils/row_cap.py).
            from qai_utils import row_cap as _row_cap
            from qai_utils import common as _common
            cap_token = _row_cap.begin_capture()
            # 이 호출의 대화 ID — 결과 저장 때 PRP 권한으로 컬럼을 가릴지 정한다(common._prp_mask_cols).
            thread_token = _common.set_call_thread(_call_thread(kwargs))
            # ── 정책 기반 per-tool cap — 외부 YAML 에서 조회 ──
            policy_cap = _policy_cap_of(name)
            policy_token = (_row_cap.set_policy_cap(policy_cap)
                            if policy_cap is not None else None)
            try:
                # 반환형 보정도 try 안에서 한다 — 직렬화가 터지면(순환참조 등) 그것도
                # 가둬야 한다. 밖에서 하면 그 예외가 다시 가드를 우회한다.
                out = _coerce_result(fn, name, await fn(*args, **kwargs))
            except Exception as e:
                # ⚠️ 오류 결과도 선언된 형에 맞춰 내보낸다. str 로만 돌려주면
                #    `-> dict` 툴에서 가드 자신이 같은 반환형 불일치를 일으킨다.
                out, status = _coerce_result(fn, name, _bug_result(name, e), warn=False), "bug"
            finally:
                if policy_token is not None:
                    _row_cap.reset_policy_cap(policy_token)
                _common.reset_call_thread(thread_token)
                capped = _row_cap.end_capture(cap_token)
                # 툴이 쓰고 버린 메모리를 돌려준다(스레드, 10초에 한 번까지) — 반납이 SQL 저장
                # 뒤에만 있어서 다른 툴이 찍은 피크가 그대로 남았다(계단식 상승).
                _trim_memory_soon()
            # 잘렸으면 **꼭** 알린다 — 응답 맨 앞 경고(LLM·외부 클라이언트) + 화면 안내 띠.
            if capped:
                cap = max(capped)
                try:
                    out = _attach_row_cap(out, cap)
                    print(f"[MCP][행수상한] tool={name} 상한 {cap:,}행 초과 — 응답·화면에 잘림 표시",
                          flush=True)
                    from .._shared import post_row_cap_notice
                    ref_id = str(kwargs.get("reference_id") or "")
                    await post_row_cap_notice(str(kwargs.get("thread_id") or "") or _thread_of(ref_id),
                                              cap, name)
                except Exception as e:                            # noqa: BLE001
                    _say(f"[MCP] ⚠️ 잘림 표시 실패 tool={name!r}: {e!r}", flush=True)
            # ⚠️ to_thread 로 돌린다. _observe 는 동기 DB INSERT 를 하는데, async 툴은
            #    MCP 서버·에이전트 턴과 **같은 이벤트루프**에서 돈다 — 여기서 블로킹하면
            #    그동안 다른 툴 호출이 전부 멈춘다.
            #    contextvar(호출자 신원)는 to_thread 가 컨텍스트를 복사하므로 따라간다.
            try:
                return await asyncio.to_thread(_observe, name, server, kwargs, out, started, status,
                                               call_id)
            except Exception as e:                                # noqa: BLE001
                _say(f"[audit] ⚠️ 관측 스레드 실패 tool={name!r}: {e!r}", flush=True)
                return out
        return async_wrapper

    @functools.wraps(fn)
    def sync_wrapper(*args, **kwargs):
        started, status = time.monotonic(), "ok"
        _fill(kwargs)
        call_id = _start(name, server, kwargs)
        from qai_utils import row_cap as _row_cap
        from qai_utils import common as _common
        cap_token = _row_cap.begin_capture()
        thread_token = _common.set_call_thread(_call_thread(kwargs))
        policy_cap = _policy_cap_of(name)
        policy_token = (_row_cap.set_policy_cap(policy_cap)
                        if policy_cap is not None else None)
        try:
            out = _coerce_result(fn, name, fn(*args, **kwargs))
        except Exception as e:
            out, status = _coerce_result(fn, name, _bug_result(name, e), warn=False), "bug"
        finally:
            if policy_token is not None:
                _row_cap.reset_policy_cap(policy_token)
            _common.reset_call_thread(thread_token)
            capped = _row_cap.end_capture(cap_token)
            _trim_memory_soon()
        if capped:          # 동기 툴은 화면 띠를 못 띄운다(이벤트루프 밖) — 응답 경고만
            try:
                out = _attach_row_cap(out, max(capped))
            except Exception as e:                                # noqa: BLE001
                _say(f"[MCP] ⚠️ 잘림 표시 실패 tool={name!r}: {e!r}", flush=True)
        return _observe(name, server, kwargs, out, started, status, call_id)
    return sync_wrapper


class _GuardedServer:
    """server.tool() 로 등록되는 **모든** 툴에 _guard 를 자동으로 두른다.

    툴마다 손으로 감싸면 결국 지금과 같아진다 — 누군가는 빠뜨린다(metro 가
    그랬다). 등록 경로가 _register 하나뿐이므로 여기서 한 번 감싸면 툴 작성자가
    이 규칙을 기억할 필요가 없어진다.

    호출 형태가 두 가지라 둘 다 받는다(실측):
        server.tool(fn, name=...)      espec/lot/sql/analyze/calculator
        server.tool(name=...)(fn)      source_finder
    ⚠️ 둘 중 하나만 처리하면 나머지 형태로 등록된 툴이 조용히 무방비가 된다.
    """

    __slots__ = ("_server",)

    def __init__(self, server):
        object.__setattr__(self, "_server", server)

    @property
    def _server_name(self) -> str:
        """감사 이력에 남길 서버 구분(qai / qaisql / qairag)."""
        return str(getattr(self._server, "name", "") or "")

    def tool(self, fn=None, **kwargs):
        name = kwargs.get("name")
        sv = self._server_name
        if fn is None:
            # 데코레이터 형태 — 실제 함수는 반환된 데코레이터에 들어온다.
            decorate = self._server.tool(**kwargs)

            def _apply(func):
                return decorate(_guard(func, name, sv))
            return _apply
        return self._server.tool(_guard(fn, name, sv), **kwargs)

    # tool 외의 모든 접근은 진짜 서버로 넘긴다(add_resource, mount, _qai_path 등).
    def __getattr__(self, item):
        return getattr(self._server, item)

    def __setattr__(self, item, value):
        setattr(self._server, item, value)


def _register(server, mods) -> None:
    """도메인 하나가 실패해도 나머지는 등록한다.

    특정 체크아웃에 qai 함수가 없거나 한 모듈에 문법 오류가 나도 나머지 툴은
    살아 있어야 한다. 실패는 로그로 남긴다(조용히 사라지면 "툴이 왜 없지"를
    추적할 수 없다).

    등록은 _GuardedServer 를 통해 한다 — import 경계(아래 try/except)뿐 아니라
    **호출 경계**도 격리하기 위해서다. 둘 다 원칙은 같다: 하나가 죽어도
    나머지는 산다(모듈 상단 "툴 예외는 서버 장애가 아니다" 참고).
    """
    guarded = _GuardedServer(server)
    for mod in mods:
        try:
            mod.register(guarded)
        except Exception as e:
            print(f"[MCP] 툴 등록 실패({mod.__name__}): {e!r}", flush=True)


def register_all(server) -> None:
    """가볍고 짧은 툴을 등록한다(mcp_server.build_server 용).

    새 도메인을 추가할 때 아래 두 줄에만 이름을 넣으면 된다(자동 탐색을 쓰지 않는 이유:
    등록 순서가 툴 목록 순서라 예측 가능해야 하고, 실수로 만든 모듈이 조용히
    툴로 올라오는 일이 없어야 한다).

    ⚠️ SQL 은 여기 없다 — register_sql() 로 **별도 서버**에 등록한다.
       Hermes 는 MCP 서버당 동시성 예산을 하나 두므로, 수 분짜리 SQL 을 같은 서버에
       두면 짧은 조회들이 그 뒤에서 기다린다(mcp_server/__init__.py 상단 설명).
    """
    from . import common, espec, quality

    _register(server, (common, quality, espec))


def register_sql(server) -> None:
    """SQL 파이프라인만 등록한다(mcp_server.build_sql_server 용).

    실행시간·메모리가 나머지 툴과 자릿수가 달라 동시성 예산을 따로 받는다.
    """
    from . import sql

    _register(server, (sql,))


def register_rag(server) -> None:
    """문서 검색(RAG)만 등록한다(mcp_server.build_rag_server 용).

    사외 RAG 서버로 나가는 네트워크 호출이라, 그쪽이 느려지면 슬롯을 오래 문다.
    같은 서버에 두면 그동안 짧은 조회들이 뒤에서 기다린다 — SQL 을 뺀 것과 같은
    이유다(mcp_server/__init__.py 상단).
    """
    from . import rag

    _register(server, (rag,))
