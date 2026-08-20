from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from typing import Any
from datetime import datetime
from pathlib import Path
import sys

PROJECT_ROOT = (
    Path(__file__)
    .resolve()
    .parents[3]
)

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mcp_server.tools.artifact.reference_store import (
    create_reference_id,
    find_source_refs_sync,
    register_reference_context_sync,
)

logger = logging.getLogger(__name__)
_active_reference_by_session: dict[str, str] = {}
_lock = threading.RLock()


def _log_dir() -> Path:
    """로그 디렉터리. HERMES_HOME 이 없거나 못 쓰면 임시 디렉터리로 떨어진다."""
    for base in (os.getenv("HERMES_HOME"), str(PROJECT_ROOT / ".hermes"),
                 tempfile.gettempdir()):
        if not base:
            continue
        try:
            d = Path(base) / "logs"
            d.mkdir(parents=True, exist_ok=True)
            return d
        except Exception:
            continue
    return Path(tempfile.gettempdir())


def _debug_log(event: str, **data: Any) -> None:
    """진단 로그. **절대 예외를 밖으로 내보내지 않는다.**

    ⚠️ 이 함수는 on_pre_llm_call / on_pre_tool_call 에서 **판단보다 먼저** 불린다.
       여기서 예외가 나면 그 아래가 통째로 안 돈다:
         · pre_llm_call  → register_reference_context_sync 도, QAI_REFERENCE_CONTEXT
                           주입도 건너뛴다 → LLM 이 reference_id 를 지어낸다
         · pre_tool_call → block 판정을 못 해서 **검증이 통째로 사라진다**
       운영에서 실제로 이 증상이 났다(36자 UUID 가 reference_id 로 들어오고
       차단되지 않음). 원인은 os.environ["HERMES_HOME"] KeyError 또는 로그
       디렉터리 쓰기 실패로 추정된다 — 어느 쪽이든 **진단 로그가 본 기능을
       죽이는 것**이 문제다.
    """
    try:
        path = _log_dir() / "qai-data-reference.log"
        record = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "event": event,
            **data,
        }
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except Exception as e:
        # 조용히 삼키면 "왜 로그가 없지"를 추적할 수 없다 → stderr 로는 남긴다.
        print(f"[qai-data-reference] 로그 실패(무시): {e!r}", file=sys.stderr, flush=True)


def _ping(event: str, **data: Any) -> None:
    """app_server 에 살아 있음을 알린다 — **파일시스템이 갈려도 닿는 유일한 경로**.

    게이트웨이와 app_server 가 다른 컨테이너면 로그 파일도 qai_reference/ 도
    서로 안 보인다. 그러면 "플러그인이 안 떴다" 와 "떴는데 파일이 안 보인다" 를
    구분할 수 없다. HTTP 는 같은 Pod 안에서 확실히 닿는다(config.yaml 이 이미
    127.0.0.1:8001 로 MCP 를 부른다).

    실패는 전부 무시한다 — 진단이 본 기능을 막으면 안 된다(위 _debug_log 교훈).
    """
    try:
        import urllib.request

        url = os.getenv("QAI_APP_URL", "http://127.0.0.1:8001").rstrip("/")
        payload = json.dumps({"event": event, "pid": os.getpid(), **data},
                             ensure_ascii=False, default=str).encode("utf-8")
        req = urllib.request.Request(
            f"{url}/api/diag/plugin-ping", data=payload,
            headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=1.5).close()
    except Exception:
        pass


def _tool_prefixes() -> tuple[str, ...]:
    # Hermes MCP 노출명은 환경/서버명에 따라 mcp_qai_xxx 형태가 될 수 있습니다.
    #
    # ⚠️ 접두를 "mcp__qai__"(밑줄 두 개로 끝)로 두면 SQL 전용 서버가 빠집니다.
    #    서버를 qai/qaisql 둘로 나눠서 노출명이 이렇게 갈립니다:
    #        mcp__qai__quality_lot_get_lot_info     ← 잡힘
    #        mcp__qaisql__query_quality_data        ← 안 잡힘
    #    가장 오래 돌고 가장 큰 데이터를 내는 게 SQL 툴이라 여기가 빠지면
    #    검증의 의미가 절반입니다. 끝의 밑줄을 떼면 둘 다 걸립니다.
    raw = os.getenv("QAI_HERMES_TOOL_PREFIXES", "qai_,mcp_qai,mcp__qai")
    return tuple(x.strip() for x in raw.split(",") if x.strip())


