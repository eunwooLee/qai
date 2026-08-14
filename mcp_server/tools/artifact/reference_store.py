from __future__ import annotations

import asyncio
import json
import os
import secrets
import string
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd
from filelock import FileLock

from .service_result_adapter import load_service_tabs


def get_reference_root() -> Path:
    """reference 저장 루트. qai_result/qai_csv_history 와 같은 규칙 — __file__ 기준으로
    레포 루트를 잡는다(env var 불필요, 실행 방식과 무관하게 항상 같은 경로).

    mcp_server/tools/artifact/reference_store.py → parents[3] = 레포 루트.
    (예전엔 HERMES_HOME 환경변수에서 .parent 로 레포 루트를 역산했는데, 이 파일이
    도는 app_server 프로세스에는 그 값이 없을 수 있고 — MCP 툴은 게이트웨이 설정을
    몰라도 되게 설계돼 있다 — 있어도 HERMES_HOME 이 전역 ~/.hermes 를 가리키면
    엉뚱한 위치가 조용히 골라졌다.)
    """
    root = Path(__file__).resolve().parents[3] / "qai_reference"
    root.mkdir(parents=True, exist_ok=True)
    return root


def create_reference_id(random_length: int = 10) -> str:
    issued_at = datetime.now().strftime("%Y%m%d_%H%M%S%f")
    alphabet = string.ascii_letters + string.digits
    random_text = "".join(secrets.choice(alphabet) for _ in range(random_length))
    return f"REF_{issued_at}_{random_text}"


def make_data_ref(*, result_id: str, tab_index: int) -> str:
    return f"DATA::{result_id}::{tab_index}"


def get_reference_data_path(reference_id: str) -> Path:
    return get_reference_root() / f"{reference_id}_data.json"


def get_reference_meta_path(reference_id: str) -> Path:
    return get_reference_root() / f"{reference_id}_meta.json"


def _data_lock_path(reference_id: str) -> Path:
    return get_reference_root() / f"{reference_id}_data.lock"


def _meta_lock_path(reference_id: str) -> Path:
    return get_reference_root() / f"{reference_id}_meta.lock"


def _append_json_items_sync(*, path: Path, lock_path: Path, root_key: str, items: Sequence[Mapping[str, Any]]) -> Path:
    if not items:
        print('error - no item')
        return path
    encoded = ",".join(
        json.dumps(dict(item), ensure_ascii=False, separators=(",", ":"), default=str)
        for item in items
    ).encode("utf-8")
    with FileLock(str(lock_path)):
        if not path.exists():
            with path.open("wb") as file:
                file.write(f'{{"{root_key}":['.encode("utf-8"))
                file.write(encoded)
                file.write(b"]}")
            return path
        with path.open("r+b") as file:
            file.seek(0, os.SEEK_END)
            if file.tell() < 3:
                raise RuntimeError(f"손상된 reference 파일: {path}")
            file.seek(-2, os.SEEK_END)
            if file.read(2) != b"]}":
                raise RuntimeError(f"JSON 종료 구조 오류: {path}")
            file.seek(-3, os.SEEK_END)
            previous = file.read(1)
            separator = b"" if previous == b"[" else b","
            file.seek(-2, os.SEEK_END)
            file.write(separator)
            file.write(encoded)
            file.write(b"]}")
            file.truncate()
    return path


def _read_json_list_sync(*, path: Path, lock_path: Path, root_key: str) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with FileLock(str(lock_path)):
        with path.open("r", encoding="utf-8") as file:
            payload = json.load(file)
    items = payload.get(root_key, [])
    if not isinstance(items, list):
        raise ValueError(f"{root_key} 형식 오류: {path}")
    return items


async def read_reference_meta(reference_id: str) -> list[dict[str, Any]]:
    return await asyncio.to_thread(
        _read_json_list_sync,
        path=get_reference_meta_path(reference_id),
        lock_path=_meta_lock_path(reference_id),
        root_key="executions",
    )


async def read_reference_data(reference_id: str) -> list[dict[str, Any]]:
    return await asyncio.to_thread(
        _read_json_list_sync,
        path=get_reference_data_path(reference_id),
        lock_path=_data_lock_path(reference_id),
        root_key="datasets",
    )


