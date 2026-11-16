"""execute_code 가 읽을 데이터를 미리 파일로 꺼내 둔다(스테이징).

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
툴이 LLM 에게 돌려주는 표는 _tabs_sample(n=15) 로 **앞 15행만** 잘라 보낸다
(전체를 실으면 수천 행이 컨텍스트를 다 먹는다). 그래서 LLM 이 execute_code 로
계산하려 하면 손에 든 게 15행뿐이라, 그 15행을 코드에 복붙해서 돌린다 —
10,000행짜리 조회에 대해 "UCL 초과한 행 전부" 같은 질문이 조용히 틀린 답을 냈다.

전체 데이터는 이미 result_id 파일에 있으므로, 실행 **전에** 그걸 꺼내 두면 된다.

왜 HTTP 가 아니라 파일인가
───────────────────────────────────────────────────────────────────────────────
샌드박스(bubblewrap) 안에서는 네트워크가 끊기고(--unshare-net) /tmp 도 새 tmpfs 라
RPC 소켓조차 안 보인다. 그리고 샌드박스 코드가 부를 수 있는 Hermes 내부 툴은
0개다(patches/apply_sandbox_toolgate.py). 즉 **읽기 전용으로 넣어준 파일**만이
데이터가 들어갈 수 있는 유일한 통로다. 0단계 검증도 그 구조(/input + manifest)로
통과했다 — qai_utils/sandbox_check.py 참고.

경로 키가 reference_id 인 이유 — tool_call_id 가 아니다
───────────────────────────────────────────────────────────────────────────────
LLM 은 코드를 **먼저** 쓰고, 이 스테이징은 그 뒤(pre_tool_call)에 돈다. 그래서
경로에 tool_call_id 를 넣으면 LLM 이 코드를 쓸 때 자기 호출 id 를 몰라 읽을 수가
없다. reference_id 는 QAI_REFERENCE_CONTEXT 로 미리 알려주므로 예측 가능하다.

한 턴에 execute_code 가 병렬로 여러 번 불려도 같은 디렉터리를 쓰는데, 내용이
reference_id 에만 의존하므로(현재 질문의 결과 전체) 서로 같은 것을 쓴다. 쓰기는
임시 디렉터리에 만든 뒤 통째로 바꿔치기해 반쯤 쓰인 상태가 안 보이게 한다.

한계 — 같은 배치에서 부르면 데이터가 아직 없다
───────────────────────────────────────────────────────────────────────────────
LLM 이 query_quality_data 와 execute_code 를 **한 응답에** 담으면 둘이 병렬로 돌아
조회 결과가 저장되기 전에 스테이징이 실행된다. 그때는 빈 manifest 가 나가고
(reason 을 실어 준다) LLM 이 다음 라운드에 다시 부르면 된다. 막지는 않는다 —
실패로 만들면 답변 자체가 끊긴다.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from .reference_store import (
    find_source_refs_sync,
    get_reference_root,
    load_data_refs_sync,
)

# ── 상한 ──────────────────────────────────────────────────────────────────────
# 결과 파일은 실측 최대 0.57GB 다. 무제한으로 두면 게이트웨이 메모리를 그대로 먹고,
# 샌드박스에 넣을 파일도 그만큼 커진다. 넘치면 **자르고 manifest 에 표시**한다 —
# 조용히 자르면 LLM 이 전수 계산인 줄 알고 틀린 답을 낸다(15행 문제의 재발).
# 20개: 툴 결과 한 번이 탭 2개(result+rawdata)인 툴이 많다 — 주차별 5회 호출이면 그것만 10개라
#       10 으로는 기준정보 표가 늘 잘려 나갔다(FB-MTS 스킬 실측).
# 100만 행: 로드 상한(RESULT_MAX_LOAD_ROWS)과 맞춘다 — 조회·전달은 되는데 계산만 20만에서
#       잘리면 "전수 계산"이라 믿는 오답이 난다.
# 2GB: 실질 상한은 이것이다. 20열 표 100만 행 ≈ 330MB(orient=table 실측) → 큰 표는 6개 안팎.
#       게이트웨이 메모리는 표를 **한 개씩** 읽고 쓰고 버려서 최고점이 "가장 큰 표 하나" 수준이다.
#       ⚠️ 샌드박스 쪽은 메모리 상한이 없다 — 이 값을 더 올리기 전에 그것부터.
MAX_DATASETS = 20
MAX_ROWS_PER_DATASET = 1_000_000
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024

# 오래된 스테이징은 다음 실행 때 함께 지운다(턴 종료 훅이 없다).
TTL_SECONDS = 6 * 3600

_SAFE = re.compile(r"[^A-Za-z0-9_.=-]")


def get_staging_root() -> Path:
    """qai_reference/qai_result 와 같은 규칙(__file__ 기준)."""
    root = Path(__file__).resolve().parents[3] / "qai_staging"
    root.mkdir(parents=True, exist_ok=True)
    return root


def staging_dir_for(reference_id: str) -> Path:
    """reference_id → 스테이징 디렉터리.

    reference_id 는 `{session_id}+REF_...` 라 '+' 가 들어 있고, session_id 형식은
    클라이언트마다 다르다(UUID 도 있고 `20260825_1245...` 도 실측됐다). 파일명에
    못 쓰는 문자가 섞일 수 있으므로 안전한 문자만 남긴다.

    ⚠️ 구분자를 지우는 것만으로는 부족하다 — '.' 은 파일명에 정상적으로 쓰이는
       문자라 안전 집합에 있는데, 그러면 ".." 가 그대로 통과해 `root/..` 가 되고
       스테이징 루트의 **부모**를 가리킨다. 점만 남는 이름은 따로 걸러낸다.
       (빈 문자열도 마찬가지로 루트 자신이 된다.)
    """
    slug = _SAFE.sub("_", str(reference_id))[:120]
    if not slug.strip(".") or slug in {".", ".."}:
        # 점뿐이거나 비었으면 원본에서 유도한 안정적인 이름으로 대체한다.
        slug = "ref_" + hashlib.sha256(str(reference_id).encode("utf-8")).hexdigest()[:16]
    return get_staging_root() / slug


def cleanup_expired(*, now: float | None = None) -> int:
    """TTL 지난 스테이징 디렉터리를 지운다. 지운 개수를 돌려준다.

    턴이 끝났다는 신호를 받을 훅이 없어서, 다음 스테이징 때 같이 청소한다.
    실패는 무시한다 — 청소가 본 기능을 막으면 안 된다.
    """
    now = time.time() if now is None else now
    removed = 0
    try:
        entries = list(get_staging_root().iterdir())
    except Exception:
        return 0
    for path in entries:
        try:
            if not path.is_dir():
                continue
            if now - path.stat().st_mtime <= TTL_SECONDS:
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
        except Exception:
            continue
    return removed


def _write_atomically(target: Path, files: dict[str, Any], manifest: dict[str, Any]) -> None:
    """임시 디렉터리에 다 쓴 뒤 통째로 바꿔치기한다.

    files 의 값은 본문(str) 이거나, 이미 써 둔 파일(Path — 옮기기만 한다)이다.
    큰 표를 문자열로 다 들고 있다가 한꺼번에 쓰면 그만큼 메모리를 먹어서 후자를 쓴다.

    병렬 execute_code 가 같은 디렉터리를 쓰므로, 한쪽이 쓰는 중간을 다른 쪽이 읽으면
    안 된다. 디렉터리 단위로 교체하면 반쯤 쓰인 상태가 노출되지 않는다.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=".staging-", dir=str(target.parent)))
    try:
        for name, body in files.items():
            if isinstance(body, Path):
                shutil.move(str(body), str(staged / name))
            else:
                (staged / name).write_text(body, encoding="utf-8")
        (staged / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

        # os.replace 는 비어 있지 않은 디렉터리를 못 덮는다(Windows 는 빈 것도 못 덮는다).
        # 이전 것을 옆으로 치웠다가 지운다 — 교체 자체는 rename 두 번이라 짧다.
        previous = None
        if target.exists():
            previous = target.with_name(target.name + f".old-{int(time.time() * 1000)}")
            target.rename(previous)
        staged.rename(target)
        staged = None            # 성공 — 아래 정리에서 건드리지 않는다
        if previous is not None:
            shutil.rmtree(previous, ignore_errors=True)
    finally:
        if staged is not None:
            shutil.rmtree(staged, ignore_errors=True)


def stage_current_turn(*, reference_id: str, data_refs: list[str] | None = None) -> dict[str, Any]:
    """이 질문의 QAI 결과를 파일로 꺼내 두고 manifest 를 돌려준다.

    data_refs 를 주면 그것만, 없으면 현재 질문(scope='current')의 결과 전부를 넣는다.
    어느 쪽이든 load_data_refs_sync 가 **같은 세션 범위**만 읽으므로 남의 데이터는
    들어올 수 없다.

    예외를 밖으로 내보내지 않는다 — 이 함수는 pre_tool_call 훅에서 불리고, 거기서
    터지면 execute_code 자체가 죽는다. 실패는 manifest 의 reason 으로 알린다.
    """
    started = time.time()
    manifest: dict[str, Any] = {
        "reference_id": reference_id,
        "created_at": started,
        "artifacts": [],
        "truncated": False,
    }
    target = staging_dir_for(reference_id)

    try:
        cleanup_expired(now=started)

        refs = [str(x) for x in (data_refs or []) if str(x).strip()]
        labels: dict[str, dict[str, str]] = {}
        if not refs:
            # ⚠️ scope 는 'session' 이어야 한다 — 'current' 로는 거의 항상 빈손이다.
            #    실제 사용은 턴이 갈린다:
            #        턴 1 "LOT 조회해줘"       → 결과가 REF_1 아래 저장
            #        턴 2 "UCL 넘은 것 찾아줘" → execute_code, reference_id=REF_2
            #    scope='current' 면 REF_2 만 뒤지므로 턴 1 의 결과를 못 본다.
            #    조회와 실행이 **같은 턴**일 때만 동작하는 셈인데, 그건 오히려 드물다
            #    (같은 응답에 넣으면 병렬로 돌아 저장 전에 스테이징된다).
            #
            #    범위를 넓혀도 load_data_refs_sync 가 **같은 세션**만 읽으므로 남의
            #    데이터는 들어올 수 없다. 늘어나는 건 "이 사용자의 이전 질문 결과"
            #    뿐이고, 그건 MAX_DATASETS 로 묶는다(최근 것부터).
            found = find_source_refs_sync(reference_id=reference_id, scope="session",
                                          limit=MAX_DATASETS * 4)
            # ⚠️ 여기서 MAX_DATASETS 로 끊지 않는다 — 끊어 버리면 아래의
            #    "후보가 상한보다 많았나" 검사가 영영 안 걸려서 **조용히** 잘린다.
            #    후보를 다 모은 뒤에 자르고 표시한다.
            seen: set[str] = set()
            for item in reversed(found):          # 최근 것부터
                ref = str(item.get("data_ref", ""))
                if not ref or ref in seen:
                    continue
                seen.add(ref)
                refs.append(ref)
                # 여러 개가 올라가므로 LLM 이 **어느 표인지** 골라야 한다.
                labels[ref] = {
                    "title": str(item.get("title", "")),
                    "tool_name": str(item.get("tool_name", "")),
                    "question": str(item.get("question", ""))[:200],
                }

        # 사용자가 붙여넣은 표·스킬 표는 **앞으로 당긴다**(상한에 걸려도 남게). 스킬 절차의
        # 기준정보처럼 질문 맨 처음에 등록돼 "가장 오래된 것" 이 되는데, 그게 계산의 뼈대다 —
        # 최근 것부터 자르면 늘 그것부터 빠졌다.
        try:
            from qai_utils.pasted_table import PASTE_TOOL_NAME as _PASTE
        except Exception:                                         # noqa: BLE001
            _PASTE = "user_pasted_table"
        refs.sort(key=lambda r: 0 if (labels.get(r) or {}).get("tool_name") == _PASTE else 1)

        if not refs:
            manifest["reason"] = (
                "이 세션에서 만들어진 QAI 결과가 아직 없습니다. 데이터 조회 툴을 먼저 "
                "호출해 결과가 저장된 뒤 execute_code 를 다시 부르세요. "
                "(같은 응답에서 조회와 실행을 함께 호출하면 병렬로 돌아 이 상태가 됩니다.)")
            _write_atomically(target, {}, manifest)
            return manifest

        if len(refs) > MAX_DATASETS:
            manifest["truncated"] = True
            manifest["truncated_reason"] = f"데이터셋이 {len(refs)}개라 {MAX_DATASETS}개만 넣었습니다."
            refs = refs[:MAX_DATASETS]

        # ⚠️ 표를 **한 개씩** 읽고 → 파일로 쓰고 → 버린다. 예전엔 전부 메모리에 올린 뒤에
        #    총량을 셌다 — 총량 상한이 디스크만 막고 읽는 동안의 메모리는 못 막았다.
        #    같은 결과 파일의 탭들(result·rawdata)은 한 번에 읽는다(파일을 두 번 파싱하지 않게).
        groups: list[list[str]] = []
        by_rid: dict[str, list[str]] = {}
        for ref in refs:
            rid = ref.split("::")[1] if ref.count("::") >= 2 else ref
            if rid not in by_rid:
                by_rid[rid] = []
                groups.append(by_rid[rid])
            by_rid[rid].append(ref)
        order = {ref: n for n, ref in enumerate(refs)}

        skipped: dict[str, str] = {}
        files: dict[str, Any] = {}
        entries: list[dict[str, Any]] = []
        total_bytes = 0
        target.parent.mkdir(parents=True, exist_ok=True)
        spool = Path(tempfile.mkdtemp(prefix=".spool-", dir=str(target.parent)))
        try:
            for group in groups:
                # 통째로 읽기엔 큰 결과는 그 표만 빼고 넣는다 — 사유를 manifest 에 남겨 LLM 이 안다.
                frames = load_data_refs_sync(reference_id=reference_id, data_refs=group,
                                             skipped=skipped)
                for ref in group:
                    frame = frames.pop(ref, None)
                    if frame is None:
                        continue
                    index = order[ref]
                    rows = len(frame)
                    clipped = rows > MAX_ROWS_PER_DATASET
                    if clipped:
                        frame = frame.head(MAX_ROWS_PER_DATASET)
                        manifest["truncated"] = True
                    name = f"dataset_{index}.json"
                    path = spool / name
                    frame.to_json(path, orient="table")
                    size = path.stat().st_size
                    if total_bytes + size > MAX_TOTAL_BYTES:
                        path.unlink(missing_ok=True)
                        skipped[ref] = (f"총 크기 상한({MAX_TOTAL_BYTES // 1024 // 1024}MB)을 넘어 "
                                        f"넣지 않았습니다({size // 1024 // 1024}MB).")
                        continue
                    total_bytes += size
                    files[name] = path
                    entry = {
                        "data_ref": ref,
                        "path": name,      # manifest 기준 상대 경로 — 5단계에서 /input 으로 바뀐다
                        "rows": int(len(frame)),
                        "total_rows": int(rows),
                        "clipped": bool(clipped),
                        "columns": [str(c) for c in frame.columns],
                    }
                    # 세션 범위라 여러 질문의 결과가 함께 올라간다 — LLM 이 **어느 표인지**
                    # 골라야 하므로 제목과 그때의 질문을 같이 싣는다. 컬럼 목록만으로는
                    # "LOT A 조회" 와 "LOT B 조회" 를 구분할 수 없다.
                    entry.update({k: v for k, v in (labels.get(ref) or {}).items() if v})
                    entries.append(entry)
                    del frame
                del frames
            entries.sort(key=lambda e: order[e["data_ref"]])
            manifest["artifacts"].extend(entries)
            if skipped:
                manifest["truncated"] = True
                manifest["skipped"] = [{"data_ref": r, "reason": why, **(labels.get(r) or {})}
                                       for r, why in skipped.items()]
                if any("총 크기 상한" in why for why in skipped.values()):
                    manifest["truncated_reason"] = (
                        f"총 크기 상한({MAX_TOTAL_BYTES // 1024 // 1024}MB)에 걸려 일부 표를 넣지 "
                        "않았습니다 — skipped 참고.")

            manifest["bytes"] = total_bytes
            manifest["elapsed_ms"] = int((time.time() - started) * 1000)
            _write_atomically(target, files, manifest)
            return manifest
        finally:
            shutil.rmtree(spool, ignore_errors=True)

    except Exception as e:
        manifest["error"] = f"{type(e).__name__}: {e}"
        manifest["reason"] = "스테이징에 실패했습니다 — execute_code 는 그대로 실행됩니다."
        try:
            _write_atomically(target, {}, manifest)
        except Exception:
            pass
        return manifest
