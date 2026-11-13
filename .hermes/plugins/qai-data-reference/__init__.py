from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from typing import Any
from datetime import datetime
from pathlib import Path
import sys

PROJECT_ROOT = (
    Path(__file__)
    .resolve()
    .parents[3]
)

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# ── QAI 저장소 연동은 **선택**이다 ────────────────────────────────────────────
# 예전엔 이 import 가 최상단 필수라, 실패하면 플러그인이 통째로 로드 실패했다.
# 그런데 이 플러그인에서 제일 중요한 일(QAI_REFERENCE_CONTEXT 주입, reference_id
# 검증)은 reference_store 가 **전혀 없어도** 할 수 있다. 저장소가 필요한 건
# 세션 인덱스 기록과 후보 검색뿐이다.
#
# 게이트웨이가 app_server 와 다른 컨테이너면 /project 가 없거나 구버전일 수 있고,
# 그때 import 하나 때문에 컨텍스트 주입까지 사라지면 LLM 이 reference_id 를
# 지어내고 연결이 전부 끊긴다(운영에서 실제로 이 상태였다 — 36자 UUID 유입).
# 그래서 없으면 없는 대로 돌게 한다.
_STORE_IMPORT_ERROR: str = ""
try:
    from mcp_server.tools.artifact.reference_store import (  # type: ignore
        create_reference_id as _store_create_reference_id,
        find_source_refs_sync as _store_find_source_refs_sync,
        register_reference_context_sync as _store_register_context,
    )
    # execute_code 스테이징도 저장소가 있어야 한다 — 없으면 안내 자체를 안 내보낸다
    # (없는 경로를 알려주면 LLM 이 그걸 읽으려다 실패한다).
    from mcp_server.tools.artifact.exec_staging import (  # type: ignore
        staging_dir_for as _store_stage_dir_for,
    )
except Exception as _e:                                      # noqa: BLE001
    _STORE_IMPORT_ERROR = f"{type(_e).__name__}: {_e}"
    _store_create_reference_id = None                        # type: ignore[assignment]
    _store_find_source_refs_sync = None                      # type: ignore[assignment]
    _store_register_context = None                           # type: ignore[assignment]
    _store_stage_dir_for = None                              # type: ignore[assignment]
    print(f"[qai-data-reference] reference_store 를 못 불러왔습니다 — 컨텍스트 주입과 "
          f"검증만 동작합니다(세션 인덱스·후보검색 비활성): {_STORE_IMPORT_ERROR}",
          file=sys.stderr, flush=True)


def create_reference_id(random_length: int = 10) -> str:
    """저장소 것을 쓰되, 없으면 같은 규칙으로 직접 만든다(형식이 계약이다).

    형식이 `REF_{timestamp}_{random}` 이어야 reference_store 쪽 파일명 규칙과
    맞으므로, 폴백도 같은 모양으로 만든다.
    """
    if _store_create_reference_id is not None:
        return _store_create_reference_id(random_length)
    import secrets
    import string
    issued_at = datetime.now().strftime("%Y%m%d_%H%M%S%f")
    alphabet = string.ascii_letters + string.digits
    return f"REF_{issued_at}_" + "".join(secrets.choice(alphabet) for _ in range(random_length))


logger = logging.getLogger(__name__)

# ── 상태는 프로세스에 **하나**만 둔다 ─────────────────────────────────────────────
# 운영 실측(2026-11-05): 한 게이트웨이에서 이 플러그인의 훅이 **두 번씩** 불렸다 —
# 질문 시작(pre_llm_call)이 20ms 간격으로 두 번, 툴 호출(pre_tool_call)도 1ms 간격으로 두 번.
# 모듈 전역 dict 를 쓰면 두 벌이 서로 다른 reference_id 를 만들어 둘 다 질문에 넣고, 서로
# 상대 값을 "틀렸다" 고 막는다 → 에이전트가 두 값을 번갈아 넣으며 끝없이 재시도한다.
# 그래서 상태를 sys.modules 에 걸어 두 벌이 **같은 dict** 를 보게 하고(아래), 같은 질문에
# 두 번 불리면 같은 reference_id 를 돌려준다(on_pre_llm_call). 등록도 한 번만 한다(register).
import types as _types

_STATE = sys.modules.setdefault("_qai_data_reference_state",
                                _types.ModuleType("_qai_data_reference_state"))
if not hasattr(_STATE, "active"):
    _STATE.active = {}            # session_id → 이번 질문 reference_id
    _STATE.turns = {}             # (session_id, 질문 지문) → (reference_id, 시각, context)
    _STATE.lock = threading.RLock()
_active_reference_by_session: dict[str, str] = _STATE.active
_lock = _STATE.lock
_SAME_TURN_SEC = 30.0             # 같은 대화·같은 질문이 이 안에 다시 오면 같은 턴으로 본다


def _log_dir() -> Path:
    """로그 디렉터리. HERMES_HOME 이 없거나 못 쓰면 임시 디렉터리로 떨어진다."""
    for base in (os.getenv("HERMES_HOME"), str(PROJECT_ROOT / ".hermes"),
                 tempfile.gettempdir()):
        if not base:
            continue
        try:
            d = Path(base) / "logs"
            d.mkdir(parents=True, exist_ok=True)
            return d
        except Exception:
            continue
    return Path(tempfile.gettempdir())


def _debug_log(event: str, **data: Any) -> None:
    """진단 로그. **절대 예외를 밖으로 내보내지 않는다.**

    ⚠️ 이 함수는 on_pre_llm_call / on_pre_tool_call 에서 **판단보다 먼저** 불린다.
       여기서 예외가 나면 그 아래가 통째로 안 돈다:
         · pre_llm_call  → register_reference_context_sync 도, QAI_REFERENCE_CONTEXT
                           주입도 건너뛴다 → LLM 이 reference_id 를 지어낸다
         · pre_tool_call → block 판정을 못 해서 **검증이 통째로 사라진다**
       운영에서 실제로 이 증상이 났다(36자 UUID 가 reference_id 로 들어오고
       차단되지 않음). 원인은 os.environ["HERMES_HOME"] KeyError 또는 로그
       디렉터리 쓰기 실패로 추정된다 — 어느 쪽이든 **진단 로그가 본 기능을
       죽이는 것**이 문제다.
    """
    try:
        path = _log_dir() / "qai-data-reference.log"
        record = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "event": event,
            # 같은 세션의 reference_id 가 번갈아 바뀌는 증상을 가리려면 **어느 프로세스·어느
            # 플러그인 사본**이 쓴 줄인지 알아야 한다(id(_active…) 는 모듈 사본마다 다르다).
            "pid": os.getpid(),
            "plugin_copy": id(_active_reference_by_session),
            **data,
        }
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except Exception as e:
        # 조용히 삼키면 "왜 로그가 없지"를 추적할 수 없다 → stderr 로는 남긴다.
        print(f"[qai-data-reference] 로그 실패(무시): {e!r}", file=sys.stderr, flush=True)


def _ping(event: str, **data: Any) -> None:
    """app_server 에 살아 있음을 알린다 — **파일시스템이 갈려도 닿는 유일한 경로**.

    게이트웨이와 app_server 가 다른 컨테이너면 로그 파일도 qai_reference/ 도
    서로 안 보인다. 그러면 "플러그인이 안 떴다" 와 "떴는데 파일이 안 보인다" 를
    구분할 수 없다. HTTP 는 같은 Pod 안에서 확실히 닿는다(config.yaml 이 이미
    127.0.0.1:8001 로 MCP 를 부른다).

    실패는 전부 무시한다 — 진단이 본 기능을 막으면 안 된다(위 _debug_log 교훈).
    """
    try:
        import urllib.request

        url = os.getenv("QAI_APP_URL", "http://127.0.0.1:8001").rstrip("/")
        payload = json.dumps({"event": event, "pid": os.getpid(), **data},
                             ensure_ascii=False, default=str).encode("utf-8")
        req = urllib.request.Request(
            f"{url}/api/diag/plugin-ping", data=payload,
            headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=1.5).close()
    except Exception:
        pass


