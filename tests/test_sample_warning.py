"""잘린 표에 경고가 붙는가 — LLM 이 샘플로 답해버리는 것을 막는다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
운영에서 실제로 이렇게 틀렸다: SPC INTLK 결과가 **115행**인데 LLM 이 앞 20행만 보고
"UCL 초과는 2건" 이라고 답했다. row_count=115 가 바로 옆에 실려 있었는데도.

숫자만으로는 부족하다는 뜻이다. 그리고 지침을 시스템 컨텍스트에만 두면 정작 답을
만드는 순간(툴 결과를 읽을 때) 눈에 안 띈다. 그래서 잘린 표에는 **데이터 바로 옆에**
경고를 붙인다:

    · 잘렸다는 사실(truncated)
    · 하면 안 되는 것(샘플로 세기·찾기)
    · 대신 할 것(execute_code 로 전체 파일)

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_sample_warning.py
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils.common import _tabs_sample  # noqa: E402


def _tab(n: int) -> dict:
    return {
        "title": "SPC INTLK",
        "columns": [{"field": "LOT_ID"}, {"field": "itl_spec2"}],
        "rows": [{"LOT_ID": f"{i:07d}", "itl_spec2": "UCL" if i % 3 else "LCL"}
                 for i in range(n)],
    }


def test_truncated_table_carries_a_warning():
    """운영에서 틀렸던 그 모양 — 115행을 20행으로 자를 때."""
    out = _tabs_sample([_tab(115)], 20)[0]
    assert out["row_count"] == 115, out
    assert len(out["rows"]) == 20, out
    assert out.get("truncated") is True, out
    warning = out.get("warning", "")
    assert warning, "잘렸는데 경고가 없다"
    assert "115" in warning and "20" in warning, warning
    assert "execute_code" in warning, "대안을 안 알려준다"


def test_full_table_has_no_noise():
    """안 잘렸으면 경고를 붙이지 않는다 — 매번 붙으면 무시하게 된다."""
    out = _tabs_sample([_tab(5)], 20)[0]
    assert out["row_count"] == 5, out
    assert "truncated" not in out and "warning" not in out, out


def test_exactly_at_the_limit_is_not_truncated():
    out = _tabs_sample([_tab(20)], 20)[0]
    assert "warning" not in out, out


def test_analyze_result_warns_too():
    """analyze_result 도 100행 상한이 있어 같은 함정이 있다."""
    import json
    import tempfile
    from unittest import mock

    import qai_utils.common as common
    from mcp_server.tools.common import analyze_result as ar

    tmp = Path(tempfile.mkdtemp(prefix="qai-warn-"))
    result_id = "sql_20260825_0000_aaaaaaaa-1111"
    (tmp / f"{result_id}.json").write_text(
        json.dumps({"tabs": [_tab(115)]}), encoding="utf-8")

    with mock.patch.object(common, "RESULT_DIR", tmp):
        out = ar._profile_tabs(result_id, 0, 30)

    assert out["row_count"] == 115 and out["truncated"] is True, out
    warning = out.get("warning", "")
    assert "115" in warning and "execute_code" in warning, warning


def test_context_tells_when_to_use_execute_code():
    """시스템 컨텍스트가 '능력'만 알리지 말고 '언제 쓰는지'를 말해야 한다.

    처음엔 "전체가 필요하면 쓰세요" 였는데, LLM 은 자기가 전체를 봤다고 여겨서
    그 조건이 걸리지 않았다. 개수·목록·집계 질문을 명시적으로 나열한다.
    """
    import importlib.util
    import os
    import tempfile

    os.environ.setdefault("HERMES_HOME", tempfile.mkdtemp(prefix="qai-ctx-"))
    path = REPO_ROOT / ".hermes" / "plugins" / "qai-data-reference" / "__init__.py"
    spec = importlib.util.spec_from_file_location("qai_ctx_plugin", path)
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)

    text = plugin._execute_code_context("sessA+REF_1")
    assert text, "안내가 비어 있다(저장소 import 실패?)"
    for phrase in ("몇 건", "전부 찾", "집계", "비교", "execute_code", "truncated"):
        assert phrase in text, f"안내에 {phrase!r} 가 없다"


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
