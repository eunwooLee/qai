"""게이트웨이 런타임 패치가 **실제로 붙었는지** 기록하고 읽는다.

무엇이 문제였나 — 조용한 실패
───────────────────────────────────────────────────────────────────────────────
quality_plugin 은 Hermes 내부 심볼을 런타임에 갈아끼운다:

    gateway.platforms.api_server._session_chat_user_message
    gateway.session_context.set_current_session_id

그런데 적용부가 이렇게 돼 있었다:

    try:
        session_isolation_patch.apply()
    except Exception:
        pass                      # ← 로그 한 줄도 없다

Hermes 를 올리면서 저 이름이 하나만 바뀌어도 패치가 **조용히** 안 붙는다. 그리고
안 붙었을 때의 증상이 "아무 일도 안 일어남" 이라 눈으로는 절대 안 보인다:

    session_isolation   동시 세션 교차오염(#46303)이 되살아난다 — 남의 대화가 섞인다
    session_interrupt   정지를 눌러도 LLM 이 계속 돈다
    model_route         모델을 바꿔도 안 바뀐다
    reasoning_stream    추론이 실시간으로 안 나온다

교차오염은 **아무도 에러를 못 보고 틀린 데이터가 나가는** 종류라 특히 나쁘다.

왜 파일로 남기나 — 프로세스가 다르다
───────────────────────────────────────────────────────────────────────────────
패치는 **게이트웨이 프로세스**에서 걸리고, 진단 엔드포인트(/api/diag/*)는
**app_server 프로세스**에 있다. 메모리를 공유하지 않으므로 app_server 가 게이트웨이의
런타임 상태를 직접 볼 방법이 없다. 둘은 같은 파일시스템을 보므로 여기를 거친다.

patch_probe.py 와 역할이 다르다 — 거기는 site-packages **소스를 읽어** 정적 패치를
확인하고, 여기는 **런타임 적용 결과를** 게이트웨이가 적어 둔 것을 읽는다.

⚠️ 기록 실패가 패치를 막지 않는다. 파일을 못 써도 패치는 이미 걸린 상태다 —
   진단이 본 기능을 깨뜨리면 안 된다(qai-data-reference 플러그인의 같은 원칙).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

# app_server 와 게이트웨이가 같은 컨테이너를 쓴다는 전제. 다른 컨테이너로 갈라지면
# 이 경로를 공유 볼륨으로 옮기거나, 게이트웨이가 HTTP 로 알리는 쪽으로 바꿔야 한다.
STATUS_PATH = Path(
    os.environ.get("QAI_PATCH_STATUS_PATH")
    or (Path(__file__).resolve().parents[1] / "qai_runtime" / "gateway_patches.json")
)

# 이 이름들이 반드시 붙어 있어야 한다. 목록을 여기 두는 이유는, 플러그인이 패치를
# 추가하고 여기 안 넣으면 "기록이 없는 것"과 "안 붙은 것"을 구분할 수 없기 때문이다.
EXPECTED = {
    "session_isolation": "동시 세션 교차오염 차단(#46303)",
    "session_interrupt": "정지 시 게이트웨이 에이전트 인터럽트",
    "model_route": "세션 경로 멀티모델 전환",
    "reasoning_stream": "추론 실시간 스트리밍",
    "skill_manage_block": "웹에서 skill_manage 차단 — 공용 스킬 폴더 쓰기 금지",
}

# 안 붙으면 데이터가 섞이거나 조용히 틀리는 것들 — 로그를 더 크게 남긴다.
CRITICAL = ("session_isolation", "session_interrupt", "skill_manage_block")


def record(results: dict[str, Any]) -> None:
    """게이트웨이가 적는다. {이름: {"ok": bool, "error": str}}

    ⚠️ 어떤 예외도 밖으로 내보내지 않는다 — 이 함수가 터지면 플러그인 등록이
       통째로 실패한다. 기록을 못 남기는 것보다 그게 훨씬 나쁘다.
    """
    try:
        STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "pid": os.getpid(),
            "patches": results,
        }
        tmp = STATUS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(STATUS_PATH)
    except Exception as e:                                        # noqa: BLE001
        print(f"[patch-status] 기록 실패(무시): {type(e).__name__}: {e}", flush=True)


def read() -> dict[str, Any]:
    """app_server 가 읽는다. 파일이 없으면 "기록 없음" 을 명시한다.

    ⚠️ 파일이 없는 것을 "정상" 으로 읽으면 안 된다. 게이트웨이가 아직 안 떴거나,
       옛 버전이라 기록을 안 남기거나, 경로가 어긋난 것 — 어느 쪽이든 **모르는
       상태**이지 괜찮은 상태가 아니다.
    """
    try:
        if not STATUS_PATH.is_file():
            return {
                "ok": False,
                "reason": "기록 없음 — 게이트웨이가 아직 안 떴거나 옛 버전입니다.",
                "path": str(STATUS_PATH),
                "patches": {},
            }
        data = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    except Exception as e:                                        # noqa: BLE001
        return {"ok": False, "reason": f"읽기 실패: {type(e).__name__}: {e}",
                "path": str(STATUS_PATH), "patches": {}}

    patches = data.get("patches") or {}
    missing = [n for n in EXPECTED if n not in patches]
    failed = [n for n, v in patches.items() if not (v or {}).get("ok")]
    return {
        "ok": not missing and not failed,
        "recorded_at": data.get("recorded_at"),
        "pid": data.get("pid"),
        "path": str(STATUS_PATH),
        "patches": patches,
        "missing": missing,
        "failed": failed,
        "critical_failed": [n for n in failed + missing if n in CRITICAL],
        "meaning": {n: EXPECTED[n] for n in EXPECTED},
    }
