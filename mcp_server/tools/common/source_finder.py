from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from mcp_server.tools.artifact.reference_store import find_source_refs
from ... import _cancel

TOOL_NAME = "qai_find_sources"
TOOL_TITLE = "QAI 이전 데이터 결과 찾기"


class FindSourceArgs(BaseModel):
    scope: Literal["current", "session"] = Field(
        default="current",
        description=(
            "검색 범위. current는 현재 사용자 질문(reference_id)에서 생성된 QAI 결과 metadata만 검색합니다. "
            "session은 같은 Hermes session의 이전 사용자 질문에서 생성된 QAI 결과 metadata까지 검색합니다. "
            "중요: session은 단순한 과거 대화 회상/설명/요약 용도가 아닙니다. "
            "과거 QAI 결과의 실제 원본 데이터가 후속 Tool 입력으로 꼭 필요할 때만 사용합니다."
        ),
    )
    reference_ids: list[str] = Field(
        default_factory=list,
        description=(
            "scope=session일 때 특정 과거 질문(reference_id)만 좁혀 실제 QAI dataset 후보를 찾을 때 사용합니다. "
            "비우면 같은 session의 QAI reference 전체 metadata를 검색합니다."
        ),
    )
    tool_names: list[str] = Field(
        default_factory=list,
        description="특정 QAI 내부 tool_name이 만든 dataset만 찾을 때 사용합니다. 비우면 전체 Tool을 검색합니다.",
    )
    title_contains: str | None = Field(
        default=None,
        description="결과 title에 포함되어야 하는 문자열. 실제 dataset을 좁힐 필요가 있을 때만 지정합니다.",
    )
    meaning_contains: str | None = Field(
        default=None,
        description="결과 meaning에 포함되어야 하는 문자열. 실제 dataset을 좁힐 필요가 있을 때만 지정합니다.",
    )
    input_contains: str | None = Field(
        default=None,
        description="해당 Tool 실행 input_summary에 포함되어야 하는 문자열. 과거 실행 조건을 구분할 때 사용합니다.",
    )
    limit: int = Field(default=20, ge=1, le=50)


async def source_finder_mcp(
    args: FindSourceArgs,
    reference_id: Annotated[
        str,
        Field(
            description=(
                "현재 사용자 질문 단위의 QAI reference_id입니다. "
                "QAI_REFERENCE_CONTEXT에서 제공된 값을 그대로 사용하고, "
                "현재 질문의 모든 QAI Tool에 동일하게 전달합니다."
            )
        ),
    ],
) -> str:
    candidates = await find_source_refs(
        reference_id=reference_id,
        scope=args.scope,
        reference_ids=args.reference_ids,
        tool_names=args.tool_names,
        title_contains=args.title_contains,
        meaning_contains=args.meaning_contains,
        input_contains=args.input_contains,
        limit=args.limit,
    )
    return json.dumps(
        {
            "reference_id": reference_id,
            "scope": args.scope,
            "candidates": candidates,
            "rawdata_loaded": False,
            "usage": (
                "이 결과는 metadata 후보만 반환하며 rawdata는 아직 로드하지 않았습니다. "
                "실제 과거 QAI 데이터가 현재 작업에 필요한 후보만 골라 candidates[].data_ref를 "
                "후속 QAI Tool의 source_refs에 전달하세요. "
                "단순 회상/설명만 필요했다면 후속 rawdata Tool 호출 없이 답변할 수 있습니다."
            ),
        },
        ensure_ascii=False,
    )


def register(server) -> None:
    server.tool(
        name=TOOL_NAME,
        description=(
            "QAI dataset metadata만 검색해 source_refs 후보를 찾는 도구이며 rawdata는 읽지 않습니다. "
            "scope=current는 한 질문 안에서 여러 QAI 결과를 연결할 때 사용합니다. "
            "scope=session은 과거 QAI 결과의 실제 원본 데이터 행을 다시 로드하여 계산/비교/재분석/재집계/검증하거나 "
            "후속 QAI Tool 입력으로 써야 할 때만 사용합니다. "
            "이전 대화의 내용, 결론, 설명을 기억해 답하는 목적이라면 이 Tool을 호출하지 말고 "
            "현재 conversation history, Hermes memory 또는 session_search를 우선 사용합니다."
        ),
        annotations={"title": TOOL_TITLE, "readOnlyHint": True},
    )(_cancel.cancellable(source_finder_mcp))
