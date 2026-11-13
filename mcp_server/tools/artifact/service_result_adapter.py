from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Sequence

from qai_utils.common import RESULT_DIR


def get_service_result_root() -> Path:
    """SQL/LOT/espec/quality 등 모든 MCP 툴이 실제로 결과를 저장하는 그 폴더.

    qai_utils.common.save_result() 가 쓰는 RESULT_DIR(=qai_result/) 을 그대로
    재사용한다 — 새 폴더를 만들지 않는다. 이전엔 HERMES_HOME 에서 역산한
    qai_service_result/ 라는 별도 폴더를 봤는데, 그 폴더엔 아무도 안 써서
    load_service_tabs 가 항상 FileNotFoundError 였다(save_result 로 저장된
    결과는 전부 qai_result/ 에 있다). RESULT_DIR 을 그대로 쓰면 두 가지가
    공짜로 딸려온다:
      · HERMES_HOME 불필요(RESULT_DIR 자체가 __file__ 기준)
      · resolve_ref/analyze_result(_shared.py) 와 같은 저장소를 보므로,
        quality/ 툴 결과도 기존 ref 체계로 바로 조회 가능해진다.
    """
    return RESULT_DIR


def get_service_result_path(result_id: str) -> Path:
    name = str(result_id).strip()
    if not name:
        raise ValueError("result_id가 비어 있습니다.")
    filename = name if name.endswith(".json") else f"{name}.json"
    return get_service_result_root() / filename


def save_service_tabs_sync(*, result_id: str, tabs: Sequence[dict[str, Any]]) -> Path:
    """예제용. 실제 QAI service가 이미 저장한다면 호출하지 않아도 됩니다."""
    path = get_service_result_path(result_id)
    with path.open("w", encoding="utf-8") as file:
        json.dump({"tabs": list(tabs)}, file, ensure_ascii=False, default=str)
    return path


async def save_service_tabs(*, result_id: str, tabs: Sequence[dict[str, Any]]) -> Path:
    return await asyncio.to_thread(save_service_tabs_sync, result_id=result_id, tabs=tabs)


def load_service_tabs_sync(result_id: str, max_rows: int | None = None, max_mb: int | None = None) -> list[dict[str, Any]]:
    """실제 service result 구조가 다르면 이 함수만 프로젝트 형식에 맞춥니다.

    max_rows / max_mb 는 D16 소비자 툴별 로드 예외 상한(None이면 기본 게이트).
    """
    path = get_service_result_path(result_id)
    if not path.exists():
        raise FileNotFoundError(f"service result 파일을 찾을 수 없습니다: {path}")
    # 통째로 읽기엔 큰 결과는 읽기 전에 거절한다(ResultTooLarge — 메시지가 안내문이다).
    from qai_utils.common import ensure_loadable
    ensure_loadable(path.stem, max_rows=max_rows, max_mb=max_mb)
    with path.open("r", encoding="utf-8") as file:
        payload = json.load(file)
    tabs = payload.get("tabs", [])
    if not isinstance(tabs, list):
        raise ValueError(f"tabs가 list가 아닙니다: {path}")
    return tabs


async def load_service_tabs(result_id: str, max_rows: int | None = None, max_mb: int | None = None) -> list[dict[str, Any]]:
    return await asyncio.to_thread(load_service_tabs_sync, result_id, max_rows, max_mb)
