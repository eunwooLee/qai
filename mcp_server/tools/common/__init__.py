"""범용 도메인 — 특정 업무(SQL/LOT/설비)에 매이지 않는 툴.

    calculator.py       qai_calculator
    analyze_result.py   analyze_result — 저장된 결과를 다시 열어본다.
                        SQL 이 만든 결과든 LOT/설비 툴이 만든 결과든 result_id 만
                        있으면 동작하므로 도메인에 두지 않고 여기 둔다.
    source_finder.py    qai_find_sources — 이전 QAI 결과의 data_ref 후보를 찾는다.
                        metadata 만 읽고 rawdata 는 안 읽는다. 역시 도메인을 안 가린다.
    procgroup_resolver.py
                        resolve_process_group — 공법·스텝 → 공정(process_group_name).
                        espec(prcgroup) 과 quality/metro(process_group_names) 가 똑같이
                        공정을 받으므로 한쪽 도메인에 두면 다른 쪽이 못 쓴다. 여기 둔다.
                        규칙(정규화·판정·기준표 캐시)과 툴 계약이 한 파일에 계층으로
                        쌓여 있어, 다른 모듈은 필요한 층만 import 해 쓴다.
    prepare_mail.py     qai_prepare_mail — 결과를 메일로 보낼 준비를 한다(보내지는
                        않는다). LOT 이력이든 SQL 집계든 result_id 만 있으면 첨부할 수
                        있어 도메인을 안 가린다 — analyze_result 와 같은 이유로 여기 둔다.

analyze_result 와 qai_find_sources 의 차이
───────────────────────────────────────────────────────────────────────────────
    analyze_result   : "이 결과(result_id) 안을 들여다본다"  — 컬럼·행수·샘플
    qai_find_sources : "어떤 결과들이 있었는지 찾는다"       — data_ref 후보 목록
전자는 하나를 파고들고, 후자는 후속 툴에 넘길 입력을 고른다.
"""

from __future__ import annotations


def register(server) -> None:
    from . import (
        analyze_result, calculator, prepare_mail, procgroup_resolver, source_finder,
    )
    for mod in (calculator, analyze_result, source_finder, procgroup_resolver,
                prepare_mail):
        mod.register(server)
