"""QAI_DIAG 스위치 — 진단 경로가 기본으로 닫혀 있는가.

왜 시험하나
───────────────────────────────────────────────────────────────────────────────
/api/diag/* 에는 인증이 없다(nginx 가 /api/ 를 app_server 로 그대로 넘긴다).
그리고 내주는 것 중에 이게 있다:

    {"ok": false, "problems": ["sandbox_exec: 패치가 없습니다 — 격리 없이 …"]}

즉 **"지금 격리가 풀려 있나" 를 물어보는 창구**가 된다. 배포 중이거나 이미지가
바뀌어 격리가 잠깐 풀린 순간을 정확히 집어낼 수 있다.

두 가지를 지킨다:
  ① 기본값이 닫힘 — "빠뜨리면 열림" 이 아니라 "빠뜨리면 닫힘"
  ② 정보를 내주는 경로는 **빠짐없이** 가드를 탄다

②가 중요한 이유: 나중에 진단을 하나 더 만들 때 _diag_guard() 를 깜빡하면 그
하나만 조용히 열린 채 남는다. 스위치를 아무리 잘 만들어도 안 타면 소용없다.

예외가 하나 있다: plugin-ping 은 **받기만 하고 내주지 않는다.** 닫으면
start-gateway.sh 의 격리 실패 신호가 사라져(404 → notify 가 삼킨다) 셸 없는
서버에서 원인을 볼 방법이 없어진다. 진단을 닫으려다 안전망을 끄면 안 된다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_diag_switch.py
"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from unittest import mock

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        try:
            _stream.reconfigure(errors="replace")
        except Exception:
            pass

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils.diag_switch import DIAG_ENV, diag_enabled  # noqa: E402

# 받기만 하는 경로 — 내주는 게 없으므로 닫지 않는다.
RECEIVE_ONLY = {"/api/diag/plugin-ping"}


# ── 스위치 자체 ──────────────────────────────────────────────────────────────

def test_closed_by_default():
    """환경변수를 안 주면 닫혀 있어야 한다 — 제일 중요한 케이스."""
    env = {k: v for k, v in os.environ.items() if k != DIAG_ENV}
    with mock.patch.dict(os.environ, env, clear=True):
        assert diag_enabled() is False


def test_explicit_values_open_it():
    for value in ("1", "true", "TRUE", "yes", "on", " 1 "):
        with mock.patch.dict(os.environ, {DIAG_ENV: value}):
            assert diag_enabled() is True, value


def test_garbage_value_stays_closed():
    """오타·빈 값은 '열림' 으로 해석하면 안 된다 — 안전한 쪽으로 실패한다."""
    for value in ("", "   ", "0", "false", "off", "no", "yes please", "enabled", "２"):
        with mock.patch.dict(os.environ, {DIAG_ENV: value}):
            assert diag_enabled() is False, repr(value)


# ── 배선: 모든 정보 노출 경로가 가드를 타는가 ────────────────────────────────

def _diag_routes() -> list[tuple[str, str, bool]]:
    """app_server.py 를 파싱해 (경로, 함수명, 가드를 타는가) 목록을 만든다.

    ⚠️ import 하지 않고 소스를 읽는다. app_server 는 DB 드라이버까지 끌어오므로
        그게 없는 환경에서는 import 자체가 안 된다 — 이 검사는 어디서든 돌아야 한다.
    """
    tree = ast.parse((REPO_ROOT / "app_server.py").read_text(encoding="utf-8"))
    routes: list[tuple[str, str, bool]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        path = ""
        for deco in node.decorator_list:
            if not isinstance(deco, ast.Call) or not deco.args:
                continue
            first = deco.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str) \
                    and first.value.startswith("/api/diag"):
                path = first.value
        if not path:
            continue
        guarded = any(
            isinstance(call.func, ast.Name) and call.func.id == "_diag_guard"
            for call in ast.walk(node) if isinstance(call, ast.Call))
        routes.append((path, node.name, guarded))
    return routes


def test_the_scan_finds_the_routes():
    """검사가 조용히 0건이 되면 아래 테스트가 전부 무의미해진다."""
    routes = _diag_routes()
    assert len(routes) >= 4, f"진단 경로를 {len(routes)}개만 찾았다 — 파싱이 깨졌나? {routes}"


def test_every_reading_route_is_guarded():
    """정보를 내주는 경로는 빠짐없이 가드를 타야 한다.

    새 진단을 만들 때 _diag_guard() 를 깜빡하면 그 하나만 조용히 열린 채 남는다.
    """
    naked = [(path, name) for path, name, guarded in _diag_routes()
             if not guarded and path not in RECEIVE_ONLY]
    assert not naked, (
        "가드를 안 타는 진단 경로가 있다 — QAI_DIAG 와 무관하게 항상 열린다:\n  "
        + "\n  ".join(f"{path}  ({name})" for path, name in naked))


def test_receive_only_route_is_not_guarded():
    """받기만 하는 경로는 닫지 않는다 — 닫으면 기동 실패 신호가 사라진다.

    start-gateway.sh 는 격리 실패를 여기로 알린다. 404 면 notify 가 조용히
    삼키고(|| true), 셸 없는 서버에서는 게이트웨이가 왜 반쪽으로 떴는지 알
    방법이 없어진다.
    """
    for path, name, guarded in _diag_routes():
        if path in RECEIVE_ONLY:
            assert not guarded, (
                f"{path} ({name}) 가 가드를 탄다 — 닫히면 기동 실패 신호가 사라진다")
            break
    else:
        raise AssertionError(f"{RECEIVE_ONLY} 경로를 못 찾았다 — 이름이 바뀌었나?")


def test_app_server_uses_the_shared_switch():
    """app_server 가 제 나름의 판정을 따로 만들면 두 곳이 갈린다."""
    source = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    assert "from qai_utils.diag_switch import" in source, (
        "app_server 가 공용 스위치를 안 쓴다")
    assert 'os.getenv("QAI_DIAG"' not in source, (
        "app_server 가 QAI_DIAG 를 직접 읽는다 — 판정이 두 곳으로 갈린다")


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
