"""[패치] Hermes MCP 클라이언트: 같은 서버로 가는 call_tool 을 조건부 병렬 허용.

무엇을 고치나
───────────────────────────────────────────────────────────────────────────────
Hermes 0.19.0 은 MCP 툴 병렬 실행을 **상위에서만** 지원한다:

    run_agent → is_mcp_tool_parallel_safe(tool)   (mcp_tool.py:5342)
                  → _parallel_safe_servers        (config 의 supports_parallel_tool_calls)
                ⇒ 병렬로 띄운다 ✅

그런데 전송 계층은 그 플래그를 보지 않고 서버당 락으로 무조건 직렬화한다:

    _make_tool_handler → _handler → _call        (mcp_tool.py:4174)
        async with server._rpc_lock:              ← 플래그 검사 없음
            await server.session.call_tool(...)
                                                  ⇒ 결국 한 줄로 세운다 ❌

결과: **대화(세션)가 서로 달라도** 같은 MCP 서버를 쓰면 툴 호출이 순서대로 처리된다.
사용자 A 의 SQL 조회가 도는 동안 사용자 B 의 espec 조회가 시작조차 못 한다.
(app_server 쪽은 결백하다 — fastmcp 서버를 직접 두드리면 동시에 처리된다.)

락 자체는 stdio 를 위한 것이다. stdio 는 단일 JSON-RPC 스트림이라 인터리빙되면
스트림이 wedge 된다. Streamable HTTP 는 요청마다 별도 POST 라 해당이 없고,
원본 주석도 HTTP 에 대해선 "conservative" 라고 스스로 밝히고 있다.

어떻게 고치나
───────────────────────────────────────────────────────────────────────────────
`_rpc_lock` 은 **건드리지 않는다**(list_tools/resources/prompts 는 그대로 직렬).
`call_tool` 전용 세마포어를 새로 만들어 그 경로에만 쓴다.

    HTTP + supports_parallel_tool_calls + sampling/elicitation 미사용
        → _tool_call_semaphore(N) 로 상한 있는 병렬
    그 외(stdio / 플래그 off / sampling·elicitation 사용)
        → 기존 _rpc_lock 유지

⚠️ sampling·elicitation 게이트가 핵심이다. 두 기능은 서버→클라이언트 역방향 요청이라
   `_pending_call_context`(서버당 **단일 슬롯**, mcp_tool.py:4181)로 "누가 불렀는지"를
   추적한다. 병렬로 풀면 A 의 컨텍스트를 B 가 덮어써 **승인창이 남의 세션에 뜬다.**
   그래서 두 기능이 켜져 있으면 병렬을 허용하지 않는다.

⚠️ config 주의 — sampling/elicitation 은 **명시적으로 꺼야 한다.**
   mcp_tool.py:2822 가 `sampling_config.get("enabled", True)` 라서, 블록을 생략하면
   기본값 True 로 핸들러가 만들어진다(= 게이트가 막힌다). 반드시 이렇게 쓸 것:

       mcp_servers:
         qai:
           url: "http://127.0.0.1:8001/mcp"
           supports_parallel_tool_calls: true
           max_parallel_tool_calls: 4
           sampling:     {enabled: false}
           elicitation:  {enabled: false}

왜 몽키패치가 아니라 소스 수정인가
───────────────────────────────────────────────────────────────────────────────
바꿔야 할 지점(`_call`)이 `_make_tool_handler → _handler → _call` 이중 중첩 함수라
런타임에 잡을 손잡이가 없다. 감싸는 함수를 통째로 교체하려면 150줄 넘게 복제해야 해서
업그레이드 때마다 재검증 부담이 더 크다.

대신 이 스크립트를 **레포에 두고 설치 직후 실행**해 재현성을 지킨다:
  · git 에 기록 → clone 하면 동료도 같은 상태
  · Docker 재빌드해도 유지(Dockerfile 에서 호출)
  · 패턴이 안 맞으면 **시끄럽게 실패**한다 → 업그레이드 시 조용히 무효화되지 않는다

사용법
───────────────────────────────────────────────────────────────────────────────
    python patches/apply_mcp_parallel.py            # 적용
    python patches/apply_mcp_parallel.py --check    # 적용 상태만 확인(변경 없음)
    python patches/apply_mcp_parallel.py --revert   # .orig 백업으로 되돌리기

Dockerfile 예:
    RUN pip install /project/hermes-agent && \
        python /project/patches/apply_mcp_parallel.py

되돌리려면 이 스크립트를 안 돌리면 그만이다(Hermes 원본은 순정 그대로 재설치된다).
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

# ⚠️ Windows 콘솔은 기본이 cp949 라 ✓ · — 같은 문자를 못 써서 **패처가 죽는다**:
#        UnicodeEncodeError: 'cp949' codec can't encode character '\u2713'
#    start-gateway.ps1 은 PYTHONUTF8=1 을 켜서 넘어갔지만, 직접 실행하면 터진다.
#    출력이 본 기능을 죽이면 안 되므로 인코딩을 먼저 안전하게 만든다.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        try:
            _stream.reconfigure(errors="replace")   # 인코딩은 그대로, 못 쓰는 글자만 대체
        except Exception:
            pass


MARKER = "_tool_call_semaphore"


def _locate() -> Path:
    """설치된 Hermes 의 tools/mcp_tool.py 를 찾는다."""
    try:
        import tools  # Hermes 가 심는 top-level 패키지
    except Exception as e:  # pragma: no cover
        raise SystemExit(f"❌ Hermes 의 'tools' 패키지를 못 찾습니다: {e!r}\n"
                         f"   hermes-agent 가 설치된 환경에서 실행하세요.")
    path = Path(tools.__file__).resolve().parent / "mcp_tool.py"
    if not path.is_file():
        raise SystemExit(f"❌ {path} 가 없습니다.")
    return path


# ── 치환 규칙 ────────────────────────────────────────────────────────────────
# (설명, 찾을 문자열, 바꿀 문자열)
# 줄번호가 아니라 본문 패턴으로 찾는다 — 마이너 버전 차이에 덜 민감하다.

_SLOT_OLD = '''        "_rpc_lock", "_pending_refresh_tasks",'''
_SLOT_NEW = '''        "_rpc_lock", "_tool_call_semaphore", "_pending_refresh_tasks",'''

_INIT_OLD = '''        self._rpc_lock = asyncio.Lock()
        self._pending_refresh_tasks: set[asyncio.Task] = set()'''
_INIT_NEW = '''        self._rpc_lock = asyncio.Lock()
        # [QAI 패치] call_tool 전용 동시 실행 제한. run() 에서 조건이 맞을 때만 만든다.
        # None 이면 기존대로 _rpc_lock 으로 직렬화한다.
        self._tool_call_semaphore = None
        self._pending_refresh_tasks: set[asyncio.Task] = set()'''

_RUN_OLD = '''        if elicitation_config.get("enabled", True) and _MCP_ELICITATION_TYPES:
            self._elicitation = ElicitationHandler(self.name, elicitation_config, owner=self)
        else:
            self._elicitation = None'''
_RUN_NEW = _RUN_OLD + '''

        # [QAI 패치] call_tool 병렬 허용 여부를 여기서 확정한다.
        # sampling/elicitation 이 켜져 있으면 _pending_call_context(서버당 단일 슬롯)가
        # 동시 호출에 덮어써지므로 절대 허용하지 않는다.
        _parallel_requested = _parse_boolish(
            config.get("supports_parallel_tool_calls", False), default=False
        )
        try:
            _max_parallel = int(config.get("max_parallel_tool_calls", 4))
        except (TypeError, ValueError):
            _max_parallel = 4
        _max_parallel = max(1, min(_max_parallel, 32))

        if (
            self._is_http()
            and _parallel_requested
            and self._sampling is None
            and self._elicitation is None
        ):
            self._tool_call_semaphore = asyncio.Semaphore(_max_parallel)
            logger.info(
                "MCP server '%s': parallel call_tool enabled, limit=%d",
                self.name, _max_parallel,
            )
        else:
            self._tool_call_semaphore = None
            if _parallel_requested:
                logger.warning(
                    "MCP server '%s': parallel call_tool NOT enabled "
                    "(http=%s sampling=%s elicitation=%s)",
                    self.name, self._is_http(),
                    self._sampling is not None, self._elicitation is not None,
                )'''

_CALL_OLD = '''            async with server._rpc_lock:
                # Snapshot the agent's context so an elicitation callback
                # triggered during this call (fired on the MCP recv loop
                # task, which doesn't inherit our contextvars) can replay
                # it and detect the gateway platform / session for routing.
                server._pending_call_context = contextvars.copy_context()
                try:
                    result = await server.session.call_tool(tool_name, arguments=args)
                finally:
                    server._pending_call_context = None'''
_CALL_NEW = '''            # [QAI 패치] 병렬이 허용된 서버는 전용 세마포어로 동시 실행한다.
            # 이 경로에서는 run() 의 게이트가 sampling/elicitation 을 배제했으므로
            # _pending_call_context 를 쓰지 않는다 — 덮어쓸 일 자체가 없다.
            if server._tool_call_semaphore is not None:
                async with server._tool_call_semaphore:
                    result = await server.session.call_tool(tool_name, arguments=args)
            else:
                async with server._rpc_lock:
                    # Snapshot the agent's context so an elicitation callback
                    # triggered during this call (fired on the MCP recv loop
                    # task, which doesn't inherit our contextvars) can replay
                    # it and detect the gateway platform / session for routing.
                    server._pending_call_context = contextvars.copy_context()
                    try:
                        result = await server.session.call_tool(tool_name, arguments=args)
                    finally:
                        server._pending_call_context = None'''

_RULES = [
    ("__slots__ 에 _tool_call_semaphore 추가", _SLOT_OLD, _SLOT_NEW),
    ("__init__ 에서 초기화", _INIT_OLD, _INIT_NEW),
    ("run() 에 병렬 게이트 추가", _RUN_OLD, _RUN_NEW),
    ("_call() 에서 세마포어 분기", _CALL_OLD, _CALL_NEW),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="적용 여부만 확인(변경 없음)")
    ap.add_argument("--revert", action="store_true", help=".orig 백업으로 되돌린다")
    args = ap.parse_args()

    path = _locate()
    backup = path.with_suffix(".py.orig")
    print(f"대상: {path}")

    if args.revert:
        if not backup.is_file():
            print("❌ 백업(.orig)이 없습니다 — 되돌릴 수 없습니다.")
            return 1
        # 현재 파일이 '우리가 패치한 그 파일' 인지 확인한다.
        # Hermes 를 업그레이드하면 mcp_tool.py 가 새 버전으로 덮어써져 패치가 사라지는데,
        # 그때 .orig(옛 버전)로 되돌리면 조용히 다운그레이드가 된다.
        if MARKER not in path.read_text(encoding="utf-8"):
            print("❌ 현재 파일에 패치 흔적이 없습니다 — 되돌릴 게 없습니다.")
            print("   (Hermes 를 재설치/업그레이드했다면 .orig 는 옛 버전이라 위험합니다.")
            print("    그 백업은 지우고, 새 버전에 다시 적용하세요.)")
            return 1
        shutil.copy2(backup, path)
        print(f"✅ 원본 복구: {backup} → {path}")
        return 0

    src = path.read_text(encoding="utf-8")

    if MARKER in src:
        print("✅ 이미 적용돼 있습니다 (변경 없음).")
        return 0
    if args.check:
        print("❌ 아직 적용되지 않았습니다.")
        return 1

    # 모든 패턴이 정확히 1회씩 나오는지 먼저 검증한다 —
    # 하나라도 어긋나면 아무것도 바꾸지 않고 멈춘다(부분 적용 방지).
    for label, old, _new in _RULES:
        n = src.count(old)
        if n != 1:
            print(f"❌ '{label}': 패턴이 {n}회 발견됨(1회여야 함).")
            print("   Hermes 버전이 다를 수 있습니다. 원본을 확인하고 이 스크립트를 갱신하세요.")
            return 2

    # 백업은 **매번 갱신**한다. 여기 도달했다는 건 현재 파일에 패치가 없다는 뜻
    # (위에서 MARKER 로 걸렀다) → 지금 파일이 그 버전의 정당한 원본이다.
    # 갱신하지 않으면 Hermes 업그레이드 후 재적용 시 .orig 가 옛 버전인 채로 남아
    # --revert 가 새 설치본을 옛 파일로 덮어쓴다.
    shutil.copy2(path, backup)
    print(f"   백업 갱신: {backup}")

    for label, old, new in _RULES:
        src = src.replace(old, new, 1)
        print(f"   ✓ {label}")

    path.write_text(src, encoding="utf-8")
    print("\n✅ 적용 완료. 게이트웨이를 재시작하세요.")
    print("   확인: 기동 로그에 \"parallel call_tool enabled, limit=N\" 이 뜨는지.")
    print("   안 뜨고 'NOT enabled' 가 뜨면 config 의 sampling/elicitation 을 확인하세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
