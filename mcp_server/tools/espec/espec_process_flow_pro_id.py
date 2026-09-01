"""espec_process_flow_pro_id — E-SPEC 공정흐름도 조회 MCP 툴.

E-SPEC API 를 통해 제품 (PRCGROUP) 의 공정흐름도 (PCS) 데이터를 조회한다.
조회 결과는 JSON 으로 저장되고, 화면에는 카드 형태로 표시된다.

E-SPEC 호출·가공은 `_espec_utils` 가 하고, 이 파일은 **MCP 툴 계약**만 담당한다:
reference_id 선검사 → 진행표시 중계 → 결과 저장(result_id) → 카드 되쏘기(ref) →
크로스턴 등록(append_tool_execution) → 요약 반환. 계약은 quality/lot/get_lot_info.py 와 동일하다.

사내 E-SPEC API 호출부는 `_espec_utils.py` 에 둔다(이 저장소에 커밋하지 않는 모듈).
없으면 이 도메인만 등록에 실패하고 나머지 툴은 그대로 뜬다 — tools/register_all 참고.
"""
from __future__ import annotations
import asyncio
import json
from typing import Annotated, Optional

from pydantic import BaseModel, Field

from ... import _cancel
from ..._shared import post_stage
from .._common import finish_tool_execution
from ._espec_utils import (
    get_token,
    get_process_flow_data,
    convert_line_code_to_nm,
    split_line_plus_col,
    merge_split_rows,
    get_espec_line_id,
    get_layer_info,
    LINE_MAP,
)
from qai_utils.common import _to_tabs, save_result, _tabs_sample


# 기록명(reference_store meta)과 등록명(register 의 name=)이 반드시 같아야 한다 —
# 갈리면 find_source_refs(tool_names=[...]) 가 아무것도 못 찾는다(LOT 툴에서 실제로
# 겪은 버그). 이 툴은 등록명이 바뀐 적 없어 그대로 둔다.
TOOL_NAME = "espec_process_flow_pro_id"
TOOL_DISPLAY_NAME = "process_flow,pro_id"
# LLM 이 읽는 문구 — 이 툴을 고를지 판단하는 근거다.
TOOL_DESCRIPTION = (
    "E-SPEC API 를 통해 제품 (PRCGROUP) 의 공정흐름도를 조회한다. "
    "라인 ID 를 직접 지정하거나, 자동으로 라인을 찾을 수 있다. "
    "prcgroup 은 공정(process_group_name)이다 — 사용자가 공법이나 스텝만 말했다면 "
    "먼저 resolve_process_group 으로 공정을 찾아 그 값을 넣는다. "
    "공법을 그대로 넣으면 '라인 정보를 찾을 수 없습니다' 로 실패한다. "
    "수율·불량률 같은 측정 데이터는 여기 없다 — 그건 query_quality_data 를 쓴다."
)


def _shape(process_data, prcgroup, line_id: str):
    """원본 응답 → 화면에 낼 표. 동기 pandas 작업이라 호출부가 스레드로 돌린다."""
    # 라인 코드 변환
    if line_id == 'PIMS':
        process_data['LINE_COL'] = convert_line_code_to_nm(process_data, 'APPLY_LINE_IDS')
    else:
        process_data['LINE_COL'] = convert_line_code_to_nm(process_data, 'LINE_AREA_ID')

    # PIMS 라인인 경우 중복 행 병합
    col_dict = {}
    if line_id == 'PIMS':
        col_dict = {}
        split_col_list = ['UPP_STEP_ID', 'UPP_STEP_NM', 'EQP_TYPE_ID', 'PRO_TIME', 'STEP_GBN', 'DC_SPEC_ID']
        for tmp_col in split_col_list:
            process_data, col_dict[f"COL_{tmp_col}"] = split_line_plus_col(
                process_data, "LINE_COL", tmp_col
            )
        all_split_columns = [col for columns in col_dict.values() for col in columns]
        process_data = merge_split_rows(process_data, key_col="STEP_ID", line_col="LINE_COL", split_columns=all_split_columns)

    # 컬럼 정리 — PIMS 여부와 무관하게 항상 돈다.
    process_data = get_layer_info(pro_id_flow=process_data, tmp_prcgroup=prcgroup)
    process_data = process_data.rename(columns={'LAG_FLAG': 'LAG_BASE', 'LAG_BASE_TIME_MIN': 'LAG_BASE', 'LAG_BASE_MIN_TIME': 'LAG_BASE'})
    process_data = process_data.rename(columns={'LAYER_NAME': 'LAYER'})

    if line_id == 'PIMS':
        col_idx = ((['LINE_COL', 'STEP_ID', 'PARENT_STEP', 'STEP_NM', 'STEP_NM_ENG', 'STEP_NM_B2B'] + col_dict[
            'COL_UPP_STEP_ID'] + ['PPID'] + col_dict['COL_UPP_STEP_NM'] + col_dict['COL_EQP_TYPE_ID']
                    + ['DELAY_TYPE', 'DELAY_START_STEP', 'ALPS_LIMIT_MIN', 'SCRAP_LIMIT_MIN', 'N2_DELAY_TIME_MIN',
                    'N2_LIMIT_TIME_MIN', 'LAG_TIME_MIN', 'LAG_BASE', 'REWORK_TYPE', 'PARTIAL_REWORK_TYPE'])
                + col_dict['COL_PRO_TIME'] + col_dict['COL_STEP_GBN'] + ['UNIT_PRO_ID', 'LAYER'] + col_dict[
                    'COL_DC_SPEC_ID'] + ['DC_FLAG', 'RETICLE_YN', 'MATERIAL_INFO', 'ON_FLAG', 'OFF_FLAG', 'RPT_DOC_ID'])
    else:
        col_idx = ['STEP_ID', 'STEP_NM', 'STEP_NM_ENG', 'STEP_NM_B2B', 'UPP_STEP_ID', 'UPP_STEP_NM', 'PPID',
                   'EQP_TYPE_ID', 'DELAY_TYPE', 'DELAY_START_STEP', 'ALPS_LIMIT_MIN', 'SCRAP_LIMIT_MIN', 'N2_DELAY_TIME_MIN',
                   'N2_LIMIT_TIME_MIN', 'LAG_TIME_MIN', 'LAG_BASE',
                   'REWORK_TYPE', 'PARTIAL_REWORK_TYPE', 'PRO_TIME', 'STEP_GBN', 'UNIT_PRO_ID', 'LAYER',
                   'DC_SPEC_ID',
                   'DC_FLAG', 'RETICLE_YN', 'AUTO_SEND', 'RPT_DOC_ID']

    process_data = process_data[col_idx]

    return process_data


