"""웹에서 skill_manage 가 막혀 있는가 — 공용 스킬 폴더는 모든 사용자가 같이 쓴다.

무엇을 막는가
───────────────────────────────────────────────────────────────────────────────
skill_manage 는 HERMES_HOME/skills 에 SKILL.md 를 쓴다. 한 사람이 대화 중에 만든
스킬이 다음 사람 목록에 그대로 뜬다. 개인 스킬(DB)과 섞이면 안 된다.

두 겹으로 막는다(skill_manage_block.py):
  1. check_fn 을 False 로 → 툴 목록에서 빠진다(모델이 모른다, Hermes 의 부추김도 꺼진다)
  2. pre_tool_call 훅 → 그래도 오면 block

Hermes 가 설치돼 있지 않아도 돌게 registry 는 가짜로 끼운다.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO / ".hermes" / "plugins" / "quality_plugin"
sys.path.insert(0, str(REPO))


class _Entry:
    def __init__(self, name):
        self.name = name
        self.check_fn = None


class _Registry:
    def __init__(self, names):
        import threading
        self._tools = {n: _Entry(n) for n in names}
        self._lock = threading.Lock()
        self._generation = 0

    def get_entry(self, name):
        return self._tools.get(name)


def _load(registry):
    """가짜 tools.registry 를 끼우고 모듈을 새로 읽는다."""
    fake = types.ModuleType("tools.registry")
    fake.registry = registry
    sys.modules["tools"] = types.ModuleType("tools")
    sys.modules["tools.registry"] = fake
    spec = importlib.util.spec_from_file_location(
        "smb_under_test", PLUGIN_DIR / "skill_manage_block.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Ctx:
    def __init__(self):
        self.hooks = {}

    def register_hook(self, name, cb):
        self.hooks.setdefault(name, []).append(cb)


def test_툴_목록에서_숨긴다():
    reg = _Registry(["skills_list", "skill_view", "skill_manage"])
    mod = _load(reg)
    mod.apply(_Ctx())
    fn = reg.get_entry("skill_manage").check_fn
    assert fn is not None and fn() is False, "skill_manage 가 여전히 사용 가능으로 남았다"
    assert reg.get_entry("skill_view").check_fn is None, "skill_view 까지 막으면 공용 스킬을 못 연다"
    assert reg.get_entry("skills_list").check_fn is None
    assert reg._generation == 1, "툴 목록 캐시를 무효화하지 않았다 — 이미 만든 목록에 남는다"


def test_호출을_막는다():
    reg = _Registry(["skill_manage"])
    mod = _load(reg)
    ctx = _Ctx()
    mod.apply(ctx)
    hooks = ctx.hooks.get("pre_tool_call") or []
    assert hooks, "pre_tool_call 훅이 걸리지 않았다"
    got = hooks[0](tool_name="skill_manage", args={"action": "create"}, session_id="s")
    assert got and got["action"] == "block" and got["message"], got
    assert hooks[0](tool_name="skill_view", args={"name": "x"}) is None, "skill_view 는 통과해야 한다"


def test_내장_툴보다_먼저_로드돼도_숨긴다():
    """게이트웨이는 설정을 읽다가 플러그인을 먼저 로드한다 — 그때 skill_manage 가 아직 없다.
    정의 모듈을 import 하면 등록되므로 그걸 먼저 하고 숨겨야 한다(운영 PC 에서 실제로 났다)."""
    reg = _Registry(["skills_list"])
    mod = _load(reg)
    defining = types.ModuleType("tools.skill_manager_tool")
    reg_on_import = lambda: reg._tools.setdefault("skill_manage", _Entry("skill_manage"))
    sys.modules.pop("tools.skill_manager_tool", None)

    import importlib
    real_import = importlib.import_module

    def fake_import(name, *a, **k):
        if name == "tools.skill_manager_tool":
            reg_on_import()
            sys.modules[name] = defining
            return defining
        return real_import(name, *a, **k)
    importlib.import_module = fake_import
    try:
        mod.apply(_Ctx())
    finally:
        importlib.import_module = real_import
    fn = reg.get_entry("skill_manage").check_fn
    assert fn is not None and fn() is False, "늦게 등록되는 skill_manage 를 숨기지 못했다"


def test_코드_실행으로_스킬_파일을_쓰는_우회도_막는다():
    """격리 없는 PC 에서 execute_code 로 .hermes/skills/<분류>/<이름>/SKILL.md 를 직접 썼다."""
    reg = _Registry(["skill_manage"])
    mod = _load(reg)
    ctx = _Ctx()
    mod.apply(ctx)
    hook = ctx.hooks["pre_tool_call"][0]
    bad = [
        "open(r'C:\\Users\\x\\QAI\\.hermes\\skills\\qai-work\\a\\SKILL.md','w').write(s)",
        "from pathlib import Path\nPath(os.environ['HERMES_HOME'])/'skills'",
        "p = base / 'skill.md'",
    ]
    for code in bad:
        got = hook(tool_name="execute_code", args={"code": code}, session_id="s")
        assert got and got["action"] == "block", f"안 막혔다: {code}"
    assert hook(tool_name="mcp__x__execute_code", args={"code": bad[0]})["action"] == "block"
    ok = "import pandas as pd\ndf = pd.read_csv('/input/a.csv')\nprint(df['CPK'].mean())"
    assert hook(tool_name="execute_code", args={"code": ok}) is None, "평범한 계산 코드까지 막았다"


def test_숨기기가_실패해도_훅은_걸린다():
    """등록 순서가 바뀌어 skill_manage 가 아직 없으면 — 실패로 기록하되 훅은 이미 걸려 있다."""
    reg = _Registry(["skills_list"])
    mod = _load(reg)
    sys.modules["tools.skill_manager_tool"] = types.ModuleType("tools.skill_manager_tool")  # 등록 안 하는 모듈
    ctx = _Ctx()
    try:
        mod.apply(ctx)
    except RuntimeError:
        pass
    else:
        raise AssertionError("숨기지 못했는데 성공으로 끝났다 — 진단에서 못 본다")
    assert ctx.hooks.get("pre_tool_call"), "훅을 숨기기보다 먼저 걸어야 한다"


def test_플러그인이_적용하고_중요로_기록한다():
    src = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")
    assert "skill_manage_block.apply(ctx)" in src, "플러그인 등록부가 차단을 걸지 않는다"
    from qai_utils.patch_status import CRITICAL, EXPECTED
    assert "skill_manage_block" in EXPECTED, "기록이 없는 것과 안 붙은 것을 구분 못 한다"
    assert "skill_manage_block" in CRITICAL, "공용 스킬 오염은 중요로 다뤄야 한다"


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
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
