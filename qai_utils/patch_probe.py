"""배포된 컨테이너에서 Hermes 패치가 실제로 걸려 있는지 확인한다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
운영·개발 서버는 **배포만** 가능하다 — 셸이 없어 `python patches/apply_*.py --verify`
를 손으로 못 돌린다. 그런데 이 패치들은 site-packages 를 고치는 것이라

  · pip 재설치·이미지 재빌드
  · 런타임 초기화 스크립트의 `pip install`
  · Hermes 업그레이드

셋 중 아무것으로나 **조용히** 사라진다. 사라진 상태의 증상이 "아무 일도 안 일어남"
이라 — 코드 실행이 격리 없이 잘 돌 뿐이다 — 눈으로는 절대 안 보인다.

그래서 앱이 스스로 확인하고 결과를 HTTP 로 낸다. `/api/diag/patches`.

왜 소스만 읽고 import 는 안 하나
───────────────────────────────────────────────────────────────────────────────
`import tools.code_execution_tool` 은 Hermes 내부를 app_server 프로세스로 끌어온다.
진단 하나 때문에 그럴 이유가 없고, 부작용도 예측하기 어렵다. 확인해야 할 것들은
전부 소스에 그대로 드러나 있다:

    SANDBOX_ALLOWED_TOOLS = frozenset()   ← 상수가 비었나
    if not sandbox_tools:                 ← fail-open 이 남았나
    if tool_name not in allowed_tools:    ← 서버 측 강제가 살아 있나 (2곳)
    _qai_argv,                            ← Popen 이 감싼 argv 를 쓰나

게이트웨이와 app_server 는 같은 이미지·같은 site-packages 를 보므로, 이 파일을
읽은 결과가 곧 게이트웨이의 상태다.
"""

from __future__ import annotations

import importlib.util
import io
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PATCH_DIR = REPO_ROOT / "patches"


def _load_patcher(name: str):
    """patches/*.py 를 모듈로 읽어 상수(MARKER·패턴)를 그대로 재사용한다.

    복사해 두면 패처를 고쳤을 때 진단만 낡는다 — 그게 제일 나쁜 실패다.

    ⚠️ 패처들은 모듈 최상단에서 sys.stdout/stderr 를 UTF-8 로 reconfigure 한다
        (cp949 콘솔에서 죽지 않으려고). 서버 프로세스의 스트림을 진단 하나 때문에
        건드릴 이유가 없으므로, import 동안만 StringIO 로 바꿔치기해 그 호출이
        허공을 때리게 둔다(StringIO 에는 reconfigure 가 없어 except 로 빠진다).
    """
    path = PATCH_DIR / f"{name}.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(f"_qai_patch_{name}", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    saved = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None
    finally:
        sys.stdout, sys.stderr = saved
    return module


TOOLS_DIR_ENV = "QAI_HERMES_TOOLS_DIR"


def _hermes_tools_dir() -> Path | None:
    """검사할 Hermes `tools` 디렉터리.

    보통은 import 해서 찾는다. 다만 app_server 와 게이트웨이가 서로 다른
    가상환경에서 도는 배포가 있어(app_server 쪽에서는 `import tools` 가 실패한다)
    경로를 직접 지정할 수 있게 열어 둔다. 그런 배포에서 진단이 "Hermes 가 없다" 로
    끝나면 정작 봐야 할 것을 못 본다.
    """
    override = os.getenv(TOOLS_DIR_ENV, "").strip()
    if override:
        path = Path(override)
        return path if path.is_dir() else None
    try:
        import tools                      # Hermes 가 심는 top-level 패키지
    except Exception:
        return None
    return Path(tools.__file__).resolve().parent