class ProcessFlowArgs(BaseModel):
    # ⚠️ prcgroup 은 항상 있어야 하는 필수값이다 — Field(None, ...) 로 두면
    # str 타입인데 None 기본값을 허용해 생략 가능해진다. required 로 되돌린다.
    prcgroup: str = Field(
        ...,
        description=(
            "제품/공정 ID(PRCGROUP = process_group_name). 공법(process_id)이나 스텝(step_seq)이 "
            "아니다 — 공법·스텝만 안다면 resolve_process_group 으로 먼저 공정을 찾아 그 값을 넣는다."
        ),
    )
    line_id: Optional[str] = Field(
        None, description="라인 ID. None 이면 자동으로 라인 탐색(시간 소요)."
    )


async def espec_process_flow_pro_id_service(
    args: ProcessFlowArgs, thread_id: str = ""
) -> dict:
    """E-SPEC 을 조회해 저장까지 한다.

    ⚠️ 모든 반환 경로가 dict 여야 한다 — 호출부(espec_process_flow_pro_id_mcp)가
    result.get(...) 으로 읽으므로, 에러 경로가 문자열을 돌려주면 곧장
    'str' object has no attribute 'get' 로 죽는다(get_lot_info_mcp 에서 겪은 것과
    같은 버그 패턴).
    """
    line_id = args.line_id
    prcgroup = args.prcgroup

    try:
        # 로그인
        await post_stage(thread_id, "espec_login")
        token, domain_url = await asyncio.to_thread(get_token, "prod")

        # 라인 ID 자동 탐색 — line_id 가 이미 있으면 이 블록 전체를 건너뛴다.
        # (사용자가 라인을 지정했는데도 무조건 재탐색으로 덮어쓰면, 재탐색이
        #  실패하는 제품에서 지정해도 매번 같은 에러가 난다.)
        if not line_id:
            line_id, doc_id = await asyncio.to_thread(get_espec_line_id, prcgroup, "PCS")
            print(f"\n[1] 공정흐름도 데이터 조회 (Line: {line_id}, Product: {prcgroup})")

            if not line_id:
                return {
                    "error": f"제품 {prcgroup} 에 대한 라인 정보를 찾을 수 없습니다.",
                    "prcgroup": prcgroup,
                }

        # 공정흐름도 조회
        process_data = await asyncio.to_thread(
            get_process_flow_data, token, domain_url, line_id, prcgroup, object="pro_id"
        )

        if len(process_data) == 0:
            return {
                "error": f"제품 {prcgroup}, 라인 {line_id} 에 대한 데이터가 없습니다.",
                "prcgroup": prcgroup,
                "line_id": line_id,
            }

        process_data = await asyncio.to_thread(_shape, process_data, prcgroup, line_id)

    except Exception as e:
        return {"error": str(e), "prcgroup": prcgroup, "line_id": line_id}

    # 결과 요약
    title = f"{prcgroup} 공정흐름도"

    tabs = await _to_tabs({title: process_data})
    result_id = save_result(tabs, node="espec")  # node 는 도메인 이름으로(진단 도구가 이 접두로 분류한다)
    message = f"""**{title} 추출 완료** eSPEC API 활용 - 공정흐름도(공정단위)"""

    return {
        "content": message,
        "tabs": tabs,
        "result_id": result_id,
        "prcgroup": prcgroup,
        "line_id": line_id,   # ← _mcp 가 실제 사용된 라인을 알아야 하므로 같이 돌려준다
        "summary": _tabs_sample(tabs, 20),
    }


