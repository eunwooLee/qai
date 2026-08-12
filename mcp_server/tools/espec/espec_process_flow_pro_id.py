"""espec_process_flow_pro_id — 제품(PRCGROUP)의 공정흐름도(PCS)를 표 카드로 띄운다.

E-SPEC 호출·가공은 `_espec_utils` 가 하고, 이 파일은 **MCP 툴 계약**만 담당한다:
thread_id 선검사 → 진행표시 중계 → 결과 저장(result_id) → 카드 되쏘기(ref) → 요약 반환.
계약은 sql/query.py, lot/get_lot_info.py 와 동일하다.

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
import uuid
from typing import Annotated, Optional

from pydantic import Field

from ... import _cancel
from ..._shared import has_table, make_ref, post_artifact, relay_progress
from ._espec_utils import (
    convert_line_code_to_nm,
    get_process_flow_data,
    get_token,
    merge_split_rows,
    split_line_plus_col,
)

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
    thread_id: Annotated[
        Optional[str],
        Field(description="현재 대화 ID. 시스템 프롬프트에서 안내된 값을 그대로 넣는다. "
                          "이 값이 있어야 진행상황과 결과 표가 화면에 표시된다."),
    ] = None,
) -> str:
    """E-SPEC 공정흐름도를 조회해 저장하고 카드 재료를 되쏜다.

    실행마다 두 키를 쓴다 — execution_key(진행상황 큐 격리, 내부용)와
    ref(화면 슬롯 키 겸 에이전트 손잡이, result_id 에서 유도).

    모듈 레벨 함수라 다른 툴이 import 해 부를 수 있다(반환은 JSON 문자열).
    그때 _cancel.cancellable 로 다시 감싸지 말 것 — 바깥 툴이 이미 감싸져 있다.
    """
    # thread_id 없이는 조회해봐야 결과가 화면에 못 뜬다 — 돌리기 전에 되돌린다.
    # (관대하게 넘기면 조회는 정상 수행되고 파일까지 저장되는데 카드만 조용히
    #  사라져서 원인 추적이 어렵다. SQL 툴에서 실제로 겪은 사고다.)
    if not thread_id:
        return json.dumps({
            "error": "thread_id 가 필요합니다.",
            "retry": "시스템 프롬프트의 '현재 대화 ID' 값을 thread_id 에 그대로 "
                     "넣어 이 도구를 다시 호출하세요. 조회는 아직 실행되지 않았습니다.",
        }, ensure_ascii=False)

    # 진행상황 큐는 실행별(execution_key), 화면 전달은 대화별(thread_id).
    # 같은 대화에서 이 툴이 두 번 병렬로 돌아도 진행 표시가 섞이지 않는다.
    execution_key = f"{thread_id}__{uuid.uuid4().hex[:8]}"
    queue = stop_event = drainer = None
    try:
        from sql_agent_graph import get_progress_queue
        queue = get_progress_queue(execution_key)
        stop_event = asyncio.Event()
        drainer = asyncio.create_task(relay_progress(thread_id, queue, stop_event))
    except Exception:
        queue = stop_event = drainer = None   # 진행표시 없이도 조회는 계속한다

    def stage(node: str) -> None:
        """단계 표시. 라벨은 fine_progress.SQL_NODE_LABELS 에서 찾는다."""
        if queue is None:
            return
        try:
            queue.put_nowait({"node": node})   # 이벤트루프 스레드에서만 호출할 것
        except Exception:
            pass

    try:
        stage("espec_login")
        token, domain_url = await asyncio.to_thread(get_token, "prod")

        if line_id:
            stage("espec_fetch")
            df = await asyncio.to_thread(
                get_process_flow_data, token, domain_url, line_id, prcgroup,
                object="pro_id",
            )
        else:
            # 자동 탐색 — 본 조회와 **같은 조건**으로 두드리고, 나온 결과를 그대로 쓴다
            # (원본은 object 없이 존재만 확인하고 다시 조회해서, 탐색은 성공했는데
            #  본 조회가 0행이 되는 경우가 있었고 API 도 두 번 맞았다).
            stage("espec_line_scan")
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
    finally:
        # 정지로 취소돼도 이 정리는 돌아야 진행표시 중계와 큐가 새지 않는다.
        if stop_event is not None:
            stop_event.set()
        if drainer is not None:
            try:
                await asyncio.wait_for(drainer, timeout=2)
            except Exception:
                drainer.cancel()
        if queue is not None:
            try:
                from sql_agent_graph import _close_progress_queue
                _close_progress_queue(execution_key)   # 안 하면 큐가 레지스트리에 쌓인다
            except Exception:
                pass

    # ── 저장 · 카드 · 반환 ──────────────────────────────────────────────────
    title = f"{prcgroup} 공정흐름도"
    rows = int(len(df))
    unique_steps = int(df["STEP_ID"].nunique()) if "STEP_ID" in df.columns else 0
    unique_ppid = int(df["PPID"].nunique()) if "PPID" in df.columns else 0

    from qai_utils.common import _to_tabs, save_result

    tabs = await _to_tabs({title: df})          # {탭 제목: DataFrame} → 화면 표 형식
    result_id = save_result(tabs, node="espec")

    # 표가 없으면 카드를 만들지 않는다 — 껍데기 카드가 남으면 답으로 오해한다.
    if not has_table(result_id):
        print(f"[MCP][espec] 카드 생략 result_id={result_id!r} "
              f"prcgroup={prcgroup!r} line={line_id!r}", flush=True)
        return json.dumps({
            "thread_id": thread_id,
            "prcgroup": prcgroup, "line_id": line_id,
            "content": "조회된 표가 없습니다.",
        }, ensure_ascii=False, default=str)

    ref = make_ref(result_id)
    # 카드 재료는 UI 로 가는 값이다(LLM 이 읽는 값이 아니다). 프론트가 쓰는 키만 보낸다
    # — ArtifactCards 는 sql/result_id/tabs 만 렌더한다. 표 샘플을 여기 실으면
    #   SSE 와 저장 payload 에 같은 데이터가 한 벌 더 들어갈 뿐 화면엔 안 나온다.
    await post_artifact(thread_id, ref, {
        "result_id": result_id, "title": title, "rows": rows,
    })
    print(f"[MCP][espec] 카드 등록 ref={ref} rows={rows} title={title[:30]!r}", flush=True)

    return json.dumps({
        "thread_id": thread_id,
        # ref/title/rows: 결과가 여러 개일 때 에이전트가 어느 것인지 고르는 근거이자
        # analyze_result 로 이어가는 손잡이.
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
        name="espec_process_flow_pro_id",
        tags={"espec", "process_flow"},
        description=_DESCRIPTION,
    )