def _tool_prefixes() -> tuple[str, ...]:
    # Hermes MCP 노출명은 환경/서버명에 따라 mcp_qai_xxx 형태가 될 수 있습니다.
    #
    # ⚠️ 접두를 "mcp__qai__"(밑줄 두 개로 끝)로 두면 SQL 전용 서버가 빠집니다.
    #    서버를 qai/qaisql 둘로 나눠서 노출명이 이렇게 갈립니다:
    #        mcp__qai__quality_lot_get_lot_info     ← 잡힘
    #        mcp__qaisql__query_quality_data        ← 안 잡힘
    #    가장 오래 돌고 가장 큰 데이터를 내는 게 SQL 툴이라 여기가 빠지면
    #    검증의 의미가 절반입니다. 끝의 밑줄을 떼면 둘 다 걸립니다.
    raw = os.getenv("QAI_HERMES_TOOL_PREFIXES", "qai_,mcp_qai,mcp__qai")
    return tuple(x.strip() for x in raw.split(",") if x.strip())


def _is_qai_tool(tool_name: str) -> bool:
    name = str(tool_name or "")
    return any(name.startswith(prefix) for prefix in _tool_prefixes())


def _extract_reference_id(tool_args: dict[str, Any] | None) -> str:
    return str((tool_args or {}).get("reference_id") or "").strip()


def _execute_code_context(reference_id: str) -> str:
    """execute_code 로 전수 계산할 때 데이터를 어디서 읽는지 알려준다.

    이걸 **pre_llm_call 에서** 넣어야 하는 이유: LLM 은 코드를 먼저 쓰고 스테이징은
    그 뒤(pre_tool_call)에 돈다. 코드 작성 시점에 경로를 몰라도 되게 하려면 여기서
    미리 알려주는 수밖에 없다. reference_id 기준이라 예측 가능하다.

    툴 응답은 앞 15행만 싣는다(_tabs_sample). 그 샘플로 계산하면 10,000행짜리
    질문에 조용히 틀린 답이 나오므로, "전부" 를 물으면 파일을 읽으라고 못 박는다.

    저장소 모듈을 못 불러온 배포에서는 이 안내를 빼는 게 맞다 — 없는 경로를
    알려주면 LLM 이 그걸 읽으려다 실패한다.
    """
    if _store_stage_dir_for is None:
        return ""
    try:
        path = str(_store_stage_dir_for(reference_id))
    except Exception:
        return ""

    # ⚠️ 격리가 걸리면 **호스트 경로는 샌드박스 안에 존재하지 않는다.** 스테이징
    #    폴더는 /input 으로 읽기전용 bind 된다. 개발서버에서 격리를 켠 직후 이걸
    #    안 바꿔서 LLM 이 호스트 경로의 manifest.json 을 읽으려다 실패했다.
    #    판단은 sandbox_exec.will_wrap() 한 곳에 있다 — 실행부와 안내가 갈리면
    #    이 사고가 그대로 재발한다.
    try:
        from qai_utils.sandbox_exec import INPUT_DIR, will_wrap
        if will_wrap():
            path = INPUT_DIR
    except Exception:
        pass                    # 모듈이 없는 배포 = 감싸지도 않는다 → 호스트 경로가 맞다
    return (
        "\n[QAI_EXECUTE_CODE_DATA]\n"
        "QAI Tool 응답의 표는 앞 15~20행 **샘플**입니다(전체는 row_count 로 표시).\n"
        "표에 truncated=true 나 warning 이 있으면 잘린 것입니다. 그 샘플을 세거나 훑어서 "
        "다음에 답하지 마세요 — 거의 확실히 틀립니다:\n"
        "  · \"몇 건인가\", \"전부 찾아줘\", \"어떤 게 초과했나\" 같은 개수·목록 질문\n"
        "  · 합계·평균·최대·최소 등 집계\n"
        "  · 두 결과 비교, 조인, 그룹별 통계\n"
        "**사용자가 그런 것을 실제로 물었을 때만** execute_code 로 스테이징된 전체 파일을 "
        "읽어 계산하세요.\n"
        "묻지 않았으면 부르지 마세요. \"~ 알려줘\", \"~ 보여줘\" 처럼 조회 결과를 보여주면 "
        "끝나는 요청에는 표가 이미 카드로 떠 있습니다 — 받은 샘플로 설명하고 샘플 기준임을 "
        "밝히면 됩니다. **요청하지 않은 집계·요약표를 먼저 만들지 마세요.**\n"
        "execute_code 를 호출하면 이 대화에서 조회한 QAI 결과 **전체**(최근 것부터)가 "
        "아래 폴더에 파일로 준비됩니다:\n"
        f"  {path}\n"
        "코드에서는 manifest.json 을 먼저 읽으세요. artifacts 에는 여러 질문의 표가 함께 "
        "들어 있으므로 title / question / columns 를 보고 필요한 것을 고릅니다:\n"
        "  import json, os, pandas as pd\n"
        # 환경변수를 먼저 본다 — 격리 여부에 따라 경로가 달라지는데, 자식 프로세스의
        # 환경변수가 그 시점의 정답이다. 안내가 틀려도 코드는 스스로 맞는 곳을 본다.
        f"  base = os.environ.get('QAI_INPUT_DIR', r\"{path}\")\n"
        "  mf = json.load(open(os.path.join(base, 'manifest.json'), encoding='utf-8'))\n"
        "  print([(a['path'], a.get('title'), a['rows'], a['columns']) for a in mf['artifacts']])\n"
        "  df = pd.read_json(os.path.join(base, mf['artifacts'][0]['path']), orient='table')\n"
        "manifest.artifacts 가 비어 있으면 아직 조회 결과가 없다는 뜻입니다 — 같은 응답에서 "
        "조회와 execute_code 를 함께 부르지 말고, 조회가 끝난 다음 라운드에 실행하세요.\n"
        "manifest.truncated 가 true 면 상한에 걸려 일부만 들어 있으니 그 사실을 답변에 밝히세요.\n"
        "[/QAI_EXECUTE_CODE_DATA]\n"
    )


