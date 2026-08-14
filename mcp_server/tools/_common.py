from __future__ import annotations

import json
from typing import Any, Mapping

from pydantic import BaseModel

from mcp_server._shared import make_ref, post_artifact, relay_progress, to_ref
from qai_utils.json_encoder import SafeEncoder as _SafeEncoder
from mcp_server.tools.artifact.reference_store import (
    append_tool_execution,
    compact_tool_response,
    load_data_refs,
)


def args_summary(args: BaseModel) -> str:
    return json.dumps(
        args.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )[:500]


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
