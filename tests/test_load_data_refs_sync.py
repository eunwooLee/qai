"""load_data_refs 의 sync 짝 — Hermes 플러그인 훅에서 부를 수 있는가.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
execute_code 스테이징은 플러그인의 on_pre_tool_call 에서 일어나는데, 그 훅은 **sync**
다. 거기서 async 함수를 부르려고 asyncio.run() 을 쓰면 이미 이벤트 루프가 돌고 있는
스레드라 RuntimeError 로 죽는다:

    RuntimeError: asyncio.run() cannot be called from a running event loop

그래서 본체를 sync 로 내리고 async 쪽이 to_thread 로 감싸는 구조로 바꿨다
(find_source_refs / _find_source_refs_sync 와 같은 규약). 이 테스트는 두 가지를 본다:

  · 실행 중인 이벤트 루프 안에서 sync 버전이 정말 도는가  ← 이게 핵심
  · sync 와 async 가 같은 결과를 내는가(리팩터링으로 갈라지지 않았는가)
  · 세션 밖 data_ref 는 여전히 거절하는가(소유권 검사가 살아 있는가)

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_load_data_refs_sync.py
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import mcp_server.tools.artifact.reference_store as rs  # noqa: E402

REF_A, SESSION_A, RESULT_A = "sessA+REF_1", "sessA", "sql_20260825_0000_aaaaaaaa-1111"
REF_A2 = "sessA+REF_2"                      # 같은 세션의 다음 질문
REF_B, SESSION_B, RESULT_B = "sessB+REF_1", "sessB", "sql_20260825_0000_bbbbbbbb-2222"


def _seed(root: Path, result_dir: Path, reference_id: str, session_id: str,
          result_id: str, *, others: list[str] | None = None) -> None:
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    refs = [{"reference_id": r, "created_at": "2026-08-25T00:00:00", "user_message": "q"}
            for r in ([reference_id] + list(others or []))]
    (root / "sessions" / f"{session_id}.json").write_text(
        json.dumps({"references": refs}), encoding="utf-8")
    for r in [reference_id] + list(others or []):
        (root / f"{r}_context.json").write_text(
            json.dumps({"session_id": session_id}), encoding="utf-8")
    (root / f"{reference_id}_meta.json").write_text(
        json.dumps({"executions": [{
            "tool_name": "query_quality_data", "result_id": result_id,
            "outputs": [{"data_ref": rs.make_data_ref(result_id=result_id, tab_index=0),
                         "result_id": result_id, "tab_index": 0, "title": "표"}]}]}),
        encoding="utf-8")
    result_dir.mkdir(parents=True, exist_ok=True)
    # 측정값은 옛 형식(문자열), 식별자는 0으로 시작 — 복원 규칙까지 같이 본다.
    rows = [{"LOT_ID": f"{i:07d}", "MEASURE_VALUE": f"{9.5 + i:.6f}"} for i in range(5)]
    (result_dir / f"{result_id}.json").write_text(
        json.dumps({"tabs": [{"title": "표", "columns": [{"field": c} for c in rows[0]],
                              "rows": rows}]}), encoding="utf-8")


class _Env:
    def __enter__(self):
        import mcp_server.tools.artifact.service_result_adapter as adapter
        self.tmp = Path(tempfile.mkdtemp(prefix="qai-sync-"))
        self.ref_root, self.result_dir = self.tmp / "ref", self.tmp / "res"
        self.ref_root.mkdir(parents=True)
        self.result_dir.mkdir(parents=True)
        self._patches = [
            mock.patch.object(rs, "get_reference_root", lambda: self.ref_root),
            mock.patch.object(adapter, "get_service_result_path",
                              lambda rid: self.result_dir / f"{rid}.json"),
        ]
        for p in self._patches:
            p.start()
        _seed(self.ref_root, self.result_dir, REF_A, SESSION_A, RESULT_A, others=[REF_A2])
        _seed(self.ref_root, self.result_dir, REF_B, SESSION_B, RESULT_B)
        return self

    def __exit__(self, *exc):
        for p in self._patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        return False


def _ref(result_id: str) -> str:
    return rs.make_data_ref(result_id=result_id, tab_index=0)


# ── 핵심: 돌고 있는 이벤트 루프 안에서 부를 수 있는가 ──────────────────────────

def test_sync_works_inside_a_running_event_loop():
    """이게 이 리팩터링의 존재 이유다.

    플러그인 훅은 이벤트 루프가 도는 스레드에서 불린다. 거기서 asyncio.run() 을
    쓰면 RuntimeError 로 죽는데, sync 버전은 그냥 돌아야 한다.
    """
    with _Env():
        async def inside_loop():
            # 먼저 옛 방식이 실제로 죽는지 확인한다 — 안 죽으면 이 테스트가 무의미하다.
            coro = rs.load_data_refs(reference_id=REF_A, data_refs=[_ref(RESULT_A)])
            try:
                asyncio.run(coro)
            except RuntimeError as e:
                assert "running event loop" in str(e), e
            else:
                raise AssertionError("asyncio.run() 이 루프 안에서 안 죽었다 — 전제가 바뀌었다")
            finally:
                coro.close()   # 안 닫으면 "coroutine was never awaited" 경고가 남는다

            # sync 버전은 문제없이 돈다.
            return rs.load_data_refs_sync(reference_id=REF_A, data_refs=[_ref(RESULT_A)])

        got = asyncio.run(inside_loop())
        assert list(got) == [_ref(RESULT_A)], got
        assert len(got[_ref(RESULT_A)]) == 5


# ── sync 와 async 가 갈라지지 않았는가 ────────────────────────────────────────

def test_sync_and_async_agree():
    with _Env():
        data_refs = [_ref(RESULT_A)]
        sync_out = rs.load_data_refs_sync(reference_id=REF_A, data_refs=data_refs)
        async_out = asyncio.run(rs.load_data_refs(reference_id=REF_A, data_refs=data_refs))
        assert list(sync_out) == list(async_out)
        for key in sync_out:
            assert sync_out[key].equals(async_out[key]), key


def test_dtypes_are_restored():
    """측정값은 숫자로, 0으로 시작하는 식별자는 문자열로 남아야 한다."""
    import pandas as pd
    with _Env():
        frame = rs.load_data_refs_sync(
            reference_id=REF_A, data_refs=[_ref(RESULT_A)])[_ref(RESULT_A)]
        assert pd.api.types.is_numeric_dtype(frame["MEASURE_VALUE"]), frame.dtypes.to_dict()
        assert not pd.api.types.is_numeric_dtype(frame["LOT_ID"]), frame.dtypes.to_dict()
        assert frame["LOT_ID"].iloc[1] == "0000001", frame["LOT_ID"].iloc[1]


def test_empty_refs_returns_empty():
    with _Env():
        assert rs.load_data_refs_sync(reference_id=REF_A, data_refs=None) == {}
        assert rs.load_data_refs_sync(reference_id=REF_A, data_refs=[]) == {}


# ── 소유권 검사가 살아 있는가 ─────────────────────────────────────────────────

def test_other_session_ref_is_refused():
    """세션 A 가 세션 B 의 data_ref 를 달라고 하면 거절해야 한다.

    스테이징이 이 함수를 신뢰하고 파일을 쓰므로, 여기가 뚫리면 남의 데이터가
    샌드박스 /input 에 그대로 들어간다.
    """
    with _Env():
        try:
            rs.load_data_refs_sync(reference_id=REF_A, data_refs=[_ref(RESULT_B)])
        except ValueError as e:
            assert "찾지 못한" in str(e), e
        else:
            raise AssertionError("다른 세션의 data_ref 가 통과했다")


def test_same_session_previous_turn_is_allowed():
    """같은 세션의 지난 질문 결과는 재사용할 수 있어야 한다(크로스턴의 요점)."""
    with _Env():
        got = rs.load_data_refs_sync(reference_id=REF_A2, data_refs=[_ref(RESULT_A)])
        assert len(got[_ref(RESULT_A)]) == 5, got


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
