"""[진단] 게이트웨이가 실제로 읽는 config 에 MCP 설정이 들어있는지 확인.

증상: scripts/poc_mcp.py 는 성공(=MCP 서버 정상)인데 게이트웨이엔 mcp-qai 가 안 보임.
이때 가장 흔한 원인은 **게이트웨이가 우리가 수정한 config.yaml 을 안 읽고 있는 것**이다.
Hermes 는 HERMES_HOME(미설정 시 ~/.hermes)의 config.yaml 을 읽으므로, 프로젝트 폴더의
.hermes/config.yaml 을 고쳐도 HERMES_HOME 이 딴 곳을 가리키면 반영되지 않는다.

이 스크립트는 **Hermes 자신의 로더**로 config 를 읽어, 게이트웨이가 보는 값을 그대로 보여준다.

실행 (게이트웨이와 같은 환경/같은 셸에서!)
────────────────────────────────────────────────────────────────────────────
    python scripts/diag_mcp_config.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> int:
    print("=" * 60)
    print("[1] 환경변수")
    for k in ("HERMES_HOME", "HERMES_PROFILE", "HERMES_CONFIG"):
        print(f"  {k:<16} = {os.getenv(k) or '(미설정)'}")
    if not os.getenv("HERMES_HOME"):
        print(f"  → 미설정이면 기본값은 ~/.hermes = {Path.home() / '.hermes'}")

    print("\n[2] 프로젝트 폴더의 config (우리가 수정한 파일)")
    proj = Path(__file__).resolve().parents[1] / ".hermes" / "config.yaml"
    print(f"  경로: {proj}")
    print(f"  존재: {proj.is_file()}")
    if proj.is_file():
        text = proj.read_text(encoding="utf-8")
        print(f"  mcp_servers 포함: {'mcp_servers:' in text}")
        print(f"  mcp-qai 포함    : {'mcp-qai' in text}")

    print("\n[3] Hermes 로더가 실제로 읽는 config")
    try:
        from hermes_cli.config import load_config
        cfg = load_config()
    except Exception as e:
        print(f"  ❌ load_config 실패: {e!r}")
        print("     (게이트웨이와 같은 python 환경에서 실행했는지 확인)")
        return 1

    mcp = cfg.get("mcp_servers") or {}
    print(f"  mcp_servers: {json.dumps(mcp, ensure_ascii=False) if mcp else '(없음)'}")

    toolsets = ((cfg.get("platform_toolsets") or {}).get("api_server")) or []
    print(f"  platform_toolsets.api_server: {toolsets}")

    print("\n" + "=" * 60)
    ok = True
    if not mcp:
        ok = False
        print("❌ 게이트웨이가 읽는 config 에 mcp_servers 가 없습니다.")
        print("   → HERMES_HOME 이 프로젝트의 .hermes 를 가리키는지 확인하세요.")
        print(f"     (windows) $env:HERMES_HOME=\"{proj.parent}\"")
        print("   → 또는 그 경로의 config.yaml 에 직접 mcp_servers 를 추가하세요.")
    if "mcp-qai" not in toolsets:
        ok = False
        print("❌ platform_toolsets.api_server 에 'mcp-qai' 가 없습니다.")
        print("   이 목록은 allowlist 라서 빠지면 MCP 툴이 등록돼도 활성화되지 않습니다.")
    if ok:
        print("✅ config 는 정상입니다. 그렇다면 남은 원인은:")
        print("   · 게이트웨이를 config 수정 후 재시작하지 않았다")
        print("   · 게이트웨이 기동 시점에 app_server(:8001/mcp)가 안 떠 있었다")
        print("     (MCP 발견은 게이트웨이 기동 때 1회 — 순서: app_server 먼저, 게이트웨이 나중)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