def _is_qai_tool(tool_name: str) -> bool:
    name = str(tool_name or "")
    return any(name.startswith(prefix) for prefix in _tool_prefixes())


def _extract_reference_id(tool_args: dict[str, Any] | None) -> str:
    return str((tool_args or {}).get("reference_id") or "").strip()


def on_pre_llm_call(session_id: str, user_message: str, **kwargs: Any):
    """
    매 사용자 turn마다 새 reference_id만 발급/등록합니다.

    중요:
    - 같은 session의 과거 QAI reference/meta 목록을 여기서 미리 읽거나 주입하지 않습니다.
    - 일반적인 과거 대화 회상은 Hermes의 현재 conversation history / built-in memory /
      session_search에 맡깁니다.
    - 과거 QAI raw dataset이 실제로 필요한 경우에만 모델이 qai_find_sources(scope=session)를
      명시적으로 호출하도록 정책만 알려줍니다.
    """
    del kwargs
    reference_id = create_reference_id()
    reference_id = str(session_id) +"+"+ reference_id
    with _lock:
        _active_reference_by_session[str(session_id)] = reference_id

    _debug_log(
        "PRE_LLM_ENTER",
        session_id=session_id,
        reference_id=reference_id,
        user_message=user_message,
    )

    # 향후 실제 data 재사용이 필요할 때만 찾아볼 수 있도록 mapping만 저장합니다.
    # 이 함수는 과거 meta/rawdata를 읽지 않습니다.
    # 저장소 쓰기가 실패해도 컨텍스트 주입은 반드시 해야 한다 — 주입이 빠지면
    # LLM 이 reference_id 를 지어내고 그때부터 모든 연결이 끊긴다.
    try:
        register_reference_context_sync(
            reference_id=reference_id,
            session_id=str(session_id),
            user_message=user_message,
        )
        registered = True
    except Exception as e:
        registered = False
        print(f"[qai-data-reference] session index 기록 실패(계속 진행): {e!r}",
              file=sys.stderr, flush=True)

    _ping("PRE_LLM", session_id=str(session_id)[:24],
          reference_id=reference_id[:24], registered=registered)

    today = datetime.now().strftime('%Y-%m-%d')

    context =  (
        "\n[QAI_REFERENCE_CONTEXT]\n"
        f"reference_id=`{reference_id}`\n"
        "현재 사용자 질문에서 호출하는 모든 QAI Tool에 위 reference_id를 동일하게 전달하세요.\n"
        "QAI Tool 결과의 outputs[].data_ref는 후속 QAI Tool의 실제 데이터 입력 포인터입니다.\n"
        "같은 질문 안에서 후속 QAI Tool이 앞선 QAI 결과 데이터를 사용해야 하면 "
        "[QAI_AVAILABLE_SOURCES]의 현재 질문 후보 전체에서 필요한 data_ref를 source_refs에 전달하세요.\n"
        "\n[QAI_CROSS_TURN_REUSE_POLICY]\n"
        "새 질문이라고 해서 같은 session의 과거 QAI metadata를 자동 조회하지 마세요.\n"
        "이전 대화의 설명, 결론, 조건, 사용자가 말한 사실만으로 답할 수 있으면 "
        "현재 conversation history와 Hermes의 내장 기억/회상 기능을 우선 사용하세요.\n"
        "필요한 과거 대화 내용이 현재 context에 없으면 Hermes의 session_search 같은 내장 회상 기능을 먼저 사용하세요.\n"
        "qai_find_sources(scope=session)는 과거 QAI 결과의 실제 원본 데이터 행을 다시 읽어서 "
        "계산, 비교, 재분석, 재집계, 검증하거나 후속 QAI Tool의 입력으로 써야 할 때만 호출하세요.\n"
        "단순한 회상, 설명, 요약, 이전 결론 확인만을 위해 qai_find_sources(scope=session)를 호출하지 마세요.\n"
        "과거 raw QAI data가 필요하다고 판단한 경우에만 metadata 후보를 찾고, "
        "필요한 candidates[].data_ref만 source_refs에 전달하세요.\n"
        "source_refs에는 result_id가 아니라 data_ref만 전달합니다.\n"
        "[/QAI_CROSS_TURN_REUSE_POLICY]\n"
        f"오늘 날짜(최근 날짜 조회시 활용) = `{today}`\n"
        "[/QAI_REFERENCE_CONTEXT]\n"
    )

    _debug_log(
            "PRE_LLM_CONTEXT_RETURN",
            session_id=session_id,
            reference_id=reference_id,
            context=context,
    )

    return {
        "context": context
    }


