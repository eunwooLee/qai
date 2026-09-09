"""게이트웨이 런타임 패치가 **조용히** 빠지지 않는가.

무엇을 막는가
───────────────────────────────────────────────────────────────────────────────
quality_plugin 은 Hermes 내부 심볼을 런타임에 갈아끼운다. 예전엔 넷 다

    try:  session_isolation_patch.apply()
    except Exception:  pass          ← 로그 한 줄도 없다

였다. Hermes 를 올리면서 심볼 이름이 하나만 바뀌어도 패치가 안 붙는데, 안 붙은
증상이 "아무 일도 안 일어남" 이라 눈으로는 못 본다. 그중 session_isolation 이
빠지면 **동시 세션 교차오염(#46303)** 이 되살아나 남의 대화 데이터가 섞인다.

그래서 여기서 지킨다: 실패가 로그로 나오는가, 상태가 파일로 남는가, 그리고
읽는 쪽이 "기록 없음" 을 정상으로 오해하지 않는가.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / ".hermes" / "plugins" / "quality_plugin" / "__init__.py"


def _fresh_status(tmp: Path):
    """STATUS_PATH 를 임시 경로로 갈아끼운 모듈을 준다(실제 파일을 안 건드리게)."""
    from qai_utils import patch_status as ps
    ps.STATUS_PATH = tmp / "gateway_patches.json"
    return ps


# ── 적용부가 조용하지 않은가 ─────────────────────────────────────────────────

def test_패치_실패를_삼키지_않는다():
    """`except Exception: pass` 가 돌아오면 조용한 실패로 되돌아간 것이다."""
    src = PLUGIN.read_text(encoding="utf-8")
    head = src[:src.index("capabilities_skill")]

    assert "except Exception:\n        pass" not in head, \
        "패치 적용부에 조용한 except: pass 가 돌아왔다 — 실패가 안 보인다"
    assert "패치 실패" in head, "실패를 로그로 남기지 않는다"
    assert "patch_status" in head, "패치 결과를 기록하지 않는다 — 진단에서 못 본다"


def test_중요_패치가_따로_표시된다():
    """전부 같은 무게로 찍으면 교차오염 같은 치명적 누락이 묻힌다."""
    from qai_utils.patch_status import CRITICAL, EXPECTED
    assert "session_isolation" in CRITICAL, "교차오염 차단이 중요로 분류돼야 한다"
    assert "session_interrupt" in CRITICAL
    for name in CRITICAL:
        assert name in EXPECTED, f"{name} 의 의미가 EXPECTED 에 없다"

    src = PLUGIN.read_text(encoding="utf-8")
    assert "❌ 중요" in src, "중요 패치 실패를 눈에 띄게 찍지 않는다"


def test_네_패치를_모두_적용한다():
    src = PLUGIN.read_text(encoding="utf-8")
    from qai_utils.patch_status import EXPECTED
    for name in EXPECTED:
        assert f'"{name}"' in src, f"{name} 을 적용하지 않는다"


# ── 기록·읽기 ────────────────────────────────────────────────────────────────

def test_기록과_읽기가_왕복한다():
    with tempfile.TemporaryDirectory() as d:
        ps = _fresh_status(Path(d))
        ps.record({n: {"ok": True} for n in ps.EXPECTED})
        r = ps.read()
        assert r["ok"] is True, r
        assert not r["failed"] and not r["missing"]


def test_실패한_패치가_드러난다():
    with tempfile.TemporaryDirectory() as d:
        ps = _fresh_status(Path(d))
        results = {n: {"ok": True} for n in ps.EXPECTED}
        results["session_isolation"] = {"ok": False, "error": "AttributeError: ..."}
        ps.record(results)

        r = ps.read()
        assert r["ok"] is False
        assert r["failed"] == ["session_isolation"]
        assert r["critical_failed"] == ["session_isolation"], \
            "교차오염 차단 누락이 중요로 안 잡힌다"


def test_기록이_없으면_정상으로_보지_않는다():
    """파일이 없는 것은 "괜찮음" 이 아니라 **모르는 상태**다.

    ok=true 로 읽으면 게이트웨이가 아예 안 뜬 상황을 정상으로 착각한다.
    """
    with tempfile.TemporaryDirectory() as d:
        ps = _fresh_status(Path(d))
        r = ps.read()
        assert r["ok"] is False, "기록이 없는데 정상으로 읽었다"
        assert "기록 없음" in r["reason"]


def test_패치가_빠지면_missing_으로_잡힌다():
    """새 패치를 EXPECTED 에 넣고 적용을 안 하면 그 사실이 보여야 한다."""
    with tempfile.TemporaryDirectory() as d:
        ps = _fresh_status(Path(d))
        partial = {n: {"ok": True} for n in ps.EXPECTED if n != "session_interrupt"}
        ps.record(partial)
        r = ps.read()
        assert r["ok"] is False
        assert "session_interrupt" in r["missing"]
        assert "session_interrupt" in r["critical_failed"]


def test_기록이_터져도_예외를_안_낸다():
    """기록이 실패해도 패치는 이미 걸린 상태다 — 진단이 본 기능을 깨면 안 된다."""
    ps = _fresh_status(Path("/proc/nonexistent-지어낸경로"))
    ps.record({"x": {"ok": True}})        # 예외가 나오면 여기서 실패
    assert ps.read()["ok"] is False


# ── 진단 엔드포인트가 둘 다 보는가 ───────────────────────────────────────────

def test_진단이_정적패치와_런타임패치를_함께_본다():
    """한쪽만 보고 "패치 정상" 이라 판단하면 나머지 절반이 조용히 빠진다."""
    src = (REPO / "app_server.py").read_text(encoding="utf-8")
    start = src.index("def diag_patches")
    body = src[start:start + 2000]
    assert "patch_status" in body, "런타임 패치 상태를 진단에 안 싣는다"
    assert "gateway_runtime" in body, "응답에 런타임 패치 결과가 없다"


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
