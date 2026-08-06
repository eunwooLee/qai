"""app_server 의 MCP 엔드포인트가 뜰 때까지 기다린다 (컨테이너 기동 순서용).

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
Hermes 게이트웨이는 **기동 시 딱 한 번** MCP 서버에 접속한다(gateway/run.py 의
discover_mcp_tools). 그때 app_server(:8001/mcp)가 아직 안 떠 있으면 3회 재시도 후
"parking until a reconnect is requested" 상태로 포기하고, 그 뒤에 app_server 가 떠도
자동으로 다시 붙지 않는다. 즉 **app_server → (준비 대기) → 게이트웨이** 순서가 필수다.

컨테이너 CMD 예:
    python -m uvicorn app_server:app --host 0.0.0.0 --port 8001 &
    python scripts/wait_for_mcp.py && hermes gateway run &

판정 방법
───────────────────────────────────────────────────────────────────────────────
빈 JSON 을 POST 해서 **404 가 아니면** 라우트가 살아있는 것으로 본다.
(MCP 규격에 맞지 않는 본문이라 400/406 이 정상 응답이다. 200 을 기대하면 안 된다.)
QAI_MCP_ENABLED 가 꺼져 있으면 계속 404 이므로 타임아웃 후 실패로 끝난다 —
그 경우에도 게이트웨이는 띄워야 하므로 CMD 에서 `|| true` 로 감싸는 것을 권한다.
"""

from __future__ import annotations

import os
import sys
import time
import urllib.error
import urllib.request

URL = os.getenv("QAI_MCP_URL", "http://127.0.0.1:8001/mcp")
TIMEOUT = float(os.getenv("QAI_MCP_WAIT_TIMEOUT", "90"))
INTERVAL = 1.0


def _probe() -> bool:
    """라우트가 살아있으면 True(404 가 아니면 살아있는 것)."""
    req = urllib.request.Request(
        URL, method="POST", data=b"{}",
        headers={"Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream"},
    )
    try:
        urllib.request.urlopen(req, timeout=3)
        return True                      # 200 계열
    except urllib.error.HTTPError as e:
        return e.code != 404             # 400/406 등 = 라우트 존재
    except Exception:
        return False                     # 아직 서버가 안 뜸(연결 거부 등)


def main() -> int:
    deadline = time.monotonic() + TIMEOUT
    print(f"[wait_for_mcp] {URL} 대기 (최대 {TIMEOUT:.0f}s)", flush=True)
    while time.monotonic() < deadline:
        if _probe():
            print("[wait_for_mcp] MCP 준비됨 — 게이트웨이를 기동해도 됩니다.", flush=True)
            return 0
        time.sleep(INTERVAL)
    print(f"[wait_for_mcp] 타임아웃({TIMEOUT:.0f}s) — MCP 없이 진행합니다. "
          f"(QAI_MCP_ENABLED 가 꺼져 있거나 app_server 기동 실패일 수 있음)", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
