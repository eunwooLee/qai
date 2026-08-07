"""SQL 파이프라인 툴 — sql_agent_graph 를 MCP 툴로 노출.

플러그인(.hermes/plugins/quality_plugin/tools.py)의 query_quality_data 를 MCP 로 옮긴 것.
로직은 동일하고, 달라지는 건 아래 두 가지다.

① 상관키(thread_id) 를 **파라미터로 받는다**
───────────────────────────────────────────────────────────────────────────────
플러그인은 게이트웨이 안에서 돌아 kwargs["session_id"] 로 세션ID를 받을 수 있었다.
MCP 툴은 **선언한 파라미터만** 받고, Hermes 는 MCP 서버로 세션 정보를 보내지 않는다
(tools/mcp_tool.py 확인 — config 의 정적 headers + protocol version 만 전송).
→ thread_id 를 명시적 파라미터로 두고, 에이전트가 채우도록 system_message 에서 안내한다
   (hermes_session_agent 가 매 턴 현재 thread_id 를 알려준다).
   못 받으면 **조회를 시작하지 않고 즉시 되돌린다.** 예전엔 "없어도 조회는 되게" 관대하게
   넘겼는데, 에이전트가 여러 번 호출하다 한 번 빠뜨리면 수십 초짜리 조회가 정상 수행되고
   파일까지 저장되는데 화면엔 **카드만 조용히 사라진다**(답변 본문엔 데이터가 있어 더
   헷갈린다). 즉시 되돌리면 조회 비용 0 으로 에이전트가 값을 채워 다시 부른다.

② 취소(정지)는 같은 프로세스라 훨씬 단순하다
───────────────────────────────────────────────────────────────────────────────
정지 요청을 받는 app_server(/api/threads/{id}/cancel)와 이 툴이 **같은 프로세스**이므로,
_cancel 모듈의 이벤트 하나로 끝난다(게이트웨이 몽키패치·정지 API·HTTP 왕복 불필요).
그래프를 task 로 돌리고 워처가 신호를 감시하다 cancel() 한다.

취소는 협조적이다 — 그래프가 다음 await(노드 사이/LLM/SQL 대기)에 닿아야 끊긴다.
이미 실행 중인 DB 쿼리 자체는 스레드라 즉시 못 죽이지만, 다음 노드로는 안 넘어간다.

③ 한 턴에 여러 번 불릴 수 있다
───────────────────────────────────────────────────────────────────────────────
에이전트가 질문 하나에 이 툴을 두세 번 부르는 게 정상이다(서로 다른 조회).
그래서 실행마다 두 개의 키를 쓴다:

  execution_key  내부용. 진행상황 큐를 실행별로 갈라 서로 안 섞이게 한다(화면 표시용).
  ref            에이전트/화면용 8자리 핸들. result_id 에서 유도한다.
                 결과 카드의 슬롯 키이자, analyze_result 에 넘기는 인자다.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Annotated, Optional

from pydantic import Field

from .. import _cancel
from .._shared import make_ref, post_artifact, relay_progress, to_ref

# 카드를 만들면 안 되는 종료 사유. 결과 파일은 있어도 내용이 쓸모없다.
_FAILED_REASONS = {"timeout", "max_trial_limit_reached"}


def _has_table(result_id: str) -> bool:
    """저장된 결과에 실제로 표가 들어 있는가.

    화면 렌더를 결정하는 **바로 그 값**을 본다 — save_result 가 남긴 tabs.
    조회가 0행이면 _to_tabs_sync 가 빈 DataFrame 을 건너뛰어 tabs 가 [] 가 되고,
    TablesCard 는 아무것도 안 그린다. 그때 SqlCard 만 남아 '표 없는 쿼리 카드'가 뜬다.

    data_profile 로 판정하지 않는 이유: 그래프 상태를 거쳐 오는 값이라 최종 결과까지
    제대로 실려 온다는 보장이 없다(실측에서 정상 결과도 exists=False 로 와서
    카드가 전부 사라졌다). 파일은 우리가 방금 쓴 것이라 거짓말하지 않는다.

    대형 조회 결과는 수백 MB 라 여기서 파싱하면 그게 더 큰 문제다 →
    **작은 파일만 읽는다**. 빈 결과는 {"tabs": []} 수준이라 항상 이 안에 든다.
    """
    try:
        from qai_utils.common import RESULT_DIR
        path = RESULT_DIR / f"{result_id}.json"
        if not path.exists():
            return False
        if path.stat().st_size > 4096:
            return True          # 이 크기면 표가 확실히 있다 — 열어볼 필요 없다
        return bool(json.loads(path.read_text(encoding="utf-8")).get("tabs"))
    except Exception:
        return True              # 판단 불가 → 카드를 띄운다(정상 결과를 잃는 쪽이 더 나쁘다)


def _is_failed(result: dict) -> bool:
    """카드를 띄우면 안 되는 결과인가.

    ① 하드 실패 — error / timeout / max_trial / result_id 없음.
    ② 표가 없는 결과 — 그래프는 정상 종료했는데 조회 결과가 0행인 경우.
       error 도 없고 termination_reason 도 실패 값이 아니라 ① 로는 안 걸린다.
       실사용에서 제일 자주 보이는 케이스이고, 에이전트가 이어서 재조회하면
       그 껍데기가 성공한 표 옆에 나란히 남는다.
    """
    if bool(result.get("error")) or not result.get("result_id"):
        return True
    if (result.get("termination_reason") or "") in _FAILED_REASONS:
        return True
    return not _has_table(result["result_id"])


def _discard(thread_id: str, ref: str) -> None:
    """버려진 시도의 카드와 결과 파일을 치운다(현재 턴의 것만)."""
    try:
        from hermes_bridge.fine_progress import drop_artifact
        removed = drop_artifact(thread_id, ref)
    except Exception as e:
        print(f"[MCP][sql] 카드 회수 실패(무시) ref={ref}: {e!r}", flush=True)
        return
    if not removed:
        # 현재 턴에 없던 슬롯 — 저장된 답변의 것일 수 있어 건드리지 않는다.
        print(f"[MCP][sql] supersedes={ref} — 현재 턴에 없는 슬롯이라 무시", flush=True)
        return
    print(f"[MCP][sql] 카드 회수 ref={ref} (재조회로 대체됨)", flush=True)
    rid = removed.get("result_id")
    if not rid:
        return
    try:
        from qai_utils.common import RESULT_DIR
        # rid 는 우리가 만든 값이지만, 경로 조작 여지를 남기지 않는다.
        if "/" not in rid and "\\" not in rid and ".." not in rid:
            (RESULT_DIR / f"{rid}.json").unlink(missing_ok=True)
    except Exception as e:
        # 파일이 잠겨 있으면(Windows) 지워지지 않는다 — 카드는 이미 걷혔으니 치명적이진
        # 않지만, "파일은 있는데 카드가 없다" 를 디버깅할 때 이 로그가 결정적이다.
        print(f"[MCP][sql] 버려진 결과 파일 삭제 실패 {rid}: {e!r}", flush=True)


def register(server) -> None:
    @server.tool(tags={"sql", "quality"})
    @_cancel.cancellable          # 정지 지원(@server.tool 안쪽에 둔다)
    async def query_quality_data(
        question: Annotated[
            str, Field(description="품질 데이터에 대한 자연어 질문 "
                                   "(예: '최근 3개월 SNOW 라인 불량률').")
        ],
        thread_id: Annotated[
            Optional[str],
            Field(description="현재 대화 ID. 시스템 프롬프트에서 안내된 값을 그대로 넣는다. "
                              "이 값이 있어야 진행상황과 결과 표가 화면에 표시된다."),
        ] = None,
        supersedes: Annotated[
            Optional[str],
            Field(description="**직전 조회가 잘못돼 다시 조회하는 경우에만** 그 조회의 ref 를 "
                              "넣는다. 잘못된 결과 표가 화면에서 사라진다. "
                              "서로 다른 것을 조회하는 경우에는 넣지 않는다(둘 다 보여야 한다)."),
        ] = None,
    ) -> str:
        """품질 데이터를 자연어 질문으로 조회한다(SQL 생성·검증·실행·해석까지 수행).

        표/SQL 은 화면에 별도로 렌더되므로, 반환값에는 요약과 상관 id 만 담는다.
        반환값의 `ref`(8자리) 는 이 조회 결과의 손잡이다 — 결과를 더 파고들 때
        analyze_result(ref=...) 로 **그대로** 넘긴다.
        """
        # thread_id 없이는 조회해봐야 결과가 화면에 못 뜬다 — **돌리기 전에** 되돌린다.
        #
        # 예전엔 "없어도 조회는 되게" 관대하게 넘겼는데, 그게 실제로 사고를 냈다:
        # 에이전트가 여러 번 호출하다 한 번 이 값을 빠뜨리면, 수십 초 걸린 조회가
        # 정상 수행되고 파일까지 저장되지만 **카드만 조용히 사라진다**
        # (답변 본문엔 데이터가 들어 있어 더 헷갈린다).
        # 여기서 즉시 되돌리면 조회 비용 없이 에이전트가 값을 채워 다시 부른다.
        if not thread_id:
            return json.dumps({
                "error": "thread_id 가 필요합니다.",
                "retry": "시스템 프롬프트의 '현재 대화 ID' 값을 thread_id 에 그대로 "
                         "넣어 이 도구를 다시 호출하세요. 조회는 아직 실행되지 않았습니다.",
            }, ensure_ascii=False)

        # 무거운 모듈이라 호출 시점에 import 한다(서버 기동을 느리게 하지 않는다).
        from sql_agent_graph import run_sql_agent_graph

        # 실행별 진행상황 큐 키. 같은 대화에서 이 툴이 병렬로 두 번 돌아도
        # 진행 표시가 섞이거나 서로의 큐를 닫지 않게 한다.
        execution_key = f"{thread_id}__{uuid.uuid4().hex[:8]}"

        stop_event = None
        drainer = None
        try:
            from sql_agent_graph import get_progress_queue
            queue = get_progress_queue(execution_key)   # 그래프와 공유(idempotent)
            stop_event = asyncio.Event()
            # 큐는 실행별(execution_key), 화면 전달은 대화별(thread_id).
            drainer = asyncio.create_task(relay_progress(thread_id, queue, stop_event))
        except Exception:
            drainer = None  # 진행표시 없이도 조회는 계속한다

        try:
            # 정지 감시·중지됨 응답은 @cancellable 이 담당한다.
            result = await run_sql_agent_graph(
                question, thread_id=thread_id, progress_key=execution_key
            )
        except Exception as e:
            return json.dumps({"error": str(e), "thread_id": thread_id}, ensure_ascii=False)
        finally:
            # 정지로 취소돼도 이 정리는 돌아야 진행표시 중계가 안 샌다.
            if stop_event is not None:
                stop_event.set()
            if drainer is not None:
                try:
                    await asyncio.wait_for(drainer, timeout=2)
                except Exception:
                    drainer.cancel()

        result_id = result.get("result_id")
        ref = make_ref(result_id)
        title = (result.get("title") or "").strip() or question[:60]
        profile = result.get("data_profile") or {}
        rows = profile.get("row_count")
        failed = _is_failed(result)

        # 다시 조회한 것이면 잘못된 시도의 카드를 먼저 걷어낸다.
        # (이번 조회의 성공 여부와 무관하게 — 앞의 결과는 어차피 버려진 것이다.)
        superseded = to_ref(supersedes)
        if superseded and superseded != ref:
            _discard(thread_id, superseded)

        # 카드 재료를 UI 로 되쏜다(LLM 에게 줄 값이 아니라 화면용).
        # ref 가 슬롯 키 — 한 턴에 여러 번 불려도 카드가 각각 뜬다.
        # 실패한 조회는 카드를 만들지 않는다 — 사용자가 답으로 오해한다.
        if not failed:
            await post_artifact(thread_id, ref, {
                "sql": result.get("final_sql"),
                "result_id": result_id,
                "keywords": result.get("keywords"),
                "log_file_path": str(result.get("log_file_path") or ""),
                "title": title,
                "rows": rows,
            })
            print(f"[MCP][sql] 카드 등록 ref={ref} rows={rows} title={title[:30]!r}", flush=True)
        else:
            # 카드가 안 뜨는 이유를 로그로 남긴다 — "파일은 있는데 화면엔 없다" 를
            # 추측으로 쫓지 않게. (표 없음 / 하드 실패 중 어느 쪽인지 여기서 갈린다)
            print(f"[MCP][sql] 카드 생략 result_id={result_id!r} "
                  f"reason={result.get('termination_reason')!r} error={result.get('error')!r}",
                  flush=True)

        out = {
            "thread_id": thread_id,
            "answer": result.get("final_answer"),
            "final_sql": result.get("final_sql"),
            "termination_reason": result.get("termination_reason"),
            "error": result.get("error"),
        }
        if not failed:
            # ref/title/rows 는 **카드가 뜬 결과에만** 붙인다.
            # 실패한 조회의 ref 를 주면 에이전트가 analyze_result 나 supersedes 에
            # 그 값을 넣게 되는데, 가리킬 카드도 쓸 만한 표도 없다.
            # 결과가 여러 개일 때 어느 것인지 고르는 근거이기도 하다(title/rows).
            out.update({"ref": ref, "title": title, "rows": rows, "result_id": result_id})
        return json.dumps(out, ensure_ascii=False, default=str)
