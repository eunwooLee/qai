from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import string
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd
from filelock import FileLock

from .service_result_adapter import load_service_tabs, load_service_tabs_sync

logger = logging.getLogger(__name__)


def get_reference_root() -> Path:
    # mcp_server/tools/artifact/reference_store.py → parents[3] = 레포 루트
    # qai_result/qai_csv_history 와 같은 규칙(__file__ 기준, env var 불필요)
    root = Path(__file__).resolve().parents[3] / "qai_reference"
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_session_root() -> Path:
    root = get_reference_root() / "sessions"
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


def get_reference_context_path(reference_id: str) -> Path:
    return get_reference_root() / f"{reference_id}_context.json"


def _data_lock_path(reference_id: str) -> Path:
    return get_reference_root() / f"{reference_id}_data.lock"


def _meta_lock_path(reference_id: str) -> Path:
    return get_reference_root() / f"{reference_id}_meta.lock"


def _context_lock_path(reference_id: str) -> Path:
    return get_reference_root() / f"{reference_id}_context.lock"


def _session_key(session_id: str) -> str:
    return hashlib.sha256(str(session_id).encode("utf-8")).hexdigest()[:24]


def get_session_index_path(session_id: str) -> Path:
    return get_session_root() / f"{session_id}.json"
    #return get_session_root() / f"{_session_key(session_id)}.json"


def _session_lock_path(session_id: str) -> Path:
    return get_session_root() / f"{session_id}.lock"
    #return get_session_root() / f"{_session_key(session_id)}.lock"


def _append_json_items_sync(
    *,
    path: Path,
    lock_path: Path,
    root_key: str,
    items: Sequence[Mapping[str, Any]],
) -> Path:
    if not items:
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


def _write_json_sync(*, path: Path, lock_path: Path, payload: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(lock_path)):
        temp = path.with_suffix(path.suffix + ".tmp")
        with temp.open("w", encoding="utf-8") as file:
            json.dump(dict(payload), file, ensure_ascii=False, separators=(",", ":"), default=str)
        os.replace(temp, path)
    return path


