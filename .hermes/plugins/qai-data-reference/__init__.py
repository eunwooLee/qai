from __future__ import annotations

import logging
import threading
from typing import Any
import sys
import json
import os
from datetime import datetime
from pathlib import Path
import string
import secrets


logger = logging.getLogger(__name__)
_active_reference_by_session: dict[str, str] = {}
_lock = threading.RLock()


def _debug_log(event: str, **data: Any) -> None:
    hermes_home = Path(os.environ["HERMES_HOME"])
    log_dir = hermes_home / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    path = log_dir / "qai-data-reference.log"

    record = {
        "time": datetime.now().isoformat(timespec="milliseconds"),
        "event": event,
        **data,
    }

    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def create_reference_id(random_length: int = 10) -> str:
    issued_at = datetime.now().strftime("%Y%m%d_%H%M%S%f")
    alphabet = string.ascii_letters + string.digits
    random_text = "".join(secrets.choice(alphabet) for _ in range(random_length))
    return f"REF_{issued_at}_{random_text}"


def on_pre_llm_call(
    session_id: str,
    user_message: str,
    conversation_history: list,
    is_first_turn: bool,
    model: str,
    platform: str,
    **kwargs,
) -> None:

    reference_id = create_reference_id()
    reference_id = session_id + '+' + reference_id

    _debug_log(
        "PRE_LLM_ENTER",
        session_id=session_id,
        reference_id=reference_id,
        user_message=user_message,
        is_first_turn=is_first_turn,
        platform=platform,
        kwargs=kwargs,
    )

    print(reference_id)
    print(reference_id,file=sys.stderr)
    with _lock:
        _active_reference_by_session[session_id] = reference_id

    print('::==::==:: pre llm session_id', session_id, reference_id)
    print('first set session id, reference id:', session_id, reference_id)
    print('::==::==:: pre llm session_id', session_id, reference_id,file=sys.stderr)
    print('first set session id, reference id:', session_id, reference_id,file=sys.stderr)

    context = (
            "\n[QAI_REFERENCE_CONTEXT]\n"
            f"reference_id=`{reference_id}`\n"
            "현재 질문에서 호출하는 모든 qai_ Tool에 같은 reference_id를 전달하세요.\n"
            "이전 QAI Tool 결과가 필요하면 필요한 outputs[].data_ref를 "
            "source_refs에 0개 이상 전달하세요.\n"
            "선행 Tool 종류와 개수는 고정되어 있지 않습니다.\n"
            "[/QAI_REFERENCE_CONTEXT]\n"
    )


    _debug_log(
        "PRE_LLM_CONTEXT_RETURN",
        session_id=session_id,
        reference_id=reference_id,
        context=context,
    )

    return {"context": context}


def on_pre_tool_call(
    tool_name: str,
    args: dict,
    task_id: str = "",
    **kwargs: Any,
):
    #del kwargs
    if not str(tool_name).startswith("qai_"):
        return None

    supplied = str(args.get("reference_id") or "").strip()
    with _lock:
        expected = _active_reference_by_session.get(str(task_id), "")

    _debug_log(
        "PRE_TOOL",
        tool_name=tool_name,
        task_id=task_id,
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
    _debug_log("PLUGIN_REGISTER")
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
    logger.info("qai-reference plugin registered")

    _debug_log(
        "HOOKS_REGISTERED",
        hooks=["pre_llm_call", "pre_tool_call", "post_tool_call"],
    )