def _execute_code_output_context() -> str:
    """계산 **결과**를 밖으로 꺼내는 법 — /output.

    왜 알려줘야 하나: print 는 64KB 에서 잘리고 /work 는 실행이 끝나면 사라진다.
    그래서 LLM 이 1,000행짜리 계산을 해놓고 앞 몇 줄만 답변에 옮겨 적는 일이 난다.
    파일로 내보내면 QAI 조회 결과와 **같은 표 카드**로 떠서 전체보기·엑셀 내려받기가
    그대로 붙는다.

    경로를 문자열로 박지 않는다 — 격리 여부에 따라 /output 이기도 하고 호스트
    경로이기도 한데, 폴더는 이 안내문이 나간 **뒤**(pre_tool_call)에 만들어져서
    여기서는 호스트 경로를 알 수도 없다. 자식 프로세스의 환경변수가 그 시점의
    정답이므로 그것만 보게 한다(sandbox_exec.wrap 이 두 경우 모두 넣어 준다).
    """
    if not _output_enabled():
        return ""            # 꺼 놓고 안내만 나가면 LLM 이 안 뜨는 표를 띄웠다고 답한다
    return (
        "\n[QAI_EXECUTE_CODE_OUTPUT]\n"
        "아래는 execute_code 를 **부르기로 한 뒤** 결과를 꺼내는 방법입니다. 부를지 말지는 "
        "위 [QAI_EXECUTE_CODE_DATA] 의 기준을 따르세요 — 이 안내가 execute_code 를 "
        "부를 이유가 되지는 않습니다.\n"
        "계산 결과를 사용자 화면에 **표**로 띄우려면 환경변수 "
        "QAI_OUTPUT_DIR 폴더에 파일로 저장하세요. print 는 64KB 에서 잘리고 작업 폴더는 "
        "실행이 끝나면 사라지므로, 만든 표가 몇십 줄만 넘어가도 파일로 내보내세요.\n"
        "  import os\n"
        "  out = os.environ.get('QAI_OUTPUT_DIR')\n"
        "  if out:\n"
        "      df.to_json(os.path.join(out, 'UCL초과_LOT.json'), orient='table')\n"
        "**파일 이름(확장자 제외)이 표 제목**이 되므로 내용을 알 수 있게 지으세요.\n"
        "규칙:\n"
        "  · **to_json(orient='table') 을 쓰세요.** 스키마를 같이 실어서 타입이 보존됩니다.\n"
        "  · to_csv 도 수거되지만 타입을 잃습니다 — LOT_ID '007' 이 숫자 7 이 되고 "
        "STEP '01' 이 1 이 되어 화면에 **틀린 식별자**가 뜹니다. 식별자·날짜가 있으면 쓰지 마세요.\n"
        "  · .csv 와 .json 만 표로 수거됩니다(그 외 확장자·심볼릭 링크·하위 폴더 링크는 무시).\n"
        "  · 최대 20개 파일, 파일당 32MB, 표당 10만 행까지입니다.\n"
        "  · 요청받은 계산의 결과가 0행이어도 파일로 내보내세요 — \"해당 없음\" 도 답입니다.\n"
        "  · QAI_OUTPUT_DIR 이 없으면(구버전 배포) 내보내기를 건너뛰고 print 로 요약만 하세요.\n"
        "수거되면 툴 응답 끝에 [QAI_EXECUTE_CODE_OUTPUT_RESULT] 로 알려 줍니다. 그때는 표가 이미 "
        "화면에 떠 있으므로 답변에 행을 다시 나열하지 말고 해석만 쓰세요.\n"
        "\n메일 본문(HTML)을 만들 때 — **사용자가 메일 발송을 요청했을 때만**\n"
        "요청하지 않았으면 HTML 을 만들지 마세요. 조회 결과는 이미 표 카드로 화면에 떠 "
        "있으므로, 보고서·요약본을 알아서 만들어 붙일 이유가 없습니다.\n"
        "사용자가 사내 메일로 보낼 본문을 요청했다면 같은 폴더에 .html 로 저장하세요. 화면에 "
        "**렌더된 모습**으로 미리보기가 떠서, 보내기 전에 확인할 수 있습니다.\n"
        "  open(os.path.join(out, '주간_품질요약.html'), 'w', encoding='utf-8').write(body)\n"
        "  · **1MB(1,048,576바이트) 미만**으로 만드세요 — 사내 메일 API 본문 제한입니다. "
        "수거 후 실제 크기를 알려주니, 넘었으면 줄여서 다시 저장하세요.\n"
        "  · 스타일은 **인라인 style 속성**만 쓰세요. <style> 블록·외부 CSS·<script> 는 "
        "메일 클라이언트가 대부분 지웁니다(미리보기·첨부 .html 에서는 스크립트가 돌지만 "
        "메일 본문에서는 안 돕니다 — 본문은 스크립트 없이도 읽히게 쓰세요).\n"
        "  · 이미지·외부 링크를 넣지 마세요. 사내 데이터가 바깥으로 새는 경로가 됩니다.\n"
        "  · 표는 <table> 에 border/padding 을 인라인으로 주세요. flex·grid 는 메일에서 깨집니다.\n"
        "  · 상세 데이터는 본문에 넣지 말고 표로 따로 내보내세요(첨부용). 본문은 요약만입니다.\n"
        "[/QAI_EXECUTE_CODE_OUTPUT]\n"
    )


