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
import time
import traceback
from typing import Annotated

from pydantic import BaseModel, Field, field_validator

from ... import _cancel
from ..._shared import post_stage
from .._common import finish_tool_execution
from ._espec_utils import (
    full_prp_check,
    get_token,
    get_process_flow_data,
    convert_line_code_to_nm,
    split_line_plus_col,
    merge_split_rows,
    remove_duplicated_send_row,
    split_process_id,
    get_espec_line_id,
    get_layer_info,
    LINE_MAP,
)
from qai_utils.common import _to_tabs, save_result_async, _tabs_sample


# 기록명(reference_store meta)과 등록명(register 의 name=)이 반드시 같아야 한다 —
# 갈리면 find_source_refs(tool_names=[...]) 가 아무것도 못 찾는다(LOT 툴에서 실제로
# 겪은 버그). 이 툴은 등록명이 바뀐 적 없어 그대로 둔다.
TOOL_NAME = "espec_process_flow_pro_id"
TOOL_DISPLAY_NAME = "process_flow,pro_id"
# LLM 이 읽는 문구 — 이 툴을 고를지 판단하는 근거다.
TOOL_DESCRIPTION = (
    "E-SPEC API 를 통해 제품 (PRCGROUP) 의 공정흐름도를 조회한다. "
    "사용자가 말한 코드를 **그대로 prcgroup 에 넣어 바로 호출한다** — 그게 공정인지 "
    "공법인지 미리 알아내려고 다른 도구를 먼저 부르지 마세요. 대부분 공정이고, "
    "아니면 이 도구가 응답으로 알려준다(그때 resolve_process_group 으로 공정을 찾아 "
    "다시 부르면 된다). 예: 'LN0PM 공정흐름도' → prcgroup='LN0PM' 으로 곧장 호출. "
    "사용자가 **'공법'이라고 명시**했을 때만 다르다 — 그 값은 process_id 에 넣고, "
    "prcgroup 에는 resolve_process_group 으로 찾은 공정을 넣는다. "
    "예: 'KU 공법의 공정흐름도' → prcgroup='LNPU', process_id=['KU']. "
    "process_id 를 비우면 공법 구분 없는 공정단위 표만 나온다. "
    "라인은 제품으로 자동 결정되므로 지정하지 않는다. "
    "수율·불량률 같은 측정 데이터는 여기 없다 — 그건 query_quality_data 를 쓴다."
)


# ── 조회 권한(PRP) ─────────────────────────────────────────────────────────────
#
# 공정흐름도는 PRP_ALL 권한자(team_common.espec_prp_role)만 본다. 판정은 _espec_utils 의
# full_prp_check(sabun). 사번은 **LLM 이 넣은 값으로 정하지 않는다** — 호출자에서 찾는다:
#   웹(내부)     reference_id → thread_id → 대화 소유자의 사번(SSO 때 저장된 app_users.sabun)
#   외부(개인토큰) 토큰 → loginid → app_users.sabun
# 사번을 못 찾으면(공용 토큰 등) 권한 없음으로 막는다.
NO_PRP_MESSAGE = "공정흐름도 조회 권한(PRP 권한)이 없습니다."
_PRP_CACHE_SEC = 600          # 권한자 목록 쿼리를 호출마다 치지 않게 사번별로 10분 기억
_prp_cache: dict[str, tuple[float, bool]] = {}


def _caller_sabun(thread_id: str) -> str:
    """이 호출을 한 사람의 사번. 못 찾으면 "". DB 오류는 그대로 올린다."""
    from qai_store import get_thread_owner, get_user_by_loginid
    from qai_utils import mcp_caller
    caller = mcp_caller.get_caller()
    if caller.kind == "external":
        row = get_user_by_loginid(caller.name) if caller.name else None
    else:
        row = get_thread_owner(thread_id) if thread_id else None
    return str((row or {}).get("sabun") or "").strip()


def _has_prp(sabun: str) -> bool:
    now = time.monotonic()
    hit = _prp_cache.get(sabun)
    if hit and now - hit[0] < _PRP_CACHE_SEC:
        return hit[1]
    ok = bool(full_prp_check(sabun))
    _prp_cache[sabun] = (now, ok)
    return ok


