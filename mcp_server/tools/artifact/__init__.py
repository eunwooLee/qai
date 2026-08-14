"""quality/ 서브도메인이 공유하는 reference_id 저장소 — 툴 등록 없음(register() 없음).

    reference_store.py           reference_id ↔ data_ref 메타/데이터 저장·조회
    service_result_adapter.py    result_id → tabs 로 읽어오는 어댑터

register_all()/register_sql() 에서 직접 안 부른다. quality/ 밑 도메인들이
mcp_server.tools._common 을 거쳐 이 모듈을 import 해서 쓴다.
"""

from __future__ import annotations
