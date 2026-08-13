"""E-SPEC 도메인 — 제품(PRCGROUP) 기준 스펙·공정흐름도 조회.

    espec_process_flow_pro_id.py   espec_process_flow_pro_id

사내 E-SPEC API 호출부는 `_espec_utils.py` 에 둔다(이 저장소에 커밋하지 않는 모듈).
없으면 이 도메인만 등록에 실패하고 나머지 툴은 그대로 뜬다 — tools/register_all 참고.
"""

from __future__ import annotations


def register(server) -> None:
    from . import espec_process_flow_pro_id
    espec_process_flow_pro_id.register(server)
