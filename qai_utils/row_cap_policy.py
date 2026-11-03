"""row_cap_policy.yaml(툴별 행 수 상한 정책)을 읽어 각 사용처가 쓰는 모양으로 내준다.

툴별 cap 값을 한 곳에서 관리한다. 파일이 바뀌면 다시 읽는다(mtime).
row_cap.py 에는 툴 목록을 두지 않는다 — 정책 데이터는 이 YAML 파일이 단일 진실 공급원.

  get_cap(name)       툴 이름 → cap 값 (int). 정책에 없으면 None
  tool_names()        정책에 등록된 모든 툴 이름 (set)
  reload()            캐시 무시하고 강제 재로딩 (테스트용)

⚠️ 이 모듈은 stdlib + PyYAML 만 쓴다(row_cap 이 무거운 의존성 없이 import 되어야 한다).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

POLICY_FILE = Path(__file__).resolve().parent.parent / "row_cap_policy.yaml"

_cache: dict = {}


def _is_enabled() -> bool:
    """env QAI_ROW_CAP_POLICY=0 으로 정책 전체를 끌 수 있다 (비상 정지 스위치)."""
    return os.environ.get("QAI_ROW_CAP_POLICY", "1").strip() not in (
        "0", "false", "False", "",
    )


def _load() -> dict:
    """row_cap_policy.yaml 을 읽고 검사한다. 파일이 바뀌면 다시 읽는다(mtime).

    파일이 없으면 빈 정책(모든 툴이 기본 1M cap)으로 동작한다 — 안전한 실패.
    """
    if not POLICY_FILE.exists():
        return {"tools": []}
    mtime = POLICY_FILE.stat().st_mtime
    if _cache.get("mtime") == mtime:
        return _cache["data"]
    import yaml
    data = yaml.safe_load(POLICY_FILE.read_text(encoding="utf-8")) or {}
    tools = data.get("tools") or []
    if not isinstance(tools, list):
        raise ValueError(f"{POLICY_FILE.name}: tools 가 리스트가 아니다")
    seen: set[str] = set()
    for t in tools:
        name = str(t.get("name") or "").strip()
        if not name:
            raise ValueError(f"{POLICY_FILE.name}: name 이 없는 항목이 있다: {t!r}")
        if name in seen:
            raise ValueError(f"{POLICY_FILE.name}: 툴 이름이 겹친다: {name}")
        seen.add(name)
        mr = t.get("max_rows")
        if mr is None:
            raise ValueError(f"{POLICY_FILE.name}: {name} 의 max_rows 가 없다")
        try:
            int(mr)
        except (TypeError, ValueError):
            raise ValueError(
                f"{POLICY_FILE.name}: {name} 의 max_rows 가 정수가 아니다: {mr!r}")
        if int(mr) < 0:
            raise ValueError(
                f"{POLICY_FILE.name}: {name} 의 max_rows 는 0 이상이어야 한다: {mr}")
    _cache.update(mtime=mtime, data=data)
    return data


def get_cap(tool_name: str) -> Optional[int]:
    """툴 이름 → cap 값. 정책에 없거나 비활성화면 None (기본 로직 사용)."""
    if not _is_enabled():
        return None
    for t in _load().get("tools") or []:
        if t.get("name") == tool_name:
            return int(t.get("max_rows") or 0)
    return None


def tool_names() -> set[str]:
    """정책에 등록된 모든 툴 이름."""
    if not _is_enabled():
        return set()
    return {t["name"] for t in _load().get("tools") or []}


def reload() -> None:
    """캐시 무시 강제 재로딩 (테스트용)."""
    _cache.pop("mtime", None)
    _cache.pop("data", None)
