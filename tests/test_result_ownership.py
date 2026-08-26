"""analyze_result 소유권 검증 — 남의 결과를 못 열게 됐는가.

GPT 리뷰가 짚은 마지막 구멍이다. resolve_ref 는 qai_result 를 통째로 glob 하므로
세션 개념이 없다 — 8자리 핸들만 알면 남의 결과 파일이 열린다.

여기서 확인하는 건 셋이다:
    own      내 세션 meta 에 있는 결과      → 열린다
    foreign  다른 세션 meta 에만 있는 결과  → 거절
    unknown  어느 meta 에도 없는 결과       → 열린다(근거 없이는 막지 않는다)

unknown 을 허용하는 게 핵심이다. meta 는 finish_tool_execution 을 쓰는 툴만
남기므로(실측 결과파일 221개 중 20개≈9%), unknown 을 막으면 마이그레이션 전에
쌓인 결과가 전부 안 열린다. 그래서 **남의 것이라는 적극적 증거**가 있을 때만
거절한다 — 그 경계가 정확히 지켜지는지를 본다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_result_ownership.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server.tools.artifact import reference_store as rs  # noqa: E402


def _seed(root: Path, reference_id: str, result_id: str, session_id: str) -> None:
    """reference 하나를 통째로 만든다 — 세션 인덱스 + context + meta."""
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "sessions" / f"{session_id}.json").write_text(
        json.dumps({"references": [{"reference_id": reference_id,
                                    "created_at": "2026-08-24T00:00:00",
                                    "user_message": "질문"}]}),
        encoding="utf-8")
    (root / f"{reference_id}_context.json").write_text(
        json.dumps({"session_id": session_id, "user_message": "질문"}), encoding="utf-8")
    (root / f"{reference_id}_meta.json").write_text(
        json.dumps({"executions": [{
            "tool_name": "some_tool",
            "result_id": result_id,
            "outputs": [{"data_ref": rs.make_data_ref(result_id=result_id, tab_index=0),
                         "result_id": result_id, "tab_index": 0, "title": "표"}],
        }]}),
        encoding="utf-8")


def _make_result(result_dir: Path, result_id: str) -> None:
    result_dir.mkdir(parents=True, exist_ok=True)
    (result_dir / f"{result_id}.json").write_text(
        json.dumps({"tabs": [{"title": "표",
                              "columns": [{"field": "a"}],
                              "rows": [{"a": 1}, {"a": 2}, {"a": 3}]}]}),
        encoding="utf-8")


class _Env:
    """qai_reference/ 와 qai_result/ 를 임시 디렉터리로 돌려놓는다.

    get_reference_root 도 RESULT_DIR 도 __file__ 기준이라 env 로 못 바꾼다 —
    그래서 함수/상수를 직접 patch 한다.
    """

    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="qai-owner-"))
        self.ref_root = self.tmp / "qai_reference"
        self.result_dir = self.tmp / "qai_result"
        self.ref_root.mkdir(parents=True, exist_ok=True)
        self.result_dir.mkdir(parents=True, exist_ok=True)

    def __enter__(self):
        import qai_utils.common as common
        self._patches = [
            mock.patch.object(rs, "get_reference_root", lambda: self.ref_root),
            mock.patch.object(common, "RESULT_DIR", self.result_dir),
        ]
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self._patches:
            p.stop()
        return False


# 세션 A(내 것) / 세션 B(남의 것)
REF_A, RESULT_A, SESSION_A = "sessA+REF_1", "sql_20260824_0000_aaaaaaaa-1111", "sessA"
REF_B, RESULT_B, SESSION_B = "sessB+REF_1", "sql_20260824_0000_bbbbbbbb-2222", "sessB"
RESULT_ORPHAN = "sql_20260824_0000_cccccccc-3333"   # meta 가 없는 결과(레거시)


def _env() -> _Env:
    env = _Env()
    env.__enter__()
    _seed(env.ref_root, REF_A, RESULT_A, SESSION_A)
    _seed(env.ref_root, REF_B, RESULT_B, SESSION_B)
    for rid in (RESULT_A, RESULT_B, RESULT_ORPHAN):
        _make_result(env.result_dir, rid)
    return env


# ── check_result_ownership_sync ────────────────────────────────────────────────

def test_own_result_is_own():
    env = _env()
    try:
        got = rs.check_result_ownership_sync(reference_id=REF_A, result_id=RESULT_A)
        assert got["verdict"] == "own", got
    finally:
        env.__exit__()


def test_other_session_result_is_foreign():
    env = _env()
    try:
        got = rs.check_result_ownership_sync(reference_id=REF_A, result_id=RESULT_B)
        assert got["verdict"] == "foreign", got
        assert got["owners"] == [REF_B], got
    finally:
        env.__exit__()


def test_result_without_meta_is_unknown():
    """meta 가 없으면 unknown — 막지 않는다(마이그레이션 전 결과 보호)."""
    env = _env()
    try:
        got = rs.check_result_ownership_sync(reference_id=REF_A, result_id=RESULT_ORPHAN)
        assert got["verdict"] == "unknown", got
    finally:
        env.__exit__()


# ── analyze_result 통합 ────────────────────────────────────────────────────────

def _analyze(**kw) -> dict:
    from mcp_server.tools.common.analyze_result import analyze_result
    return json.loads(asyncio.run(analyze_result(**kw)))


def test_analyze_opens_own_result():
    env = _env()
    try:
        out = _analyze(ref=RESULT_A, reference_id=REF_A)
        assert out.get("result_id") == RESULT_A, out
        assert out.get("row_count") == 3, out
        assert out.get("ownership") == "own", out
    finally:
        env.__exit__()


def test_analyze_refuses_other_session_by_short_handle():
    """실제 공격면은 8자리 핸들이다 — LLM 이 옮겨 적는 값이 그것이라서.

    resolve_ref 가 `*_{ref}-*.json` 로 qai_result 전체를 glob 하므로, 남의 8자리를
    알거나 찍으면 파일이 잡힌다. 전체 result_id 뿐 아니라 이 경로도 막혀야 한다.
    """
    env = _env()
    try:
        short = RESULT_B.rsplit("_", 1)[-1].split("-", 1)[0]   # 'bbbbbbbb'
        assert len(short) == 8, short
        out = _analyze(ref=short, reference_id=REF_A)
        assert out.get("error"), f"8자리 핸들로 남의 결과가 열렸다: {out}"
        assert "row_count" not in out, f"거절했는데 데이터가 샜다: {out}"
    finally:
        env.__exit__()


def test_analyze_refuses_other_session_result():
    """세션 A 가 세션 B 의 결과를 열려 하면 거절(GPT 지적 음성테스트 3)."""
    env = _env()
    try:
        out = _analyze(ref=RESULT_B, reference_id=REF_A)
        assert out.get("error"), f"남의 결과가 그대로 열렸다: {out}"
        assert "row_count" not in out, f"거절했는데 데이터가 샜다: {out}"
    finally:
        env.__exit__()


def test_analyze_opens_orphan_result():
    """meta 가 없는 레거시 결과는 계속 열려야 한다 — 과잉차단 방지."""
    env = _env()
    try:
        out = _analyze(ref=RESULT_ORPHAN, reference_id=REF_A)
        assert out.get("row_count") == 3, out
        assert out.get("ownership") == "unknown", out
    finally:
        env.__exit__()


def test_analyze_requires_reference_id():
    """reference_id 없이는 조회 자체를 하지 않고 재시도 안내를 준다."""
    env = _env()
    try:
        out = _analyze(ref=RESULT_A)
        assert out.get("error") and out.get("retry"), out
        assert "row_count" not in out, out
    finally:
        env.__exit__()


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
