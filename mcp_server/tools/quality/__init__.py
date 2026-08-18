"""quality 도메인 — 품질 업무별 하위 패키지를 모아 등록한다.

    lot/        LOT 정보 조회(quality_lot_get_lot_info)
    abnormal/   이상감지        — 구현이 들어오면 아래 목록에 추가
    anomaly/    이상치
    eqp/        설비
    metro/      계측
    product/    제품

하위 도메인 하나가 실패해도 나머지는 등록한다 — 규약은 tools/__init__.py 와 같다
(체크아웃마다 사내 모듈 유무가 달라서, 하나 없다고 전부 사라지면 안 된다).
"""

from __future__ import annotations


def register(server) -> None:
    from .. import _register  # 도메인별 실패 격리 헬퍼(로그 남기고 계속 진행)
    from . import lot

    _register(server, (lot,))