def _build_outputs(*, result_id: str, tabs: Sequence[Mapping[str, Any]], output_meanings: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    meanings = output_meanings or {}
    outputs: list[dict[str, Any]] = []
    for index, tab in enumerate(tabs):
        title = str(tab.get("title", f"tab_{index}"))
        outputs.append({
            "data_ref": make_data_ref(result_id=result_id, tab_index=index),
            "result_id": result_id,
            "tab_index": index,
            "title": title,
            "meaning": str(meanings.get(title, title)),
        })
    return outputs


async def append_tool_execution(
    *,
    reference_id: str,
    tool_name: str,
    result_id: str,
    tabs: Sequence[Mapping[str, Any]],
    input_summary: str = "",
    output_meanings: Mapping[str, str] | None = None,
    source_refs: Sequence[str] | None = None,
) -> dict[str, Any]:
    outputs = _build_outputs(result_id=result_id, tabs=tabs, output_meanings=output_meanings)

    data_items = [
        {
            "tool_name": tool_name,
            "result_id": result_id,
            "data_ref": output["data_ref"],
            "title": output["title"],
            "columns": tab.get("columns", []),
            "rows": tab.get("rows", []),
        }
        for output, tab in zip(outputs, tabs, strict=True)
    ]

    meta_item = {
        "tool_name": tool_name,
        "result_id": result_id,
        "source_refs": list(source_refs or []),
        "input_summary": input_summary,
        "outputs": outputs,
    }

    await asyncio.gather(
        asyncio.to_thread(
            _append_json_items_sync,
            path=get_reference_data_path(reference_id),
            lock_path=_data_lock_path(reference_id),
            root_key="datasets",
            items=data_items,
        ),
        asyncio.to_thread(
            _append_json_items_sync,
            path=get_reference_meta_path(reference_id),
            lock_path=_meta_lock_path(reference_id),
            root_key="executions",
            items=[meta_item],
        ),
    )
    return meta_item


async def load_data_refs(*, reference_id: str, data_refs: Sequence[str] | None) -> dict[str, pd.DataFrame]:
    """
    모든 QAI Tool의 공통 선행 데이터 loader.
    source_refs 0~N개를 정확한 result_id/tab_index로 해석하여 DataFrame으로 복원합니다.
    큰 reference_id_data.json 전체는 읽지 않습니다.
    """
    if not data_refs:
        return {}

    ordered_refs = list(dict.fromkeys(str(x) for x in data_refs))
    executions = await read_reference_meta(reference_id)
    locator: dict[str, tuple[str, int]] = {}

    for execution in executions:
        for output in execution.get("outputs", []):
            data_ref = str(output.get("data_ref", ""))
            if data_ref in ordered_refs:
                locator[data_ref] = (str(output["result_id"]), int(output["tab_index"]))

    missing = [data_ref for data_ref in ordered_refs if data_ref not in locator]
    if missing:
        raise ValueError(f"reference_id={reference_id}에서 찾지 못한 source_refs: {missing}")

    result_cache: dict[str, list[dict[str, Any]]] = {}
    source_data: dict[str, pd.DataFrame] = {}

    for data_ref in ordered_refs:
        result_id, tab_index = locator[data_ref]
        if result_id not in result_cache:
            result_cache[result_id] = await load_service_tabs(result_id)
        tabs = result_cache[result_id]
        if tab_index >= len(tabs):
            raise IndexError(f"result_id={result_id}에 tab_index={tab_index}가 없습니다.")
        source_data[data_ref] = pd.DataFrame(tabs[tab_index].get("rows", []))

    return source_data


async def find_source_refs(
    *,
    reference_id: str,
    tool_names: Sequence[str] | None = None,
    title_contains: str | None = None,
    input_contains: str | None = None,
    limit: int = 20,
) -> list[dict[str, str]]:
    """선택이 애매할 때만 쓰는 meta 검색 helper. rawdata는 읽지 않습니다."""
    executions = await read_reference_meta(reference_id)
    tool_name_set = set(tool_names or [])
    candidates: list[dict[str, str]] = []

    for execution in executions:
        if tool_name_set and execution.get("tool_name") not in tool_name_set:
            continue
        input_summary = str(execution.get("input_summary", ""))
        if input_contains and input_contains.lower() not in input_summary.lower():
            continue
        for output in execution.get("outputs", []):
            title = str(output.get("title", ""))
            if title_contains and title_contains.lower() not in title.lower():
                continue
            candidates.append({
                "data_ref": str(output["data_ref"]),
                "tool_name": str(execution.get("tool_name", "")),
                "title": title,
                "meaning": str(output.get("meaning", "")),
                "input_summary": input_summary,
            })

    return candidates[-limit:]


def compact_tool_response(*, reference_id: str, result_id: str, outputs: Sequence[Mapping[str, Any]], content: str | None, summary: str | None) -> dict[str, Any]:
    return {
        "reference_id": reference_id,
        "result_id": result_id,
        "outputs": [
            {
                "data_ref": str(output["data_ref"]),
                "title": str(output["title"]),
                "meaning": str(output.get("meaning", "")),
            }
            for output in outputs
        ],
        "content": content,
        "summary": summary,
    }
