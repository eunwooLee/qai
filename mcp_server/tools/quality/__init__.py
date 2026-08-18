"""quality 도메인 — 품질 업무별 하위 패키지를 모아 등록한다.

    anomaly/    이상치
    lot/        LOT 정보 조회(quality_lot_get_lot_info)
    metro/      계측
    product/    제품

_PENDING 은 아직 안 들어온 것들이다 — 폴더를 만들고 register(server) 만 두면
_DOMAINS 로 옮기는 것 외에 할 일이 없다.

왜 `from . import anomaly, lot, metro, product` 로 안 쓰는가
───────────────────────────────────────────────────────────────────────────────
그 한 줄은 **넷 중 하나만 없어도 통째로 ImportError** 라 quality 도메인 전체가
사라진다(체크아웃마다 사내 모듈 유무가 다르다). 게다가 실패가 tools/_register 의
except 로 잡히면 로그에 남는 건 "quality 등록 실패" 한 줄뿐이라, 정작 어느 하위
도메인이 문제인지 안 보인다. 그래서 하나씩 import 하고 실패는 각각 로그로 남긴다
— 규약은 tools/__init__.py 의 _register 와 같다(하나가 죽어도 나머지는 뜬다).
"""

from __future__ import annotations

from importlib import import_module

# 등록 순서 = 툴 목록 순서. 자동 탐색을 쓰지 않는 이유는 tools/__init__.py 참고.
_DOMAINS = ("anomaly", "lot", "metro", "product")
_PENDING = ("abnormal", "eqp", "fdc", "excursion", "npw")


def register(server) -> None:
    from .. import _register

    mods = []
    for name in _DOMAINS:
        try:
            mods.append(import_module(f".{name}", __name__))
        except Exception as e:
            print(f"[MCP] 툴 등록 실패(quality.{name}): {e!r}", flush=True)
    _register(server, mods)