def on_pre_llm_call(session_id: str, user_message: str, **kwargs: Any):
    """
    매 사용자 turn마다 새 reference_id만 발급/등록합니다.

    중요:
    - 같은 session의 과거 QAI reference/meta 목록을 여기서 미리 읽거나 주입하지 않습니다.
    - 일반적인 과거 대화 회상은 Hermes의 현재 conversation history / built-in memory /
      session_search에 맡깁니다.
    - 과거 QAI raw dataset이 실제로 필요한 경우에만 모델이 qai_find_sources(scope=session)를
      명시적으로 호출하도록 정책만 알려줍니다.
    """
    # 진단용으로 몇 개만 남기고 버린다(같은 세션에 턴이 겹쳐 들어오는지 가리려면 필요하다).
    turn_info = {k: str(kwargs.get(k) or "")[:80] for k in ("turn_id", "task_id", "platform")}
    del kwargs

    # 같은 질문으로 다시 불렸으면(훅이 두 번 걸린 경우) 처음 만든 값을 그대로 돌려준다.
    # turn_id 가 있으면 그걸로, 없으면(0.19 일부 경로) 질문 글 지문 + 시각으로 가린다.
    import hashlib
    import time as _time
    turn_key = (str(session_id), turn_info.get("turn_id")
                or hashlib.sha1(str(user_message or "").encode("utf-8")).hexdigest())
    now = _time.monotonic()
    with _lock:
        for k, (_, t, _c) in list(_STATE.turns.items()):
            if now - t > _SAME_TURN_SEC:
                del _STATE.turns[k]
        seen = _STATE.turns.get(turn_key)
        if seen is not None:
            _active_reference_by_session[str(session_id)] = seen[0]
    if seen is not None:
        _debug_log("PRE_LLM_REENTER", session_id=session_id, reference_id=seen[0], **turn_info)
        # turn_id 로 같은 턴임이 확실하면 같은 안내를 두 번 넣지 않는다(첫 호출이 넣었다).
        # 지문으로만 가린 경우는 사용자가 같은 질문을 다시 했을 수도 있으니 같은 안내를 준다
        # — 안내가 빠지면 LLM 이 reference_id 를 지어낸다.
        if turn_info.get("turn_id") or not seen[2]:
            return None
        return {"context": seen[2]}

    reference_id = create_reference_id()
    reference_id = str(session_id) +"+"+ reference_id
    with _lock:
        _active_reference_by_session[str(session_id)] = reference_id
        _STATE.turns[turn_key] = (reference_id, now, None)

    _debug_log(
        "PRE_LLM_ENTER",
        session_id=session_id,
        reference_id=reference_id,
        **turn_info,
        user_message=user_message,
    )

    # 향후 실제 data 재사용이 필요할 때만 찾아볼 수 있도록 mapping만 저장합니다.
    # 이 함수는 과거 meta/rawdata를 읽지 않습니다.
    # 저장소 쓰기가 실패해도 컨텍스트 주입은 반드시 해야 한다 — 주입이 빠지면
    # LLM 이 reference_id 를 지어내고 그때부터 모든 연결이 끊긴다.
    registered = False
    if _store_register_context is not None:
        try:
            _store_register_context(
                reference_id=reference_id,
                session_id=str(session_id),
                user_message=user_message,
            )
            registered = True
        except Exception as e:
            print(f"[qai-data-reference] session index 기록 실패(계속 진행): {e!r}",
                  file=sys.stderr, flush=True)

    _ping("PRE_LLM", session_id=str(session_id)[:24],
          reference_id=reference_id[:24], registered=registered,
          store=not _STORE_IMPORT_ERROR)

    # 질문에 붙여넣은 엑셀 표(표식 [붙여넣은 표 N · … · result_id=…])를 이번 턴 실행 기록에
    # 넣어 data_ref 를 만든다 — 조회 결과처럼 source_refs·execute_code·analyze_result 로 쓴다.
    # 표 내용은 질문 글에 없다(qai_utils/pasted_table.py 머리말). 실패해도 턴은 계속한다.
    pasted_block = ""
    # ⚠️ 표식은 두 가지다 — 입력창에 붙여넣은 표([붙여넣은 표 N …])와 스킬 본문의 표([스킬 표 이름 …]).
    #    예전엔 앞의 것만 봐서 /스킬명 으로 부른 스킬 표가 등록되지 않았다(source_refs 가 "세션에서
    #    찾지 못함" 으로 실패). 정확한 판정은 register_for_turn 의 정규식이 한다 — 여기는 빠른 거름망.
    _msg = str(user_message or "")
    if registered and ("[붙여넣은 표 " in _msg or "[스킬 표 " in _msg):
        try:
            from qai_utils.pasted_table import context_block, register_for_turn
            pasted_block = context_block(register_for_turn(
                reference_id=reference_id, session_id=str(session_id),
                user_message=str(user_message or "")))
        except Exception as e:                                    # noqa: BLE001
            print(f"[qai-data-reference] 붙여넣은 표 등록 실패(계속 진행): {e!r}",
                  file=sys.stderr, flush=True)

    today = datetime.now().strftime('%Y-%m-%d')

    context =  (
        "\n[QAI_REFERENCE_CONTEXT]\n"
        f"reference_id=`{reference_id}`\n"
        "현재 사용자 질문에서 호출하는 모든 QAI Tool에 위 reference_id를 동일하게 전달하세요.\n"
        "QAI Tool 결과의 outputs[].data_ref는 후속 QAI Tool의 실제 데이터 입력 포인터입니다.\n"
        "같은 질문 안에서 후속 QAI Tool이 앞선 QAI 결과 데이터를 사용해야 하면 "
        "[QAI_AVAILABLE_SOURCES]의 현재 질문 후보 전체에서 필요한 data_ref를 source_refs에 전달하세요.\n"
        "\n[QAI_CROSS_TURN_REUSE_POLICY]\n"
        "새 질문이라고 해서 같은 session의 과거 QAI metadata를 자동 조회하지 마세요.\n"
        "이전 대화의 설명, 결론, 조건, 사용자가 말한 사실만으로 답할 수 있으면 "
        "현재 conversation history와 Hermes의 내장 기억/회상 기능을 우선 사용하세요.\n"
        "필요한 과거 대화 내용이 현재 context에 없으면 Hermes의 session_search 같은 내장 회상 기능을 먼저 사용하세요.\n"
        "qai_find_sources(scope=session)는 과거 QAI 결과의 실제 원본 데이터 행을 다시 읽어서 "
        "계산, 비교, 재분석, 재집계, 검증하거나 후속 QAI Tool의 입력으로 써야 할 때만 호출하세요.\n"
        "단순한 회상, 설명, 요약, 이전 결론 확인만을 위해 qai_find_sources(scope=session)를 호출하지 마세요.\n"
        "과거 raw QAI data가 필요하다고 판단한 경우에만 metadata 후보를 찾고, "
        "필요한 candidates[].data_ref만 source_refs에 전달하세요.\n"
        "source_refs에는 result_id가 아니라 data_ref만 전달합니다.\n"
        "[/QAI_CROSS_TURN_REUSE_POLICY]\n"
        + pasted_block
        # ⚠️ 두 안내는 서로 독립이다. _execute_code_context 는 저장소(exec_staging)가
        #    없으면 ""를 돌려주는데, 결과를 **내보내는** 길은 저장소와 무관하므로
        #    그 경우에도 살아 있어야 한다. 안에서 이어 붙이면 같이 사라진다.
        + _execute_code_context(reference_id)
        + _execute_code_output_context() +
        f"오늘 날짜(최근 날짜 조회시 활용) = `{today}`\n"
        "[/QAI_REFERENCE_CONTEXT]\n"
    )

    _debug_log(
            "PRE_LLM_CONTEXT_RETURN",
            session_id=session_id,
            reference_id=reference_id,
            context=context,
    )

    with _lock:
        if turn_key in _STATE.turns:
            _STATE.turns[turn_key] = (reference_id, now, context)
    return {
        "context": context
    }


def on_transform_tool_result(
    tool_name: str,
    result: str,
    arguments: dict[str, Any] | None = None,
    task_id: str | None = None,
    **kwargs: Any,
) -> str | None:
    """
    현재 질문(reference_id) 안의 QAI 결과만 누적 후보로 붙입니다.

    여기서는 scope='current'만 사용하므로 과거 질문/session metadata는 자동 주입하지 않습니다.
    cross-turn 데이터 재사용은 모델이 실제 raw data 필요성을 판단한 뒤
    qai_find_sources(scope='session')를 명시적으로 호출했을 때만 시작됩니다.
    """
    # execute_code 는 QAI 툴이 아니지만(접두가 없다) 우리가 /output 을 붙여 줬으므로
    # 결과를 걷어 오는 것도 우리 일이다. 여기가 실행 후 우리에게 돌아오는 유일한 지점이다.
    if _is_execute_code(tool_name):
        return _collect_execute_code_output(result, task_id, kwargs, arguments)

    del task_id, kwargs
    if not _is_qai_tool(tool_name):
        return None

    tool_args = arguments or {}
    reference_id = _extract_reference_id(tool_args)

    # 일부 Hermes 버전/adapter에서 arguments 전달 방식이 다를 수 있어
    # raw result의 reference_id를 fallback으로 사용합니다.
    if not reference_id:
        try:
            parsed = json.loads(result)
            if isinstance(parsed, dict):
                reference_id = str(parsed.get("reference_id") or "").strip()
        except Exception:
            pass

    if not reference_id:
        return None

    if _store_find_source_refs_sync is None:
        return None                      # 저장소 없이는 후보를 못 찾는다(주입은 계속 동작)

    try:
        candidates = _store_find_source_refs_sync(
            reference_id=reference_id,
            scope="current",
            limit=int(os.getenv("QAI_TRANSFORM_SOURCE_LIMIT", "30")),
        )
    except Exception:
        logger.exception("failed to collect current QAI source candidates")
        return None

    if not candidates:
        return None

    lines = [
        str(result),
        "",
        "[QAI_AVAILABLE_SOURCES]",
        f"reference_id={reference_id}",
        "현재 사용자 질문에서 지금까지 생성된 사용 가능한 QAI 데이터 후보 전체:",
    ]

    for item in candidates:
        lines.append(
            "- "
            f"data_ref={item['data_ref']} | "
            f"tool={item['tool_name']} | "
            f"title={item['title']} | "
            f"meaning={item['meaning']} | "
            f"input={item['input_summary']}"
        )

    lines += [
        "",
        "다음 QAI Tool이 현재 질문에서 생성된 이전 결과를 실제 데이터 입력으로 사용하는 경우에만 "
        "위 후보 중 필요한 data_ref를 source_refs에 전달하세요.",
        "직전 Tool 결과만 선택할 필요는 없고, 서로 다른 Tool/실행의 여러 data_ref를 동시에 사용할 수 있습니다.",
        "현재 질문과 무관한 독립 Tool이면 source_refs를 생략하세요.",
        "이 목록은 현재 질문(scope=current)만 포함하며 과거 질문의 후보를 자동 노출하지 않습니다.",
        "result_id를 source_refs에 넣지 마세요.",
        "[/QAI_AVAILABLE_SOURCES]",
    ]
    return "\n".join(lines)