async def _prp_denied(thread_id: str) -> dict | None:
    """권한이 없으면 응답 dict, 있으면 None. 확인 자체가 실패하면 그 오류를 그대로 알린다
    (권한 없음으로 뭉개면 권한자가 "권한이 없다" 는 틀린 안내를 받는다)."""
    try:
        sabun = await asyncio.to_thread(_caller_sabun, thread_id)
        ok = bool(sabun) and await asyncio.to_thread(_has_prp, sabun)
    except Exception as e:                                        # noqa: BLE001
        print(f"[espec] ⚠️ PRP 권한 확인 실패 thread={thread_id!r}: {e!r}", flush=True)
        return {"error": f"공정흐름도 조회 권한을 확인하지 못했습니다({type(e).__name__}: {e})",
                "retry": "권한 확인 중 서버 오류입니다. 인자를 바꿔 다시 부르지 말고 사용자에게 "
                         "오류를 그대로 알리세요."}
    if ok:
        return None
    print(f"[espec] PRP 권한 없음 — 막음 sabun={sabun or '(못 찾음)'} thread={thread_id!r}",
          flush=True)
    return {"error": NO_PRP_MESSAGE,
            "retry": "권한 문제라 인자를 바꿔도 결과는 같습니다. 다시 부르지 말고 이 문구를 "
                     "사용자에게 그대로 전하세요."}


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
        split_col_list = ['UPP_STEP_ID', 'UPP_STEP_NM', 'EQP_TYPE_ID', 'PRO_TIME', 'STEP_GBN', 'DC_SPEC_ID']
        for tmp_col in split_col_list:
            process_data, col_dict[f"COL_{tmp_col}"] = split_line_plus_col(
                process_data, "LINE_COL", tmp_col
            )
        all_split_columns = [col for columns in col_dict.values() for col in columns]
        process_data = merge_split_rows(process_data, key_col="STEP_ID", line_col="LINE_COL", split_columns=all_split_columns)

    # 컬럼 정리 — PIMS 여부와 무관하게 항상 돈다.
    process_data = get_layer_info(pro_id_flow=process_data, tmp_prcgroup=prcgroup,
                                  LAYER_ID='LAYER_ID')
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

    # col_dict 는 PIMS 에서 쪼개진 컬럼 이름들이다 — 공법단위 표(_shape_proplan_id)가
    # 같은 이름으로 열을 골라야 해서 함께 돌려준다. PIMS 가 아니면 빈 dict 다.
    return process_data, col_dict


def _shape_proplan_id(process_flow_data, process_data, prcgroup, line_id: str,
                      process_id: list, col_dict: dict):
    """공법(PROCESS_ID)단위 응답 → 화면에 낼 표. 동기 pandas 작업이라 스레드로 돌린다."""
    process_flow_data, line_process_list = split_process_id(process_flow_data, line_id, process_id)

    # 공법 별 분리
    group_cols = ['STEP_ID']
    process_flow_data = process_flow_data.dropna(subset=line_process_list, how='all').drop_duplicates().reset_index(
        drop=True)
    process_flow_data = remove_duplicated_send_row(process_flow_data, group_cols, line_process_list)
    process_flow_data = process_flow_data.merge(process_data, on='STEP_ID', how='left')

    # 컬럼 정리
    process_flow_data = get_layer_info(pro_id_flow=process_flow_data, tmp_prcgroup=prcgroup,
                                       LAYER_ID='LAYER')
    process_flow_data = process_flow_data.rename(
        columns={'LAG_FLAG': 'LAG_BASE', 'LAG_BASE_TIME_MIN': 'LAG_BASE', 'LAG_BASE_MIN_TIME': 'LAG_BASE'})
    process_flow_data = process_flow_data.rename(columns={'LAYER_NAME': 'LAYER'})

    if line_id == 'PIMS':
        col_idx = ((['STEP_ID', 'STEP_NM', 'STEP_NM_ENG'] + col_dict[
            'COL_UPP_STEP_ID'] + ['PPID'] + col_dict['COL_UPP_STEP_NM'] + col_dict['COL_EQP_TYPE_ID'])
                   + line_process_list + ['RPT_DOC_ID'])
    else:
        col_idx = ['STEP_ID', 'STEP_NM', 'STEP_NM_ENG', 'STEP_NM_B2B', 'UPP_STEP_ID', 'UPP_STEP_NM', 'PPID',
                   'EQP_TYPE_ID', 'DELAY_TYPE', 'DELAY_START_STEP', 'ALPS_LIMIT_MIN', 'SCRAP_LIMIT_MIN',
                   'N2_DELAY_TIME_MIN',
                   'N2_LIMIT_TIME_MIN', 'LAG_TIME_MIN', 'LAG_BASE',
                   'REWORK_TYPE', 'PARTIAL_REWORK_TYPE', 'PRO_TIME', 'STEP_GBN', 'UNIT_PRO_ID', 'LAYER',
                   'DC_SPEC_ID',
                   'DC_FLAG', 'RETICLE_YN', 'AUTO_SEND', 'RPT_DOC_ID'] + line_process_list

    process_flow_data = process_flow_data[col_idx]

    return process_flow_data


