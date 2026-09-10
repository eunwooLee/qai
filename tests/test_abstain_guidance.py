"""AGENTS.md 의 "모른다" 지침이 **실제 코드와 맞는가**.

왜 테스트가 필요한가
───────────────────────────────────────────────────────────────────────────────
이 지침은 LLM 에게 "결과에 truncated 가 있으면 전체 건수를 말하지 마라" 처럼
**구체적인 필드 이름**을 근거로 행동을 지시한다. 그런데 그 필드는 코드가 만든다.

한쪽만 바뀌면 지침이 조용히 거짓말이 된다:

  · 코드가 필드 이름을 바꾸면 → LLM 은 있지도 않은 신호를 찾다가 그냥 답한다
    (= 잘린 표로 전체 건수를 말하는 그 사고가 되돌아온다)
  · 지침에서 항목이 빠지면  → 그 실패 유형에 대한 방어가 사라진다

둘 다 **증상이 조용하다.** 아무도 에러를 못 보고 오답만 나간다. 그래서 문서와
코드를 여기서 묶는다.

⚠️ 이 테스트는 문구를 검사하는 게 아니라 **연결**을 검사한다. 표현을 다듬는 것은
   자유롭게 하되, 지침이 근거로 삼는 필드가 실재하는지는 항상 참이어야 한다.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REPO = Path(__file__).resolve().parent.parent
AGENTS = REPO / "AGENTS.md"


def _guidance() -> str:
    src = AGENTS.read_text(encoding="utf-8")
    assert '## 모르면 "모른다"고 한다' in src, "abstain 지침 절이 사라졌다"
    start = src.index('## 모르면 "모른다"고 한다')
    return src[start:src.index("## 금지", start)]


# ── 지침이 근거로 드는 신호가 실재하는가 ─────────────────────────────────────

def test_truncated_신호가_실재한다():
    """지침: "truncated 가 있으면 전체에 대해 말하지 마라".

    그 필드를 만드는 곳이 없으면 LLM 은 영영 없는 신호를 기다린다.
    """
    g = _guidance()
    assert "truncated" in g, "잘린 표 항목이 지침에서 빠졌다"

    src = (REPO / "qai_utils" / "common.py").read_text(encoding="utf-8")
    assert '"truncated"' in src, \
        "지침은 truncated 를 근거로 삼는데 _tabs_sample 이 그걸 안 넣는다"
    assert '"warning"' in src, "잘렸다는 경고 문구가 없다 — 데이터 옆에 붙어야 한다"


def test_bug_신호가_실재한다():
    """지침: "bug 가 있으면 데이터가 없는 게 아니라 코드가 터진 것".

    이 구분이 없으면 LLM 이 버그를 "그런 데이터가 없나 보다" 로 읽고 오답을 낸다.
    """
    g = _guidance()
    assert "bug" in g, "툴 실패 항목이 지침에서 빠졌다"

    src = (REPO / "mcp_server" / "tools" / "__init__.py").read_text(encoding="utf-8")
    assert '"bug": True' in src, "지침이 근거로 삼는 bug 플래그를 가드가 안 넣는다"
    assert '"error"' in src, "error 필드가 없다"


def test_세_가지_실패유형이_모두_적혀_있다():
    """실측 사고 셋 — 잘린 표, 툴 실패, 없는 값. 하나라도 빠지면 그 방어가 사라진다."""
    g = _guidance()
    for must, why in (
        ("115행", "잘린 표로 전체 건수를 말한 실측 사고"),
        ("LOT ID 형식", "툴 실패에 원인을 지어낸 실측 사고"),
        ("되묻는다", "값이 없을 때 묻는 지침"),
    ):
        assert must in g, f"빠졌다: {why}"


def test_모른다로_끝내지_않게_한다():
    """연구의 요지 — 거절은 답을 포기하는 게 아니라 다음 행동으로 이어져야 한다.

    "모르겠습니다" 로 끝나면 사용자는 아무것도 못 한다. 멈춤과 다음 수를 같이 준다.
    """
    g = _guidance()
    assert "다음 수" in g, "거절 뒤 무엇을 할지가 없다"
    for nxt in ("어떤 툴로 확인할지", "구체적으로 묻는다", "대신 할 수 있는 것"):
        assert nxt in g, f"다음 행동이 빠졌다: {nxt}"


def test_지침이_예시로_가르친다():
    """규칙만 적으면 안 지킨다. 좋은 예/나쁜 예가 붙어야 행동이 바뀐다."""
    g = _guidance()
    assert g.count("이렇게:") >= 2, "좋은 예가 부족하다"
    assert g.count("이러지 말 것:") >= 2, "나쁜 예가 부족하다"


def test_금지절보다_앞에_있다():
    """'하지 마라' 목록에 묻히면 안 된다 — 답을 만드는 순간에 읽혀야 한다."""
    src = AGENTS.read_text(encoding="utf-8")
    assert src.index('## 모르면 "모른다"고 한다') < src.index("## 금지"), \
        "abstain 지침이 금지 절 뒤에 있다"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:                                    # noqa: BLE001
            failed += 1
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
