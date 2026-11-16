"""execute_code 스테이징 — 전체 데이터가 파일로 나가고, 남의 것은 안 섞이는가.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
툴 응답은 앞 15행 샘플만 싣는다(_tabs_sample). LLM 이 그 샘플을 코드에 복붙해
계산하니 10,000행짜리 질문에 조용히 틀린 답이 나왔다. 스테이징은 실행 **전에**
전체 데이터를 파일로 꺼내 두는 일이다.

여기서 확인하는 것
    · 15행이 아니라 전체 행이 나가는가        ← 존재 이유
    · 소비자가 쓰는 코드 그대로 읽히는가      ← manifest → read_json(orient='table')
    · 다른 세션 데이터가 섞이지 않는가
    · 상한을 넘으면 **자르고 표시**하는가     ← 조용히 자르면 15행 문제의 재발이다
    · 결과가 아직 없을 때 죽지 않고 사유를 남기는가
    · 병렬 호출이 반쯤 쓰인 디렉터리를 보지 않는가

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_exec_staging.py
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import mcp_server.tools.artifact.reference_store as rs  # noqa: E402
import mcp_server.tools.artifact.exec_staging as st  # noqa: E402

REF_A, SESSION_A = "sessA+REF_1", "sessA"
REF_B, SESSION_B = "sessB+REF_1", "sessB"
RESULT_A1, RESULT_A2 = "sql_20260825_0000_aaaaaaaa-1111", "lot_20260825_0000_a2a2a2a2-1111"
RESULT_B = "sql_20260825_0000_bbbbbbbb-2222"
N_ROWS = 500        # 15행 샘플보다 훨씬 크게 — 잘림 여부가 드러나야 한다


def _rows(n: int, tag: str) -> list[dict]:
    # 측정값은 옛 형식(문자열), 식별자는 0으로 시작 — dtype 복원까지 같이 본다.
    return [{"LOT_ID": f"{i:07d}", "TAG": tag, "MEASURE_VALUE": f"{9.5 + i:.6f}"}
            for i in range(n)]


def _seed(root: Path, result_dir: Path, reference_id: str, session_id: str,
          results: dict[str, int]) -> None:
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "sessions" / f"{session_id}.json").write_text(
        json.dumps({"references": [{"reference_id": reference_id,
                                    "created_at": "2026-08-25T00:00:00",
                                    "user_message": "q"}]}), encoding="utf-8")
    (root / f"{reference_id}_context.json").write_text(
        json.dumps({"session_id": session_id, "user_message": "q"}), encoding="utf-8")
    (root / f"{reference_id}_meta.json").write_text(
        json.dumps({"executions": [
            {"tool_name": "query_quality_data", "result_id": rid,
             "input_summary": "{}",
             "outputs": [{"data_ref": rs.make_data_ref(result_id=rid, tab_index=0),
                          "result_id": rid, "tab_index": 0,
                          "title": f"표 {rid[:3]}", "meaning": "결과"}]}
            for rid in results]}), encoding="utf-8")

    result_dir.mkdir(parents=True, exist_ok=True)
    for rid, count in results.items():
        rows = _rows(count, rid[:3])
        (result_dir / f"{rid}.json").write_text(
            json.dumps({"tabs": [{"title": f"표 {rid[:3]}",
                                  "columns": [{"field": c} for c in rows[0]],
                                  "rows": rows}]}), encoding="utf-8")


class _Env:
    def __enter__(self):
        import mcp_server.tools.artifact.service_result_adapter as adapter
        self.tmp = Path(tempfile.mkdtemp(prefix="qai-stage-"))
        self.ref_root = self.tmp / "ref"
        self.result_dir = self.tmp / "res"
        self.stage_root = self.tmp / "stage"
        for d in (self.ref_root, self.result_dir, self.stage_root):
            d.mkdir(parents=True)
        self._patches = [
            mock.patch.object(rs, "get_reference_root", lambda: self.ref_root),
            mock.patch.object(st, "get_reference_root", lambda: self.ref_root),
            mock.patch.object(st, "get_staging_root", lambda: self.stage_root),
            mock.patch.object(adapter, "get_service_result_path",
                              lambda rid: self.result_dir / f"{rid}.json"),
        ]
        for p in self._patches:
            p.start()
        _seed(self.ref_root, self.result_dir, REF_A, SESSION_A,
              {RESULT_A1: N_ROWS, RESULT_A2: 42})
        _seed(self.ref_root, self.result_dir, REF_B, SESSION_B, {RESULT_B: 7})
        return self

    def __exit__(self, *exc):
        for p in self._patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        return False


def _read_like_the_agent(reference_id: str):
    """LLM 에게 안내한 것과 **똑같은 코드**로 읽는다 — 안내가 틀리면 여기서 걸린다."""
    import pandas as pd
    base = st.staging_dir_for(reference_id)
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    frames = [pd.read_json(base / art["path"], orient="table")
              for art in manifest["artifacts"]]
    return manifest, frames


# ── 열려야 하는 것 ──────────────────────────────────────────────────────────────

def test_stages_every_row_not_just_the_sample():
    """15행 샘플이 아니라 전체가 나가야 한다 — 이 기능의 존재 이유다."""
    with _Env():
        st.stage_current_turn(reference_id=REF_A)
        manifest, frames = _read_like_the_agent(REF_A)
        assert len(manifest["artifacts"]) == 2, manifest
        assert sorted(len(f) for f in frames) == [42, N_ROWS], [len(f) for f in frames]
        assert manifest["truncated"] is False, manifest


def test_previous_turn_results_are_staged():
    """턴이 갈려도 스테이징돼야 한다 — 운영에서 실제로 빈손이 났던 그 경우다.

        턴 1 "LOT 조회해줘"       → 결과가 REF_1 아래 저장
        턴 2 "UCL 넘은 것 찾아줘" → execute_code, reference_id=REF_2

    scope='current' 였을 때는 REF_2 만 뒤져서 artifacts 가 늘 비었다. 조회와 실행이
    같은 턴일 때만 동작했는데, 그건 오히려 드문 경우다(같은 응답에 넣으면 병렬로
    돌아 저장 전에 스테이징된다).
    """
    with _Env() as env:
        # 같은 세션의 다음 질문 — 이 턴 자체에는 결과가 없다.
        next_ref = "sessA+REF_2"
        (env.ref_root / f"{next_ref}_context.json").write_text(
            json.dumps({"session_id": SESSION_A}), encoding="utf-8")
        index = env.ref_root / "sessions" / f"{SESSION_A}.json"
        payload = json.loads(index.read_text(encoding="utf-8"))
        payload["references"].append(
            {"reference_id": next_ref, "created_at": "2026-08-25T01:00:00",
             "user_message": "UCL 넘은 것 찾아줘"})
        index.write_text(json.dumps(payload), encoding="utf-8")

        manifest = st.stage_current_turn(reference_id=next_ref)
        assert manifest["artifacts"], f"지난 턴 결과가 안 올라갔다: {manifest}"
        assert sorted(a["rows"] for a in manifest["artifacts"]) == [42, N_ROWS], manifest


def test_manifest_labels_let_the_agent_choose():
    """여러 질문의 표가 함께 올라가므로 어느 것인지 구분할 정보가 있어야 한다.

    컬럼 목록만으로는 "LOT A 조회" 와 "LOT B 조회" 를 구분할 수 없다.
    """
    with _Env():
        manifest = st.stage_current_turn(reference_id=REF_A)
        for art in manifest["artifacts"]:
            assert art.get("title"), f"제목이 없다: {art}"
            assert art.get("tool_name"), f"어느 툴 결과인지 없다: {art}"


def test_dtypes_survive_the_round_trip():
    """측정값은 숫자로, 0으로 시작하는 식별자는 문자열로."""
    import pandas as pd
    with _Env():
        st.stage_current_turn(reference_id=REF_A)
        _, frames = _read_like_the_agent(REF_A)
        big = max(frames, key=len)
        assert pd.api.types.is_numeric_dtype(big["MEASURE_VALUE"]), big.dtypes.to_dict()
        assert not pd.api.types.is_numeric_dtype(big["LOT_ID"]), big.dtypes.to_dict()
        assert big["LOT_ID"].iloc[1] == "0000001", big["LOT_ID"].iloc[1]


def test_manifest_records_shape():
    with _Env():
        manifest = st.stage_current_turn(reference_id=REF_A)
        art = next(a for a in manifest["artifacts"] if a["rows"] == N_ROWS)
        assert art["total_rows"] == N_ROWS and art["clipped"] is False, art
        assert set(art["columns"]) == {"LOT_ID", "TAG", "MEASURE_VALUE"}, art
        assert art["data_ref"].startswith("DATA::"), art


def test_only_named_refs_are_staged():
    """data_refs 를 주면 그것만 나간다(장래 source_refs 경로)."""
    with _Env():
        ref = rs.make_data_ref(result_id=RESULT_A2, tab_index=0)
        manifest = st.stage_current_turn(reference_id=REF_A, data_refs=[ref])
        assert len(manifest["artifacts"]) == 1, manifest
        assert manifest["artifacts"][0]["data_ref"] == ref


# ── 막혀야 하는 것 ──────────────────────────────────────────────────────────────

def test_other_session_data_is_not_staged():
    """세션 A 의 스테이징에 세션 B 결과가 섞이면 안 된다."""
    with _Env():
        manifest = st.stage_current_turn(reference_id=REF_A)
        staged = {a["data_ref"] for a in manifest["artifacts"]}
        assert rs.make_data_ref(result_id=RESULT_B, tab_index=0) not in staged, manifest

        # 명시적으로 남의 것을 지목해도 실려서는 안 된다.
        foreign = rs.make_data_ref(result_id=RESULT_B, tab_index=0)
        got = st.stage_current_turn(reference_id=REF_A, data_refs=[foreign])
        assert not got["artifacts"], got
        assert got.get("error"), "남의 data_ref 가 조용히 통과했다"


# ── 상한과 표시 ──────────────────────────────────────────────────────────────────

def test_row_cap_marks_truncated():
    """자르면 **반드시 표시**한다 — 조용히 자르면 15행 문제가 그대로 재발한다."""
    with _Env(), mock.patch.object(st, "MAX_ROWS_PER_DATASET", 100):
        manifest = st.stage_current_turn(reference_id=REF_A)
        assert manifest["truncated"] is True, manifest
        art = next(a for a in manifest["artifacts"] if a["total_rows"] == N_ROWS)
        assert art["rows"] == 100 and art["clipped"] is True, art
        _, frames = _read_like_the_agent(REF_A)
        assert max(len(f) for f in frames) == 100


def test_dataset_cap_marks_truncated():
    with _Env(), mock.patch.object(st, "MAX_DATASETS", 1):
        manifest = st.stage_current_turn(reference_id=REF_A)
        assert len(manifest["artifacts"]) == 1, manifest
        assert manifest["truncated"] is True and manifest.get("truncated_reason"), manifest


def test_pasted_table_survives_dataset_cap():
    """붙여넣은 표·스킬 표는 가장 오래돼도 상한에서 살아남는다(FB-MTS 기준정보 실측)."""
    with _Env() as env:
        root = st.get_reference_root()
        meta_path = root / f"{REF_A}_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        rid = "paste_20260825_0000_cccccccc-3333"
        meta["executions"].insert(0, {          # 맨 앞 = 가장 오래된 것
            "tool_name": "user_pasted_table", "result_id": rid, "input_summary": "{}",
            "outputs": [{"data_ref": rs.make_data_ref(result_id=rid, tab_index=0),
                         "result_id": rid, "tab_index": 0, "title": "스킬 표 기준정보",
                         "meaning": "결과"}]})
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        rows = _rows(13, "ref")
        (env.result_dir / f"{rid}.json").write_text(json.dumps({"tabs": [{
            "title": "스킬 표 기준정보", "columns": [{"field": c} for c in rows[0]],
            "rows": rows}]}), encoding="utf-8")
        with mock.patch.object(st, "MAX_DATASETS", 1):
            manifest = st.stage_current_turn(reference_id=REF_A)
        assert [a["data_ref"] for a in manifest["artifacts"]] == [
            rs.make_data_ref(result_id=rid, tab_index=0)], manifest
        assert manifest["truncated"] is True


def test_byte_cap_skips_only_the_big_one_and_loads_one_by_one():
    """총량을 넘는 표만 빼고 나머지는 넣는다. 표는 결과 파일 단위로 **하나씩** 읽는다
    (예전엔 전부 메모리에 올린 뒤 총량을 셌다 — 총량 상한이 메모리를 못 막았다)."""
    calls: list[list[str]] = []
    real = st.load_data_refs_sync

    def spy(**kw):
        calls.append(list(kw["data_refs"]))
        return real(**kw)

    with _Env(), mock.patch.object(st, "load_data_refs_sync", spy), \
            mock.patch.object(st, "MAX_TOTAL_BYTES", 20_000):     # 42행은 들어가고 500행은 넘친다
        manifest = st.stage_current_turn(reference_id=REF_A)
    assert all(len(c) == 1 for c in calls) and len(calls) == 2, calls
    assert [a["total_rows"] for a in manifest["artifacts"]] == [42], manifest
    assert manifest["truncated"] is True and "크기 상한" in manifest["truncated_reason"]
    assert any("총 크기 상한" in s["reason"] for s in manifest["skipped"]), manifest


def test_byte_cap_marks_truncated():
    with _Env(), mock.patch.object(st, "MAX_TOTAL_BYTES", 500):
        manifest = st.stage_current_turn(reference_id=REF_A)
        assert manifest["truncated"] is True, manifest
        assert "크기 상한" in manifest.get("truncated_reason", ""), manifest


# ── 데이터가 없을 때 ────────────────────────────────────────────────────────────

def test_no_results_yet_leaves_a_reason():
    """세션에 결과가 하나도 없으면 사유를 남긴다.

    첫 질문부터 execute_code 를 부르거나, 조회와 실행을 같은 응답에 담아 병렬로
    돌아 저장 전에 스테이징된 경우다. 죽이지 않고 사유를 남겨 LLM 이 다음 라운드에
    다시 부르게 한다.

    ⚠️ 같은 **세션**에 결과가 없어야 한다 — scope 가 session 이라 같은 세션의 지난
       질문 결과는 올라온다(그게 이 기능의 요점이다).
    """
    with _Env():
        empty_session, empty_ref = "sessEMPTY", "sessEMPTY+REF_1"
        root = st.get_reference_root()
        (root / "sessions" / f"{empty_session}.json").write_text(
            json.dumps({"references": [{"reference_id": empty_ref,
                                        "created_at": "2026-08-25T00:00:00",
                                        "user_message": "첫 질문"}]}), encoding="utf-8")
        (root / f"{empty_ref}_context.json").write_text(
            json.dumps({"session_id": empty_session}), encoding="utf-8")

        manifest = st.stage_current_turn(reference_id=empty_ref)
        assert manifest["artifacts"] == [], manifest
        assert "아직 없습니다" in manifest.get("reason", ""), manifest
        # manifest 파일 자체는 있어야 한다 — 없으면 코드가 열다가 죽는다.
        assert (st.staging_dir_for(empty_ref) / "manifest.json").is_file()


def test_failure_does_not_raise():
    """스테이징이 터져도 예외를 밖으로 내보내면 안 된다(execute_code 가 죽는다)."""
    with _Env(), mock.patch.object(st, "load_data_refs_sync",
                                   side_effect=RuntimeError("boom")):
        manifest = st.stage_current_turn(reference_id=REF_A)
        assert "boom" in manifest.get("error", ""), manifest


# ── 경로·정리 ────────────────────────────────────────────────────────────────────

def test_path_stays_inside_the_staging_root():
    """reference_id 에는 '+' 가 들어 있고 session_id 형식도 제각각이다(UUID 도,
    `20260825_1245...` 도 실측됐다). 무엇이 들어와도 스테이징 루트를 벗어나면 안 된다.

    문자열 패턴이 아니라 **경로 봉쇄**를 본다 — `.._.._etc_passwd` 처럼 점이 남아도
    구분자가 없으면 단일 세그먼트라 탈출이 불가능하다. 중요한 건 결과 경로다.
    """
    with _Env():
        root = st.get_staging_root().resolve()
        for raw in ("sessA+REF_1", "20260825_1245+REF_x", "../../etc/passwd",
                    "a/b\\c", "..", ".", "", "x" * 500):
            resolved = st.staging_dir_for(raw).resolve()
            assert resolved.parent == root, f"{raw!r} → {resolved}"
            assert resolved != root, f"{raw!r} 가 루트 자신을 가리킨다"


def test_replacing_is_atomic():
    """두 번째 스테이징이 첫 번째를 깨끗이 대체한다(반쯤 쓰인 상태가 없어야 한다)."""
    with _Env():
        st.stage_current_turn(reference_id=REF_A)
        first = sorted(p.name for p in st.staging_dir_for(REF_A).iterdir())
        ref = rs.make_data_ref(result_id=RESULT_A2, tab_index=0)
        st.stage_current_turn(reference_id=REF_A, data_refs=[ref])
        second = sorted(p.name for p in st.staging_dir_for(REF_A).iterdir())
        assert first == ["dataset_0.json", "dataset_1.json", "manifest.json"], first
        assert second == ["dataset_0.json", "manifest.json"], second
        # 임시/이전 디렉터리가 남지 않았는가
        leftovers = [p.name for p in st.get_staging_root().iterdir()
                     if p.name.startswith(".staging-") or ".old-" in p.name]
        assert not leftovers, leftovers


def test_expired_staging_is_cleaned():
    with _Env():
        st.stage_current_turn(reference_id=REF_A)
        stale = st.staging_dir_for(REF_A)
        assert stale.is_dir()
        old = time.time() - st.TTL_SECONDS - 60
        import os
        os.utime(stale, (old, old))
        assert st.cleanup_expired() == 1
        assert not stale.exists()


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:
            failed += 1
            # ⚠️ 예상 못 한 예외는 **어디서** 났는지가 곧 원인이다. 종류와 메시지만
            #    찍으면 "AttributeError: module 'os' has no attribute 'geteuid'" 를
            #    보고도 어느 파일 몇 번째 줄인지 몰라 한참 헤맨다(실제로 그랬다).
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            # 첫 프레임은 항상 이 main() 의 fn() 호출이라 정보가 없다 — 뺀다.
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
