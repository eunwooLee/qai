#!/usr/bin/env bash
# Hermes 게이트웨이 실행 (Linux) — start-gateway.ps1 의 짝.
#
# 왜 따로 있나
# ─────────────────────────────────────────────────────────────────────────────
# .ps1 은 Windows 전용이라 개발/운영(Linux)에서는 돌지 않는다. 그런데 Hermes 패치는
# **기동할 때마다** 확인해야 한다 — pip 재설치·이미지 재빌드로 site-packages 가
# 덮어써지면 패치가 조용히 사라지기 때문이다. 그래서 두 벌을 둔다.
#
# Dockerfile 에서 빌드 시점에 한 번 적용해도, 런타임에 다시 확인하는 편이 안전하다
# (멱등이라 이미 돼 있으면 그냥 넘어간다).
#
# 사용:  ./scripts/start-gateway.sh
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export HERMES_HOME="${HERMES_HOME:-$REPO/.hermes}"
export PYTHONUTF8=1
# 이미지마다 python3 만 있기도 하고 python 만 있기도 하다(베이스가 python:3.x 면
# 보통 둘 다 있지만, 없는 쪽을 부르면 패처가 통째로 실패해 fail-closed 로 기동이
# 막힌다 — 그건 "격리 실패" 가 아니라 그냥 잘못 부른 것이다).
if [ -z "${PYTHON:-}" ]; then
    for candidate in python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then PYTHON="$candidate"; break; fi
    done
fi
PYTHON="${PYTHON:-python3}"

echo "[start-gateway] REPO=$REPO"
echo "[start-gateway] HERMES_HOME=$HERMES_HOME"
cd "$REPO"

# ── 기동 결과를 app_server 로 흘린다 ─────────────────────────────────────────
# 운영·개발 서버는 배포만 가능하다(셸 없음). 여기서 fail-closed 로 멈추면 증상은
# "챗이 대답을 안 함" 하나뿐이고, 게이트웨이 로그는 볼 수 없다. 그래서 이유를
# app_server 로 보내 둔다 — 그쪽 stdout 에 찍히고 GET /api/diag/reference 의
# plugin_pings 에도 남아서, 셸 없이 브라우저만으로 원인을 볼 수 있다.
# curl 이 없는 이미지가 있어 파이썬으로 보낸다. 실패해도 무시한다(진단이 본
# 기능을 막으면 안 된다).
notify() {
    "$PYTHON" - "$1" "$2" <<'PY' 2>/dev/null || true
import json, sys, urllib.request
body = json.dumps({"event": sys.argv[1], "detail": sys.argv[2],
                   "source": "start-gateway.sh"}).encode()
req = urllib.request.Request("http://127.0.0.1:8001/api/diag/plugin-ping",
                             data=body, headers={"Content-Type": "application/json"})
urllib.request.urlopen(req, timeout=3).read()
PY
}

# ── MCP 병렬 패치 — 실패해도 띄운다 ──────────────────────────────────────────
# 안 걸려도 느려질 뿐 동작에는 지장이 없다. 자세한 내용: patches/apply_mcp_parallel.py
"$PYTHON" "$REPO/patches/apply_mcp_parallel.py" || {
    echo "[start-gateway] ⚠️ MCP 병렬 패치 미적용 — 툴 호출이 서버당 1개씩 직렬 처리됩니다."
}

# ── 보안 패치 둘 — 실패하면 execute_code 만 막는다 ──────────────────────────
# 병렬 패치와 정책이 다르다. 안 걸리면 execute_code 가 격리 없이 도는데, 경고 한 줄은
# 기동 로그에 묻혀 아무도 안 본다. 그렇다고 기동을 멈추면 챗이 통째로 죽는다 —
# 위험한 건 execute_code 하나뿐이라 그것만 막는 게 맞다(플러그인 훅이 막는다).
#   apply_sandbox_toolgate.py  샌드박스가 부를 수 있는 Hermes 내부 툴을 0개로
#   apply_sandbox_exec.py      자식 프로세스를 bubblewrap 으로 감싼다
gate_ok=1
for patch in apply_sandbox_toolgate apply_sandbox_exec; do
    if ! "$PYTHON" "$REPO/patches/$patch.py"; then gate_ok=0; break; fi
    if ! "$PYTHON" "$REPO/patches/$patch.py" --verify; then gate_ok=0; break; fi