def _scalar_line_id(found) -> tuple[str, str]:
    """자동탐색 결과 → (라인 ID, 문서번호). 무엇이 오든 **문자열**로 만든다.

    왜 필요한가 — 실측으로 잡은 사고
    ───────────────────────────────────────────────────────────────────────────
    get_espec_line_id 는 `('PIMS', 'KPC07688')` 처럼 (라인, 문서번호) 2-튜플을
    돌려준다. 그걸 언팩하지 않고 그대로 line_id 에 담아 API 로 보내면, 튜플이 JSON
    **배열**로 직렬화돼 서버가 이렇게 거절한다:

        Cannot deserialize value of type `java.lang.String` from Array value
        (through reference chain: DocumentRequestDto["line_id"])

    이 실패가 특히 나빴던 이유는 **원인이 인자 모양처럼 보인다**는 것이다. LLM 은
    자기가 보낸 line_id 가 잘못됐다고 판단해 null → 빈 문자열 → 생략 → 다른 라인값
    으로 바꿔가며 몇 번이고 다시 불렀다. 정작 그 값은 우리가 덮어쓴 것이었다.

    두 번째 값(문서번호)이 곧 API 가 말하는 std_doc_no 다 — 라인만 넘기고 이걸
    버리면 "No necessary information provided std_doc_no" 로 실패한다. 지금 호출부는
    문서번호를 넘기지 않지만(get_process_flow_data 가 안 받는다) 진단에 필요하므로
    함께 돌려준다.

    ⚠️ 문자열/튜플 어느 쪽이 와도 받는다 — _espec_utils 는 이 저장소 밖이라 언제
       계약이 바뀌어도 여기서 터지지 않아야 한다.
    """
    doc_id = ""
    if isinstance(found, (tuple, list)):
        parts = list(found)
        line_id = parts[0] if parts else ""
        doc_id = parts[1] if len(parts) > 1 else ""
    else:
        line_id = found
    # None 은 "못 찾았다" 라 빈 문자열로 만든다. 그 외에는 문자열로 굳힌다 —
    # 여기서 str() 을 안 하면 다시 배열/객체가 API 로 나갈 수 있다.
    return ("" if line_id is None else str(line_id),
            "" if doc_id is None else str(doc_id))


def _failure(exc: Exception, *, stage: str, prcgroup: str, line_id, process_id) -> dict:
    """실패를 **읽을 수 있게** 만든다 — 터미널에는 전문, LLM 에게는 종류와 조언.

    왜 필요한가 — 조용한 실패가 LLM 을 헤매게 한다
    ───────────────────────────────────────────────────────────────────────────
    예전엔 `return {"error": str(e), ...}` 뿐이었다. 함수가 예외를 **스스로 잡아
    dict 로 돌려주니** 중앙 가드(tools/__init__.py)는 볼 일이 없고, 터미널에도 아무
    것도 안 남는다. 그러면:

      · 운영자는 줄 로그가 없어서 원인을 못 짚는다(셸 없는 서버라 더 그렇다)
      · LLM 은 `str(e)` 한 줄만 보고 원인을 **지어낸다.** 실측으로, 인자 모양을
        바꿔 가며 같은 호출을 반복했다 — null → 빈 문자열 → 생략 → 다른 라인값 →
        배열 → 단일 문자열 … 그때마다 "직렬화 문제", "API 가 배열을 기대" 같은
        틀린 자가진단을 붙였다.

    그래서 두 방향으로 연다. 터미널에는 traceback 전문(원인을 짚을 유일한 자료),
    LLM 에게는 **예외 종류**와 "인자 모양을 바꿔 재시도하지 말라" 는 지시.
    중앙 가드의 _bug_result 와 같은 규약이다.
    """
    print(f"[espec] ❌ {stage} 실패 — prcgroup={prcgroup!r} line_id={line_id!r} "
          f"process_id={process_id!r}\n{traceback.format_exc()}", flush=True)
    return {
        "error": f"{type(exc).__name__}: {exc}",
        "stage": stage,
        "prcgroup": prcgroup,
        "line_id": line_id,
        "process_id": process_id,
        "retry": (
            "인자 모양(process_id 를 배열/문자열)을 바꿔 재시도하지 마세요 — 스키마 "
            "문제가 아닙니다. 이 실패는 E-SPEC 로그인·API 호출 또는 응답 가공에서 "
            "났습니다. 같은 값으로 한 번 더 부르는 것도 소용없습니다. "
            "라인(line_id)은 인자가 아니라 제품으로 자동 결정되므로 지정할 수 없습니다. "
            "prcgroup 이 공정(process_group_name)이 맞는지 확인하고, 아니면 사용자에게 "
            "실패 사실과 위 error 를 그대로 알리세요."
        ),
    }


