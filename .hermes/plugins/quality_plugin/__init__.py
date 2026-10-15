"""Quality Plugin — 등록 진입점.

Hermes는 플러그인 로드 시 이 모듈의 register(ctx) 를 호출한다. 품질 데이터 툴은 MCP 서버로
옮겼고, 여기 남은 일은 게이트웨이 런타임 패치·skill_manage 차단·개인 스킬 툴·clarify 다.
"""

from __future__ import annotations

import os
from typing import Any


def register(ctx: Any) -> None:
    # ── 게이트웨이 런타임 패치 ────────────────────────────────────────────
    # ⚠️ 예전엔 넷 다 `except Exception: pass` 였다. Hermes 내부 심볼(예:
    #    gateway.platforms.api_server._session_chat_user_message)을 갈아끼우는 것이라
    #    업그레이드로 이름이 하나만 바뀌어도 **조용히** 안 붙는데, 안 붙은 증상이
    #    "아무 일도 안 일어남" 이라 눈으로는 안 보였다. 특히 session_isolation 이
    #    빠지면 동시 세션 교차오염(#46303)이 되살아나 **남의 대화 데이터가 섞인다.**
    #
    #    그래서 결과를 남긴다: 실패는 로그로 크게, 상태는 파일로(app_server 의
    #    /api/diag/patches 가 읽는다 — 프로세스가 달라 메모리를 공유 못 한다).
    #    실패해도 툴 등록은 계속한다 — 패치는 부가 기능이지 등록의 전제가 아니다.
    _patch_results: dict[str, Any] = {}
    for _name, _mod_name in (
        # 순서 = 중요도. 앞의 둘은 빠지면 데이터가 섞이거나 정지가 안 먹는다.
        ("session_isolation", "session_isolation_patch"),
        ("session_interrupt", "session_interrupt_patch"),
        ("model_route", "model_route_patch"),
        ("reasoning_stream", "reasoning_stream_patch"),
    ):
        try:
            _mod = __import__(f"{__name__}.{_mod_name}", fromlist=[_mod_name])
            _mod.apply()
            _patch_results[_name] = {"ok": True}
        except Exception as _e:                                  # noqa: BLE001
            _patch_results[_name] = {"ok": False,
                                     "error": f"{type(_e).__name__}: {_e}"[:300]}
            try:
                from qai_utils.patch_status import CRITICAL as _CRIT
            except Exception:                                    # noqa: BLE001
                _CRIT = ("session_isolation", "session_interrupt")
            _mark = "❌ 중요" if _name in _CRIT else "⚠️"
            print(f"[quality_plugin] {_mark} 패치 실패: {_name} — "
                  f"{type(_e).__name__}: {_e}", flush=True)
            if _name in _CRIT:
                print(f"[quality_plugin] ❌ {_name} 이(가) 안 걸렸습니다. Hermes 를 "
                      f"올린 뒤라면 내부 심볼 이름이 바뀌었을 수 있습니다 — "
                      f"패치를 고치기 전까지 그 보호는 없는 상태입니다.", flush=True)

    # 웹에서 skill_manage 차단 — 공용 스킬 폴더(모든 사용자 공유)에 아무도 못 쓰게.
    # 훅 등록이 필요해 위 반복문과 따로 건다(ctx 를 받는다). 자세한 이유: skill_manage_block.py
    try:
        from . import skill_manage_block
        skill_manage_block.apply(ctx)
        _patch_results["skill_manage_block"] = {"ok": True}
    except Exception as _e:                                      # noqa: BLE001
        _patch_results["skill_manage_block"] = {"ok": False,
                                                "error": f"{type(_e).__name__}: {_e}"[:300]}
        print(f"[quality_plugin] ❌ 중요 패치 실패: skill_manage_block — "
              f"{type(_e).__name__}: {_e}", flush=True)

    _ok = [n for n, v in _patch_results.items() if v["ok"]]
    _bad = [n for n, v in _patch_results.items() if not v["ok"]]
    print(f"[quality_plugin] 게이트웨이 패치 {len(_ok)}/{len(_patch_results)} 적용"
          + (f" — 실패: {', '.join(_bad)}" if _bad else ""), flush=True)

    try:
        from qai_utils.patch_status import record as _record_patches
        _record_patches(_patch_results)
    except Exception as _e:                                      # noqa: BLE001
        print(f"[quality_plugin] 패치 상태 기록 생략: {_e!r}", flush=True)

    # (기능 안내) UI 사용가이드(frontend/src/docs)를 정본으로 qai-capabilities 스킬을
    # 생성한다. "뭘 할 수 있어?/무슨 데이터 있어?" 메타 질문에만 온디맨드로 로드되므로
    # 매 턴 프롬프트에 4KB 를 붙이지 않는다. 자세한 내용: capabilities_skill.py
    try:
        from . import capabilities_skill
        capabilities_skill.generate()
    except Exception as e:
        # 조용히 삼키면 "왜 스킬이 안 생기지?"를 진단할 수 없다 → 이유는 남긴다.
        print(f"[quality_plugin] qai-capabilities 생성 건너뜀: {e!r}", flush=True)

    # 품질 데이터 툴은 전부 MCP 서버(mcp_server/tools/)에 있다. 플러그인에는 옛 툴을 두지
    # 않는다 — 둘 다 있으면 호출마다 아무거나 걸려 결과가 들쭉날쭉했다(한 답변 안에서
    # 1·3번째는 MCP, 2번째는 플러그인이 걸려 카드가 하나만 빠진 사고).

    # 개인 스킬 — 본인만 보이는 플레이북(DB). 누구 것인지는 Hermes 가 넣는 session_id 로
    # 정한다(인자로 받지 않는다). 첫 턴에 이름·설명 목록만 붙인다. 자세한 내용: personal_skills.py
    # 툴셋을 quality 로 두는 이유: 이미 켜져 있는 툴셋이라 config.yaml 을 안 고쳐도 된다.
    from . import personal_skills as PS
    ctx.register_tool(name="personal_skills_list", toolset="quality",
                      schema=PS.LIST_SCHEMA, handler=PS.list_handler, is_async=True)
    ctx.register_tool(name="personal_skill_view", toolset="quality",
                      schema=PS.VIEW_SCHEMA, handler=PS.view_handler, is_async=True)
    ctx.register_tool(name="personal_skill_propose", toolset="quality",
                      schema=PS.PROPOSE_SCHEMA, handler=PS.propose_handler, is_async=True)
    ctx.register_hook("pre_llm_call", PS.on_pre_llm_call)

    # [임시 점검] 개인 스킬 POC 2단계 — 압축 뒤에도 대화 주인을 찾는지 실제 게이트웨이에서 본다.
    # QAI_DEBUG_WHOAMI=1 일 때만 등록한다. 툴셋이 따로라 config.yaml 의
    # platform_toolsets.api_server 에 qai_debug 를 넣어야 웹에서 보인다(점검이 끝나면 뺀다).
    # 켜짐·꺼짐을 **항상** 찍는다 — 안 뜨면 "코드가 안 들어왔다", 꺼짐이면 "값이 안 왔다"로
    # 바로 갈린다(환경변수는 게이트웨이를 띄운 창에서만 유효하다. .hermes/.env 가 확실하다).
    _whoami_raw = os.environ.get("QAI_DEBUG_WHOAMI")
    _whoami_on = (_whoami_raw or "").strip().strip('"').strip("'").lower() in {"1", "true", "yes", "on"}
    print(f"[quality_plugin] 점검 툴 qai_whoami: {'켜짐' if _whoami_on else '꺼짐'} "
          f"(QAI_DEBUG_WHOAMI={_whoami_raw!r})", flush=True)
    if _whoami_on:
        from .whoami_debug import WHOAMI_SCHEMA, whoami_handler
        ctx.register_tool(
            name="qai_whoami",
            toolset="qai_debug",
            schema=WHOAMI_SCHEMA,
            handler=whoami_handler,
        )
        print("[quality_plugin] ⚠️ 점검용 qai_whoami 등록(QAI_DEBUG_WHOAMI=1) — 운영에서는 끌 것",
              flush=True)