def _read(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


# 소스를 못 읽은 이유. "파일이 없다" 와 "Hermes 자체가 없다" 는 고치는 방법이
# 전혀 다르므로, 진단이 그걸 구분해 주지 않으면 아무 쓸모가 없다.
_NO_HERMES = "Hermes 가 설치돼 있지 않습니다('tools' 패키지 없음) — 이미지 빌드를 확인하세요."
_NO_FILE = "Hermes 는 있는데 대상 파일이 없습니다 — 버전이 바뀌었을 수 있습니다."


def _toolgate(source: str | None, no_src: str) -> dict:
    """샌드박스 내부 Tool 전면 차단(3단계)."""
    patcher = _load_patcher("apply_sandbox_toolgate")
    out: dict = {"name": "sandbox_toolgate",
                 "what": "샌드박스 안에서 Hermes 내부 툴 7개 전면 차단"}
    if source is None:
        return {**out, "state": "unknown", "why": no_src}
    if patcher is None:
        return {**out, "state": "unknown", "why": "패처를 못 읽었습니다."}

    const_empty = "SANDBOX_ALLOWED_TOOLS = frozenset()" in source
    failopen_left = patcher._FAILOPEN_OLD in source
    marker = patcher.MARKER in source
    guards = source.count("if tool_name not in allowed_tools:")

    out["checks"] = {
        "상수가 비었다": const_empty,
        "fail-open 없음": not failopen_left,
        "서버 측 allow-list 검사 2곳": guards == 2,
    }
    out["server_side_guards"] = guards

    if const_empty and not failopen_left:
        out["state"] = "ok"
    elif marker:
        out["state"] = "broken"
        out["why"] = "패치 흔적은 있는데 상태가 어긋났습니다(반쯤 적용됐거나 누가 되돌렸습니다)."
    else:
        out["state"] = "missing"
        out["why"] = ("패치가 없습니다 — 샌드박스 안에서 terminal/read_file/web_extract 가 "
                      "열려 있습니다. 그 RPC 는 부모(게이트웨이)가 실행하므로 격리를 그대로 우회합니다.")
    if guards != 2:
        out.setdefault("warnings", []).append(
            f"서버 측 allow-list 검사가 {guards}곳입니다(2곳 기대). "
            "Hermes 구조가 바뀌었을 수 있습니다 — 직접 RPC 차단을 재확인하세요.")
    return out


def _sandbox_exec(source: str | None, no_src: str) -> dict:
    """자식 프로세스를 bubblewrap 으로 감싸기(5단계)."""
    patcher = _load_patcher("apply_sandbox_exec")
    out: dict = {"name": "sandbox_exec",
                 "what": "execute_code 자식 프로세스를 bubblewrap 으로 격리"}
    if source is None:
        return {**out, "state": "unknown", "why": no_src}
    if patcher is None:
        return {**out, "state": "unknown", "why": "패처를 못 읽었습니다."}

    marker = patcher.MARKER in source
    wrapped = "_qai_argv," in source
    # 패치에는 레포 경로가 박혀 있다. 레포를 옮기면(=이미지 레이아웃이 바뀌면)
    # 그 경로가 낡아 import 가 실패하고 **격리 없이** 실행된다 — 조용한 실패다.
    path_ok = repr(str(REPO_ROOT)) in source

    out["checks"] = {
        "Popen 이 감싼 argv 사용": wrapped,
        "박힌 레포 경로 일치": path_ok,
    }
    out["repo_root"] = str(REPO_ROOT)

    if marker and wrapped and path_ok:
        out["state"] = "ok"
    elif marker and wrapped and not path_ok:
        out["state"] = "stale"
        out["why"] = (f"패치에 박힌 레포 경로가 지금 위치({REPO_ROOT})와 다릅니다. "
                      "import 가 실패해 격리 없이 실행됩니다 — 패처를 다시 적용해야 합니다.")
    elif marker:
        out["state"] = "broken"
        out["why"] = "패치 흔적은 있는데 Popen 이 감싼 argv 를 쓰고 있지 않습니다."
    else:
        out["state"] = "missing"
        out["why"] = "패치가 없습니다 — execute_code 가 격리 없이 호스트에서 그대로 돕니다."
    return out


def _mcp_parallel(source: str | None, no_src: str) -> dict:
    """MCP 툴 호출 병렬화(성능). 없어도 동작은 한다 — 느려질 뿐이다."""
    patcher = _load_patcher("apply_mcp_parallel")
    out: dict = {"name": "mcp_parallel", "what": "MCP 툴 호출 병렬화(성능)",
                 "security": False}
    if source is None:
        return {**out, "state": "unknown", "why": no_src}
    if patcher is None:
        return {**out, "state": "unknown", "why": "패처를 못 읽었습니다."}
    out["state"] = "ok" if patcher.MARKER in source else "missing"
    if out["state"] == "missing":
        out["why"] = "성능 패치가 없습니다 — 툴 호출이 직렬화돼 느려집니다(기능은 정상)."
    return out


def _sandbox_runtime() -> dict:
    """정책과 bwrap 가용성 — 패치가 걸려도 이게 아니면 격리는 안 걸린다."""
    out = {"policy_env": os.getenv("QAI_SANDBOX_EXEC", "") or "(미설정 → auto)"}
    try:
        from qai_utils import sandbox_exec
    except Exception as e:
        return {**out, "ok": False, "why": f"qai_utils.sandbox_exec 를 못 불러옵니다: {e!r}"}
    ok, reason = sandbox_exec.availability()
    out.update({"policy": sandbox_exec.policy(), "bwrap_ok": ok, "bwrap": reason})
    return out


_STATUS_TTL = 30.0
_status_cache: tuple[float, bool, str] | None = None


def execute_code_isolation_status() -> tuple[bool, str]:
    """지금 execute_code 를 실행하면 정말 격리되는가. 반환 (안전한가, 이유).

    왜 이게 따로 필요한가
    ───────────────────────────────────────────────────────────────────────────
    격리가 깨졌을 때 **게이트웨이를 죽이는 것은 과한 대응**이다. 그러면 챗이 통째로
    멈춘다 — SQL 조회도, LOT 이력도, 스펙 조회도 전부. 정작 위험한 건 execute_code
    하나뿐인데 서비스 전체를 끄는 셈이다.

    require 의 약속은 "격리 없이는 실행하지 않는다" 이지 "격리 없으면 서비스를
    중단한다" 가 아니다. 그래서 이 함수로 execute_code **하나만** 막는다.

    세 가지가 다 맞아야 안전하다 — 하나라도 빠지면 우회된다:
      · sandbox_exec 패치   없으면 Popen 이 안 감싸져 호스트에서 그대로 돈다
      · toolgate 패치       없으면 샌드박스 안에서 terminal RPC 로 격리를 우회한다
                            (그 RPC 는 부모 프로세스가 실행한다)
      · bwrap 가용          패치가 걸려도 이게 없으면 감싸지지 않는다

    툴 호출마다 부르므로 짧게 캐시한다. 파일 두 개를 읽는 정도라 무겁지는 않지만,
    한 턴에 여러 번 부를 이유는 없다.
    """
    global _status_cache
    now = time.monotonic()
    if _status_cache and now - _status_cache[0] < _STATUS_TTL:
        return _status_cache[1], _status_cache[2]

    try:
        report = collect()
    except Exception as e:                                   # noqa: BLE001
        # 판정을 못 하면 안전하다고 말하지 않는다 — 모르는 것은 괜찮은 것이 아니다.
        ok, why = False, f"격리 상태를 확인하지 못했습니다: {type(e).__name__}: {e}"
    else:
        broken = [p for p in report["patches"]
                  if p.get("security") is not False and p["state"] != "ok"]
        if broken:
            ok = False
            why = "; ".join(f"{p['name']}: {p.get('why', p['state'])}" for p in broken)
        elif not report["runtime"].get("bwrap_ok"):
            ok, why = False, str(report["runtime"].get("bwrap") or "bwrap 을 쓸 수 없습니다")
        else:
            ok, why = True, "격리가 걸려 있습니다"

    _status_cache = (now, ok, why)
    return ok, why


def collect() -> dict:
    """모든 패치 상태를 모아 한 판정으로 돌려준다."""
    tools_dir = _hermes_tools_dir()
    exec_src = _read(tools_dir / "code_execution_tool.py" if tools_dir else None)
    mcp_src = _read(tools_dir / "mcp_tool.py" if tools_dir else None)

    no_src = _NO_HERMES if tools_dir is None else _NO_FILE
    patches = [_toolgate(exec_src, no_src), _sandbox_exec(exec_src, no_src),
               _mcp_parallel(mcp_src, no_src)]
    runtime = _sandbox_runtime()

    problems: list[str] = []
    for patch in patches:
        if patch.get("security") is False:
            continue                     # 성능 패치는 판정에 넣지 않는다
        if patch["state"] != "ok":
            problems.append(f"[{patch['name']}] {patch.get('why', patch['state'])}")
        for warning in patch.get("warnings", []):
            problems.append(f"[{patch['name']}] {warning}")

    # 패치가 다 걸려도 bwrap 이 없으면 격리는 안 걸린다. policy 에 따라 무게가 다르다:
    # require 면 execute_code 가 전부 거부되고(기능 정지), auto 면 격리 없이 돈다(무방비).
    if runtime.get("bwrap_ok") is False:
        if runtime.get("policy") == "require":
            problems.append(f"[bwrap] {runtime.get('bwrap')} — require 라 execute_code 가 "
                            "전부 거부됩니다. bubblewrap 설치 또는 securityContext 를 확인하세요.")
        else:
            problems.append(f"[bwrap] {runtime.get('bwrap')} — auto 라 **격리 없이** 실행됩니다.")
    elif runtime.get("policy") == "auto":
        problems.append("[정책] QAI_SANDBOX_EXEC 가 auto 입니다 — bwrap 이 나중에 깨지면 "
                        "조용히 격리 없이 돕니다. 확인이 끝났으면 require 로 바꾸세요.")

    ok = not problems
    return {
        "ok": ok,
        "verdict": ("✅ 격리가 걸려 있습니다." if ok else
                    f"❌ 확인 필요 {len(problems)}건 — 아래 problems 를 보세요."),
        "problems": problems,
        "target": str(tools_dir / "code_execution_tool.py") if tools_dir else None,
        "patches": patches,
        "runtime": runtime,
        "repo_root": str(REPO_ROOT),
    }
