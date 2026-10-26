"""[중요·멀티유저] 웹에서 skill_manage 를 막는다 — 공용 스킬 폴더에 아무도 못 쓰게.

═══════════════════════════════════════════════════════════════════════════════
문제 (설치된 게이트웨이 0.19.0 소스로 확인)
───────────────────────────────────────────────────────────────────────────────
config.yaml 의 platform_toolsets.api_server 에 `skills` 를 넣으면 툴 셋이
skills_list · skill_view · **skill_manage** 셋으로 같이 들어온다(toolsets.py — 셋을
나눠 둔 툴셋이 없다). skill_manage 는 HERMES_HOME/skills 에 SKILL.md 를 만들고 고친다.
그 폴더는 **모든 사용자가 같이 쓴다** — 한 사람이 대화 중에 만든 스킬이 다음 사람의
스킬 목록에 그대로 뜬다. 개인 스킬(DB, 본인만 보임)과 섞이면 안 되는 이유다.

게다가 skill_manage 가 툴 목록에 있으면 Hermes 가 스스로 쓰게 부추긴다:
  - 시스템 프롬프트에 "복잡한 일을 끝내면 skill_manage 로 스킬을 저장하라" 를 넣는다
    (agent/system_prompt.py — `"skill_manage" in agent.valid_tool_names` 일 때)
  - 툴 호출 10번마다 백그라운드 리뷰를 띄워 스킬을 **알아서** 만들게 한다
    (agent/turn_finalizer.py — 같은 조건)
  - curator 가 주기적으로 포크 에이전트를 띄워 skill_manage 로 정리한다

═══════════════════════════════════════════════════════════════════════════════
해결 — 두 겹
───────────────────────────────────────────────────────────────────────────────
  1. **숨긴다.** 등록된 skill_manage 의 check_fn 을 "항상 사용 불가" 로 바꾼다.
     Hermes 는 check_fn 이 False 인 툴을 툴 목록에서 뺀다(tools/registry.get_definitions)
     → 모델이 존재를 모르고, valid_tool_names 에 없으니 위 세 가지 부추김이 모두 꺼진다.
     deregister 를 안 쓰는 이유: 플러그인이 남의 툴을 지우려면
     plugins.entries.<이름>.allow_tool_override 가 필요하다(Hermes 의 권한 장치).
     그 권한을 여는 것보다 "사용 불가" 표시가 범위가 좁다.
  2. **막는다.** pre_tool_call 훅이 skill_manage 호출을 무조건 block 한다.
     1번이 어떤 이유로 안 먹어도(Hermes 업그레이드로 등록 순서가 바뀌어 아직 등록 전
     이었다 등) 실행은 여기서 멈춘다. 포크 에이전트(백그라운드 리뷰·curator)의 호출도
     같은 디스패치를 지나므로 같이 막힌다.

실패하면 patch_status 에 "skill_manage_block" 으로 남고 중요(CRITICAL)로 찍힌다.

⚠️ 개인 스킬은 이 툴을 쓰지 않는다 — personal_skill_* (DB) 로 따로 간다.
⚠️ 공용 스킬은 관리자가 저장소의 파일(.hermes/skills · 플러그인 skills)로 고친다.
"""

from __future__ import annotations

import json
import re
from typing import Any

BLOCKED_TOOLS = frozenset({"skill_manage"})

# execute_code 로 스킬 파일을 직접 쓰는 우회도 막는다(아래 _code_touches_skills 참고).
_EXEC_TOOL_NAMES = ("execute_code",)
_SKILL_FILE_PATTERNS = (
    re.compile(r"skill\.md", re.I),                       # SKILL.md 를 만들거나 고치는 코드
    re.compile(r"\.hermes[\\/]+skills", re.I),          # .hermes/skills 경로
    re.compile(r"HERMES_HOME"),                           # 스킬 폴더를 찾아가는 첫걸음
)

EXEC_BLOCK_MESSAGE = (
    "코드 실행으로 스킬 파일(SKILL.md, .hermes/skills)을 만들거나 고칠 수 없습니다. "
    "사용자가 절차를 스킬로 저장·스킬북에 등록해 달라고 하면 personal_skill_propose 로 개인 스킬 초안을 "
    "만드세요(사용자가 카드에서 [저장] 을 누릅니다). 다른 방법으로 다시 시도하지 마세요."
)

BLOCK_MESSAGE = (
    "이 서비스에서는 공용 스킬을 만들거나 고칠 수 없습니다(관리자만 관리합니다). "
    "사용자가 절차를 자기 스킬로 저장·스킬북에 등록해 달라고 하면 personal_skill_propose 로 "
    "개인 스킬 초안을 만드세요. 다시 시도하지 마세요."
)


