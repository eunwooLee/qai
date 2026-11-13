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


async def prepare_source_data(
    *,
    reference_id: str,
    source_refs: list[str] | None,
    consumer_tool_name: str | None = None,
):
    """모든 WAVE Tool에서 동일하게 사용하는 선행 결과 loader.

    consumer_tool_name 을 주면 D16 로드 예외 정책(row_cap_policy.yaml
    result_load_exceptions)이 적용된다 — 예외 소비자 툴은 소스 툴의 row_cap 값을
    로드 상한으로 쓴다("조회가 됐으면 로드도 된다").
    """
    return await load_data_refs(
        reference_id=reference_id,
        data_refs=source_refs,
        consumer_tool_name=consumer_tool_name,
    )


async def finish_tool_execution(
    *,
    reference_id: str,
    source_refs: list[str] | None,
    args: BaseModel,
    tool_name: str,
    result_id: str | None,
    tabs: list[dict[str, Any]] | None,
    output_meanings: Mapping[str, str] | None = None,
    content: str | None = None,
    summary: str | None = None,
) -> str:
    # 서비스 단계의 인자 검증/조회 실패는 보통 {"error": ...}와 함께
    # result_id/tabs 없이 돌아온다. 이 상태를 정상 결과처럼 reference_store에
    # 넘기면 _build_outputs가 enumerate(None)에서 TypeError를 내고, FastMCP 요청
    # 자체가 실패해 Hermes가 MCP 연결 장애로 오인할 수 있다.
    #
    # 실패 결과는 카드/크로스턴 reference에 등록하지 않고 Tool 결과 JSON으로
    # 정상 반환한다. 개별 Tool의 누락된 방어 코드가 있어도 transport까지
    # 예외가 번지지 않게 하는 공통 안전망이다.
    if not result_id or not tabs:
        missing = []
        if not result_id:
            missing.append("result_id")
        if not tabs:
            missing.append("tabs")
        detail = f"Tool 결과에 {', '.join(missing)}가 없어 결과 등록을 생략했습니다."
        print(f"[MCP][artifact] 결과 등록 생략 tool={tool_name!r} "
              f"missing={missing} reference_id={reference_id!r}", flush=True)
        return json.dumps(
            {
                "reference_id": reference_id,
                "result_id": result_id,
                "error": detail,
                "content": content,
                "summary": summary,
            },
            ensure_ascii=False,
            cls=_SafeEncoder,
        )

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
