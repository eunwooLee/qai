"""resolve_process_group — 공법·스텝을 공정(process_group_name)으로 바꾸는 MCP 툴.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
조회 툴들이 실제로 받는 값은 **공정**인데, 사용자는 보통 공법이나 스텝만 말한다:

    "KKKI 공법의 공정흐름도 찾아줘"   → espec_process_flow_pro_id 는 prcgroup(공정) 을 받는다
    "AB1234 스텝 CPK 뽑아줘"          → extract_cpk_ppk 는 process_group_names 를 받는다

이 툴이 없으면 LLM 은 슬롯이 하나뿐이라 공법을 그대로 prcgroup 에 넣고, E-SPEC 은
"제품 KKKI 에 대한 라인 정보를 찾을 수 없습니다" 로 답한다 — **"공법을 넣었다"가
아니라 "없는 제품"처럼 보이는 에러**라 LLM 이 되돌아갈 근거가 없다. 그래서 변환
단계를 툴로 노출해, LLM 이 조회 전에 한 번 부르게 한다.

규칙 자체는 `qai_utils.procgroup_resolver` 에 있고 여기서 다시 구현하지 않는다.
이 파일은 **MCP 툴 계약**만 담당한다: 슬롯 정의 → 변환 호출 → LLM 이 읽을 수 있는
형태로 주석 달기.

왜 reference_id 를 안 받나
───────────────────────────────────────────────────────────────────────────────
표를 만들지도, 저장하지도 않는다(result_id 없음). 크로스턴에 등록할 data_ref 가
없으므로 reference_id 도 필요 없다 — qai_calculator 와 같은 최소 형태다.
필수 인자가 적을수록 LLM 이 호출에 실패할 여지도 준다.

왜 스레드로 도나
───────────────────────────────────────────────────────────────────────────────
캐시가 비어 있으면 기준표를 한 번 읽는다(동기 DB 호출). 이벤트루프에서 그대로
돌리면 그동안 다른 툴 응답이 밀린다. TTL 안에서는 메모리 조회라 사실상 공짜다.

⚠️ 예외를 밖으로 내보내지 않는다
───────────────────────────────────────────────────────────────────────────────
resolver 가 DB 실패를 unmatched 로 바꿔 돌려주므로 이 툴도 던질 게 없다.
(tools/__init__ 의 _guard 가 한 겹 더 있지만, 거기 기대지 않는다 — 그건 버그를
가두는 장치지 정상 경로가 아니다.)
"""

from __future__ import annotations

import asyncio
import json

import pandas as pd
from pydantic import BaseModel, Field

from qai_utils.procgroup_resolver import (
    known_process_groups,
    known_process_ids,
    norm,
    resolve_process_group,
)

TOOL_NAME = "resolve_process_group"
TOOL_DISPLAY_NAME = "공법·스텝 → 공정"

# LLM 이 읽는 문구 — 이 툴을 고를지 판단하는 근거다(아래 docstring 은 개발자용).
_DESCRIPTION = (
    "공법(process_id) 또는 스텝(step_seq)을 공정(process_group_name)으로 바꾼다. "
    "espec_process_flow_pro_id 의 prcgroup, extract_cpk_ppk 의 process_group_names 처럼 "
    "공정을 받는 도구에 사용자가 공법이나 스텝만 말했다면 그 도구를 부르기 전에 이 도구를 먼저 부른다. "
    "예: 'KKKI 공법의 공정흐름도 보여줘' → 이 도구로 KKKI 의 공정을 찾고, 그 값을 prcgroup 에 넣어 "
    "espec_process_flow_pro_id 를 호출한다. "
    "사용자가 이미 공정을 말했다면 부를 필요가 없다. "
    "기준표(공정·공법·스텝접두사)만 본다 — 수율·CPK 같은 측정 데이터는 여기 없다."
)


class ResolveProcessGroupArgs(BaseModel):
    # 슬롯을 나눠 두는 이유: 공법('T1')과 스텝접두사('XX')는 둘 다 짧은 영숫자라
    # 값만 보고는 구분할 수 없다. 사용자가 "~공법"/"~스텝" 이라고 말해 주므로
    # 그 판단은 LLM 이 하고, 표 조회는 코드가 결정론적으로 한다.
    process_ids: list[str] = Field(
        default_factory=list,
        description=(
            "공법(process_id) 목록. 사용자가 '~공법' 이라고 말한 값을 그대로 넣는다. "
            "예: ['KKKI'], ['T1','T2']."
        ),
    )
    step_seqs: list[str] = Field(
        default_factory=list,
        description=(
            "스텝(step_seq) 목록. 앞 2자리로 공정을 찾으므로 스텝명을 자르지 말고 그대로 넣는다. "
            "예: ['AB1234']."
        ),
    )


