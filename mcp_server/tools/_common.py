from __future__ import annotations

import json
from typing import Any, Mapping, Union

from pydantic import BaseModel

from mcp_server._shared import make_ref, post_artifact, relay_progress, to_ref
from qai_utils.json_encoder import SafeEncoder as _SafeEncoder
from mcp_server.tools.artifact.reference_store import (
    append_tool_execution,
    compact_tool_response,
    load_data_refs,
)


def args_summary(args: Union[BaseModel, Mapping[str, Any]]) -> str:
    """호출 인자를 요약 문자열로 — BaseModel 이든 평범한 dict 든 받는다.

    LOT/find_sources 처럼 인자를 BaseModel(`args: LotInfoArgs`)로 감싼 툴도 있고,
    espec/SQL 처럼 파라미터를 **평평하게** 둔 툴도 있다(중첩 스키마 `{"args":{...}}`
    가 LLM 이 다루기 어렵다는 게 이전에 확인된 이유라 의도적으로 평평하다).
    양쪽 다 이 함수 하나로 요약할 수 있어야 한다.
    """
    payload = (args.model_dump(mode="json") if isinstance(args, BaseModel)
              else dict(args))
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                      default=str)[:500]


async def prepare_source_data(*, reference_id: str, source_refs: list[str] | None):
    """모든 QAI Tool에서 동일하게 사용하는 선행 결과 loader."""
    return await load_data_refs(reference_id=reference_id, data_refs=source_refs)


async def finish_tool_execution(
    *,
    reference_id: str,
    source_refs: list[str] | None,
    args: BaseModel,
    tool_name: str,
    result_id: str,
    tabs: list[dict[str, Any]],
    output_meanings: Mapping[str, str] | None = None,
    content: str | None = None,
    summary: str | None = None,
) -> str:
    meta = await append_tool_execution(
        reference_id=reference_id,
        tool_name=tool_name,
        result_id=result_id,
        tabs=tabs,
        input_summary=args_summary(args),
        output_meanings=output_meanings,
        source_refs=source_refs,
    )
    ref = make_ref(result_id)
    thread_id = reference_id.split('+')[0]
    await post_artifact(thread_id, ref, {
            "result_id": result_id,
            "content": content,
            "summary": summary,
    })

    return json.dumps(
        compact_tool_response(
            reference_id=reference_id,
            result_id=result_id,
            outputs=meta["outputs"],
            content=content,
            summary=summary,
        ),
        ensure_ascii=False, cls=_SafeEncoder,
    )