def on_transform_tool_result(
    tool_name: str,
    result: str,
    arguments: dict[str, Any] | None = None,
    task_id: str | None = None,
    **kwargs: Any,
) -> str | None:
    """
    현재 질문(reference_id) 안의 QAI 결과만 누적 후보로 붙입니다.

    여기서는 scope='current'만 사용하므로 과거 질문/session metadata는 자동 주입하지 않습니다.
    cross-turn 데이터 재사용은 모델이 실제 raw data 필요성을 판단한 뒤
    qai_find_sources(scope='session')를 명시적으로 호출했을 때만 시작됩니다.
    """
    del task_id, kwargs
    if not _is_qai_tool(tool_name):
        return None

    tool_args = arguments or {}
    reference_id = _extract_reference_id(tool_args)

    # 일부 Hermes 버전/adapter에서 arguments 전달 방식이 다를 수 있어
    # raw result의 reference_id를 fallback으로 사용합니다.
    if not reference_id:
        try:
            parsed = json.loads(result)
            if isinstance(parsed, dict):
                reference_id = str(parsed.get("reference_id") or "").strip()
        except Exception:
            pass

    if not reference_id:
        return None

    try:
        candidates = find_source_refs_sync(
            reference_id=reference_id,
            scope="current",
            limit=int(os.getenv("QAI_TRANSFORM_SOURCE_LIMIT", "30")),
        )
    except Exception:
        logger.exception("failed to collect current QAI source candidates")
        return None

    if not candidates:
        return None

    lines = [
        str(result),
        "",
        "[QAI_AVAILABLE_SOURCES]",
        f"reference_id={reference_id}",
        "현재 사용자 질문에서 지금까지 생성된 사용 가능한 QAI 데이터 후보 전체:",
    ]

    for item in candidates:
        lines.append(
            "- "
            f"data_ref={item['data_ref']} | "
            f"tool={item['tool_name']} | "
            f"title={item['title']} | "
            f"meaning={item['meaning']} | "
            f"input={item['input_summary']}"
        )

    lines += [
        "",
        "다음 QAI Tool이 현재 질문에서 생성된 이전 결과를 실제 데이터 입력으로 사용하는 경우에만 "
        "위 후보 중 필요한 data_ref를 source_refs에 전달하세요.",
        "직전 Tool 결과만 선택할 필요는 없고, 서로 다른 Tool/실행의 여러 data_ref를 동시에 사용할 수 있습니다.",
        "현재 질문과 무관한 독립 Tool이면 source_refs를 생략하세요.",
        "이 목록은 현재 질문(scope=current)만 포함하며 과거 질문의 후보를 자동 노출하지 않습니다.",
        "result_id를 source_refs에 넣지 마세요.",
        "[/QAI_AVAILABLE_SOURCES]",
    ]
    return "\n".join(lines)


def on_pre_tool_call(
    tool_name: str,
    args: dict,
    task_id: str = "",
    **kwargs: Any,
):
    del task_id
    if not _is_qai_tool(tool_name):
        return None

    supplied = _extract_reference_id(args)
    hook_session_id = str(kwargs.get("session_id") or "").strip()

    expected = ""
    if hook_session_id:
        with _lock:
            expected = _active_reference_by_session.get(hook_session_id, "")

    _debug_log(
        "PRE_TOOL",
        tool_name=tool_name,
        session_id=hook_session_id,
        supplied_reference_id=supplied,
        args=args,
        kwargs_keys=list(kwargs.keys()),
        kwargs=kwargs,
    )

    if not supplied:
        message = (
            "QAI Tool 호출에 reference_id가 없습니다. "
            "현재 QAI_REFERENCE_CONTEXT의 reference_id로 같은 Tool을 다시 호출하세요."
        )
        if expected:
            message += f" 현재 reference_id는 `{expected}`입니다."
        return {"action": "block", "message": message}

    if expected and supplied != expected:
        return {
            "action": "block",
            "message": (
                f"현재 질문의 reference_id는 `{expected}`입니다. "
                f"`{expected}`로 같은 Tool을 다시 호출하세요."
            ),
        }
    return None


def register(ctx) -> None:
    # 플러그인이 **로드는 됐는지** 를 파일시스템 없이 확인하는 유일한 신호.
    _ping("REGISTER", prefixes=list(_tool_prefixes()))
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
    ctx.register_hook("transform_tool_result", on_transform_tool_result)
    logger.info("qai-data-reference plugin registered with selective cross-turn data reuse")