def _annotate(
    result: dict,
    *,
    process_ids: list[str],
    step_seqs: list[str],
    groups: list[str],
    pids: list[str],
) -> dict:
    """resolver 결과에 'LLM 이 다음 행동을 정할 근거'를 붙인다. 순수 함수라 DB 없이 테스트된다.

    resolver 는 규칙만 안다(무엇이 무엇에 걸렸는가). 여기서 더하는 건 세 가지다:

      matched_as   무엇으로 **해석**했는지 — 슬롯을 잘못 골랐을 때 눈에 보이게
      ambiguous    하나로 안 좁혀진 입력 — 임의로 고르면 조용히 틀린다
      warnings     조용히 틀릴 수 있는 자리(아래)

    ⚠️ warnings 의 실제 위험: 공법도 2자리, 접두사도 2자리라 공법을 step_seqs 에
       넣으면 `step_prefix()` 를 그대로 통과해 **우연히 다른 공정에 걸릴 수 있다**.
       그때는 unmatched 로도 안 떨어지므로 여기서 짚지 않으면 아무도 못 본다.
    """
    matched: dict = dict(result.get("matched") or {})
    found: list[str] = list(result.get("process_group_names") or [])
    unmatched: list[str] = list(result.get("unmatched") or [])

    matched_as: dict[str, str] = {}
    warnings: list[str] = []

    for value in process_ids:
        if value in matched:
            matched_as[value] = "process_id"

    for value in step_seqs:
        if value in matched:
            matched_as[value] = "step_prefix"
            if norm(value) in pids:
                warnings.append(
                    f"'{value}' 는 스텝으로 받아 앞 2자리로 찾았지만 공법 목록에도 있는 값입니다. "
                    f"공법이었다면 process_ids 로 다시 호출하세요."
                )

    # 이미 공정을 준 경우 — resolver 는 공법·스텝만 찾으므로 unmatched 로 떨어진다.
    # 그대로 두면 LLM 이 "그런 공정이 없다"로 읽어 오답을 낸다.
    already: dict[str, str] = {}
    still_unmatched: list[str] = []
    for value in unmatched:
        group = norm(value)
        if group in groups:
            already[value] = group
            matched_as[value] = "process_group"
            matched[value] = [group]
            if group not in found:
                found.append(group)
        else:
            still_unmatched.append(value)

    ambiguous = {k: v for k, v in matched.items() if len(v) > 1}

    out: dict = {
        "process_group_names": found,
        "matched": matched,
        "matched_as": matched_as,
        "unmatched": still_unmatched,
    }
    if ambiguous:
        out["ambiguous"] = ambiguous
    if already:
        out["already_process_group"] = already
    if warnings:
        out["warnings"] = warnings
    if "reason" in result:
        out["reason"] = result["reason"]
    out["usage"] = _usage(found, still_unmatched, ambiguous)
    return out


def _usage(found: list[str], unmatched: list[str], ambiguous: dict) -> str:
    """LLM 에게 다음 행동을 말해 준다.

    빈 결과를 그냥 돌려주면 LLM 이 "데이터가 없나 보다" 로 읽고 원래 값을 그대로
    다음 툴에 밀어넣는다 — 그게 바로 이 툴이 막으려는 상황이다. 그래서 못 찾았을 때
    **무엇을 하지 말아야 하는지**까지 적는다.
    """
    if not found:
        return (
            "공정을 찾지 못했습니다. 입력이 공법인지 스텝인지 다시 확인해 알맞은 슬롯으로 "
            "재호출하거나, 사용자에게 공정을 물어보세요. "
            "찾지 못한 값을 그대로 다른 도구의 공정 인자에 넣지 마세요 — 그 도구는 "
            "'없는 값' 에러를 낼 뿐 원인을 알려주지 않습니다."
        )
    parts = [
        "process_group_names 를 espec_process_flow_pro_id 의 prcgroup, "
        "extract_cpk_ppk 의 process_group_names 같은 공정 인자에 넣으세요."
    ]
    if len(found) > 1:
        parts.append(
            "공정이 여러 개입니다. prcgroup 처럼 하나만 받는 인자라면 공정마다 따로 호출하거나 "
            "사용자에게 어느 공정인지 되물으세요 — 임의로 하나만 고르지 마세요."
        )
    if ambiguous:
        parts.append(
            f"다음 입력은 공정이 하나로 좁혀지지 않았습니다: {list(ambiguous)}."
        )
    if unmatched:
        parts.append(
            f"다음 입력은 기준표에 없습니다: {unmatched}. 결과에서 빠졌다는 점을 사용자에게 알리세요."
        )
    return " ".join(parts)


def _resolve_sync(
    process_ids: list[str],
    step_seqs: list[str],
    table: pd.DataFrame | None = None,
) -> dict:
    """기준표를 읽어 변환한다(동기). 호출부가 스레드로 돌린다.

    table 을 주면 그것을 쓴다(테스트용) — 안 주면 캐시된 기준표를 읽는다.
    resolver 와 같은 규약이라 DB 없는 체크아웃에서도 이 계층을 검증할 수 있다.
    """
    result = resolve_process_group(
        process_ids=process_ids, step_seqs=step_seqs, table=table
    )
    return _annotate(
        result,
        process_ids=process_ids,
        step_seqs=step_seqs,
        groups=known_process_groups(table),
        pids=known_process_ids(table),
    )


async def resolve_process_group_mcp(args: ResolveProcessGroupArgs) -> str:
    """공법·스텝 → 공정. 반환은 JSON 문자열(다른 툴이 import 해 쓸 수 있다)."""
    if not args.process_ids and not args.step_seqs:
        return json.dumps({
            "error": "process_ids 또는 step_seqs 중 하나는 있어야 합니다.",
            "retry": "사용자가 말한 공법을 process_ids 에, 스텝을 step_seqs 에 넣어 다시 호출하세요.",
        }, ensure_ascii=False)

    out = await asyncio.to_thread(
        _resolve_sync, list(args.process_ids), list(args.step_seqs)
    )
    return json.dumps(out, ensure_ascii=False)


def register(server) -> None:
    server.tool(
        resolve_process_group_mcp,
        name=TOOL_NAME,
        tags={"common", "reference"},
        description=_DESCRIPTION,
        annotations={
            "title": TOOL_DISPLAY_NAME,
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    )