def _read_json_sync(*, path: Path, lock_path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with FileLock(str(lock_path)):
        with path.open("r", encoding="utf-8") as file:
            payload = json.load(file)
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object 형식 오류: {path}")
    return payload


def register_reference_context_sync(
    *,
    reference_id: str,
    session_id: str,
    user_message: str = "",
) -> None:
    """
    새 사용자 turn 시작 시 plugin(pre_llm_call)이 호출합니다.
    rawdata가 아니라 reference_id와 질문 preview만 session index에 저장합니다.
    """
    now = datetime.now().isoformat(timespec="milliseconds")
    message_preview = " ".join(str(user_message).split())[:500]

    context = {
        "reference_id": str(reference_id),
        "session_id": str(session_id),
        "created_at": now,
        "user_message": message_preview,
    }
    _write_json_sync(
        path=get_reference_context_path(reference_id),
        lock_path=_context_lock_path(reference_id),
        payload=context,
    )

    session_path = get_session_index_path(session_id)
    session_lock = _session_lock_path(session_id)
    with FileLock(str(session_lock)):
        if session_path.exists():
            with session_path.open("r", encoding="utf-8") as file:
                payload = json.load(file)
        else:
            payload = {"session_id": str(session_id), "references": []}

        refs = payload.setdefault("references", [])
        if not any(str(item.get("reference_id")) == str(reference_id) for item in refs):
            refs.append({
                "reference_id": str(reference_id),
                "created_at": now,
                "user_message": message_preview,
            })

        temp = session_path.with_suffix(session_path.suffix + ".tmp")
        with temp.open("w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False, separators=(",", ":"), default=str)
        os.replace(temp, session_path)


def read_reference_context_sync(reference_id: str) -> dict[str, Any]:
    return _read_json_sync(
        path=get_reference_context_path(reference_id),
        lock_path=_context_lock_path(reference_id),
    )


def list_session_references_sync(
    *,
    session_id: str,
    exclude_reference_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, str]]:
    payload = _read_json_sync(
        path=get_session_index_path(session_id),
        lock_path=_session_lock_path(session_id),
    )
    refs = [
        {
            "reference_id": str(item.get("reference_id", "")),
            "created_at": str(item.get("created_at", "")),
            "user_message": str(item.get("user_message", "")),
        }
        for item in payload.get("references", [])
        if item.get("reference_id")
        and str(item.get("reference_id")) != str(exclude_reference_id or "")
    ]
    if limit is not None:
        refs = refs[-limit:]
    return refs


def list_reference_scope_sync(
    *,
    reference_id: str,
    scope: str = "current",
    reference_ids: Sequence[str] | None = None,
) -> list[str]:
    """current 또는 같은 Hermes session 안에서 검색할 reference_id 목록을 반환합니다."""
    scope = str(scope or "current").lower()
    explicit = [str(x) for x in (reference_ids or []) if str(x).strip()]

    if scope not in {"current", "session"}:
        raise ValueError("scope는 'current' 또는 'session'이어야 합니다.")

    if scope == "current":
        allowed = [str(reference_id)]
    else:
        context = read_reference_context_sync(reference_id)
        session_id = str(context.get("session_id", "")).strip()
        if not session_id:
            # 구버전 reference처럼 context 파일이 없는 경우 현재 질문만 허용합니다.
            allowed = [str(reference_id)]
        else:
            prior = list_session_references_sync(session_id=session_id)
            allowed = [str(item["reference_id"]) for item in prior]
            if str(reference_id) not in allowed:
                allowed.append(str(reference_id))

    if explicit:
        allowed_set = set(allowed)
        # 다른 session reference_id를 임의로 지정해도 검색되지 않도록 교집합만 허용합니다.
        allowed = [ref for ref in explicit if ref in allowed_set]

    return list(dict.fromkeys(allowed))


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


def _build_outputs(
    *,
    result_id: str,
    tabs: Sequence[Mapping[str, Any]],
    output_meanings: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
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
    # 계약 검사 — 빈 결과는 [] 다. None 은 "안 채웠다" 는 뜻이라 버그다.
    #
    # 왜 조용히 [] 로 바꾸지 않는가
    # ───────────────────────────────────────────────────────────────────────
    # 그냥 통과시키면 넘긴 툴의 버그가 영영 안 고쳐지고, 사용자는 "그런 항목이
    # 없습니다" 라는 **틀린 답**을 받는다(실제로는 툴이 데이터를 안 넘긴 것).
    # 빈 결과의 표현은 이미 [] 로 정해져 있다(get_lot_info 의 empty 참고).
    #
    # 여기서 검사하는 이유는 tool_name 을 아는 유일한 자리라서다. _build_outputs
    # 안에서 터지면 traceback 이 reference_store 만 가리켜, 정작 어느 툴이
    # 범인인지 안 보인다(실측 사고: quality_metro_get_spc_grade_item — 그 이름은
    # traceback 어디에도 없었다).
    #
    # 이 예외는 등록 경계의 가드가 정상 결과로 바꿔 준다 — 서버 전체가 아니라
    # 이 호출 하나만 실패한다(mcp_server/tools/__init__.py 상단 참고).
    if tabs is None:
        raise TypeError(
            f"{tool_name} 이(가) tabs=None 을 넘겼습니다 — 계약 위반입니다. "
            f"빈 결과면 [] 를 넘기세요(result_id={result_id!r}). "
            f"조회 결과가 없을 때도 tabs 는 반드시 리스트여야 합니다."
        )
    outputs = _build_outputs(result_id=result_id, tabs=tabs, output_meanings=output_meanings)

    # 기존 v2와의 호환성을 위해 reference_id_data.json 저장은 유지합니다.
    # 이미 원본 result_id 파일만 쓰기로 했다면 아래 data_items + 첫 번째 append를 제거해도 됩니다.
    # data_items = [
    #     {
    #         "tool_name": tool_name,
    #         "result_id": result_id,
    #         "data_ref": output["data_ref"],
    #         "title": output["title"],
    #         "columns": tab.get("columns", []),
    #         "rows": tab.get("rows", []),
    #     }
    #     for output, tab in zip(outputs, tabs, strict=True)
    # ]
    meta_item = {
        "tool_name": tool_name,
        "result_id": result_id,
        "source_refs": list(source_refs or []),
        "input_summary": input_summary,
        "outputs": outputs,
    }
    # 툴 호출마다 stdout 으로 meta 전체를 뱉으면(특히 SQL 처럼 탭이 여러 개면)
    # 게이트웨이 로그가 결과 메타로 덮인다. 필요할 때만 켠다.
    logger.debug("append_tool_execution %s", meta_item)

    await asyncio.gather(
        # asyncio.to_thread(
        #     _append_json_items_sync,
        #     path=get_reference_data_path(reference_id),
        #     lock_path=_data_lock_path(reference_id),
        #     root_key="datasets",
        #     items=data_items,
        # ),
        asyncio.to_thread(
            _append_json_items_sync,
            path=get_reference_meta_path(reference_id),
            lock_path=_meta_lock_path(reference_id),
            root_key="executions",
            items=[meta_item],
        ),
    )
    return meta_item


def register_execution_sync(
    *,
    reference_id: str,
    tool_name: str,
    result_id: str,
    tabs: Sequence[Mapping[str, Any]],
    input_summary: str = "",
) -> dict[str, Any]:
    """툴이 아닌 곳에서 만든 결과를 이번 턴 실행 기록에 넣는다(sync — 플러그인 훅용).

    지금은 붙여넣은 엑셀 표(qai_utils.pasted_table.register_for_turn)가 쓴다. 넣고 나면
    data_ref·find_source_refs·execute_code 스테이징·소유권 판정이 툴 결과와 똑같이 동작한다.
    tabs 는 data_ref 를 만들 탭 수·제목만 본다(rows 불필요).
    """
    outputs = _build_outputs(result_id=result_id, tabs=tabs)
    meta_item = {
        "tool_name": tool_name,
        "result_id": result_id,
        "source_refs": [],
        "input_summary": input_summary,
        "outputs": outputs,
    }
    _append_json_items_sync(
        path=get_reference_meta_path(reference_id),
        lock_path=_meta_lock_path(reference_id),
        root_key="executions",
        items=[meta_item],
    )
    return meta_item


def _find_source_refs_sync(
    *,
    reference_id: str,
    scope: str = "current",
    reference_ids: Sequence[str] | None = None,
    tool_names: Sequence[str] | None = None,
    title_contains: str | None = None,
    input_contains: str | None = None,
    meaning_contains: str | None = None,
    limit: int = 20,
) -> list[dict[str, str]]:
    """meta-only 검색. scope='session'이면 현재 Hermes session의 이전 질문까지 검색합니다."""
    refs = list_reference_scope_sync(
        reference_id=reference_id,
        scope=scope,
        reference_ids=reference_ids,
    )
    tool_name_set = set(str(x) for x in (tool_names or []))
    candidates: list[dict[str, str]] = []

    for origin_reference_id in refs:
        executions = _read_json_list_sync(
            path=get_reference_meta_path(origin_reference_id),
            lock_path=_meta_lock_path(origin_reference_id),
            root_key="executions",
        )
        origin_context = read_reference_context_sync(origin_reference_id)
        question = str(origin_context.get("user_message", ""))

        for execution in executions:
            if tool_name_set and str(execution.get("tool_name")) not in tool_name_set:
                continue
            input_summary = str(execution.get("input_summary", ""))
            if input_contains and input_contains.lower() not in input_summary.lower():
                continue
            for output in execution.get("outputs", []):
                title = str(output.get("title", ""))
                meaning = str(output.get("meaning", ""))
                if title_contains and title_contains.lower() not in title.lower():
                    continue
                if meaning_contains and meaning_contains.lower() not in meaning.lower():
                    continue
                candidates.append({
                    "data_ref": str(output["data_ref"]),
                    "origin_reference_id": str(origin_reference_id),
                    "tool_name": str(execution.get("tool_name", "")),
                    "title": title,
                    "meaning": meaning,
                    "input_summary": input_summary,
                    "question": question,
                })

    return candidates[-max(1, int(limit)):]


def _meta_has_result_sync(reference_id: str, result_id: str) -> bool:
    """이 reference_id 의 meta 가 해당 result_id 를 담고 있는가."""
    try:
        executions = _read_json_list_sync(
            path=get_reference_meta_path(reference_id),
            lock_path=_meta_lock_path(reference_id),
            root_key="executions",
        )
    except Exception as e:
        # "모르면 막지 않는다" 가 원칙이라 False(=근거 없음)로 넘긴다. 다만 meta
        # 읽기가 계속 깨지면 소유권 검증이 통째로 무력해지므로 로그는 남긴다.
        print(f"[MCP] meta 읽기 실패(소유권 판정 생략) reference_id={reference_id!r}: {e!r}",
              flush=True)
        return False
    for execution in executions:
        if str(execution.get("result_id", "")) == result_id:
            return True
        for output in execution.get("outputs", []):
            if str(output.get("result_id", "")) == result_id:
                return True
    return False


def check_result_ownership_sync(*, reference_id: str, result_id: str) -> dict[str, Any]:
    """result_id 가 이 reference_id 의 **세션 소유**인지 판정한다.

    왜 필요한가 — resolve_ref 는 qai_result **전체**를 glob 해서 8자리 핸들을
    파일로 되짚는다. 세션 개념이 없으므로, 남의 ref 8자리를 알면(또는 찍으면)
    그 파일이 열린다. 지금은 단일 사용자 데스크톱이라 실害가 없지만, execute_code
    처럼 **신뢰할 수 없는 코드**가 이 경로에 닿는 순간 그대로 구멍이 된다.

    판정은 셋이다. 핵심은 **"모르면 막지 않는다"** 는 것:

        own      내 세션 범위의 meta 에 있다            → 허용
        foreign  meta 에 있는데 **다른 세션 것뿐**이다  → 차단
        unknown  어느 meta 에도 없다                    → 허용(단, 근거 없음)

    unknown 을 허용하는 이유: meta 는 finish_tool_execution 을 쓰는 툴만 남긴다.
    실측으로 결과 파일 221개 중 meta 가 있는 건 20개뿐이라(≈9%), unknown 을 막으면
    마이그레이션 전에 쌓인 결과와 아직 전환 안 된 툴의 결과가 **전부** 열리지
    않는다. 반대로 foreign 은 "남의 것"이라는 적극적 증거가 있는 경우라 막아도
    오탐이 없다. 툴 전환이 진행될수록 unknown 이 줄고 검증 범위가 저절로 넓어진다.
    """
    result_id = str(result_id)

    # ① 내 세션 범위부터 본다 — 보통 한 세션에 reference 가 한 자릿수라 싸다.
    try:
        mine = list_reference_scope_sync(reference_id=reference_id, scope="session")
    except Exception:
        mine = [str(reference_id)]
    for rid in mine:
        if _meta_has_result_sync(rid, result_id):
            return {"verdict": "own", "owners": []}

    # ② 여기 왔다는 건 내 것이 아니라는 뜻 — 그때만 전체를 훑는다(드문 경로).
    mine_set = set(mine)
    owners: list[str] = []
    try:
        meta_paths = sorted(get_reference_root().glob("*_meta.json"))
    except Exception:
        meta_paths = []
    for path in meta_paths:
        rid = path.name[: -len("_meta.json")]
        if rid in mine_set:
            continue
        if _meta_has_result_sync(rid, result_id):
            owners.append(rid)

    return {"verdict": "foreign" if owners else "unknown", "owners": owners}


async def check_result_ownership(*, reference_id: str, result_id: str) -> dict[str, Any]:
    return await asyncio.to_thread(
        check_result_ownership_sync, reference_id=reference_id, result_id=result_id
    )


async def find_source_refs(
    *,
    reference_id: str,
    scope: str = "current",
    reference_ids: Sequence[str] | None = None,
    tool_names: Sequence[str] | None = None,
    title_contains: str | None = None,
    input_contains: str | None = None,
    meaning_contains: str | None = None,
    limit: int = 20,
) -> list[dict[str, str]]:
    return await asyncio.to_thread(
        _find_source_refs_sync,
        reference_id=reference_id,
        scope=scope,
        reference_ids=reference_ids,
        tool_names=tool_names,
        title_contains=title_contains,
        input_contains=input_contains,
        meaning_contains=meaning_contains,
        limit=limit,
    )


def find_source_refs_sync(**kwargs: Any) -> list[dict[str, str]]:
    """Hermes plugin의 sync hook(transform_tool_result)에서 사용하는 wrapper."""
    return _find_source_refs_sync(**kwargs)


def _load_data_refs_sync(
    *,
    reference_id: str,
    data_refs: Sequence[str] | None,
    skipped: dict[str, str] | None = None,
    consumer_tool_name: str | None = None,
) -> dict[str, pd.DataFrame]:
    """
    모든 QAI Tool의 공통 선행 데이터 loader.

    1) 현재 reference_id meta에서 우선 찾고,
    2) 없으면 같은 Hermes session의 이전 reference_id meta까지 찾습니다.
    3) 실제 rawdata는 원본 result_id 파일에서 필요한 tab만 복원합니다.

    따라서 새 질문에서도 source_refs만 전달하면 이전 질문의 data_ref를 그대로 재사용할 수 있습니다.

    ⚠️ 본체가 sync 인 이유 — Hermes 플러그인 훅이 sync 다
    ───────────────────────────────────────────────────────────────────────────
    execute_code 스테이징은 on_pre_tool_call(sync)에서 일어나는데, 거기서 async
    함수를 부르려고 asyncio.run() 을 쓰면 이미 돌고 있는 이벤트 루프 안이라
    RuntimeError 로 죽는다. 그래서 find_source_refs 와 같은 규약을 따른다 —
    본체는 sync, async 쪽이 to_thread 로 감싼다(그 반대가 아니다).
    """
    if not data_refs:
        return {}

    ordered_refs = list(dict.fromkeys(str(x) for x in data_refs))
    candidate_reference_ids = list_reference_scope_sync(
        reference_id=reference_id,
        scope="session",
    )

    # 현재 질문을 가장 먼저 검색하고, 이후 최근 질문부터 역순으로 검색합니다.
    search_order = [str(reference_id)] + [
        ref for ref in reversed(candidate_reference_ids) if ref != str(reference_id)
    ]

    # (result_id, tab_index, origin_reference_id, tool_name) — tool_name은 D16 소스 cap 자동 유도용
    locator: dict[str, tuple[str, int, str, str]] = {}
    for origin_reference_id in search_order:
        executions = _read_json_list_sync(
            path=get_reference_meta_path(origin_reference_id),
            lock_path=_meta_lock_path(origin_reference_id),
            root_key="executions",
        )
        for execution in executions:
            for output in execution.get("outputs", []):
                data_ref = str(output.get("data_ref", ""))
                # 에이전트가 data_ref(DATA::…::0) 대신 result_id 나 8자리 ref 를 넣는 일이 있다
                # (스킬 표·붙여넣은 표의 표식 줄에는 result_id 만 보인다). 이 세션에 **등록된**
                # 결과의 첫 탭이면 같은 것으로 본다 — 등록되지 않은 결과는 여전히 못 찾는다.
                keys = [data_ref]
                if int(output.get("tab_index") or 0) == 0:
                    rid = str(output.get("result_id", ""))
                    keys += [rid, rid.rsplit("_", 1)[-1].split("-", 1)[0].lower()]
                for key in keys:
                    if key and key in ordered_refs and key not in locator:
                        locator[key] = (
                            str(output["result_id"]),
                            int(output["tab_index"]),
                            origin_reference_id,
                            str(execution.get("tool_name") or ""),
                        )
        if len(locator) == len(ordered_refs):
            break

    missing = [data_ref for data_ref in ordered_refs if data_ref not in locator]
    if missing:
        raise ValueError(
            f"reference_id={reference_id}와 같은 session에서 찾지 못한 source_refs: {missing}"
            + (f" (받는 툴: {consumer_tool_name})" if consumer_tool_name else "")
        )

    result_cache: dict[str, list[dict[str, Any]]] = {}
    source_data: dict[str, pd.DataFrame] = {}

    for data_ref in ordered_refs:
        result_id, tab_index, _origin_reference_id, source_tool_name = locator[data_ref]
        # D16 소비자 툴별 로드 예외: 예외 소비자는 소스 툴의 row_cap에서 로드 상한을 유도한다
        # ("조회가 됐으면 로드도 된다"). 예외 미등록 소비자는 consumer_tool_name이 None이라
        # 기본 게이트(RESULT_MAX_LOAD_ROWS)를 그대로 쓴다.
        load_max_rows = None
        if consumer_tool_name:
            try:
                from qai_utils.row_cap_policy import get_load_limit
                load_max_rows = get_load_limit(consumer_tool_name, source_tool_name)
            except Exception as _e:                                   # noqa: BLE001
                print(f"[ref] load 예외 정책 조회 실패(기본 게이트 사용): {_e}", flush=True)
        if result_id not in result_cache:
            try:
                # max_rows 는 예외 상한이 있을 때만 넘긴다 — 상한 인자를 모르는 adapter 와도 맞는다.
                result_cache[result_id] = (
                    load_service_tabs_sync(result_id, max_rows=load_max_rows)
                    if load_max_rows is not None else load_service_tabs_sync(result_id))
            except Exception as e:                                # noqa: BLE001
                # 통째로 읽기엔 큰 결과(ResultTooLarge) — skipped 를 받은 호출부(스테이징)는
                # 그 표만 빼고 나머지를 넣는다. 받지 않은 호출부엔 그대로 올린다.
                from qai_utils.common import ResultTooLarge
                if skipped is None or not isinstance(e, ResultTooLarge):
                    raise
                result_cache[result_id] = None
                skipped_reason = str(e)
                for r in ordered_refs:
                    if locator.get(r, (None,))[0] == result_id:
                        skipped[r] = skipped_reason
        tabs = result_cache[result_id]
        if tabs is None:
            continue
        if tab_index >= len(tabs):
            raise IndexError(f"result_id={result_id}에 tab_index={tab_index}가 없습니다.")
        source_data[data_ref] = _restore_numeric(
            pd.DataFrame(tabs[tab_index].get("rows", [])))

    return source_data


def load_data_refs_sync(
    *,
    reference_id: str,
    data_refs: Sequence[str] | None,
    skipped: dict[str, str] | None = None,
    consumer_tool_name: str | None = None,
) -> dict[str, pd.DataFrame]:
    """sync 경로용 loader — Hermes 플러그인 훅(on_pre_tool_call)이 sync 라서 필요하다.

    find_source_refs_sync 와 같은 규약이다. async 훅이었다면 load_data_refs 를
    그대로 쓰면 된다.

    skipped 를 주면 통째로 읽기엔 큰 결과는 예외 대신 {data_ref: 사유} 로 남기고 건너뛴다.
    """
    return _load_data_refs_sync(reference_id=reference_id, data_refs=data_refs, skipped=skipped,
                                consumer_tool_name=consumer_tool_name)


async def load_data_refs(
    *,
    reference_id: str,
    data_refs: Sequence[str] | None,
    consumer_tool_name: str | None = None,
    **_ignored: Any,
) -> dict[str, pd.DataFrame]:
    """MCP 툴(async)용 loader. 파일 IO 라 스레드로 내린다 — 이벤트 루프를 막지 않는다.

    consumer_tool_name 을 주면 D16 로드 예외 정책(row_cap_policy.yaml
    result_load_exceptions)이 적용된다 — 예외 소비자는 소스 툴의 row_cap 값을
    로드 상한으로 쓴다.

    모르는 인자(**_ignored)는 받아서 버린다 — 호출부와 이 파일의 버전이 갈려도 툴 호출이
    TypeError 로 죽지 않게(운영 실측: consumer_tool_name 이 빠진 판으로 덮어써져 CPK 툴이 죽었다).
    """
    return await asyncio.to_thread(
        _load_data_refs_sync, reference_id=reference_id, data_refs=data_refs,
        consumer_tool_name=consumer_tool_name
    )


def _restore_numeric(df: pd.DataFrame) -> pd.DataFrame:
    """옛 결과 파일의 측정값 컬럼을 숫자로 되돌린다(하위호환).

    fmt_float 이 예전엔 `"9.500000"` 처럼 **문자열**을 만들어 저장했다. 그 파일을
    그대로 DataFrame 으로 올리면 비교가 사전순이 되어 조용히 틀린 답이 나온다
    ("9.5" > "100.0" 이 참 → UCL 초과 행을 엉뚱하게 지목한다). 저장은 이미
    숫자로 고쳤지만 **이전에 쌓인 결과는 그대로 남아 있으므로**, 읽는 쪽에서도
    한 번 걸러 준다.

    전부 숫자로 변환될 때만 바꾼다 — 하나라도 실패하면 원래 값이 숫자가 아닌
    컬럼이라는 뜻이므로 건드리지 않는다(예: SPEC_ID 같은 코드값).
    """
    from qai_utils.common import is_spec_column

    for col in df.columns:
        # ⚠️ `dtype != object` 로 거르면 안 된다 — pandas 2.x 는 문자열 컬럼을
        #    object 가 아니라 str(StringDtype) 로 추론해서 전부 빠져나간다.
        #    "이미 숫자인가" 로 판정해야 한다.
        if not is_spec_column(col) or pd.api.types.is_numeric_dtype(df[col]):
            continue
        converted = pd.to_numeric(df[col], errors="coerce")
        # 원래 값이 있던 자리가 전부 숫자로 바뀌었는가
        if converted.notna().sum() == df[col].notna().sum():
            df[col] = converted
    return df


def compact_tool_response(
    *,
    reference_id: str,
    result_id: str,
    outputs: Sequence[Mapping[str, Any]],
    content: str | None,
    summary: str | None,
) -> dict[str, Any]:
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
        "summary": summary
    }
