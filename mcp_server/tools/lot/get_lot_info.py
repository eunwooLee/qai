"""get_lot_info — ROOT LOT ID 로 LOT 정보 테이블들을 조회한다.

기존 qai_tools.get_lot_info(@tool)를 그대로 재사용한다 — 로직을 중복 구현하지 않는다.

⚠️ 그 함수는 **동기인데 내부에서 asyncio.run(_to_tabs(...))** 를 호출한다.
   이벤트 루프 안에서 그냥 부르면 "asyncio.run() cannot be called from a running
   event loop" 로 터지므로, **별도 스레드**(도는 루프가 없는 곳)에서 실행한다.
   LangChain 의 ainvoke 를 쓰면 안 되는 이유도 같다(같은 루프에서 실행됨).

반환 계약(qai_tools.get_lot_info):
    {"content": "...", "result_id": "tool_...", "summary": [{"title","row_count"}, ...]}
    실패 시 result_id 가 None.
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, List, Optional

from pydantic import Field

from ... import _cancel
from ..._shared import has_table, make_ref, post_artifact

# LLM 이 읽는 문구 — 이 툴을 고를지 판단하는 근거다(아래 함수 docstring 은 개발자용).
_DESCRIPTION = (
    "ROOT LOT ID 로 그 LOT 의 정보 테이블들을 조회한다. "
    "특정 LOT 의 이력·속성을 묻는 질문에 쓴다(예: 'LOT ABC123 정보 보여줘'). "
    "표는 화면에 카드로 렌더되므로 반환값에는 요약과 손잡이(ref)만 담긴다 — "
    "조회한 표를 더 파고들 때는 그 ref 를 analyze_result 에 넘긴다. "
    "LOT ID 가 아니라 조건(기간·라인·불량률 등)으로 찾는 질문에는 "
    "query_quality_data 를 쓴다."
)


async def get_lot_info(
    input_root_lot_id: Annotated[
        str, Field(description="조회할 ROOT LOT ID.")
    ],
    call_table_list: Annotated[
        Optional[List[str]],
        Field(description="조회할 테이블 목록. 비우면 기본 테이블 전체."),
    ] = None,
    thread_id: Annotated[
        Optional[str],
        Field(description="현재 대화 ID. 시스템 프롬프트에서 안내된 값을 그대로 넣는다. "
                          "이 값이 있어야 결과 표가 화면에 표시된다."),
    ] = None,
) -> str:
    """qai_tools.get_lot_info(@tool)의 원 함수를 스레드에서 돌리고 카드 재료를 되쏜다.

    모듈 레벨 함수라 다른 툴이 import 해 부를 수 있다(반환은 JSON 문자열).
    그때 _cancel.cancellable 로 다시 감싸지 말 것 — 바깥 툴이 이미 감싸져 있다.
    """
    # thread_id 없이는 조회해봐야 결과가 화면에 못 뜬다 — 돌리기 전에 되돌린다.
    # (관대하게 넘기면 수십 초짜리 조회가 정상 수행되고 파일까지 저장되는데
    #  카드만 조용히 사라져서 원인 추적이 어렵다. SQL 툴에서 실제로 겪은 사고다.)
    if not thread_id:
        return json.dumps({
            "error": "thread_id 가 필요합니다.",
            "retry": "시스템 프롬프트의 '현재 대화 ID' 값을 thread_id 에 그대로 "
                     "넣어 이 도구를 다시 호출하세요. 조회는 아직 실행되지 않았습니다.",
        }, ensure_ascii=False)

    try:
        from qai_tools.get_lot_info import get_lot_info as _lc_tool
    except Exception as e:
        return json.dumps({"error": f"get_lot_info 를 불러올 수 없습니다: {e}"},
                          ensure_ascii=False)

    args = {"input_root_lot_id": input_root_lot_id,
            "call_table_list": list(call_table_list or [])}
    # LangChain @tool 의 원 함수(.func). 내부 asyncio.run 때문에 반드시 스레드에서.
    fn = getattr(_lc_tool, "func", None) or _lc_tool
    try:
        raw = await asyncio.to_thread(lambda: fn(**args))
    except Exception as e:
        return json.dumps({"error": str(e), "thread_id": thread_id}, ensure_ascii=False)

    data = json.loads(raw) if isinstance(raw, str) else (raw or {})
    if not isinstance(data, dict):
        data = {"content": str(data)}

    result_id = data.get("result_id")
    summary = data.get("summary") or []
    rows = sum(int(s.get("row_count") or 0) for s in summary if isinstance(s, dict))
    title = f"LOT {input_root_lot_id}"

    # 표가 없으면 카드를 만들지 않는다 — 껍데기 카드가 남으면 답으로 오해한다.
    if has_table(result_id):
        ref = make_ref(result_id)
        await post_artifact(thread_id, ref, {
            "result_id": result_id, "title": title, "rows": rows,
        })
        print(f"[MCP][lot] 카드 등록 ref={ref} rows={rows} lot={input_root_lot_id!r}",
              flush=True)
        return json.dumps({
            "thread_id": thread_id,
            # ref/title/rows: 결과가 여러 개일 때 에이전트가 어느 것인지 고르는 근거이자
            # analyze_result 로 이어가는 손잡이.
            "ref": ref, "title": title, "rows": rows,
            "result_id": result_id,
            "content": data.get("content"),
            "summary": summary,
        }, ensure_ascii=False, default=str)

    print(f"[MCP][lot] 카드 생략 result_id={result_id!r} lot={input_root_lot_id!r}",
          flush=True)
    return json.dumps({
        "thread_id": thread_id,
        "content": data.get("content") or "조회된 표가 없습니다.",
    }, ensure_ascii=False, default=str)


def register(server) -> None:
    server.tool(
        _cancel.cancellable(get_lot_info),
        name="get_lot_info",
        tags={"lot", "quality"},
        description=_DESCRIPTION,
    )