# execute_code 는 Hermes 플랫폼 툴이라 `mcp__qai__` 접두가 없다 — _is_qai_tool 에
# 억지로 끼워 넣으면 안 된다. 그러면 reference_id 소유권 검증(이 훅의 본래 일)이
# reference_id 파라미터도 없는 툴에 걸려 매번 차단된다 — d295e7d 로 고친 그 회귀다.
# 전용 분기를 따로 둔다.
_EXEC_TOOL_NAMES = ("execute_code", "code_execution")


def _is_execute_code(tool_name: str) -> bool:
    name = str(tool_name or "")
    # 게이트웨이가 접두를 붙일 수도 있어(mcp__*__) 끝부분으로 판정한다.
    return any(name == n or name.endswith("__" + n) for n in _EXEC_TOOL_NAMES)


def _output_enabled() -> bool:
    """/output 결과 회수를 켤 것인가. QAI_EXEC_OUTPUT=off 면 끈다.

    왜 스위치가 필요한가 — 이분법으로 가르기 위해서다
    ───────────────────────────────────────────────────────────────────────────
    갓 붙인 기능이라, 이상이 생겼을 때 "이것 때문인가" 를 **재배포 없이** 확인할
    수단이 있어야 한다. off 로 두면 안내 주입·폴더 생성·수거가 전부 빠져서
    execute_code 가 이 기능이 붙기 전과 똑같이 동작한다. 그 상태에서도 증상이
    남으면 원인은 다른 데 있다.

    끄면 표 카드가 안 뜬다(print 로 요약만 나온다) — 진단용이지 상시 설정이 아니다.
    """
    return str(os.getenv("QAI_EXEC_OUTPUT", "") or "").strip().lower() not in {
        "off", "0", "false", "no"}


def _execute_code_isolation_block() -> dict[str, Any] | None:
    """격리가 깨졌으면 execute_code 만 막는다. 막지 않으면 None.

    왜 게이트웨이를 죽이지 않나
    ───────────────────────────────────────────────────────────────────────────
    격리가 깨졌다고 기동을 멈추면 챗이 통째로 죽는다 — SQL 조회도, LOT 이력도,
    스펙 조회도 전부. 정작 위험한 건 execute_code 하나뿐인데 서비스 전체를 끄는
    셈이다. require 의 약속은 "격리 없이는 실행하지 않는다" 이지 "격리 없으면
    서비스를 중단한다" 가 아니다.

    그래서 여기서 그 하나만 막는다. 나머지 툴은 그대로 돈다.

    ⚠️ QAI_SANDBOX_EXEC=require 일 때만 막는다. auto 는 "되면 하고 안 되면 만다"
       라는 뜻이고(로컬 개발), off 는 일부러 끈 것이다. 개발·운영은 require 로
       두는 것이 전제다 — 그래야 이 차단이 의미가 있다.
    """
    try:
        from qai_utils.sandbox_exec import policy
        if policy() != "require":
            return None
        from qai_utils.patch_probe import execute_code_isolation_status
        ok, why = execute_code_isolation_status()
    except Exception as e:                                   # noqa: BLE001
        # 판정 자체가 안 되면 막지 않는다. 이 모듈들이 없는 배포도 있고, 진단이
        # 본 기능을 죽이면 안 된다는 원칙은 여기서도 같다.
        _debug_log("EXEC_CODE_GATE_ERROR", error=f"{type(e).__name__}: {e}")
        return None

    if ok:
        return None

    _debug_log("EXEC_CODE_BLOCKED", reason=why)
    print(f"[qai-data-reference] ❌ execute_code 차단 — 격리가 걸려 있지 않습니다: {why}",
          file=sys.stderr, flush=True)
    return {
        "action": "block",
        "message": (
            "코드 실행이 현재 비활성화돼 있습니다(서버 격리 설정 문제). "
            "다른 기능은 정상이니 조회·분석 툴로 답변하시고, 전수 계산이 꼭 필요한 "
            "질문이면 그 사실을 사용자에게 알리세요. "
            "같은 호출을 반복하지 마세요 — 재시도해도 같은 결과입니다.\n"
            f"(관리자용 사유: {why})"
        ),
    }


def _prepare_output_dir(task_id: str, session_id: str, reference_id: str) -> dict[str, Any]:
    """실행 결과를 꺼내올 폴더를 만들고 실행기에 넘긴다. 반환은 진단 기록 조각.

    ⚠️ 예외를 밖으로 내보내지 않는다 — 폴더를 못 만들면 결과 회수만 없어지고
       execute_code 자체는 그대로 돌아야 한다.
    """
    if not _output_enabled():
        # 끈 것은 고장이 아니다 — output_error 로 남기면 로그에서 진짜 실패와 섞인다.
        return {"output_dir": False, "output_disabled": True}
    try:
        from qai_utils.exec_handoff import set_output_dir
        from qai_utils.exec_output import make_output_dir

        out_dir = make_output_dir(str(task_id or ""))
        # session_id/reference_id 를 같이 실어 둔다 — 수거 훅은 이 값을 못 받을 수
        # 있는데, 카드를 어느 대화로 보낼지는 그것으로만 알 수 있다.
        set_output_dir(str(task_id or ""), str(out_dir),
                       session_id=session_id, reference_id=reference_id)
        return {"output_dir": True}
    except Exception as e:                                       # noqa: BLE001
        # 디버그 파일에만 남기면 운영에서 못 본다(셸이 없다). 이게 실패하면 그 실행의
        # 표·메일 본문이 통째로 수거되지 않으므로 stdout 에 한 줄 남긴다.
        print(f"[qai-data-reference] ⚠️ 출력 폴더 준비 실패 task={str(task_id or '')[:8]}: "
              f"{type(e).__name__}: {e}"[:300], flush=True)
        return {"output_dir": False,
                "output_error": f"{type(e).__name__}: {e}"[:200]}