class ProcessFlowArgs(BaseModel):
    """⚠️ 선택 인자에 Optional 을 쓰지 않는다 — LLM 이 보는 스키마가 달라진다.

    `Optional[str]` 은 JSON Schema 에서 `anyOf: [string, null]` 이 된다. 그러면 LLM 이
    "비우려면 null 을 넣어야 하나" 를 고민하기 시작한다. 실측 사고가 있었다 — 지금은
    없어진 line_id 인자에 null 을 넣었다가 실패하자 **null 직렬화 문제라고 스스로
    오진하며** 같은 호출을 형태만 바꿔 반복했다(빈 문자열 → 생략 → 다른 라인값 …).
    타입이 그냥 string 이면 그런 고민 자체가 생기지 않는다.
    (line_id 는 그 뒤 인자에서 아예 뺐다. 라인은 제품으로 정해지므로 고를 값이 아니다 —
     고를 수 없는 것을 인자로 열어 두면 LLM 은 결국 지어낸다.)

    `default_factory` 도 쓰지 않는다 — 스키마에 `default` 키가 아예 안 실려서
    ("default": [] 이 사라진다) LLM 이 "생략해도 되는 값" 임을 알 수 없다.
    가변 기본값이지만 pydantic 이 인스턴스마다 복사하므로 공유 사고는 안 난다.

    그래도 null 이 들어오면 받아준다(아래 validator) — 스키마에 광고하지 않을 뿐,
    옛 대화 기록이나 다른 클라이언트가 보낼 수 있다. 여기서 튕기면 그 호출만 죽는다.
    """

    # ⚠️ prcgroup 은 항상 있어야 하는 필수값이다 — Field(None, ...) 로 두면
    # str 타입인데 None 기본값을 허용해 생략 가능해진다. required 로 되돌린다.
    prcgroup: str = Field(
        ...,
        description=(
            "제품/공정 ID(PRCGROUP = process_group_name). 공법(process_id)이나 스텝(step_seq)이 "
            "아니다 — 공법·스텝만 안다면 resolve_process_group 으로 먼저 공정을 찾아 그 값을 넣는다."
        ),
    )
    # ⚠️ line_id 는 **인자가 아니다.** 라인은 제품(prcgroup)이 정해지면 함께 정해지므로
    #    고를 여지가 없고, 인자로 열어 두면 LLM 이 값을 지어내 조회가 통째로 빗나갔다.
    #    항상 get_espec_line_id 로 찾는다(service 참고).
    #
    # ⚠️ 남은 필드에도 해당: 끝에 쉼표를 찍지 말 것. `= Field(...),` 로 쓰면 기본값이
    #    FieldInfo 가 아니라 **1-튜플** `(FieldInfo,)` 이 되고, pydantic 은 그걸 평범한
    #    기본값으로 받아들인다(클래스 정의는 통과한다 — 그래서 안 들킨다).
    process_id: list[str] = Field(
        [],
        description=(
            "PROCESS_ID(공법) 목록. 예: [\"KU\", \"KJ\"]. "
            "비우면(생략) 공법 구분 없는 공정단위 표만 제공한다."
        ),
    )

    @field_validator("process_id", mode="before")
    @classmethod
    def _listify(cls, value):
        if value is None:
            return []
        # 공법 하나를 문자열로 보내는 실수가 흔하다. 튕기지 말고 감싼다 —
        # 문자열을 그대로 두면 list[str] 검증에서 글자 단위로 쪼개진다.
        return [value] if isinstance(value, str) else value


