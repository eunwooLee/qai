"""툴 하나가 터져도 MCP 서버 전체가 죽지 않는가.

무엇이 문제였나
───────────────────────────────────────────────────────────────────────────────
Hermes 는 툴이 던진 예외를 **MCP 서버 실패**로 센다. 3번 연속이면 서킷브레이커가
열려 그 서버의 툴이 전부 차단된다:

    [Tool loop warning: same_tool_failure_warning; count=3; mcp__qai__quality_metro_…
    Tool mcp__qai__quality_metro_spc_integrated_setting returned error (0.00s):
    {"error": "MCP server 'qai' is unreachable after 3 consecutive failures.
               Auto-retry available in ~57s. ..."}

그런데 같은 시각 app_server 로그는 `POST /mcp 200 OK` 였다 — **서버는 멀쩡했다.**
툴 하나의 버그가 서버 전체 장애로 승격된 것이다. 실측 사고 둘:

    line_converter.validate_process_line_match   process_ids=None → TypeError
    reference_store._build_outputs               tabs=None        → TypeError

그리고 "인자를 고쳐 다시 부르라"는 **정상 안내를 raise 로 하는 코드**도 같은 일을
낸다 — LLM 이 안내대로 재시도하다 3회를 채운다.

이 사고가 난 진짜 이유는 방어가 **툴마다 제각각**이었다는 것이다. 같은 위험에:

    espec   조기 반환 (`if not tabs: return`)
    lot     계약 통일 (모든 경로에 `"tabs": []`)
    sql     예외 흡수 (`try/except`)
    metro   **아무것도 안 함**   ← 사고

여기서 지키는 것
───────────────────────────────────────────────────────────────────────────────
  · 툴이 무엇을 던지든 **정상 결과**로 바뀐다 (서킷브레이커를 안 건드린다)
  · 그 결과는 "데이터 없음" 과 **구분된다** (`bug: true`) — 안 그러면 오답이 나간다
  · 시그니처가 보존된다 (fastmcp 의 JSON Schema 자동 생성이 깨지면 툴이 통째로 죽는다)
  · 등록만 하면 자동으로 적용된다 — 툴 작성자가 기억할 필요가 없다  ← 핵심
  · 취소는 삼키지 않는다
  · tabs=None 은 **범인 이름과 함께** 드러난다 (조용히 [] 로 바꾸지 않는다)

마지막 둘이 진짜 회귀 지점이다. 앞의 것이 다 맞아도 자동 적용이 안 되면 결국
툴마다 기억해야 하고, 조용히 넘기면 버그가 오답으로 바뀐다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_tool_guard.py
"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
from pathlib import Path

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

from mcp_server import tools as T  # noqa: E402
from mcp_server.tools.artifact import reference_store as RS  # noqa: E402


# ── 가짜 서버 ────────────────────────────────────────────────────────────────

class FakeServer:
    """fastmcp 서버 흉내 — 등록된 함수를 그대로 보관한다.

    두 가지 호출 형태를 다 지원한다(실제 코드가 둘 다 쓴다):
        server.tool(fn, name=...)      espec/lot/sql/analyze/calculator
        server.tool(name=...)(fn)      source_finder
    """

    def __init__(self):
        self.registered: dict[str, object] = {}
        self.other_attr = "건드리지 않음"

    def tool(self, fn=None, **kwargs):
        name = kwargs.get("name")

        def _store(func):
            self.registered[name or getattr(func, "__name__", "?")] = func
            return func

        return _store(fn) if fn is not None else _store


def _call(fn, *args, **kwargs):
    """동기·비동기 모두 결과를 돌려준다."""
    out = fn(*args, **kwargs)
    return asyncio.run(out) if inspect.isawaitable(out) else out


# ── 예외를 값으로 바꾼다 ─────────────────────────────────────────────────────

def test_async_tool_exception_becomes_a_value():
    async def boom(x: int) -> str:
        raise TypeError("'NoneType' object is not iterable")

    out = json.loads(_call(T._guard(boom, "boom_tool"), 1))
    assert out.get("bug") is True, out
    assert "NoneType" in out.get("error", ""), out


def test_sync_tool_exception_becomes_a_value():
    """qai_calculator 는 동기 함수다 — 비동기만 감싸면 그대로 터진다."""
    def boom(x: int) -> str:
        raise ValueError("계산 실패")

    out = json.loads(_call(T._guard(boom, "calc"), 1))
    assert out.get("bug") is True, out
    assert "계산 실패" in out.get("error", ""), out


def test_bug_is_distinguishable_from_no_data():
    """'없다' 로 읽히면 사용자에게 오답이 나간다 — 그게 크래시보다 나쁘다."""
    async def boom() -> str:
        raise TypeError("boom")

    out = json.loads(_call(T._guard(boom, "t")))
    assert out.get("bug") is True, "코드 결함임을 표시하지 않는다"
    assert out.get("tool") == "t", "어느 툴인지 안 알려준다"
    retry = out.get("retry", "")
    assert "다시 호출하지 마세요" in retry, f"재시도를 막지 않는다: {retry!r}"


def test_trapped_exception_is_logged(capsys=None):
    """가드가 조용하면 안 된다 — 버그가 로그에서 사라진다.

    실제로 "예전엔 터미널에 에러가 보였는데 지금은 안 보인다" 는 보고가 있었다.
    traceback 과 요약이 **같은 스트림에 flush 로** 나가야 한다.
    """
    import io
    import contextlib

    async def boom() -> str:
        raise TypeError("무언가 터졌다")

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        _call(T._guard(boom, "loud_tool"))
    text = out.getvalue()
    assert "loud_tool" in text, f"툴 이름이 안 남는다: {text!r}"
    assert "TypeError" in text, f"예외 종류가 안 남는다: {text!r}"
    assert "Traceback" in text, f"traceback 이 안 남는다 — 어느 줄인지 모른다: {text!r}"


def test_logging_failure_does_not_break_the_guard():
    """로깅이 터지면 그 예외가 가드의 except 를 뚫고 나가 **가드가 무력화**된다.
    (cp949 콘솔에서 한글 traceback 을 찍다 UnicodeEncodeError 가 나는 경우)"""
    import builtins

    async def boom() -> str:
        raise TypeError("한글 예외 메시지")

    real_print = builtins.print

    def exploding_print(*a, **kw):
        raise UnicodeEncodeError("cp949", "가", 0, 1, "인코딩 실패")

    builtins.print = exploding_print
    try:
        out = json.loads(_call(T._guard(boom, "t")))
    finally:
        builtins.print = real_print
    assert out.get("bug") is True, "로깅 실패가 가드를 깨뜨렸다"


def test_healthy_tool_is_untouched():
    async def fine(a: int, b: int) -> str:
        return json.dumps({"sum": a + b})

    assert json.loads(_call(T._guard(fine, "fine"), 1, 2)) == {"sum": 3}


def test_signature_survives():
    """fastmcp 는 시그니처로 JSON Schema 를 만든다 — 깨지면 툴이 통째로 죽는다."""
    async def typed(ref: str, tab: int = 0) -> str:
        return "ok"

    guarded = T._guard(typed, "typed")
    assert list(inspect.signature(guarded).parameters) == ["ref", "tab"], \
        inspect.signature(guarded)
    assert guarded.__name__ == "typed"


def test_cancellation_is_not_swallowed():
    """정지는 예외가 아니라 흐름이다 — 삼키면 정지가 안 먹는다."""
    async def cancelled() -> str:
        raise asyncio.CancelledError()

    try:
        _call(T._guard(cancelled, "c"))
    except asyncio.CancelledError:
        return
    raise AssertionError("CancelledError 를 삼켰다 — 정지가 동작하지 않는다")


# ── 자동 적용: 툴 작성자가 기억할 필요가 없어야 한다 ─────────────────────────

def test_positional_registration_is_guarded():
    """server.tool(fn, name=...) — espec/lot/sql/analyze/calculator 형태."""
    server = FakeServer()

    async def boom() -> str:
        raise RuntimeError("terrible")

    T._GuardedServer(server).tool(boom, name="boom")
    out = json.loads(_call(server.registered["boom"]))
    assert out.get("bug") is True, out


def test_decorator_registration_is_guarded():
    """server.tool(name=...)(fn) — source_finder 형태. 이 형태를 빠뜨리면
    그 툴만 조용히 무방비가 된다."""
    server = FakeServer()

    async def boom() -> str:
        raise RuntimeError("terrible")

    T._GuardedServer(server).tool(name="boom")(boom)
    out = json.loads(_call(server.registered["boom"]))
    assert out.get("bug") is True, out


def test_register_applies_the_guard_automatically():
    """_register 를 거치기만 하면 감싸진다 — **이게 핵심이다.**

    툴마다 손으로 감싸야 하면 결국 지금과 같아진다(metro 가 빠뜨려 사고가 났다).
    """
    import types

    mod = types.ModuleType("fake_domain")

    async def boom() -> str:
        raise TypeError("잊고 안 감쌌다")

    def register(server):
        server.tool(boom, name="boom")

    mod.register = register

    server = FakeServer()
    T._register(server, (mod,))

    assert "boom" in server.registered, "등록 자체가 안 됐다"
    out = json.loads(_call(server.registered["boom"]))
    assert out.get("bug") is True, "자동으로 감싸지지 않았다 — 툴마다 기억해야 한다"


def test_other_server_attributes_pass_through():
    """tool 만 가로챈다 — 나머지는 진짜 서버 것이어야 한다."""
    server = FakeServer()
    guarded = T._GuardedServer(server)
    assert guarded.other_attr == "건드리지 않음"
    guarded.some_new_attr = 7
    assert server.some_new_attr == 7, "설정이 프록시에 갇혔다"


def test_one_broken_tool_does_not_stop_the_others():
    """사고의 본질 — 하나가 터져도 나머지는 살아야 한다."""
    server = FakeServer()
    g = T._GuardedServer(server)

    async def broken() -> str:
        raise TypeError("boom")

    async def healthy() -> str:
        return json.dumps({"ok": True})

    g.tool(broken, name="broken")
    g.tool(healthy, name="healthy")

    json.loads(_call(server.registered["broken"]))          # 안 터진다
    assert json.loads(_call(server.registered["healthy"])) == {"ok": True}


# ── 계약: tabs 는 리스트다 ───────────────────────────────────────────────────

def test_tabs_none_names_the_culprit():
    """traceback 이 reference_store 만 가리키면 어느 툴이 범인인지 안 보인다.

    실측 사고에서 정확히 그랬다 — TypeError 가 _build_outputs 에서 났고,
    범인(quality_metro_get_spc_grade_item)은 traceback 어디에도 없었다.
    """
    try:
        asyncio.run(RS.append_tool_execution(
            reference_id="th-1+REF_x",
            tool_name="quality_metro_get_spc_grade_item",
            result_id="r1",
            tabs=None,          # ← 사고 재현
        ))
    except TypeError as e:
        assert "quality_metro_get_spc_grade_item" in str(e), \
            f"범인 이름이 없다: {e}"
        assert "[]" in str(e), f"무엇을 넘겨야 하는지 안 알려준다: {e}"
        return
    raise AssertionError("tabs=None 이 통과했다 — 계약이 강제되지 않는다")


def test_empty_tabs_is_allowed():
    """빈 결과(0건)는 정상이다 — 막으면 안 된다. None 만 계약 위반이다."""
    assert RS._build_outputs(result_id="r1", tabs=[]) == []


def test_tabs_none_is_not_silently_coerced():
    """`tabs or []` 로 조용히 넘기면 넘긴 툴의 버그가 영영 안 고쳐지고,
    사용자는 '그런 항목이 없습니다' 라는 **틀린 답**을 받는다."""
    source = (REPO_ROOT / "mcp_server" / "tools" / "artifact"
              / "reference_store.py").read_text(encoding="utf-8")
    body = source.split("async def append_tool_execution", 1)[1][:2500]
    # 주석은 걷어낸다 — 이 검사를 **설명하는 주석**에 스스로 걸린다.
    code = "\n".join(line.split("#", 1)[0] for line in body.splitlines())
    assert "tabs or []" not in code, \
        "tabs 를 조용히 [] 로 바꾼다 — 버그가 오답으로 바뀐다"
    assert "raise TypeError" in code, "계약 위반을 드러내지 않는다"


# ── 통합: 실제 사고 전체 재현 ────────────────────────────────────────────────

def test_the_real_incident_no_longer_takes_down_the_server():
    """metro 가 tabs=None 을 넘긴 그 사고를 처음부터 끝까지 재현한다.

    기대: 툴 호출은 실패하되 **예외가 서버 경계를 넘지 않는다** →
          Hermes 의 실패 카운터가 안 올라간다 → 서킷브레이커가 안 열린다.
    """
    import types

    mod = types.ModuleType("fake_metro")

    async def get_spc_grade_item(process_ids=None, line_ids=None) -> str:
        # 결과가 비어 tabs 를 안 채운 그 상황.
        return await RS.append_tool_execution(
            reference_id="th-1+REF_x",
            tool_name="quality_metro_get_spc_grade_item",
            result_id="r1",
            tabs=None,
        )

    mod.register = lambda server: server.tool(
        get_spc_grade_item, name="quality_metro_get_spc_grade_item")

    server = FakeServer()
    T._register(server, (mod,))
    tool = server.registered["quality_metro_get_spc_grade_item"]

    # LLM 이 3번 재시도해도(= 브레이커가 열리던 횟수) 매번 값이 돌아온다.
    for attempt in range(3):
        out = json.loads(_call(tool))
        assert out.get("bug") is True, f"{attempt+1}회차에서 예외가 새어나갔다: {out}"
        assert "quality_metro_get_spc_grade_item" in out.get("error", ""), out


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
