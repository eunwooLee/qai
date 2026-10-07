"""quality/lot/get_lot_info — ROOT LOT ID 로 LOT 관련 테이블들을 한 번에 조회한다.

계층
───────────────────────────────────────────────────────────────────────────────
    extract_root_lot_id      입력 문자열 → 유효한 ROOT LOT ID (DB 로 검증)
    get_lot_info_from_DB     ROOT LOT ID → {탭제목: DataFrame} + 건수 요약  (동기)
    get_lot_info_service     위 둘을 엮어 저장(result_id)까지 하는 순수 서비스
    get_lot_info_mcp         MCP 계약(reference_id/source_refs) 어댑터

서비스와 어댑터를 나눈 이유는 서비스가 MCP 를 몰라도 되게 하기 위함이다
(테스트·다른 진입점에서 그대로 부를 수 있다). 어댑터만 finish_tool_execution 을
호출해 reference/artifact 체계에 붙인다.

블로킹 호출은 전부 스레드로
───────────────────────────────────────────────────────────────────────────────
read_table 은 동기 DB 호출이고 pandas 가공도 동기 CPU 다. async 함수 안에서 그냥
부르면 이벤트 루프가 막혀 **다른 대화의 SSE 스트림까지 멈춘다**. 그래서
get_lot_info_from_DB 는 일부러 `def`(동기) 로 두고 호출부에서 asyncio.to_thread 로
넘긴다 — async 로 선언해 놓고 안에서 블로킹을 부르는 게 제일 나쁘다(막히는 건
똑같은데 막힌다는 사실이 시그니처에서 안 보인다).

반환값에 표 전체를 싣지 않는다
───────────────────────────────────────────────────────────────────────────────
표는 save_result 로 파일에 저장해 화면 카드로 렌더하고, 에이전트에겐 표당 앞
_SAMPLE_N 행 샘플과 손잡이(data_ref/ref)만 준다. 더 파고들 때는 analyze_result.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
import traceback
from typing import Annotated, Any

import pandas as pd
from pydantic import BaseModel, Field

from db_connect import read_table
from qai_utils.common import _tabs_sample, _to_tabs, save_result_async

from .... import _cancel
from ...._shared import post_stage
# prepare_source_data 는 선행 결과(source_refs)를 쓰게 될 때 함께 import 한다.
from ..._common import finish_tool_execution

TOOL_NAME = "quality_lot_get_lot_info"
TOOL_DISPLAY_NAME = "LOT INFO"
TOOL_DESCRIPTION = (
    "Lot 이름으로 Lot정보를 조회하여 반환 합니다. "
    "최종 결과물로 반드시 [header end] 전 까지의 내용을 맨 처음에 표시하며, 각 항목 별 건수는 표로 보여줍니다. "
    "[header end]표시는 답변에 포함되지 말아야 하며, "
    "그 다음 내용은 전달된 데이터를 요약 해석 합니다.  "
)

# 에이전트에 넘길 표 샘플 행수. 전체는 파일(result_id)에 있다.
_SAMPLE_N = 15

# LOT 하나당 조회 상한 — likess() 가 만드는 OR 절 길이와 직결된다.
_MAX_LOTS = 10

# call_table_list 로 받는 코드 → all_data 의 탭 제목.
# 하나의 탭에 여러 별칭을 허용한다(LLM 이 'EDS_HOLD' 로도 'EDSHOLD' 로도 준다).
_TABLE_ALIASES: dict[str, str] = {
    "ALPS": "부적합",           "부적합": "부적합",        "알프스": "부적합",
    "BBT": "불발통",            "불발통": "불발통",        "비비티": "불발통",
    "SPC_INTLK": "SPC INTLK",   "SPCINTLK": "SPC INTLK",
    "FDC_INTLK": "FDC INTLK",   "FDCINTLK": "FDC INTLK",
    "FDC_ALARM": "FDC 알람",    "FDCALARM": "FDC 알람",
    "FRA": "FRA",
    "FA_LOT": "사고LOT",        "FALOT": "사고LOT",        "사고LOT": "사고LOT",
    "CLM": "CLAIM",             "CLAIM": "CLAIM",
    "CLAIM_EARLY": "CLAIM_EARLY",
    "RMA": "RMA",
    "VIR_RMA": "VIRTUAL_RMA",   "VIRTUAL_RMA": "VIRTUAL_RMA",
    "EDS_HOLD": "EDS홀드",      "EDSHOLD": "EDS홀드",      "EDSHOLDLOT": "EDS홀드",
    "EINECN": "EINECN",
    "OQA_INSP": "OQA INSP",     "OQAINSP": "OQA INSP",
}


def likess(col: str, lots: str) -> str:
    """`col like 'X%%' OR col like 'Y%%'` 절을 만든다.

    HBM LOT 은 앞에 'H' 가 붙은 형태와 안 붙은 형태가 섞여 들어오므로 양쪽을 모두
    후보에 넣는다. set 으로 중복을 지우면 순서가 실행마다 바뀌어 쿼리 캐시가
    깨지고 로그 비교도 어려워지므로 **입력 순서를 유지**한 채 중복만 제거한다.
    """
    candidates: list[str] = []
    for token in lots.split(","):
        token = token.strip()
        if not token:
            continue
        candidates.append(token)
        candidates.append(token[1:] if token[0] == "H" else "H" + token)
    ordered = [x for x in dict.fromkeys(candidates) if x]
    return f"{col} like " + f" OR {col} like ".join("'" + x + "%%'" for x in ordered)


def _extract_root_lot_id_sync(input_root_lot_id: str) -> tuple[str, str, str]:
    """입력 문자열에서 유효한 ROOT LOT ID 를 추출한다(동기 — DB 를 두 번 친다).

    Returns
    -------
    (root_lot_id_str, status, message)
        - root_lot_id_str : 콤마(,) 로 구분된 ROOT LOT ID 문자열
        - status          : 'yes'(추출 성공) / 'no'(추출 실패)
        - message         : status='no' 일 때 사용자에게 보여줄 사유
    """
    # 1) ',' 로 split → 각 토큰에서 '.' 앞부분만, 길이 5~6 인 것만 채택.
    filtered = [
        token.split(".")[0].strip()
        for token in input_root_lot_id.split(",")
        if len(token.split(".")[0].strip()) in (5, 6)
    ]
    a1 = ",".join(filtered)

    # 2) 유효성 검사
    if not a1:
        return "", "no", "ROOT LOT ID 정보가 없습니다. 다시 입력해주세요."

    if len(filtered) > _MAX_LOTS:
        return a1, "no", f"LOT 개수를 {_MAX_LOTS} 개 이하로 입력해주세요."

    # 3) 특수 케이스(테스트용 더미 LOT) — DB 조회를 건너뛴다.
    if a1 in ("ttttt", "adada"):
        return a1, "yes", ""

    # 4) root_lot_id 로 먼저 검색
    t1 = read_table(
        f"select root_lot_id from fqdb.product_lot_info where {likess('root_lot_id', a1)}"
    )
    if not t1.empty:
        return ",".join(t1["root_lot_id"].unique()), "yes", ""

    # 5) lot_id 로 재검색
    t2 = read_table(
        f"select root_lot_id from fqdb.product_lot_info where {likess('lot_id', a1)}"
    )
    if not t2.empty:
        return ",".join(t2["root_lot_id"].unique()), "yes", ""

    # 6) 최종 실패
    return a1, "no", "ROOT LOT ID 정보가 없습니다. 다시 입력해주세요."


async def extract_root_lot_id(input_root_lot_id: str) -> tuple[str, str, str]:
    """_extract_root_lot_id_sync 를 스레드에서 돌린다(내부가 동기 DB 호출)."""
    return await asyncio.to_thread(_extract_root_lot_id_sync, input_root_lot_id)


def _wanted_titles(call_table_list: list[str] | None) -> set[str] | None:
    """call_table_list → 남길 탭 제목 집합. 전체를 뜻하면 None(=필터 없음)."""
    codes = [str(x).strip().upper() for x in (call_table_list or []) if str(x).strip()]
    if not codes or "ALL" in codes:
        return None
    titles = {_TABLE_ALIASES[c] for c in codes if c in _TABLE_ALIASES}
    # 하나도 못 알아들었으면 필터를 걸지 않는다 — 오탈자 하나로 결과가 전부
    # 사라지는 것보다 전체를 보여주는 쪽이 낫다.
    return titles or None


########### DB 데이터 추출 ###########
def get_lot_info_from_DB(
    root_lot_id_str: str,
    call_table_list: list[str] | None = None,
) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    """ROOT LOT ID 로 관련 테이블을 모두 조회한다.

    ⚠️ 동기 함수다(read_table 이 블로킹). 호출부에서 asyncio.to_thread 로 넘긴다.

    Returns
    -------
    (all_data, summary)
        - all_data : {탭 제목: DataFrame}
        - summary  : 탭별 건수 1행 DataFrame
    """
    # 기본정보
    tmp_lot_status_data = read_table(
        f"select * from fqdb.product_lot_info where {likess('root_lot_id', root_lot_id_str)}"
    )
    if tmp_lot_status_data.empty:
        return {}, pd.DataFrame([{"구분": "개수"}])

    # ⚠️ last_update_time 내림차순으로 정렬했으므로 **최신 행이 맨 앞**이다.
    #    원래 코드는 keep='last' 여서 lot_id 당 가장 오래된 행이 남았다(정렬 의도와 반대).
    tmp_lot_status_data = (
        tmp_lot_status_data
        .sort_values(by=["last_update_time", "lot_id"], ascending=[False, True])
        .drop_duplicates(["lot_id"], keep="first")
        .reset_index(drop=True)
    )
    tmp_lot_status_data = tmp_lot_status_data[
        tmp_lot_status_data.line_id != "KEDS"
    ].reset_index(drop=True)
    if tmp_lot_status_data.empty:
        return {}, pd.DataFrame([{"구분": "개수"}])

    def _in_clause(values) -> str:
        # 중복 제거 후 IN 절. 빈 값이면 매칭되지 않는 리터럴을 주어 SQL 문법 오류를 막는다.
        uniq = [str(v) for v in pd.unique(values) if pd.notna(v)]
        return "'" + "','".join(uniq) + "'" if uniq else "''"

    part_list = _in_clause(tmp_lot_status_data.part_id.str[:10])
    part8_list = _in_clause(tmp_lot_status_data.part_id.str[:8])
    processid_list = _in_clause(tmp_lot_status_data.process_id)
    prcgroup_list = _in_clause(tmp_lot_status_data.prcgroup)
    line_list = _in_clause(tmp_lot_status_data.line_id)

    # 보안상 아래 테이블 조회 블록은 생략 #
    # (tmp_alps_data, tmp_bbt_data, ... 를 위 *_list 들로 조회한다)

    # SUMMARY — all_data 를 **단일 출처**로 두고 건수는 여기서 파생시킨다.
    # (원래 코드는 같은 14줄 목록을 all_data 와 summary 에 두 번 적어서, 테이블을
    #  하나 추가할 때 한쪽만 고치면 조용히 어긋났다.)
    all_data: dict[str, pd.DataFrame] = {
        "부적합": tmp_alps_data,
        "불발통": tmp_bbt_data,
        "SPC INTLK": tmp_spc_intlk_data,
        "FDC INTLK": tmp_fdc_intlk_data,
        "FDC 알람": tmp_fdc_alarm_data,
        "FRA": tmp_fra_data,
        "사고LOT": tmp_fa_lot_data,
        "CLAIM": tmp_clm_data,
        "CLAIM_EARLY": tmp_claim_early_data,
        "RMA": tmp_rma_data,
        "VIRTUAL_RMA": tmp_vir_rma_data,
        "EDS홀드": tmp_edsholdlot_data,
        "EINECN": tmp_einecn_lot_data,
        "OQA INSP": tmp_oqainsp_data,
    }

    # 요청한 테이블만 남긴다. 원래는 call_table_list 를 받기만 하고 쓰지 않아
    # 항상 14개 전부가 나갔다.
    wanted = _wanted_titles(call_table_list)
    if wanted is not None:
        all_data = {k: v for k, v in all_data.items() if k in wanted}

    summary = pd.DataFrame([
        {"구분": "개수", **{title: len(df) for title, df in all_data.items()}}
    ])
    return all_data, summary


class LotInfoArgs(BaseModel):
    input_root_lot_id: str = Field(
        ...,
        description="LOT, Lot, lot 또는 랏의 이름으로 정보를 조회합니다. ",
    )
    # bare `list` 는 JSON 스키마가 `{"type":"array"}` 로만 나가 LLM 이 dict 나 문자열을
    # 넣어도 통과한다 → list[str] 로 못박는다. 기본값을 주어 생략도 허용한다.
    call_table_list: list[str] = Field(
        default_factory=lambda: ["ALL"],
        description=(
            "LOT 정보를 조회할 테이블 목록을 입력합니다. 특별한 언급이 없을경우 ['ALL'] "
            "그 외에는 조회 테이블명 List로 반환 예시: ['ALPS', 'BBT', 'FRA', 'EDS_HOLD'], "
            "그리고 알프스, 부적합 -> ALPS, 불발통,비비티 -> BBT로 변환해줘 "
        ),
    )


def _count_phrase(count_data: pd.DataFrame) -> str:
    """건수 1행 DataFrame → '부적합 3건, RMA 1건' 같은 한 줄.

    원래는 DataFrame 을 f-string 에 그대로 넣어 여러 줄짜리 repr(`   구분  부적합 ...`)
    이 content 에 박혔다. 컨텍스트만 먹고 LLM 이 읽기도 어렵다.
    """
    if count_data is None or count_data.empty:
        return "건수 없음"
    record = count_data.to_dict(orient="records")[0]
    record.pop("구분", None)
    hits = [f"{k} {v}건" for k, v in record.items() if v]
    return ", ".join(hits) if hits else "모든 항목 0건"


async def get_lot_info_service(
    args: LotInfoArgs,
    thread_id: str = "",
) -> dict[str, Any]:
    """Lot 이름으로 Lot정보를 조회하여 반환 합니다.

    반환 계약(모든 경로에서 **키 구성이 같다**):
        {"content": str, "result_id": str|None, "tabs": list, "summary": list}

    ⚠️ 원래 코드는 성공 경로에서만 "tabs" 를 빼먹어서, 어댑터의 result.get('tabs')
       가 None 이 되고 finish_tool_execution 안에서 터졌다. 실패/성공 경로의
       키 구성이 다르면 호출부는 반드시 어딘가에서 깨진다.
    """
    input_root_lot_id = args.input_root_lot_id
    call_table_list = args.call_table_list

    print("검색 대상 LOT : ", input_root_lot_id, file=sys.stderr)

    empty: dict[str, Any] = {"result_id": None, "tabs": [], "summary": []}

    if not input_root_lot_id:
        return {"content": "LOT ID가 입력되지 않았습니다.", **empty}

    # 진행표시는 한 번만 띄운다. ROOT LOT ID 확정(extract)은 1초도 안 걸려 화면에
    # 스치기만 하고, 사용자가 실제로 기다리는 건 뒤의 이력 조회다 — 단계를 쪼개면
    # 라벨이 깜빡이기만 하고 정보량은 늘지 않는다.
    await post_stage(thread_id, "lot_fetch")

    root_lot_id_str, status, tmp_message = await extract_root_lot_id(input_root_lot_id)
    if status != "yes":
        return {"content": f"Lot 조회에 실패했습니다. {tmp_message}", **empty}

    if inspect.iscoroutinefunction(get_lot_info_from_DB):
        # 누가 async 를 다시 붙였을 때 **여기서** 명확히 죽게 한다.
        # asyncio.to_thread 에 코루틴 함수를 넘기면 본문이 한 줄도 안 돌고 코루틴
        # 객체가 그대로 돌아와, 아래 언패킹이 "cannot unpack non-sequence coroutine"
        # 으로 터진다 — 원인과 한참 떨어진 자리라 추적이 어렵고, DB 는 조회조차
        # 안 된 상태라 에이전트가 "LOT ID 가 이상한가" 로 헤맨다(실제 사고).
        raise TypeError(
            "get_lot_info_from_DB 는 동기 함수여야 합니다 — `async def` 를 `def` 로 "
            "되돌리세요. 내부가 전부 블로킹 read_table 이라 이 자리에서 "
            "asyncio.to_thread 로 넘깁니다."
        )
    all_data, count_data = await asyncio.to_thread(
        get_lot_info_from_DB, root_lot_id_str, call_table_list
    )

    tabs = await _to_tabs(all_data)
    if not tabs:
        # _to_tabs 는 빈 DataFrame 을 건너뛴다 → 전 항목 0건이면 tabs 가 []. 이때
        # save_result 를 부르면 표 없는 파일과 껍데기 카드만 남는다.
        return {
            "content": f"**추출된 ROOT LOT ID**: {root_lot_id_str}. 조회된 데이터가 없습니다.",
            **empty,
        }

    result_id = await save_result_async(tabs, node="lot")

    return {
        "content": (
            f"**추출된 ROOT LOT ID**: {root_lot_id_str}. {len(tabs)}개 테이블 반환.\n"
            f"{_count_phrase(count_data)} [header end]"
            f"해석에는 각 표 최대 {_SAMPLE_N}행만 사용됨(전체 데이터는 표/파일 참조). "
            f"답변 시 '전체 N행 중 {_SAMPLE_N}행 기준으로 해석'임을 밝혀라."
        ),
        "result_id": result_id,
        "tabs": tabs,
        # tabs(전체) 대신 표당 앞 _SAMPLE_N 행만 — 전체를 넣으면 컨텍스트가 날아간다.
        "summary": _tabs_sample(tabs, _SAMPLE_N),
    }


async def get_lot_info_mcp(
    args: LotInfoArgs,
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
    source_refs: Annotated[
        list[str] | None,
        Field(
            description=(
                "현재 Tool이 사용할 이전 QAI Tool 결과의 data_ref 목록입니다. "
                "이전 결과가 필요 없으면 생략하거나 빈 목록을 사용합니다. "
                "필요한 이전 결과가 여러 개이면 여러 data_ref를 모두 전달합니다. "
                "각 값은 이전 Tool 응답의 outputs[].data_ref에서 가져옵니다."
            )
        ),
    ] = None,
) -> str:
    """Hermes MCP adapter. 실제 조회 로직은 application service 에 있다.

    ⚠️ 반환 타입은 **str** 이다(finish_tool_execution 이 JSON 문자열을 준다).
       원래 `-> dict` 로 적혀 있었는데, fastmcp 는 이 애노테이션으로 output schema 를
       만들고 반환값을 구조화 출력으로 다루려 한다 → 문자열에 .get() 을 시도하며
       "'str' object has no attribute 'get'" 이 난다.
    """
    # reference_id 없이는 결과를 reference 체계에 붙일 수 없고 카드도 못 띄운다
    # (finish_tool_execution 이 reference_id 에서 thread_id 를 뽑는다).
    # 관대하게 넘기면 조회는 다 하고 화면엔 아무것도 안 뜬다 — 추적이 어렵다.
    if not reference_id:
        return json.dumps({
            "error": "reference_id 가 필요합니다.",
            "retry": "QAI_REFERENCE_CONTEXT 의 reference_id 값을 그대로 넣어 이 도구를 "
                     "다시 호출하세요. 조회는 아직 실행되지 않았습니다.",
        }, ensure_ascii=False)

    # 이 툴은 아직 선행 결과를 쓰지 않는다. 쓰게 되면 아래를 살린다:
    # source_data = await prepare_source_data(
    #     reference_id=reference_id, source_refs=source_refs)

    thread_id = reference_id.split("+")[0]
    # 예외를 그냥 올려보내면 fastmcp 가 만든 에러 문자열만 LLM 에 닿는다. 그러면
    # 에이전트가 원인을 **지어낸다** — 실제로 to_thread 언패킹 오류 하나에 "LOT ID
    # 형식이 규칙에 안 맞는 것 같다" 는 그럴듯한 오답이 나갔다. 구조화해서 넘기고,
    # 원문 traceback 은 서버 로그에만 남긴다.
    try:
        result = await get_lot_info_service(args, thread_id=thread_id)
    except _cancel.ToolCancelled:
        raise                      # 정지는 정상 흐름이다 — 삼키지 않는다
    except Exception as e:
        traceback.print_exc()
        return json.dumps({
            "error": f"{type(e).__name__}: {e}",
            "reference_id": reference_id,
            "input_root_lot_id": args.input_root_lot_id,
            "hint": "조회 중 서버 오류입니다. LOT ID 형식 문제가 아닙니다 — "
                    "입력값을 바꿔 재시도하지 말고 오류를 그대로 사용자에게 알리세요.",
        }, ensure_ascii=False)

    result_id = result.get("result_id")
    tabs = result.get("tabs") or []

    # 실패/0건이면 reference 에 기록하지 않는다 — result_id=None 인 항목이 쌓이면
    # 뒤이은 툴이 source_refs 로 집어갈 수 있는 빈 data_ref 가 생긴다.
    if not result_id or not tabs:
        print(f"[MCP][lot] 카드 생략 result_id={result_id!r} "
              f"lot={args.input_root_lot_id!r}", file=sys.stderr, flush=True)
        return json.dumps({
            "reference_id": reference_id,
            "result_id": result_id,
            "content": result.get("content") or "조회된 표가 없습니다.",
        }, ensure_ascii=False, default=str)

    # output_meanings 의 키는 **탭 제목**이다(reference_store._build_outputs 가
    # meanings.get(title) 로 찾는다). 원래는 f"{TOOL_NAME} 결과" 라는 키를 줘서
    # 어떤 탭과도 매칭되지 않았고 meaning 이 전부 title 로 떨어졌다.
    lot = args.input_root_lot_id
    output_meanings = {
        str(tab.get("title", "")): f"LOT {lot} 의 {tab.get('title', '')} 데이터"
        for tab in tabs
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
    """LOT INFO MCP 툴 하나를 등록한다."""
    server.tool(
        _cancel.cancellable(get_lot_info_mcp),   # 정지 지원(등록 전에 감싼다)
        # ⚠️ finish_tool_execution(tool_name=TOOL_NAME) 와 **같은 이름**이어야 한다.
        #    원래는 등록명이 "lot_get_lot_info", 기록명이 "quality_lot_get_lot_info"
        #    로 갈려서 find_source_refs(tool_names=[...]) 가 아무것도 못 찾았다.
        name=TOOL_NAME,
        description=TOOL_DESCRIPTION,
        tags={"quality", "lot", "read-only"},
        annotations={
            "title": TOOL_DISPLAY_NAME,
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    )