def _prepare_execute_code_staging(tool_name: str, args: dict, task_id: str,
                                  kwargs: dict[str, Any]) -> None:
    """execute_code 가 읽을 데이터를 실행 **전에** 파일로 꺼내 둔다.

    reference_id 는 LLM 에게 받지 않는다 — session_id 로 신뢰 경로에서 직접 찾는다.
    LLM 이 준 값을 쓰면 남의 것을 지목할 수 있고, 그건 이 훅이 막으라고 있는 바로 그
    문제다.

    ⚠️ 무슨 일이 있어도 예외를 밖으로 내보내지 않는다. 여기서 터지면 execute_code 가
       통째로 죽는다 — 스테이징은 편의 기능이지 실행의 전제가 아니다.
       (_debug_log 상단의 같은 교훈 참고: 진단이 본 기능을 죽이면 안 된다.)
    """
    session_id = str(kwargs.get("session_id") or "").strip()
    active = ""
    if session_id:
        with _lock:
            active = _active_reference_by_session.get(session_id, "")

    code = args.get("code") if isinstance(args, dict) else None
    record: dict[str, Any] = {
        "tool_name": tool_name,
        "session_id": session_id,
        "task_id": str(task_id or ""),
        "tool_call_id": str(kwargs.get("tool_call_id") or ""),
        "turn_id": str(kwargs.get("turn_id") or ""),
        "active_reference_id": active,
        "has_active_reference": bool(active),
        # ⚠️ 코드 본문(args["code"])은 사내 데이터가 섞일 수 있어 싣지 않는다.
        "arg_keys": sorted(args.keys()) if isinstance(args, dict) else None,
        "code_len": len(code) if isinstance(code, str) else None,
        "kwargs_keys": sorted(kwargs.keys()),
    }

    # ── /output — 결과를 꺼내올 폴더 ────────────────────────────────────────
    # 스테이징(입력)과 **독립**이다. 조회 결과가 하나도 없어도 코드는 계산을 하고
    # 표를 내보낼 수 있으므로, active 가 없다고 건너뛰면 안 된다.
    record.update(_prepare_output_dir(task_id, session_id, active))

    if not active:
        # pre_llm_call 이 안 돌았다는 뜻 — 스테이징할 질문 자체가 없다.
        record["staged"] = False
        record["stage_reason"] = "활성 reference_id 없음"
        _debug_log("PRE_TOOL_EXEC_CODE", **record)
        return

    try:
        from mcp_server.tools.artifact.exec_staging import (
            stage_current_turn, staging_dir_for)

        manifest = stage_current_turn(reference_id=active)

        # 실행기(tools/code_execution_tool.py)는 reference_id 를 모른다 — task_id 만
        # 안다. 어느 폴더를 /input 으로 bind 할지 알려면 여기서 넘겨줘야 한다.
        # 훅과 실행기가 같은 프로세스(게이트웨이)라 프로세스 내 dict 로 충분하다.
        try:
            from qai_utils.exec_handoff import set_staging_dir
            set_staging_dir(str(task_id or ""), str(staging_dir_for(active)))
            record["handoff"] = True
        except Exception as e:                                   # noqa: BLE001
            # 넘기지 못하면 /input 없이 실행된다 — 코드는 돌되 데이터가 없다.
            record["handoff"] = False
            record["handoff_error"] = f"{type(e).__name__}: {e}"[:200]

        record["staged"] = True
        record["datasets"] = len(manifest.get("artifacts") or [])
        record["staged_bytes"] = manifest.get("bytes")
        record["truncated"] = bool(manifest.get("truncated"))
        # 표 제목·행 데이터는 싣지 않는다. 개수와 사유만.
        if manifest.get("reason"):
            record["stage_reason"] = manifest["reason"][:200]
        if manifest.get("error"):
            record["stage_error"] = manifest["error"][:200]
    except Exception as e:
        record["staged"] = False
        record["stage_error"] = f"{type(e).__name__}: {e}"[:200]

    _debug_log("PRE_TOOL_EXEC_CODE", **record)


def _artifact_ref(result_id: str) -> str:
    """아티팩트 슬롯 키(8자리 hex). mcp_server._shared.make_ref 와 같은 규칙.

    여기서 복제하는 이유는 quality_plugin._make_ref 와 같다 — 이 플러그인은 게이트웨이
    프로세스에서 로드되고 qai 모듈이 없는 체크아웃에서도 죽지 않아야 한다.
    """
    import re
    import uuid
    if result_id:
        head = str(result_id).rsplit("_", 1)[-1].split("-", 1)[0].lower()
        if re.fullmatch(r"[0-9a-f]{8}", head):
            return head
    return uuid.uuid4().hex[:8]


def _post_artifact_background(thread_id: str, artifact_id: str, artifact: dict) -> bool:
    """표 카드를 FastAPI(fine_progress)로 되쏜다. 반환: 보내기를 **시도**했는가.

    별도 스레드로 던지는 이유 — 이 훅은 동기 함수이고 게이트웨이의 이벤트루프에서
    불린다. 여기서 동기 HTTP 를 때리면 최대 타임아웃만큼 루프가 멈춘다(스트리밍
    중인 다른 대화까지 함께). 카드가 조금 늦게 떠도 상관없지만 답변이 멈추면 안 된다.
    """
    progress_url = os.getenv("QAI_PROGRESS_URL", "").strip()
    if not progress_url or not thread_id or not artifact:
        return False

    def _send() -> None:
        try:
            import httpx
            headers = {}
            token = os.getenv("QAI_PROGRESS_TOKEN", "")
            if token:
                headers["X-Progress-Token"] = token
            with httpx.Client(timeout=5) as client:
                client.post(progress_url, headers=headers,
                            json={"thread_id": thread_id, "artifact": artifact,
                                  "artifact_id": artifact_id})
        except Exception as e:                                   # noqa: BLE001
            # 삼키되 조용하지 않게 — "계산은 됐다는데 표가 안 보여요" 의 유일한 단서다.
            print(f"[qai-data-reference] 표 카드 전송 실패(무시) thread={thread_id!r}: {e!r}",
                  file=sys.stderr, flush=True)

    threading.Thread(target=_send, name="qai-exec-output-card", daemon=True).start()
    return True


_HTML_WRITE_HINTS = (".html", ".htm")


def _code_writes_html(arguments: dict[str, Any] | None) -> bool:
    """실행한 코드가 HTML 파일을 쓰려던 것인가 — 수거가 비었을 때 안내할지 가르는 데만 쓴다.

    문자열에 '.html' 이 있는지만 본다. 틀려도 손해는 안내 한 줄이고, 놓치면 예전처럼
    조용할 뿐이라 정교하게 만들 이유가 없다.
    """
    code = str((arguments or {}).get("code") or "")
    lowered = code.lower()
    return any(h in lowered for h in _HTML_WRITE_HINTS)