async def espec_process_flow_pro_id_service(
    args: ProcessFlowArgs, thread_id: str = ""
) -> dict:
    """E-SPEC 을 조회해 저장까지 한다.

    ⚠️ 모든 반환 경로가 dict 여야 한다 — 호출부(espec_process_flow_pro_id_mcp)가
    result.get(...) 으로 읽으므로, 에러 경로가 문자열을 돌려주면 곧장
    'str' object has no attribute 'get' 로 죽는다(get_lot_info_mcp 에서 겪은 것과
    같은 버그 패턴).
    """
    prcgroup = args.prcgroup
    # validator 가 이미 리스트로 굳혔지만, 원소 타입까지는 보장 못 한다
    # (숫자 공법이 오면 join 이 죽는다).
    process_id = [str(p) for p in (args.process_id or [])]

    # ⚠️ 아래 except 가 _failure 에 line_id 를 넘기는데, 그 값은 try **안에서**
    #    탐색으로 만들어진다. 탐색까지 가지 못하고 터지면(로그인 실패, 망 문제 등)
    #    이름이 없어서 UnboundLocalError 가 나고, **진짜 원인이 그 예외에 덮인다.**
    #    실측 사고다 — 로컬은 로그인이 되니 except 에 들어가지 않아 안 보였고,
    #    개발서버에서만 터지면서 원인 대신 UnboundLocalError 만 올라왔다.
    #    except 에서 쓰는 이름은 반드시 try 밖에서 초기화한다.
    #    (실패 로그에 line_id='' 로 찍히면 "라인 탐색 전에 죽었다" 는 신호다.)
    line_id = ""
    doc_id = ""

    # ── 공정단위 공정흐름도 ──────────────────────────────────────────────────
    try:
        # 로그인
        await post_stage(thread_id, "espec_login")
        token, domain_url = await asyncio.to_thread(get_token, "prod")

        # 라인 ID 는 **항상 여기서 찾는다** — 인자로 받지 않는다.
        # (라인은 제품이 정해지면 함께 정해지므로 고를 여지가 없고, 인자로 열어 두면
        #  LLM 이 값을 지어내 조회가 통째로 빗나갔다.)
        found = await asyncio.to_thread(get_espec_line_id, prcgroup, "PCS")
        # ⚠️ 반환값을 그대로 쓰지 말 것 — (라인, 문서번호) 2-튜플이 온다.
        #    그대로 API 에 보내면 JSON 배열이 돼 서버가 거절하고, 그 실패가
        #    LLM 에게는 "내가 보낸 인자가 틀렸다" 로 보여 재시도 루프가 된다.
        line_id, doc_id = _scalar_line_id(found)
        print(f"\n[1] 공정흐름도 데이터 조회 "
              f"(Line: {line_id!r}, Doc: {doc_id!r}, Product: {prcgroup})")

        if not line_id:
            # ⚠️ 여기가 "일단 넣어보고 실패하면 안내" 전략의 **안내 지점**이다.
            #    툴 설명이 "공정인지 공법인지 미리 알아내려 하지 말고 그대로 넣어라"
            #    라고 시키므로, 틀렸을 때 다음 수를 여기서 알려줘야 한다.
            #    이 안내가 없으면 LLM 은 막다른 길에 서서 인자만 바꿔 재시도한다.
            return {
                "error": f"제품 {prcgroup} 에 대한 라인 정보를 찾을 수 없습니다.",
                "prcgroup": prcgroup,
                "retry": (
                    f"'{prcgroup}' 이 공정(process_group_name)이 아니라 **공법(process_id)**"
                    f"이거나 스텝일 수 있습니다. resolve_process_group 으로 '{prcgroup}' 의 "
                    f"공정을 찾은 뒤, 그 공정을 prcgroup 에, '{prcgroup}' 은 process_id 에 "
                    f"넣어 다시 호출하세요. "
                    f"resolve_process_group 도 못 찾으면 존재하지 않는 코드이니 "
                    f"사용자에게 확인을 요청하세요 — 같은 값으로 재시도하지 마세요."
                ),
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

        process_data, col_dict = await asyncio.to_thread(_shape, process_data, prcgroup, line_id)

    except Exception as e:
        return _failure(e, stage="공정단위 조회", prcgroup=prcgroup, line_id=line_id,
                        process_id=process_id)

    # ── 공법(PROCESS_ID)단위 공정흐름도 — 요청했을 때만 ──────────────────────
    # ⚠️ 실패해도 공정단위 결과는 살린다. 대신 **반드시 None 으로 초기화**한다 —
    #    예전엔 except 에서 print 만 하고 넘어가서, 아래 tabs 를 만들 때
    #    `NameError: name 'process_flow_data' is not defined` 로 죽었다.
    #    진짜 원인(토큰 만료 등)은 print 로 흘러가고 사용자와 LLM 은 엉뚱한
    #    이름 오류를 받는다 — 증상이 원인을 가리는, 이 파일이 경고하는 그 패턴이다.
    process_flow_data = None
    proplan_error = ""          # ← 초기화를 빼면 아래에서 NameError. 위 경고 그대로다.
    if process_id:
        try:
            await post_stage(thread_id, "espec_login")
            token, domain_url = await asyncio.to_thread(get_token, "prod")

            process_flow_data = await asyncio.to_thread(
                get_process_flow_data, token, domain_url, line_id, prcgroup, object="proplan_id"
            )
            process_flow_data = await asyncio.to_thread(
                _shape_proplan_id, process_flow_data, process_data, prcgroup, line_id,
                process_id, col_dict
            )
        except Exception as e:
            process_flow_data = None
            # 여기는 치명적이지 않다(공정단위는 살아 있다). 그래도 traceback 은
            # 남긴다 — 왜 공법 표가 없는지 물어볼 때 이 줄 말고는 단서가 없다.
            print(f"[espec] ⚠️ 공법단위 조회 실패 — 공정단위 결과만 제공합니다 "
                  f"(prcgroup={prcgroup!r} line_id={line_id!r} process_id={process_id!r})\n"
                  f"{traceback.format_exc()}", flush=True)
            proplan_error = f"{type(e).__name__}: {e}"

    # ── 결과 요약 ────────────────────────────────────────────────────────────
    # ⚠️ f-string 안에서 바깥과 **같은 따옴표**를 다시 쓰지 말 것. 3.12 부터는 되지만
    #    (PEP 701) 로컬·운영이 3.11 이라 import 시점에 SyntaxError 로 죽는다:
    #        f"{",".join(process_id)} ..."  →  SyntaxError: f-string: expecting '}'
    #    모듈이 통째로 로드 실패해서 이 툴이 등록조차 안 된다. 미리 만들어 두고 쓴다.
    joined = ", ".join(process_id)
    if process_flow_data is not None:
        title = f"{prcgroup} / {joined} 공정흐름도"
        tabs = await _to_tabs({
            f"{prcgroup} 공정흐름도": process_data,
            f"{joined} 공정흐름도": process_flow_data,
        })
        message = f"""**{title} 추출 완료** eSPEC API 활용 - 공정흐름도(공정/공법단위)"""
    else:
        title = f"{prcgroup} 공정흐름도"
        tabs = await _to_tabs({title: process_data})
        message = f"""**{title} 추출 완료** eSPEC API 활용 - 공정흐름도(공정단위)"""
        if process_id:
            # 공법을 요청했는데 못 준 것은 **말해야 한다.** 조용히 공정단위만 주면
            # LLM 이 "공법별 결과" 라고 답한다. 사유까지 실어야 인자를 바꿔 가며
            # 재시도하지 않는다 — 사유가 없으면 자기 호출이 잘못된 줄 안다.
            message += (f"\n\n(공법 {joined} 단위 조회는 실패해 공정단위만 포함됩니다"
                        + (f": {proplan_error}" if proplan_error else "")
                        + ". 인자를 바꿔 재시도하지 마세요 — 같은 결과입니다.)")

    result_id = await save_result_async(tabs, node="espec")  # node 는 도메인 이름으로(진단 도구가 이 접두로 분류한다)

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

    # E-SPEC 을 부르기 **전에** 막는다 — 권한 없는 사람의 조회가 로그인·조회까지 가지 않게.
    denied = await _prp_denied(thread_id)
    if denied:
        return json.dumps({"reference_id": reference_id, "result_id": None,
                           "content": denied["error"], **denied}, ensure_ascii=False)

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
