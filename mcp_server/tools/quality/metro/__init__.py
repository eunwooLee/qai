"""quality.metro — 계측(metrology) 도메인.

quality/__init__.py 의 _DOMAINS 에 "metro" 가 이미 들어 있으므로 이 패키지만
있으면 자동으로 등록된다(등록부를 손댈 필요 없다).

툴이 늘면 여기 _MODULES 에 이름만 추가한다. lot/ 과 같은 규약이다 —
하나가 실패해도 나머지는 등록된다(tools/__init__.py 의 _register).
"""

from __future__ import annotations

from importlib import import_module

# 등록 순서 = 툴 목록 순서.
_MODULES = ("extract_cpk_ppk",)


def register(server) -> None:
    from ... import _register

    mods = []
    for name in _MODULES:
        try:
            mods.append(import_module(f".{name}", __name__))
        except Exception as e:
            print(f"[MCP] 툴 등록 실패(quality.metro.{name}): {e!r}", flush=True)
    _register(server, mods)