def _collect_execute_code_output(result: str, task_id: str | None,
                                 kwargs: dict[str, Any],
                                 arguments: dict[str, Any] | None = None) -> str | None:
    """샌드박스가 /output 에 쓴 표를 걷어 화면 카드로 띄우고, LLM 에게 알린다.

    반환은 transform_tool_result 의 규약 그대로 — 바꿀 게 없으면 None(원본 유지),
    있으면 새 결과 문자열.

    ⚠️ 예외를 밖으로 내보내지 않는다. 여기서 터지면 execute_code 의 **결과 자체가**
       사라진다. 수거는 덤이지 실행의 전제가 아니다.
    """
    path = ""
    try:
        from qai_utils.exec_handoff import pop_output_context
        from qai_utils.exec_output import collect

        wrote_html = _code_writes_html(arguments)
        context = pop_output_context(str(task_id or ""))
        if not context or not str(context.get("path") or ""):
            # 폴더를 못 만들었거나 우리가 붙이지 않은 호출. 보통은 할 말이 없지만,
            # **메일 본문을 쓰려던 코드**라면 조용히 넘기면 안 된다 — 모델은 body_id 가
            # 왜 안 나오는지 모른 채 헤맨다(메일 요청이 가끔 "본문을 못 찾는" 원인 후보).
            if not wrote_html:
                return None
            print(f"[qai-data-reference] ⚠️ HTML 을 쓰는 코드인데 출력 폴더가 없다 "
                  f"task={str(task_id or '')[:8]} — 본문 수거·body_id 불가", flush=True)
            return (f"{result}\n\n[QAI_EXECUTE_CODE_OUTPUT_RESULT]\n"
                    "출력 폴더(QAI_OUTPUT_DIR)가 준비되지 않아 HTML 을 수거하지 못했습니다 — "
                    "body_id 가 없어 메일을 준비할 수 없습니다. 같은 코드를 한 번 더 "
                    "실행해 보고, 또 이 안내가 나오면 사용자에게 지금은 메일 본문을 만들 "
                    "수 없다고 알리세요.\n[/QAI_EXECUTE_CODE_OUTPUT_RESULT]")
        path = str(context.get("path") or "")

        report = collect(path)
        tabs = report.get("tabs") or []
        docs = report.get("html") or []
        skipped = report.get("skipped") or []

        record: dict[str, Any] = {
            "task_id": str(task_id or ""),
            "tabs": len(tabs),
            "html": len(docs),
            "files": report.get("files"),
            "skipped": skipped[:10],
            "truncated": bool(report.get("truncated")),
        }

        if not tabs and not docs:
            _debug_log("EXEC_CODE_OUTPUT", **record)
            if not skipped and wrote_html:
                # .html 을 쓰는 코드였는데 /output 에 아무것도 없다 → 다른 곳에 저장했다
                # (/work·/tmp 는 실행이 끝나면 사라진다). 조용히 넘기면 모델은 "썼는데
                # body_id 가 안 나온다" 로 헤맨다.
                print(f"[qai-data-reference] ⚠️ HTML 을 쓰는 코드인데 /output 수거 0건 "
                      f"task={str(task_id or '')[:8]} — QAI_OUTPUT_DIR 밖에 저장한 것으로 보임",
                      flush=True)
                return (f"{result}\n\n[QAI_EXECUTE_CODE_OUTPUT_RESULT]\n"
                        "HTML 을 쓴 것 같은데 수거된 파일이 없습니다 — QAI_OUTPUT_DIR 밖에 "
                        "저장하면 실행이 끝날 때 사라집니다. 아래처럼 저장해 다시 실행하세요:\n"
                        "  out = os.environ['QAI_OUTPUT_DIR']\n"
                        "  open(os.path.join(out, '메일본문.html'), 'w', encoding='utf-8').write(doc)\n"
                        "[/QAI_EXECUTE_CODE_OUTPUT_RESULT]")
            if not skipped:
                return None                # 아무것도 안 내보냈다 — 정상이다(할 말 없음)
            # ⚠️ 이건 터미널에 남겨야 한다. 내보내긴 했는데 하나도 못 읽은 상황이라,
            #    사용자에게는 "표가 안 뜬다" 로만 보인다. 사유가 여기 말고는 없다
            #    (_debug_log 는 파일로 가는데 운영 서버는 셸이 없어 못 읽는다).
            print(f"[qai-data-reference] /output 수거 0건 — 내보낸 파일을 못 읽었습니다: "
                  f"{'; '.join(skipped[:5])}", flush=True)
            # 내보내긴 했는데 하나도 못 읽었다. 조용히 넘기면 LLM 이 "표를 띄웠다" 고
            # 답하고 사용자는 빈 화면을 본다.
            return (f"{result}\n\n[QAI_EXECUTE_CODE_OUTPUT_RESULT]\n"
                    "내보낸 파일을 수거하지 못했습니다:\n"
                    + "\n".join(f"- {s}" for s in skipped[:10])
                    + "\n표는 .csv/.json, 메일 본문 미리보기는 .html 로 저장하세요.\n"
                      "[/QAI_EXECUTE_CODE_OUTPUT_RESULT]")

        # ── 표를 QAI 결과와 **같은 경로**로 올린다 ─────────────────────────
        # save_result 가 qai_result/{result_id}.json 을 만들고, 프론트는 그 id 로
        # 전체보기·엑셀 내려받기를 붙인다. 조회 툴 결과와 구분이 없다.
        #
        # ⚠️ HTML 은 여기 태우지 않는다. 표가 아니라 메일 본문 조각이라 result_id
        #    경로(전체보기·엑셀)가 의미 없고, 아티팩트에 직접 실어 보내면 저장된
        #    메시지에 그대로 남아 보관기간 삭제와도 무관해진다.
        result_id = ""
        if tabs:
            try:
                from qai_utils.common import save_result
                result_id = save_result(tabs, node="execute_code")
            except Exception as e:                               # noqa: BLE001
                record["save_error"] = f"{type(e).__name__}: {e}"[:200]

        thread_id = str(context.get("session_id") or "")
        if not thread_id:
            # 넘겨받지 못했으면 훅 인자에서라도 찾는다(버전에 따라 온다).
            thread_id = str(kwargs.get("session_id") or "").strip()
        if not thread_id:
            thread_id = str(context.get("reference_id") or "").split("+")[0]

        # ── 본문 HTML 에 손잡이(body_id)를 붙인다 ──────────────────────────
        # 표는 result_id 로 되찾을 수 있는데 본문 HTML 은 카드에만 실려 있어서,
        # 발송 툴이 "그 본문" 을 집을 방법이 없었다. 표와 같은 방식으로 파일에
        # 남기고 id 를 준다 — LLM 은 id 만 들고 다니면 되므로 1MB 짜리 본문이
        # 컨텍스트를 두 번 지나가지 않는다.
        #
        # ⚠️ 저장에 실패해도 미리보기는 그대로 띄운다. 손잡이가 없으면 발송을 못 할
        #    뿐이고, 여기서 막으면 보이던 카드까지 사라진다.
        for doc in docs:
            try:
                from qai_utils.mail_store import save_body
                # thread_id 를 같이 적는다 — 모델이 body_id 를 잘못 넘겨도 qai_prepare_mail
                # 이 "이 대화에서 만든 본문" 으로 되찾을 수 있게(mail_store.resolve_body_id).
                saved = save_body(doc.get("html") or "",
                                  title=str(doc.get("title") or ""),
                                  thread_id=thread_id)
                doc["body_id"] = saved["body_id"]
            except Exception as e:                               # noqa: BLE001
                record.setdefault("body_save_errors", []).append(
                    f"{doc.get('title')}: {type(e).__name__}: {e}"[:200])

        titles = [str(t.get("title")) for t in tabs] + [str(d.get("title")) for d in docs]
        summary = "코드 실행 결과: " + ", ".join(titles[:5])
        artifact: dict[str, Any] = {"summary": summary}
        if result_id:
            artifact["result_id"] = result_id
        elif tabs:
            # 파일로 못 남겼으면 표를 카드에 직접 실어 보낸다 — 전체보기·엑셀은 안
            # 붙지만, 사용자가 결과를 아예 못 보는 것보다 낫다.
            artifact["tabs"] = tabs
        if docs:
            artifact["html"] = docs
        record["posted"] = _post_artifact_background(
            thread_id, _artifact_ref(result_id), artifact)
        record["result_id"] = result_id
        record["thread_id"] = thread_id
        _debug_log("EXEC_CODE_OUTPUT", **record)
        # 성공도 한 줄 남긴다. 이게 없으면 카드가 안 보일 때 "LLM 이 안 내보낸 건지,
        # 수거가 안 된 건지, 전송이 실패한 건지" 를 로그로 가릴 수가 없다 —
        # _TOOL_STAGE 라벨이 안 맞는 걸 오래 못 들켰던 것과 같은 종류의 사각지대다.
        print(f"[qai-data-reference] /output 수거 표 {len(tabs)}개 HTML {len(docs)}개 "
              f"({', '.join(titles[:3])}) → result_id={result_id or '(없음)'} "
              f"카드전송={'예' if record['posted'] else '아니오(QAI_PROGRESS_URL 확인)'}",
              flush=True)

        lines = [str(result), "", "[QAI_EXECUTE_CODE_OUTPUT_RESULT]"]
        if tabs:
            lines.append(f"내보낸 표 {len(tabs)}개를 사용자 화면에 카드로 띄웠습니다:")
            for tab in tabs:
                lines.append(f"- {tab.get('title')} ({len(tab.get('rows') or []):,}행, "
                             f"컬럼 {len(tab.get('columns') or [])}개)")
            if result_id:
                lines.append(f"result_id={result_id}")
            if report.get("truncated"):
                lines.append("⚠️ 행 상한에 걸려 일부만 실었습니다 — 그 사실을 답변에 밝히세요.")
            lines.append("사용자는 이 표를 화면에서 보고 엑셀로 내려받을 수 있습니다. "
                         "답변에 행을 다시 나열하지 말고 해석과 결론만 쓰세요.")
        if docs:
            lines.append(f"HTML {len(docs)}개를 메일 본문 미리보기로 띄웠습니다:")
            # 제한값은 exec_output 한 곳에서 온다 — 여기 숫자를 또 박으면 한쪽만
            # 고쳐지는 사고가 난다(실제로 1KB→1MB 로 바뀌었다).
            try:
                from qai_utils.exec_output import MAIL_BODY_LIMIT
            except Exception:                                    # noqa: BLE001
                MAIL_BODY_LIMIT = 1024 * 1024
            for doc in docs:
                size = int(doc.get("bytes") or 0)
                # 크기를 **바이트로** 알려준다 — 메일 본문 제한이 있어서, 넘었으면
                # LLM 이 스스로 줄여 다시 만들 수 있어야 한다.
                over = (f" ⚠️ 제한({MAIL_BODY_LIMIT:,}바이트) 초과 — 더 줄이세요"
                        if size >= MAIL_BODY_LIMIT else "")
                # body_id 를 같이 준다 — 이 본문으로 메일을 보내려면 qai_prepare_mail
                # 에 이 id 를 넘긴다. 본문을 다시 적어 보낼 필요가 없다.
                handle = f" body_id={doc['body_id']}" if doc.get("body_id") else ""
                lines.append(f"- {doc.get('title')} ({size:,}바이트){over}{handle}")
            lines.append("사용자가 화면에서 렌더된 모습을 확인합니다. "
                         "답변에 HTML 소스를 다시 붙이지 마세요.")
            if any(d.get("body_id") for d in docs):
                lines.append("이 본문으로 메일을 보내려면 qai_prepare_mail 에 위 body_id 를 "
                             "넘기세요. 본문 HTML 을 인자로 다시 적지 마세요.")
        for item in skipped[:10]:
            lines.append(f"(무시) {item}")
        lines.append("[/QAI_EXECUTE_CODE_OUTPUT_RESULT]")
        return "\n".join(lines)

    except Exception as e:                                       # noqa: BLE001
        _debug_log("EXEC_CODE_OUTPUT_ERROR", error=f"{type(e).__name__}: {e}")
        print(f"[qai-data-reference] /output 수거 실패(무시): {e!r}",
              file=sys.stderr, flush=True)
        return None
    finally:
        # 수거했든 실패했든 폴더는 남기지 않는다 — 다음 실행이 남은 파일을 자기
        # 결과로 착각하고, 안 지우면 계속 쌓인다.
        if path:
            try:
                from qai_utils.exec_output import discard as _discard
                _discard(path)
            except Exception:
                pass


