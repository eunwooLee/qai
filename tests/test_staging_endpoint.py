"""execute_code 스테이징 엔드포인트 — 전체 데이터를 내주되 남의 것은 막는가.

무엇을 푸는 엔드포인트인가
───────────────────────────────────────────────────────────────────────────────
툴 응답은 _tabs_sample(n=15) 로 앞 15행만 싣는다. 그래서 LLM 이 execute_code 로
계산할 때 손에 든 게 15행뿐이고, 그걸 코드에 복붙해 돌리니 10,000행짜리 조회에
대한 질문이 조용히 틀린 답을 냈다. /api/staging 은 생성된 코드가 **전체 행**을
읽어가는 통로다.

여기서 확인하는 것
    · 전체 행이 나오는가(15행 잘림이 아니라)
    · 남의 세션 결과는 403 인가        ← analyze_result 와 같은 판정을 쓴다
    · meta 없는 결과(unknown)는 열리는가 — "모르면 막지 않는다"
    · 문자열로 저장된 옛 측정값이 숫자로 복원되는가
      ("9.5" > "100.0" 이 참이 되는 사전순 비교 사고를 여기서 막는다)

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_staging_endpoint.py
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

REF_A, SESSION_A = "sessA+REF_1", "sessA"
REF_B, SESSION_B = "sessB+REF_1", "sessB"
RESULT_A = "sql_20260825_0000_aaaaaaaa-1111"
RESULT_B = "sql_20260825_0000_bbbbbbbb-2222"
RESULT_ORPHAN = "sql_20260825_0000_cccccccc-3333"
N_ROWS = 300          # _tabs_sample 의 15행보다 훨씬 크게 — 잘림 여부가 드러나야 한다


def _seed(root: Path, reference_id: str, session_id: str, result_id: str) -> None:
    import mcp_server.tools.artifact.reference_store as rs
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "sessions" / f"{rs._session_key(session_id)}.json").write_text(
        json.dumps({"references": [{"reference_id": reference_id,
                                    "created_at": "2026-08-25T00:00:00",
                                    "user_message": "질문"}]}), encoding="utf-8")
    (root / f"{reference_id}_context.json").write_text(
        json.dumps({"session_id": session_id}), encoding="utf-8")
    (root / f"{reference_id}_meta.json").write_text(
        json.dumps({"executions": [{
            "tool_name": "query_quality_data", "result_id": result_id,
            "outputs": [{"data_ref": f"DATA::{result_id}::0", "result_id": result_id,
                         "tab_index": 0, "title": "표"}]}]}), encoding="utf-8")


def _write_result(result_dir: Path, result_id: str) -> None:
    """옛 저장 형식 그대로 — 측정값이 문자열이다(fmt_float 이 예전에 그랬다)."""
    rows = [{"STEP": f"S{i:03d}",
             "MEASURE_VALUE": f"{9.5 + i * 0.5:.6f}",   # ← 문자열. 숫자로 와야 한다
             "SPEC_UCL": "100.000000",
             "LOT_ID": f"{i:07d}",                  # ← 0 으로 시작 — 문자열로 남아야 한다
             "SPEC_ID": f"CODE_{i}"}                # 숫자 아님 — 그대로 남아야 한다
            for i in range(N_ROWS)]
    result_dir.mkdir(parents=True, exist_ok=True)
    (result_dir / f"{result_id}.json").write_text(
        json.dumps({"tabs": [{"title": "표",
                              "columns": [{"field": c} for c in rows[0]],
                              "rows": rows}]}), encoding="utf-8")


class _Env:
    """qai_reference/ 와 qai_result/ 를 임시 디렉터리로 돌려놓는다."""

    def __enter__(self):
        import mcp_server.tools.artifact.reference_store as rs
        import mcp_server.tools.artifact.service_result_adapter as adapter
        import qai_utils.common as common

        self.tmp = Path(tempfile.mkdtemp(prefix="qai-staging-"))
        self.ref_root = self.tmp / "qai_reference"
        self.result_dir = self.tmp / "qai_result"
        self.ref_root.mkdir(parents=True)
        self.result_dir.mkdir(parents=True)

        self._patches = [
            mock.patch.object(rs, "get_reference_root", lambda: self.ref_root),
            mock.patch.object(common, "RESULT_DIR", self.result_dir),
            mock.patch.object(adapter, "get_service_result_path",
                              lambda rid: self.result_dir / f"{rid}.json"),
        ]
        for patch in self._patches:
            patch.start()

        _seed(self.ref_root, REF_A, SESSION_A, RESULT_A)
        _seed(self.ref_root, REF_B, SESSION_B, RESULT_B)
        for result_id in (RESULT_A, RESULT_B, RESULT_ORPHAN):
            _write_result(self.result_dir, result_id)
        return self

    def __exit__(self, *exc):
        for patch in self._patches:
            patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        return False


def _client():
    """라우터만 얹은 최소 앱 — app_server 전체를 import 하면 sqlalchemy 까지 딸려온다."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from staging_routes import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