def _never_available() -> bool:
    return False


# 툴 이름 → 그 툴을 등록하는 Hermes 모듈(import 하면 스스로 registry.register 한다).
_DEFINING_MODULE = {"skill_manage": "tools.skill_manager_tool"}


def hide_from_registry() -> list[str]:
    """skill_manage 를 툴 목록에서 뺀다. 숨긴 이름 목록을 돌려준다.

    ⚠️ 게이트웨이는 플러그인을 **내장 툴보다 먼저** 로드할 때가 있다 — 설정을 읽는 단계
       (gateway/config.py)에서 discover_plugins() 가 돌고, 내장 툴은 그 뒤 model_tools 를
       import 할 때 등록된다. 그때는 skill_manage 가 아직 없다(운영 PC 에서 실제로 났다).
       그래서 없으면 정의 모듈을 **먼저 import** 해 등록시킨 뒤 숨긴다. 나중에 Hermes 가
       내장 툴을 훑을 때는 이미 import 된 모듈이라 다시 등록하지 않는다 — 숨긴 항목이
       그대로 남는다(0.19.0 으로 그 순서를 재현해 확인).

    그래도 없으면 RuntimeError — 숨기지 못한 것을 성공으로 기록하지 않는다
    (훅이 실행은 막지만, 모델은 툴이 있는 줄 알고 계속 시도한다).
    """
    import importlib

    from tools.registry import registry

    hidden: list[str] = []
    for name in sorted(BLOCKED_TOOLS):
        entry = registry.get_entry(name)
        if entry is None and name in _DEFINING_MODULE:
            importlib.import_module(_DEFINING_MODULE[name])
            entry = registry.get_entry(name)
        if entry is None:
            raise RuntimeError(f"{name} 가 아직 등록 전이라 숨기지 못했습니다 "
                               f"(pre_tool_call 차단은 걸려 있습니다)")
        entry.check_fn = _never_available
        hidden.append(name)
    # 툴 목록 캐시(model_tools.get_tool_definitions)가 registry 세대로 무효화된다.
    lock = getattr(registry, "_lock", None)
    if lock is not None and hasattr(registry, "_generation"):
        with lock:
            registry._generation += 1
    return hidden


def _is_exec(tool_name: str) -> bool:
    name = str(tool_name or "")
    return any(name == n or name.endswith("__" + n) for n in _EXEC_TOOL_NAMES)


def _code_touches_skills(args: Any) -> bool:
    """execute_code 의 코드가 스킬 파일·폴더를 건드리는가.

    왜 필요한가 — skill_manage 를 막아도 **코드 실행으로 파일을 직접 쓰면** 공용 스킬 폴더에
    들어간다. 격리(QAI_SANDBOX_EXEC=require, 리눅스 bwrap)가 있으면 그 폴더가 안 보이지만,
    Windows 개발 PC 처럼 격리가 없는 곳에서는 그대로 써진다(실제로 동료 질문에
    .hermes/skills/qai-work/<이름>/SKILL.md 가 생겼다). 품질 데이터 계산 코드는 SKILL.md·
    .hermes/skills·HERMES_HOME 을 쓸 일이 없으므로 이 셋이 보이면 막는다.
    """
    if isinstance(args, dict):
        code = args.get("code")
        text = code if isinstance(code, str) else json.dumps(args, ensure_ascii=False)
    else:
        text = str(args or "")
    return any(p.search(text) for p in _SKILL_FILE_PATTERNS)


def on_pre_tool_call(tool_name: str = "", args: Any = None, **kwargs: Any):
    if _is_exec(tool_name):
        if not _code_touches_skills(args):
            return None
        print(f"[quality_plugin] ⛔ execute_code 로 스킬 파일 쓰기 차단 "
              f"session={str(kwargs.get('session_id') or '')[:40]}", flush=True)
        return {"action": "block", "message": EXEC_BLOCK_MESSAGE}
    if tool_name not in BLOCKED_TOOLS:
        return None
    action = (args or {}).get("action") if isinstance(args, dict) else None
    print(f"[quality_plugin] ⛔ {tool_name} 차단 action={action!r} "
          f"session={str(kwargs.get('session_id') or '')[:40]}", flush=True)
    return {"action": "block", "message": BLOCK_MESSAGE}


def apply(ctx: Any) -> None:
    """훅을 먼저 건다 — 숨기기가 실패해도 실행은 막혀 있게."""
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
    hidden = hide_from_registry()
    print(f"[quality_plugin] skill_manage 차단: 툴 목록에서 숨김({', '.join(hidden)}) "
          f"+ 호출 차단", flush=True)
