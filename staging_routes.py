"""execute_code 가 조회 결과 **전체**를 읽어가는 통로(/api/staging).

app_server 에 인라인으로 두지 않고 라우터로 뺀 이유는 테스트다 — app_server 를
import 하면 qai_store 를 거쳐 sqlalchemy 까지 딸려오므로, DB 없는 환경에서는
이 엔드포인트만 따로 검증할 수가 없다(hermes_bridge.fine_progress 와 같은 방식).
"""

from __future__ import annotations

import asyncio
import re as _re

import pandas as pd
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

router = APIRouter()


# ── execute_code 용 스테이징 ────────────────────────────────────────────────────
# 왜 필요한가
# ───────────────────────────────────────────────────────────────────────────────
# 툴이 LLM 에게 돌려주는 표는 _tabs_sample(n=15) 로 **앞 15행만** 잘라 보낸다
# (전체를 실으면 수천 행이 컨텍스트를 다 먹는다). 그래서 LLM 이 execute_code 로
# 계산하려 하면 손에 든 게 15행뿐이라, 그 15행을 코드에 복붙해서 돌린다 —
# 10,000행짜리 조회에 대해 "UCL 초과한 행 전부" 같은 질문이 조용히 틀린 답을 낸다.
# analyze_result 도 대안이 못 된다(_MAX_SAMPLE_ROWS=100 + describe() 집계뿐).
#
# 전체 데이터는 이미 result_id 파일에 있으므로, 생성된 코드가 그걸 **읽어갈 통로**만
# 있으면 된다. 여기가 그 통로다.
#
# 접근 범위
# ───────────────────────────────────────────────────────────────────────────────
# reference_id 를 요구하고 check_result_ownership 으로 세션 소유를 확인한다
# (analyze_result 와 같은 판정·같은 원칙 — "모르면 막지 않는다": meta 에 없는
# 결과는 unknown 이라 통과시키고, **남의 것이라는 증거가 있을 때만** 거절한다).
# execute_code 안에서 도는 코드에는 세션 토큰이 없으므로 reference_id 가 사실상
# 지참권 역할을 한다.
_STAGING_MAX_ROWS = 500_000


@router.get("/api/staging/{result_id}.json")
async def staging_json(result_id: str, reference_id: str, tab: int = 0,
                       limit: int = _STAGING_MAX_ROWS):
    """저장된 조회 결과 전체를 내준다 — execute_code 가 데이터를 읽는 통로.

    생성된 코드에서 이렇게 쓴다(플래그 없이 한 줄):

        df = pd.read_json(f"{QAI_APP_URL}/api/staging/{result_id}.json"
                          f"?reference_id={reference_id}", orient="table")

    data_ref(`DATA::{result_id}::{tab_index}`)를 받았다면 가운데가 result_id,
    끝이 tab 이다.

    왜 CSV 가 아니라 JSON(orient='table')인가
    ───────────────────────────────────────────────────────────────────────────
    저장 형식이 이미 JSON 이라 일관되기도 하지만, 결정적인 건 **식별자 손상**이다.
    CSV 는 타입을 싣지 못해 읽는 쪽이 전부 재추론하는데, 이 도메인의 키값은
    숫자처럼 생긴 문자열이라 그대로 망가진다:

        LOT_ID "0012345" → CSV 왕복 → 12345      (앞의 0 이 사라진다)
        STEP_ID "0100"   → CSV 왕복 → 100

    orient='table' 은 JSON Table Schema 를 같이 실어서 읽는 쪽이 **추론하지 않고**
    dtype 을 그대로 복원한다. orient='records' + dtype=False 로도 되지만, 그 플래그를
    LLM 이 매번 정확히 붙여야 해서 한 번 빠지면 위와 같이 조용히 망가진다.
    스키마 오버헤드는 고정 ~300 바이트라 큰 표에서는 무시할 수준이다.

    반대로 측정값은 숫자여야 한다 — 옛 결과 파일에는 `"9.500000"` 처럼 **문자열**로
    들어 있어(fmt_float 이 예전에 그렇게 저장했다) 그대로 두면 비교가 사전순이 되어
    조용히 틀린다("9.5" > "100.0" 이 참). 그래서 내보내기 전에 _restore_numeric 을
    태운다 — 이건 is_spec_column 으로 **측정값 컬럼만** 골라 바꾸므로 위의 식별자는
    건드리지 않는다(CSV 의 무차별 재추론과 다른 지점이다).
    """
    if not _re.fullmatch(r"[A-Za-z0-9_.\-]+", result_id or ""):
        raise HTTPException(status_code=400, detail="result_id 형식이 올바르지 않습니다.")
    if not (reference_id or "").strip():
        raise HTTPException(status_code=400, detail="reference_id 가 필요합니다.")

    from mcp_server.tools.artifact.reference_store import (
        _restore_numeric, check_result_ownership_sync)
    from mcp_server.tools.artifact.service_result_adapter import load_service_tabs_sync

    def _build() -> str:
        owner = check_result_ownership_sync(
            reference_id=reference_id, result_id=result_id)
        if owner.get("verdict") == "foreign":
            raise HTTPException(
                status_code=403,
                detail="이 결과는 현재 세션에서 만든 것이 아닙니다.")
        try:
            tabs = load_service_tabs_sync(result_id)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"결과가 없습니다: {result_id}")
        if not tabs:
            raise HTTPException(status_code=404, detail="결과에 표가 없습니다.")
        if not 0 <= tab < len(tabs):
            raise HTTPException(
                status_code=404,
                detail=f"tab={tab} 이 없습니다(표 {len(tabs)}개).")
        rows = (tabs[tab].get("rows") or [])[: max(1, int(limit))]
        return _restore_numeric(pd.DataFrame(rows)).to_json(orient="table")

    # 결과 파일이 클 수 있다(대형 쿼리 실측 ≈0.57GB) — 이벤트 루프를 막지 않는다.
    body = await asyncio.to_thread(_build)
    return StreamingResponse(
        iter([body]), media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="{result_id}.json"'})