async def espec_process_flow_pro_id_mcp(
    args: ProcessFlowArgs,
    reference_id: Annotated[
        str,
        Field(
            description=(
                "현재 사용자 질문 단위의 QAI reference_id입니다. "
                "QAI_REFERENCE_CONTEXT에서 제공된 값을 그대로 사용하고, "
                "현재 질문의 모든 QAI Tool에 동일하게 전달합니다."
            )
        ),
    ] = "",   # ← 기본값 추가. 없으면 fastmcp 스키마 검증이 우리 안내 메시지보다
              #   먼저 막아서, 아래 if not reference_id: 가 도달 불가능한 코드가 된다.
    source_refs: Annotated[
        list[str] | None,
        Field(
            description=(
                "현재 Tool이 사용할 이전 QAI Tool 결과의 data_ref 목록입니다. "
                "현재 Tool이 이전 QAI Tool의 결과를 분석, 비교, 가공, 집계하거나 이어서 처리하는 경우 반드시 전달해야 합니다. "
                "값은 이전 QAI Tool 응답의 outputs[].data_ref를 그대로 사용합니다. "
                "필요한 이전 결과가 여러 개이면 여러 data_ref를 모두 전달합니다. "
                "이전 결과가 전혀 필요 없는 독립 실행일 때만 생략합니다. "
            )
        ),
    ] = None,
) -> str:
    """E-SPEC 공정흐름도를 조회해 저장하고 카드 재료를 되쏜다.

    진행 단계는 post_stage 로 직접 띄운다. SQL 툴처럼 진행 큐를 두지 않는 이유는
    단계를 아는 쪽(이 함수)이 thread_id 도 쥐고 있어서다 — 큐는 그 둘이 떨어져
    있을 때 필요한 이음매다(_shared.relay_progress 참고).

    thread_id 는 reference_id 에서 유도한다(`{session_id}+REF_...` 의 앞부분).

    모듈 레벨 함수라 다른 툴이 import 해 부를 수 있다(반환은 JSON 문자열).
    그때 _cancel.cancellable 로 다시 감싸지 말 것 — 바깥 툴이 이미 감싸져 있다.
    """
    if not reference_id:
        return json.dumps({
            "error": "reference_id 가 필요합니다.",
            "retry": "QAI_REFERENCE_CONTEXT 의 reference_id 값을 그대로 넣어 "
                     "이 도구를 다시 호출하세요. 조회는 아직 실행되지 않았습니다.",
        }, ensure_ascii=False)
    thread_id = reference_id.split("+")[0]

    result = await espec_process_flow_pro_id_service(args, thread_id)
    result_id = result.get("result_id")
    tabs = result.get("tabs")

    # 실패/0행이면 크로스턴에 등록하지 않는다 — result_id=None 인 항목이 쌓이면
    # 뒤이은 툴이 source_refs 로 집어갈 수 있는 빈 data_ref 가 생긴다. 또한
    # finish_tool_execution 은 tabs 를 enumerate() 하므로 None 이면 그 자리에서 죽는다.
    if not result_id or not tabs:
        return json.dumps({
            "reference_id": reference_id,
            "result_id": result_id,
            "content": result.get("error") or result.get("content") or "조회된 표가 없습니다.",
        }, ensure_ascii=False)

    # output_meanings 의 키는 탭 "제목"과 정확히 일치해야 한다(_build_outputs 가
    # meanings.get(title) 로 찾는다). tabs 자체에서 만든다.
    output_meanings = {
        str(t.get("title", "")): str(t.get("title", "")) for t in tabs
    }

    return await finish_tool_execution(
        reference_id=reference_id,
        source_refs=source_refs,
        args=args,
        tool_name=TOOL_NAME,
        result_id=result_id,
        tabs=tabs,
        output_meanings=output_meanings,
        content=result.get("content"),
        summary=result.get("summary"),
    )


def register(server) -> None:
    server.tool(
        _cancel.cancellable(espec_process_flow_pro_id_mcp),   # 정지 지원(등록 전에 감싼다)
        name=TOOL_NAME,
        tags={"espec", "process_flow"},
        description=TOOL_DESCRIPTION,
        annotations={
            "title": TOOL_DISPLAY_NAME,
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    )