done

if [ "$gate_ok" -ne 1 ]; then
    cat >&2 <<'MSG'

[start-gateway] ⚠️ 샌드박스 격리 패치를 적용하지 못했습니다.
   이대로면 execute_code 안의 코드가 게이트웨이 권한으로 내부 Tool 을 부르거나
   레포 파일을 읽을 수 있습니다(삭제·유출 가능).

   ⇒ QAI_SANDBOX_EXEC=require 이면 플러그인이 execute_code **하나만** 막습니다.
      게이트웨이는 그대로 뜨고 조회·분석 등 나머지 기능은 정상 동작합니다.
      상태는 GET /api/diag/patches 에서 확인하세요.

   고치는 방법:
     1) Hermes 버전이 바뀌었으면 patches/ 아래 패처의 패턴을 갱신
     2) 코드 실행이 아예 필요 없다면 .hermes/config.yaml 의
        platform_toolsets 에서 code_execution 을 제거
MSG
    notify "gateway-degraded" "격리 패치 적용 실패 — execute_code 만 차단하고 기동합니다 (GET /api/diag/patches)"

    # ⚠️ 여기서 exit 1 을 하면 챗이 통째로 죽는다. 위험한 건 execute_code 하나뿐인데
    #    서비스 전체를 끄는 셈이라 과하다. 기본값은 "그것만 막고 뜬다" 이고,
    #    기동 자체를 막고 싶으면 QAI_GATEWAY_FAIL_CLOSED=1 로 명시한다.
    if [ "${QAI_GATEWAY_FAIL_CLOSED:-}" = "1" ]; then
        echo "[start-gateway] ❌ QAI_GATEWAY_FAIL_CLOSED=1 — 기동을 멈춥니다." >&2
        notify "gateway-blocked" "격리 패치 실패 + QAI_GATEWAY_FAIL_CLOSED=1 — 기동 중단"
        exit 1
    fi
fi

# ── 격리를 실제로 켤지 ───────────────────────────────────────────────────────
# 패치가 걸린 것과 격리가 켜지는 것은 별개다. Linux 서버에는 bwrap 이 있어야 하고,
# 없으면 require 로 두어 "격리 없이 조용히 도는" 상태를 막는다 — require 는
# "격리 없이는 실행 안 함" 이지 "격리 없으면 서비스 중단" 이 아니다.
export QAI_SANDBOX_EXEC="${QAI_SANDBOX_EXEC:-require}"
echo "[start-gateway] QAI_SANDBOX_EXEC=$QAI_SANDBOX_EXEC"
if ! command -v bwrap >/dev/null 2>&1; then
    echo "[start-gateway] ⚠️ bwrap 이 없습니다 — apt-get install -y bubblewrap" >&2
    if [ "$QAI_SANDBOX_EXEC" = "require" ]; then
        # 여기서 죽이지 않는다 — require 이므로 execute_code 는 어차피 거부된다.
        # 나머지 기능까지 멈출 이유가 없다.
        echo "[start-gateway] ⚠️ require 인데 bwrap 이 없습니다 — execute_code 만 거부되고" >&2
        echo "   나머지 기능은 정상 동작합니다. 이미지에 bubblewrap 을 설치하세요." >&2
        notify "gateway-degraded" "require 인데 bwrap 이 없습니다 — execute_code 만 차단됩니다(이미지에 bubblewrap 설치 필요)"
        if [ "${QAI_GATEWAY_FAIL_CLOSED:-}" = "1" ]; then
            notify "gateway-blocked" "bwrap 없음 + QAI_GATEWAY_FAIL_CLOSED=1 — 기동 중단"
            exit 1
        fi
    fi
fi

notify "gateway-starting" "패치 확인 완료 / QAI_SANDBOX_EXEC=$QAI_SANDBOX_EXEC"
exec hermes gateway run
