"""espec_process_flow_pro_id — 제품(PRCGROUP)의 공정흐름도(PCS)를 표 카드로 띄운다.

E-SPEC 호출·가공은 `_espec_utils` 가 하고, 이 파일은 **MCP 툴 계약**만 담당한다:
reference_id 선검사 → 진행표시 중계 → 결과 저장(result_id) → 카드 되쏘기(ref) →
크로스턴 등록(append_tool_execution) → 요약 반환. 계약은 quality/lot/get_lot_info.py 와 동일하다.

반환값에 표를 싣지 않는 이유
───────────────────────────────────────────────────────────────────────────────
공정흐름도는 수백 행이라 컨텍스트에 그대로 넣으면 답변이 밀려난다. 표는 파일로
저장(save_result)해 화면 카드로 렌더하고, 에이전트에겐 요약과 손잡이(ref)만 준다.
그 ref 를 analyze_result 에 넘기면 컬럼·행수·샘플을 다시 열어볼 수 있다
(analyze_result 는 result_id 만 있으면 도메인을 안 가린다).

블로킹 호출은 전부 스레드로
───────────────────────────────────────────────────────────────────────────────
get_token/get_process_flow_data 는 동기 HTTP 이고 pandas 가공도 동기 CPU 다. async
함수 안에서 그냥 부르면 이벤트 루프가 막혀 **다른 대화의 SSE 스트림까지 멈춘다.**
전부 asyncio.to_thread 로 넘긴다(lot/get_lot_info.py 와 같은 이유).
정지(@cancellable)가 걸리는 지점도 이 await 들이다.
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Optional

from pydantic import Field

from ... import _cancel
from ..._shared import has_table, make_ref, post_artifact, post_stage
from .._common import args_summary
from ..artifact.reference_store import append_tool_execution
from ._espec_utils import (
    convert_line_code_to_nm,
    get_process_flow_data,
    get_token,
    merge_split_rows,
    split_line_plus_col,
)

# 기록명(reference_store meta)과 등록명(register 의 name=)이 반드시 같아야 한다 —
# 갈리면 find_source_refs(tool_names=[...]) 가 아무것도 못 찾는다(LOT 툴에서 실제로
# 겪은 버그). 이 툴은 등록명이 바뀐 적 없어 그대로 둔다.
TOOL_NAME = "espec_process_flow_pro_id"

# LLM 이 읽는 문구 — 이 툴을 고를지 판단하는 근거다(아래 함수 docstring 은 개발자용).
_DESCRIPTION = (
    "제품(PRCGROUP)의 공정흐름도(PCS)를 E-SPEC 에서 조회한다. "
    "'LN03GAPM 공정흐름도 보여줘' 처럼 특정 제품의 공정 순서·설비·PPID 를 묻는 질문에 쓴다. "
    "라인(line_id)을 알면 넣고, 모르면 비워 둔다(자동으로 찾지만 그만큼 느리다). "
    "표는 화면에 카드로 렌더되므로 반환값에는 요약과 손잡이(ref)만 담긴다 — "
    "조회한 표를 더 파고들 때는 그 ref 를 analyze_result 에 넘긴다. "
    "수율·불량률 같은 측정 데이터는 여기 없다 — 그건 query_quality_data 를 쓴다."
)

# line_id 를 안 줬을 때 순서대로 두드려 볼 라인. 먼저 데이터가 나오는 라인을 채택한다.
# ⚠️ 여기에 'PIMS' 가 없으면 아래 PIMS 병합 분기는 **자동탐색 경로에서 절대 안 탄다**
#    (원본 코드도 후보가 PS/KK 였다). 자동탐색에서도 PIMS 를 잡아야 하면 추가할 것.
_LINE_CANDIDATES = ("PS", "KK")

# PIMS 는 한 STEP 이 라인별로 여러 행에 흩어져 온다 → 라인별 컬럼으로 펼친 뒤 행을 병합한다.
_SPLIT_COLS = ("UPP_STEP_ID", "UPP_STEP_NM", "EQP_TYPE_ID",
               "PRO_TIME", "STEP_GBN", "DC_SPEC_ID")
# 그중 표에 실제로 내보낼 것. 나머지는 병합 계산에만 쓰고 버린다(컬럼 수를 줄인다).
_SHOWN_SPLIT_COLS = ("UPP_STEP_ID", "UPP_STEP_NM", "EQP_TYPE_ID")

_BASE_COLS = ("LINE_COL", "STEP_ID", "STEP_NM", "STEP_NM_ENG",
              "PPID", "UNIT_PRO_ID", "LAYER_ID")


def _shape(df, line_id: str):
    """원본 응답 → 화면에 낼 표. 동기 pandas 작업이라 호출부가 스레드로 돌린다."""
    src = "APPLY_LINE_IDS" if line_id == "PIMS" else "LINE_AREA_ID"
    df["LINE_COL"] = convert_line_code_to_nm(df, src)

    shown_split: list[str] = []
    if line_id == "PIMS":
        made: dict[str, list[str]] = {}
        for col in _SPLIT_COLS:
            df, made[col] = split_line_plus_col(df, "LINE_COL", col)
        df = merge_split_rows(
            df, key_col="STEP_ID", line_col="LINE_COL",
            split_columns=[c for cols in made.values() for c in cols],
        )
        for col in _SHOWN_SPLIT_COLS:
            shown_split.extend(made.get(col, []))

    cols = [c for c in (*_BASE_COLS, *shown_split) if c in df.columns]
    return df[cols]


async def espec_process_flow_pro_id(
    prcgroup: Annotated[
        str, Field(description="제품 ID(PRCGROUP).")
    ],
    line_id: Annotated[
        Optional[str],
        Field(description="라인 ID. 비우면 자동으로 라인을 탐색한다(시간이 더 걸린다)."),
    ] = None,
    reference_id: Annotated[
        str,
        Field(
            description=(
                "현재 사용자 질문 단위의 QAI reference_id입니다. "
                "QAI_REFERENCE_CONTEXT에서 제공된 값을 그대로 사용하고, "
                "현재 질문의 모든 QAI Tool에 동일하게 전달합니다."
            )
        ),
    ] = "",
) -> str:
    """E-SPEC 공정흐름도를 조회해 저장하고 카드 재료를 되쏜다.

    진행 단계는 post_stage 로 직접 띄운다. SQL 툴처럼 진행 큐를 두지 않는 이유는
    단계를 아는 쪽(이 함수)이 thread_id 도 쥐고 있어서다 — 큐는 그 둘이 떨어져
    있을 때 필요한 이음매다(_shared.relay_progress 참고).

    thread_id 는 reference_id 에서 유도한다(`{session_id}+REF_...` 의 앞부분).
    예전엔 thread_id 를 별도 파라미터로 받았는데, reference_id 하나로 카드
    렌더링(post_artifact)과 크로스턴 재사용 등록(append_tool_execution)을 동시에
    지원하려면 reference_id 가 필수이므로 중복을 없앴다(get_lot_info_mcp 와 동일 규칙).

    ⚠️ reference_id 기본값이 ""(빈 문자열)인 이유는 필수 인자로 두되 pydantic
    이 자동으로 낼 스키마 검증 에러 대신 **우리 문구로** 안내하기 위해서다 —
    아래 첫 줄에서 즉시 검사한다.

    모듈 레벨 함수라 다른 툴이 import 해 부를 수 있다(반환은 JSON 문자열).
    그때 _cancel.cancellable 로 다시 감싸지 말 것 — 바깥 툴이 이미 감싸져 있다.
    """
    # reference_id 없이는 카드도 크로스턴 등록도 못 한다 — 돌리기 전에 되돌린다.
    # (관대하게 넘기면 조회는 정상 수행되고 파일까지 저장되는데 카드만 조용히
    #  사라져서 원인 추적이 어렵다. SQL 툴에서 실제로 겪은 사고다.)
    if not reference_id:
        return json.dumps({
            "error": "reference_id 가 필요합니다.",
            "retry": "QAI_REFERENCE_CONTEXT 의 reference_id 값을 그대로 넣어 "
                     "이 도구를 다시 호출하세요. 조회는 아직 실행되지 않았습니다.",
        }, ensure_ascii=False)
    thread_id = reference_id.split("+")[0]

    try:
        await post_stage(thread_id, "espec_login")
        token, domain_url = await asyncio.to_thread(get_token, "prod")

        if line_id:
            await post_stage(thread_id, "espec_fetch")
            df = await asyncio.to_thread(
                get_process_flow_data, token, domain_url, line_id, prcgroup,
                object="pro_id",
            )
        else:
            # 자동 탐색 — 본 조회와 **같은 조건**으로 두드리고, 나온 결과를 그대로 쓴다
            # (원본은 object 없이 존재만 확인하고 다시 조회해서, 탐색은 성공했는데
            #  본 조회가 0행이 되는 경우가 있었고 API 도 두 번 맞았다).
            await post_stage(thread_id, "espec_line_scan")
            df = None
            for candidate in _LINE_CANDIDATES:
                probe = await asyncio.to_thread(
                    get_process_flow_data, token, domain_url, candidate, prcgroup,
                    object="pro_id",
                )
                if probe is not None and len(probe) > 0:
                    line_id, df = candidate, probe
                    break
            if df is None:
                return json.dumps({
                    "error": f"제품 {prcgroup} 의 공정흐름도를 가진 라인을 찾지 못했습니다.",
                    "prcgroup": prcgroup,
                    "tried": list(_LINE_CANDIDATES),
                }, ensure_ascii=False)

        if df is None or len(df) == 0:
            return json.dumps({
                "error": f"제품 {prcgroup}, 라인 {line_id} 에 대한 데이터가 없습니다.",
                "prcgroup": prcgroup, "line_id": line_id,
            }, ensure_ascii=False)

        df = await asyncio.to_thread(_shape, df, line_id)
    except Exception as e:
        return json.dumps({"error": str(e), "prcgroup": prcgroup, "line_id": line_id},
                          ensure_ascii=False)

    # ── 저장 · 카드 · 반환 ──────────────────────────────────────────────────
    title = f"{prcgroup} 공정흐름도"
    rows = int(len(df))
    unique_steps = int(df["STEP_ID"].nunique()) if "STEP_ID" in df.columns else 0
    unique_ppid = int(df["PPID"].nunique()) if "PPID" in df.columns else 0

    from qai_utils.common import _to_tabs, save_result

    tabs = await _to_tabs({title: df})          # {탭 제목: DataFrame} → 화면 표 형식
    result_id = save_result(tabs, node="espec")

    # 표가 없으면 카드도, 크로스턴 등록도 하지 않는다 — 껍데기 카드가 남으면
    # 답으로 오해하고, result_id=None 인 항목이 reference 에 쌓이면 뒤이은 툴이
    # source_refs 로 집어갈 수 있는 빈 data_ref 가 생긴다(LOT 툴과 같은 규칙).
    if not has_table(result_id):
        print(f"[MCP][espec] 카드 생략 result_id={result_id!r} "
              f"prcgroup={prcgroup!r} line={line_id!r}", flush=True)
        return json.dumps({
            "reference_id": reference_id,
            "prcgroup": prcgroup, "line_id": line_id,
            "content": "조회된 표가 없습니다.",
        }, ensure_ascii=False, default=str)

    # 크로스턴 재사용 등록 — 이 결과를 이후 질문에서 qai_find_sources 로 찾을 수 있게
    # 한다. 카드 렌더링(post_artifact/make_ref, 아래)과는 별개 체계라 둘 다 필요하다.
    meta = await append_tool_execution(
        reference_id=reference_id,
        tool_name=TOOL_NAME,
        result_id=result_id,
        tabs=tabs,
        input_summary=args_summary({"prcgroup": prcgroup, "line_id": line_id}),
        output_meanings={title: f"{prcgroup}({line_id} 라인) 공정흐름도 데이터"},
    )

    ref = make_ref(result_id)
    # 카드 재료는 UI 로 가는 값이다(LLM 이 읽는 값이 아니다). 프론트가 쓰는 키만 보낸다
    # — ArtifactCards 는 sql/result_id/tabs 만 렌더한다. 표 샘플을 여기 실으면
    #   SSE 와 저장 payload 에 같은 데이터가 한 벌 더 들어갈 뿐 화면엔 안 나온다.
    await post_artifact(thread_id, ref, {
        "result_id": result_id, "title": title, "rows": rows,
    })
    print(f"[MCP][espec] 카드 등록 ref={ref} rows={rows} title={title[:30]!r}", flush=True)

    return json.dumps({
        "reference_id": reference_id,
        # outputs[].data_ref: qai_find_sources/source_refs 로 다음 턴에 이 결과를
        # 다시 집어가는 손잡이(reference_store 체계). ref 는 analyze_result 용
        # 손잡이(_shared 체계) — 둘은 다른 체계라 값이 다르다.
        "outputs": meta["outputs"],
        "ref": ref, "title": title, "rows": rows,
        "result_id": result_id,
        "prcgroup": prcgroup, "line_id": line_id,
        "unique_steps": unique_steps, "unique_ppid": unique_ppid,
        "columns": [str(c) for c in df.columns],
        "content": (f"{prcgroup}({line_id} 라인) 공정흐름도 {rows}행 — "
                    f"공정 {unique_steps}개, PPID {unique_ppid}종."),
    }, ensure_ascii=False, default=str)


def register(server) -> None:
    server.tool(
        _cancel.cancellable(espec_process_flow_pro_id),   # 정지 지원(등록 전에 감싼다)
        name=TOOL_NAME,
        tags={"espec", "process_flow"},
        description=_DESCRIPTION,
    )