def _get(result_id: str, reference_id: str, **params):
    with _Env():
        return _client().get(f"/api/staging/{result_id}.json",
                             params={"reference_id": reference_id, **params})


def _frame(response):
    """소비자가 쓰는 것과 **똑같은 한 줄**로 읽는다 — 플래그를 더 주면 안 된다."""
    import pandas as pd
    return pd.read_json(io.StringIO(response.text), orient="table")


# ── 열려야 하는 것 ──────────────────────────────────────────────────────────────

def test_serves_every_row_not_just_the_sample():
    """15행 잘림이 아니라 전체가 나와야 한다 — 이 엔드포인트의 존재 이유다."""
    response = _get(RESULT_A, REF_A)
    assert response.status_code == 200, response.text
    frame = _frame(response)
    assert len(frame) == N_ROWS, f"{N_ROWS}행이어야 하는데 {len(frame)}행"


def test_measure_columns_come_back_numeric():
    """문자열로 저장된 옛 측정값이 숫자로 복원돼야 한다.

    안 되면 df[df.MEASURE > df.UCL] 이 사전순 비교가 되어 조용히 틀린 행을 짚는다
    ("9.5" > "100.0" 이 참).
    """
    import pandas as pd
    frame = _frame(_get(RESULT_A, REF_A))
    assert pd.api.types.is_numeric_dtype(frame["MEASURE_VALUE"]), frame.dtypes.to_dict()
    assert pd.api.types.is_numeric_dtype(frame["SPEC_UCL"]), frame.dtypes.to_dict()
    # 숫자가 아닌 코드값은 건드리지 않는다.
    assert not pd.api.types.is_numeric_dtype(frame["SPEC_ID"]), frame.dtypes.to_dict()
    # 사전순이었다면 300행 전부가 UCL 초과로 잡힌다.
    assert int((frame.MEASURE_VALUE > frame.SPEC_UCL).sum()) < N_ROWS


def test_identifier_columns_keep_leading_zeros():
    """숫자처럼 생긴 **식별자**는 문자열로 남아야 한다 — CSV 를 안 쓰는 이유다.

    이 도메인의 키값은 0 으로 시작하는 숫자꼴 문자열이 흔한데(LOT_ID '0012345',
    STEP_ID '0100'), CSV 는 타입을 못 실어 읽는 쪽이 전부 재추론한다 →
    12345 로 바뀌어 조인·비교가 통째로 어긋난다. orient='table' 은 스키마를 같이
    실어 추론 자체를 하지 않는다.

    측정값(_restore_numeric 대상)만 숫자로 바뀌고 나머지는 그대로여야 한다는 게
    핵심이다 — CSV 의 무차별 재추론과 갈리는 지점이 정확히 여기다.
    """
    import pandas as pd
    frame = _frame(_get(RESULT_A, REF_A))
    assert not pd.api.types.is_numeric_dtype(frame["LOT_ID"]), frame.dtypes.to_dict()
    assert frame["LOT_ID"].iloc[1] == "0000001", frame["LOT_ID"].iloc[1]
    assert frame["STEP"].iloc[1] == "S001", frame["STEP"].iloc[1]


def test_result_without_meta_is_served():
    """meta 가 없는 결과(unknown)는 막지 않는다 — 마이그레이션 전 결과 보호."""
    assert _get(RESULT_ORPHAN, REF_A).status_code == 200


def test_limit_caps_rows():
    frame = _frame(_get(RESULT_A, REF_A, limit=10))
    assert len(frame) == 10, len(frame)


# ── 막혀야 하는 것 ──────────────────────────────────────────────────────────────

def test_other_session_result_is_refused():
    """세션 A 의 reference 로 세션 B 의 결과를 요구하면 403."""
    response = _get(RESULT_B, REF_A)
    assert response.status_code == 403, f"{response.status_code}: {response.text[:200]}"
    assert "MEASURE_VALUE" not in response.text, "거절했는데 데이터가 샜다"


def test_reference_id_is_required():
    with _Env():
        response = _client().get(f"/api/staging/{RESULT_A}.json")
    assert response.status_code == 422, response.status_code   # FastAPI 필수 쿼리 검증


def test_blank_reference_id_is_refused():
    assert _get(RESULT_A, "   ").status_code == 400


def test_path_traversal_is_refused():
    with _Env():
        response = _client().get("/api/staging/..%2F..%2Fetc%2Fpasswd.json",
                                 params={"reference_id": REF_A})
    assert response.status_code in (400, 404), response.status_code


def test_missing_result_is_404():
    assert _get("sql_20260825_0000_ffffffff-0000", REF_A).status_code == 404


def test_bad_tab_is_404():
    assert _get(RESULT_A, REF_A, tab=9).status_code == 404


def main() -> int:
    try:
        import fastapi.testclient  # noqa: F401
    except Exception as e:
        print(f"  SKIP  fastapi.testclient 를 못 불러왔습니다({e}) — 이 테스트는 건너뜁니다.")
        return 0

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
