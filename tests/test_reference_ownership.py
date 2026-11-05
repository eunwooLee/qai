"""reference_id 소유권 — 음성 테스트(막혀야 하는 것이 정말 막히는가).

왜 이게 따로 필요한가
───────────────────────────────────────────────────────────────────────────────
reference_diag 의 `ok: true` 는 이 한 줄이 전부다:

    verdict_ok = bool(pre_tool) and len(with_sid) == len(pre_tool)

즉 **"PRE_TOOL 기록 전부에 session_id 가 있었다"** 만 본다. session_id 가 훅까지
온다는 건 소유권 검증의 *전제조건*이지 검증 자체가 아니다. 운영 로그가 27/27 로
깨끗해도 아래는 하나도 증명되지 않는다:

    · 다른 세션의 reference_id 를 넣으면 정말 막히는가
    · 같은 세션이지만 **지난 턴**의 reference_id 를 넣으면 막히는가
    · reference_id 를 아예 안 넣는 툴이 (막히지 않고) 통과하는가

앞의 둘은 "막혀야 하는데 안 막히면" 보안 구멍이고, 셋째는 반대로 "통과해야 하는데
막히면" 장애다(실제로 그랬다 — d295e7d 이전엔 analyze_result 가 호출마다 100%
차단돼 4연속 재시도 루프가 돌았다). 로그만 봐서는 셋 다 알 수 없으므로 훅을 직접
불러서 확인한다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_reference_ownership.py

pytest 가 깔려 있으면 그걸로도 돌아간다(함수 이름이 test_* 규약을 따른다).
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_PATH = REPO_ROOT / ".hermes" / "plugins" / "qai-data-reference" / "__init__.py"

# 훅이 부수효과(로그 파일·app_server 핑)를 내지 않게 먼저 막는다.
#   · HERMES_HOME  → 디버그 로그를 임시 디렉터리로 보낸다(레포를 더럽히지 않는다).
#   · QAI_APP_URL  → 닿을 수 없는 포트. _ping 은 실패를 무시하므로 즉시 되돌아온다.
os.environ.setdefault("HERMES_HOME", tempfile.mkdtemp(prefix="qai-hooktest-"))
os.environ.setdefault("QAI_APP_URL", "http://127.0.0.1:9")

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_plugin():
    """폴더 이름에 '-' 가 있어 일반 import 가 안 된다 — 경로로 직접 올린다."""
    spec = importlib.util.spec_from_file_location("qai_data_reference_plugin", PLUGIN_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"플러그인을 못 읽었습니다: {PLUGIN_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # on_pre_llm_call 은 세션 인덱스를 **레포의 qai_reference/** 에 쓴다
    # (get_reference_root 이 __file__ 기준이라 env 로 못 돌린다). 이 테스트가 보는 건
    # 인메모리 _active_reference_by_session 뿐이므로 저장은 꺼서 부수효과를 없앤다.
    mod._store_register_context = None
    return mod


PLUGIN = _load_plugin()

# 훅이 QAI 툴로 인식하는 이름이어야 한다(_is_qai_tool). 접두가 안 맞으면 훅이
# 그냥 None 을 돌려주므로, 테스트가 "안 막혔다"를 통과로 착각할 수 있다.
QAI_TOOL = "mcp__qai__quality_lot_get_lot_info"


_TURN_SEQ = [0]


def _new_turn(session_id: str) -> str:
    """사용자 턴 하나 = reference_id 하나. 발급된 값을 돌려준다.

    Hermes 는 턴마다 turn_id 를 넘긴다(agent/turn_context.py) — 같은 턴에 훅이 두 번
    불리면 같은 값을 돌려주므로(플러그인 _STATE 머리말), 턴마다 다른 turn_id 를 준다.
    """
    _TURN_SEQ[0] += 1
    PLUGIN.on_pre_llm_call(session_id=session_id, user_message="테스트 질문",
                           turn_id=f"turn-{_TURN_SEQ[0]}")
    with PLUGIN._lock:
        return PLUGIN._active_reference_by_session[session_id]


def _call(tool_name: str, *, session_id: str | None, reference_id: str | None):
    args = {} if reference_id is None else {"reference_id": reference_id}
    kwargs = {} if session_id is None else {"session_id": session_id}
    return PLUGIN.on_pre_tool_call(tool_name, args, **kwargs)


def _call_with_args(tool_name: str, *, session_id: str, args: dict):
    return PLUGIN.on_pre_tool_call(tool_name, args, session_id=session_id,
                                   tool_call_id="call_1", turn_id="turn_1")


def _reset() -> None:
    with PLUGIN._lock:
        PLUGIN._active_reference_by_session.clear()
        PLUGIN._STATE.turns.clear()


def _blocked(verdict) -> bool:
    return isinstance(verdict, dict) and verdict.get("action") == "block"


# ── 막혀야 하는 것 ──────────────────────────────────────────────────────────────

def test_cross_session_reference_is_blocked():
    """세션 B 가 세션 A 의 reference_id 를 쓰면 막힌다(GPT 지적 음성테스트 1)."""
    _reset()
    ref_a = _new_turn("session-A")
    _new_turn("session-B")

    verdict = _call(QAI_TOOL, session_id="session-B", reference_id=ref_a)
    assert _blocked(verdict), f"다른 세션의 reference_id 가 통과했다: {verdict!r}"


def test_stale_turn_reference_is_blocked():
    """같은 세션이라도 **지난 턴**의 reference_id 는 막힌다(음성테스트 2).

    턴이 바뀌면 _active_reference_by_session 이 덮어써지므로 옛 값은 expected 와
    달라진다. 이게 막히지 않으면 '질문 단위 격리'가 사실상 없는 셈이다.
    """
    _reset()
    old_ref = _new_turn("session-A")
    new_ref = _new_turn("session-A")
    assert old_ref != new_ref, "턴이 바뀌었는데 reference_id 가 그대로다"

    verdict = _call(QAI_TOOL, session_id="session-A", reference_id=old_ref)
    assert _blocked(verdict), f"지난 턴의 reference_id 가 통과했다: {verdict!r}"


def test_block_message_names_the_expected_reference():
    """차단 메시지에 '무엇으로 다시 부르라'가 들어 있어야 LLM 이 스스로 복구한다."""
    _reset()
    ref_a = _new_turn("session-A")
    expected = _new_turn("session-B")

    verdict = _call(QAI_TOOL, session_id="session-B", reference_id=ref_a)
    assert _blocked(verdict)
    assert expected in verdict.get("message", ""), (
        f"차단 메시지에 올바른 reference_id 가 없다: {verdict!r}")


# ── 통과해야 하는 것 ────────────────────────────────────────────────────────────

def test_current_reference_passes():
    _reset()
    ref = _new_turn("session-A")
    assert _call(QAI_TOOL, session_id="session-A", reference_id=ref) is None


def test_missing_reference_passes():
    """reference_id 를 선언하지 않은 QAI 툴은 통과해야 한다 — d295e7d 회귀 가드.

    예전엔 '누락이면 block' 이 무조건 걸려서 analyze_result / espec /
    query_quality_data / qai_calculator 가 **호출마다 100% 차단**됐다. 값이 꼭
    필요한 툴은 pydantic 필수 필드라 fastmcp 스키마 검증이 먼저 막으므로, 이
    훅에서 다시 막으면 순수하게 손해다.
    """
    _reset()
    _new_turn("session-A")
    assert _call("mcp__qai__analyze_result", session_id="session-A", reference_id=None) is None
    assert _call("mcp__qai__analyze_result", session_id="session-A", reference_id="") is None


def test_non_qai_tool_is_untouched():
    """QAI 접두가 아닌 툴은 args 를 보지도 않는다."""
    _reset()
    _new_turn("session-A")
    assert _call("some_other_tool", session_id="session-A", reference_id="아무거나") is None


def test_sql_server_tool_is_covered():
    """서버가 qai/qaisql 로 갈려도 둘 다 훅에 걸려야 한다.

    가장 크고 오래 도는 데이터를 내는 게 SQL 툴이라, 접두를 'mcp__qai__'(밑줄로
    끝)로 두면 여기가 통째로 빠진다 — 검증의 의미가 절반이 된다.
    """
    _reset()
    ref_a = _new_turn("session-A")
    _new_turn("session-B")

    verdict = _call("mcp__qaisql__query_quality_data",
                    session_id="session-B", reference_id=ref_a)
    assert _blocked(verdict), f"SQL 서버 툴이 훅을 안 탔다: {verdict!r}"


# ── execute_code 전용 분기(4a) ──────────────────────────────────────────────────

def test_execute_code_is_never_blocked():
    """execute_code 는 기록만 하고 **반드시 통과**시켜야 한다.

    _is_qai_tool 에 끼워 넣으면 reference_id 파라미터가 없는 툴에 소유권 검증이
    걸려 호출마다 차단된다 — d295e7d 로 고친 그 회귀가 그대로 재발한다.
    reference_id 를 넣든 안 넣든, 심지어 **남의 것**을 넣어도 통과해야 한다
    (execute_code 는 그 인자를 쓰지 않는다).
    """
    _reset()
    ref_a = _new_turn("session-A")
    _new_turn("session-B")

    for supplied in (None, "", ref_a):
        got = _call("execute_code", session_id="session-B", reference_id=supplied)
        assert got is None, f"execute_code 가 차단됐다(reference_id={supplied!r}): {got!r}"


def test_execute_code_is_detected_with_prefix():
    """게이트웨이가 접두를 붙여 보내도 같은 분기를 타야 한다."""
    _reset()
    _new_turn("session-A")
    for name in ("execute_code", "code_execution", "mcp__hermes__execute_code"):
        assert PLUGIN._is_execute_code(name), name
    for name in ("analyze_result", "mcp__qai__quality_lot_get_lot_info", "execute_code_helper"):
        assert not PLUGIN._is_execute_code(name), name


def test_execute_code_call_is_logged():
    """진단이 읽을 수 있게 PRE_TOOL_EXEC_CODE 기록이 남아야 한다.

    이 기록이 없으면 4c 의 스테이징 경로 키를 정할 근거가 없다.
    코드 본문은 싣지 않고 길이만 남기는지도 함께 본다(사내 데이터 보호).
    """
    import json as _json
    _reset()
    ref = _new_turn("session-A")

    # ⚠️ st_size(바이트)로 문자열을 슬라이스하면 안 된다 — 한글이 섞이면
    #    바이트 ≠ 문자라 엉뚱한 데를 자른다. 전체를 읽고 마지막 기록을 본다.
    secret = "print('사내 비밀 데이터')"
    _call_with_args("execute_code", session_id="session-A", args={"code": secret})

    log = Path(PLUGIN._log_dir()) / "qai-data-reference.log"
    records = [_json.loads(line) for line in
               log.read_text(encoding="utf-8").splitlines() if line.strip()]
    recs = [r for r in records if r.get("event") == "PRE_TOOL_EXEC_CODE"]
    assert recs, f"PRE_TOOL_EXEC_CODE 기록이 없다(전체 {len(records)}건)"

    rec = recs[-1]
    assert rec["session_id"] == "session-A", rec
    assert rec["active_reference_id"] == ref, rec
    assert rec["code_len"] == len(secret), rec
    assert "사내" not in _json.dumps(rec, ensure_ascii=False), "코드 본문이 로그에 실렸다"
    assert rec["tool_call_id"] == "call_1", "tool_call_id 가 기록되지 않았다"


def test_execute_code_hook_actually_stages():
    """훅이 로그만 남기는 게 아니라 **스테이징을 실제로 부르는지** 본다.

    로그 필드만 검사하면 배선이 끊겨도(예: import 실패로 조용히 건너뜀) 통과한다.
    스테이징 함수를 가로채 호출 여부와 인자를 직접 확인한다 — 특히 reference_id 가
    LLM 이 준 값이 아니라 **session_id 로 찾은 활성 값**이어야 한다.
    """
    from unittest import mock
    import mcp_server.tools.artifact.exec_staging as staging

    _reset()
    active = _new_turn("session-A")
    other = _new_turn("session-B")     # LLM 이 남의 것을 넣어도 무시돼야 한다

    calls = []

    def _spy(*, reference_id, data_refs=None):
        calls.append(reference_id)
        return {"artifacts": [], "truncated": False, "reason": "테스트"}

    with mock.patch.object(staging, "stage_current_turn", _spy):
        got = PLUGIN.on_pre_tool_call(
            "execute_code", {"code": "print(1)", "reference_id": other},
            session_id="session-A", tool_call_id="call_1")

    assert got is None, f"스테이징 후에도 통과시켜야 한다: {got!r}"
    assert calls == [active], f"활성 reference_id 로 스테이징하지 않았다: {calls}"


def test_execute_code_survives_staging_failure():
    """스테이징이 터져도 execute_code 는 돌아야 한다 — 편의 기능이 실행을 막으면 안 된다."""
    from unittest import mock
    import mcp_server.tools.artifact.exec_staging as staging

    _reset()
    _new_turn("session-A")
    with mock.patch.object(staging, "stage_current_turn",
                           side_effect=RuntimeError("boom")):
        got = PLUGIN.on_pre_tool_call("execute_code", {"code": "print(1)"},
                                      session_id="session-A", tool_call_id="c1")
    assert got is None, f"스테이징 실패가 execute_code 를 막았다: {got!r}"


# ── 알려진 한계(고장이 아니라 '문서화') ────────────────────────────────────────

def test_without_session_id_nothing_is_enforced():
    """session_id 가 안 오면 expected 가 '' 이라 **아무것도 막지 않는다**.

    이건 버그가 아니라 설계상의 전제다 — 그래서 reference_diag 가 굳이
    session_id 전달 여부(27/27)를 최우선으로 본다. 이 테스트는 그 전제가 깨지면
    무슨 일이 벌어지는지를 못 박아 둔다: Hermes 가 session_id 를 안 넘기게 바뀌는
    순간 위 차단 테스트들이 전부 무력화된다.
    """
    _reset()
    ref_a = _new_turn("session-A")
    assert _call(QAI_TOOL, session_id=None, reference_id=ref_a) is None


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:  # 테스트 자체가 깨진 경우도 실패로 센다
            failed += 1
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())


# ── 훅이 두 번 불려도(플러그인 중복 로드) 같은 턴은 같은 값 ─────────────────────────
# 운영 실측(2026-11-05): 질문 시작·툴 호출 훅이 매번 두 번씩 불려 reference_id 가 두 개
# 생기고, 서로 상대 값을 막아 에이전트가 두 값을 번갈아 넣으며 무한 재시도했다.

def test_same_turn_twice_gives_same_reference_and_no_second_context():
    _reset()
    first = PLUGIN.on_pre_llm_call(session_id="dup", user_message="q", turn_id="T")
    ref = PLUGIN._active_reference_by_session["dup"]
    second = PLUGIN.on_pre_llm_call(session_id="dup", user_message="q", turn_id="T")
    assert PLUGIN._active_reference_by_session["dup"] == ref
    assert first and "QAI_REFERENCE_CONTEXT" in first["context"] and second is None
    assert _call(QAI_TOOL, session_id="dup", reference_id=ref) is None


def test_two_plugin_copies_share_state_and_register_once():
    import importlib.util

    class Mgr:
        def __init__(self):
            self._hooks = {}

    class Ctx:
        def __init__(self):
            self._manager = Mgr()

        def register_hook(self, name, cb):
            self._manager._hooks.setdefault(name, []).append(cb)

    spec = importlib.util.spec_from_file_location("qdr_copy2", PLUGIN.__file__)
    other = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(other)
    assert other._active_reference_by_session is PLUGIN._active_reference_by_session
    PLUGIN._ping = other._ping = lambda *a, **k: None
    ctx = Ctx()
    PLUGIN.register(ctx)
    other.register(ctx)
    assert {k: len(v) for k, v in ctx._manager._hooks.items()} == {
        "pre_llm_call": 1, "pre_tool_call": 1, "transform_tool_result": 1}