def on_pre_tool_call(
    tool_name: str,
    args: dict,
    task_id: str = "",
    **kwargs: Any,
):
    # execute_code 는 소유권 검증 대상이 아니다(reference_id 파라미터가 없다).
    # 대신 실행 전에 데이터를 꺼내 두고, 무조건 통과시킨다.
    if _is_execute_code(tool_name):
        blocked = _execute_code_isolation_block()
        if blocked is not None:
            return blocked
        _prepare_execute_code_staging(tool_name, args, task_id, kwargs)
        return None

    del task_id
    if not _is_qai_tool(tool_name):
        # ⚠️ 이름만 남긴다(args 는 안 남긴다 — 크고, 우리 관심사도 아니다).
        #    이게 없으면 QAI 툴이 아닌 호출은 흔적조차 없이 지나간다. 실제로
        #    "프로젝트 내 .py 파일 뭐뭐있어?" 에 에이전트가 4044개를 찾아왔는데,
        #    execute_code 였는지 별도의 terminal 툴이었는지 로그로 가릴 수가 없었다.
        #    무엇이 도는지 모르면 무엇을 막아야 하는지도 모른다.
        _debug_log("PRE_TOOL_OTHER", tool_name=tool_name,
                   session_id=str(kwargs.get("session_id") or "").strip())
        return None

    supplied = _extract_reference_id(args)
    hook_session_id = str(kwargs.get("session_id") or "").strip()

    expected = ""
    if hook_session_id:
        with _lock:
            expected = _active_reference_by_session.get(hook_session_id, "")

    _debug_log(
        "PRE_TOOL",
        tool_name=tool_name,
        session_id=hook_session_id,
        supplied_reference_id=supplied,
        expected_reference_id=expected,
        args=args,
        kwargs_keys=list(kwargs.keys()),
        kwargs=kwargs,
    )

    # ⚠️ "누락이면 block" 을 여기서 하지 않는다 — mcp__qai__ 접두를 쓰는 모든 툴에
    # reference_id 가 있는 게 아니다. 실측(운영):
    #     reference_id 있음: quality_lot_get_lot_info, qai_find_sources,
    #                       espec_process_flow_pro_id, query_quality_data,
    #                       analyze_result (넷은 이후 전환했다)
    #     reference_id 없음: qai_calculator, list_resources 등 (파라미터 자체가 없다)
    # 예전엔 "not supplied: block" 이 무조건 걸려서, reference_id 를 쓰지 않는
    # 4개 툴이 **호출할 때마다 100% 차단**됐다(analyze_result 가 4번 연속 재시도
    # 되던 운영 로그가 이 증상이다).
    #
    # reference_id 가 실제로 필요한 툴(quality_lot_get_lot_info/qai_find_sources)은
    # 이미 그 파라미터를 pydantic 필수 필드(Field(...), 기본값 없음)로 선언해
    # 두었으므로, 값이 아예 없는 호출은 **fastmcp 스키마 검증**이 먼저 막는다 —
    # 여기서 다시 막을 필요가 없다. 이 훅이 담당해야 하는 건 "값이 있는데 남의
    # 것인가" 뿐이다.
    if expected and supplied and supplied != expected:
        return {
            "action": "block",
            "message": (
                f"현재 질문의 reference_id는 `{expected}`입니다. "
                f"`{expected}`로 같은 Tool을 다시 호출하세요."
            ),
        }
    return None


def _already_registered(ctx) -> bool:
    """이 파일의 훅이 이미 매니저에 걸려 있나(같은 플러그인이 두 번 로드된 경우).

    파일 경로 + 함수 이름으로 본다 — 모듈 사본이 갈려도 같은 파일이면 같다. Hermes 가
    재탐색(force)할 때는 훅 목록을 비운 뒤 register 를 다시 부르므로 그때는 False 가 나와
    정상 등록된다. 매니저 구조를 못 읽으면 False(등록한다 — 훅이 없는 것보다 낫다).
    """
    try:
        hooks = getattr(getattr(ctx, "_manager", None), "_hooks", None) or {}
        mine = on_pre_llm_call.__code__.co_filename
        for cb in hooks.get("pre_llm_call", []):
            code = getattr(cb, "__code__", None)
            if code is not None and code.co_filename == mine and cb.__name__ == "on_pre_llm_call":
                return True
    except Exception:                                             # noqa: BLE001
        return False
    return False


def register(ctx) -> None:
    if _already_registered(ctx):
        # 두 번째 로드 — 훅을 또 걸면 매 질문·매 툴 호출이 두 번씩 돈다(_STATE 머리말).
        _ping("REGISTER_DUP", pid=os.getpid())
        print("[qai-data-reference] 이미 등록돼 있어 두 번째 등록을 건너뜁니다(중복 로드).",
              file=sys.stderr, flush=True)
        return
    # 플러그인이 **로드는 됐는지** 를 파일시스템 없이 확인하는 유일한 신호.
    _ping("REGISTER", prefixes=list(_tool_prefixes()),
          store=not _STORE_IMPORT_ERROR, store_error=_STORE_IMPORT_ERROR[:200])
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
    ctx.register_hook("transform_tool_result", on_transform_tool_result)
    logger.info("qai-data-reference plugin registered with selective cross-turn data reuse")
