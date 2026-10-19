"""query_quality_data — sql_agent_graph 를 MCP 툴로 노출.

플러그인(.hermes/plugins/quality_plugin/tools.py)의 query_quality_data 를 MCP 로 옮긴 것.
로직은 동일하고, 달라지는 건 아래 두 가지다.

① 상관키(reference_id) 를 **파라미터로 받는다**
───────────────────────────────────────────────────────────────────────────────
플러그인은 게이트웨이 안에서 돌아 kwargs["session_id"] 로 세션ID를 받을 수 있었다.
MCP 툴은 **선언한 파라미터만** 받고, Hermes 는 MCP 서버로 세션 정보를 보내지 않는다
(tools/mcp_tool.py 확인 — config 의 정적 headers + protocol version 만 전송).
→ reference_id 를 명시적 파라미터로 둔다. 값 자체는 hermes_session_agent 가 아니라
   qai-data-reference 플러그인이 매 LLM 호출마다 QAI_REFERENCE_CONTEXT 로 알려준다
   (get_lot_info_mcp/espec_process_flow_pro_id 와 같은 경로).
   thread_id(카드 렌더링용)는 reference_id 에서 유도한다(`{session_id}+REF_...`).
   못 받으면 **조회를 시작하지 않고 즉시 되돌린다.** 예전엔 "없어도 조회는 되게" 관대하게
   넘겼는데, 에이전트가 여러 번 호출하다 한 번 빠뜨리면 수십 초짜리 조회가 정상 수행되고
   파일까지 저장되는데 화면엔 **카드만 조용히 사라진다**(답변 본문엔 데이터가 있어 더
   헷갈린다). 즉시 되돌리면 조회 비용 0 으로 에이전트가 값을 채워 다시 부른다.

   ④ 크로스턴 재사용 등록
   ───────────────────────────────────────────────────────────────────────────
   예전엔 카드 렌더링(post_artifact/make_ref)만 했고, 이 조회 결과는 qai_find_sources
   로 못 찾았다(reference_store 를 전혀 안 썼다) — LOT 만 되고 SQL 결과는 다음 턴에서
   재사용할 방법이 없었다. append_tool_execution 을 추가해 다른 데이터 생산 툴과
   같은 체계에 태운다. tabs 는 run_sql_agent_graph 가 돌려주지 않으므로
   load_service_tabs(result_id) 로 방금 저장한 파일을 다시 읽어 제목만 취한다
   (행 데이터는 필요 없다 — append_tool_execution 은 meta 만 기록한다).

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

from ... import _cancel
from ..._shared import make_ref, post_artifact, relay_progress, to_ref
from .._common import args_summary
from ..artifact.reference_store import append_tool_execution
from qai_utils.common import _tabs_sample, load_result_head
from qai_utils.row_cap import warning_text as row_cap_warning
from ..artifact.service_result_adapter import load_service_tabs
from ._helpers import _discard, _is_failed

# 기록명(reference_store meta)과 등록명(register 의 name=)이 반드시 같아야 한다 —
# 갈리면 find_source_refs(tool_names=[...]) 가 아무것도 못 찾는다(LOT 툴에서 실제로
# 겪은 버그). 이 툴은 등록명이 바뀐 적 없어 그대로 둔다.
TOOL_NAME = "query_quality_data"

# LLM 이 읽는 문구 — 이 툴을 고를지 판단하는 근거다(아래 함수 docstring 은 개발자용).
# ⚠️ 이 글은 **우리 UI 가 아닌 곳에서도 읽힌다.** 외부 MCP 클라이언트
#    (OpenCode·Roo 등)에는 화면도 카드도 없다. 예전에는 여기에 "표는 화면에
#    카드로 렌더된다" 고 적혀 있었고, 그걸 읽은 외부 에이전트가 사용자에게
#    "표가 화면에 떠 있습니다" 라고 답했다(실측). 화면이 없는데도.
#    → **응답에 실제로 들어 있는 것만** 적는다. 화면 얘기는 하지 않는다.
_DESCRIPTION = (
    "품질 데이터를 자연어 질문으로 조회한다 — SQL 생성·검증·실행·해석까지 한 번에 수행한다. "
    "응답에는 해석(answer), 실행된 SQL, 표 요약(summary: 컬럼·전체 행수·앞 20행), "
    "결과 손잡이(ref)가 담긴다. 전체 행이 필요하면 응답의 download_data_url 을 받거나 "
    "ref 를 analyze_result 에 넘긴다 — 같은 데이터를 다시 보려고 이 툴을 또 부르지 "
    "않는다(느리고 DB 에 부하가 간다)."
)


async def query_quality_data(
    question: Annotated[
        str, Field(description="품질 데이터에 대한 자연어 질문 "
                               "(예: '최근 3개월 SNOW 라인 불량률').")
    ],
    reference_id: Annotated[
        str,
        Field(
            description=(
                "현재 사용자 질문 단위의 QAI reference_id입니다. "
                "QAI_REFERENCE_CONTEXT에서 제공된 값을 그대로 사용하고, "
                "현재 질문의 모든 QAI Tool에 동일하게 전달합니다."
            )
        ),
    ] = "",
    supersedes: Annotated[
        Optional[str],
        Field(description="**직전 조회가 잘못돼 다시 조회하는 경우에만** 그 조회의 ref 를 "
                          "넣는다. 잘못된 결과 표가 화면에서 사라진다. "
                          "서로 다른 것을 조회하는 경우에는 넣지 않는다(둘 다 보여야 한다)."),
    ] = None,
) -> str:
    """sql_agent_graph 를 돌려 결과를 저장하고 카드 재료를 되쏜다.

    실행마다 두 키를 쓴다 — execution_key(진행상황 큐 격리, 내부용)와
    ref(화면 슬롯 키 겸 에이전트 손잡이, result_id 에서 유도).
    실패·0행이면 카드를 만들지 않는다(_helpers._is_failed).

    모듈 레벨 함수라 다른 툴이 import 해 부를 수 있다(반환은 JSON 문자열).
    그때 _cancel.cancellable 로 다시 감싸지 말 것 — 바깥 툴이 이미 감싸져 있다.
    """
    # reference_id 없이는 조회해봐야 결과가 화면에 못 뜨고 크로스턴 등록도 못 한다
    # — **돌리기 전에** 되돌린다.
    #
    # 예전엔 "없어도 조회는 되게" 관대하게 넘겼는데, 그게 실제로 사고를 냈다:
    # 에이전트가 여러 번 호출하다 한 번 이 값을 빠뜨리면, 수십 초 걸린 조회가
    # 정상 수행되고 파일까지 저장되지만 **카드만 조용히 사라진다**
    # (답변 본문엔 데이터가 들어 있어 더 헷갈린다).
    # 여기서 즉시 되돌리면 조회 비용 없이 에이전트가 값을 채워 다시 부른다.
    if not reference_id:
        return json.dumps({
            "error": "reference_id 가 필요합니다.",
            "retry": "QAI_REFERENCE_CONTEXT 의 reference_id 값을 그대로 넣어 "
                     "이 도구를 다시 호출하세요. 조회는 아직 실행되지 않았습니다.",
        }, ensure_ascii=False)
    thread_id = reference_id.split("+")[0]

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

    # 사용자가 UI 에서 고른 모델. 게이트웨이 세션에만 실려 있어 툴 호출 인자로는
    # 안 오므로 app_server 가 thread_id 로 넘겨 둔 것을 읽는다. 안 읽으면
    # run_sql_agent_graph 의 기본값이 그대로 먹어, 무엇을 고르든 SQL 은 같은
    # 모델로 돈다(qai_utils/model_handoff.py 참고).
    try:
        from qai_utils.model_handoff import get_model as _turn_model
        selected_model = _turn_model(thread_id)
    except Exception:
        selected_model = None

    try:
        # 정지 감시·중지됨 응답은 @cancellable 이 담당한다.
        # model 은 못 찾았으면 넘기지 않는다 — 호출부 기본값이 답이 된다.
        extra = {"model": selected_model} if selected_model else {}
        result = await run_sql_agent_graph(
            question, thread_id=thread_id, progress_key=execution_key, **extra
        )
    except Exception as e:
        return json.dumps({"error": str(e), "reference_id": reference_id}, ensure_ascii=False)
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
    # 행 수 상한에 걸려 앞부분만 받은 결과(qai_utils/row_cap.py) — 카드 제목과 응답에 드러낸다.
    capped = profile.get("row_capped")
    if capped and not failed:
        title = f"{title} (상위 {int(capped):,}행)"

    # 다시 조회한 것이면 잘못된 시도의 카드를 먼저 걷어낸다.
    # (이번 조회의 성공 여부와 무관하게 — 앞의 결과는 어차피 버려진 것이다.)
    superseded = to_ref(supersedes)
    if superseded and superseded != ref:
        _discard(thread_id, superseded)

    # 카드 재료를 UI 로 되쏜다(LLM 에게 줄 값이 아니라 화면용).
    # ref 가 슬롯 키 — 한 턴에 여러 번 불려도 카드가 각각 뜬다.
    # 실패한 조회는 카드를 만들지 않는다 — 사용자가 답으로 오해한다.
    meta = None
    tabs = None          # 성공 경로에서 채운다 — 아래 summary 에 쓴다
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
        if capped:
            # 잘렸으면 답변 위에 안내 띠 — LLM 이 답변에 쓰든 말든 화면에는 항상 보인다.
            from ..._shared import post_row_cap_notice
            await post_row_cap_notice(thread_id, int(capped), TOOL_NAME)

        # 크로스턴 재사용 등록 — 이 결과를 이후 질문에서 qai_find_sources 로 찾을 수
        # 있게 한다. run_sql_agent_graph 는 tabs 를 돌려주지 않으므로 방금 저장한
        # 파일을 다시 읽어 제목만 취한다(행 데이터는 meta 기록에 필요 없다).
        try:
            # 앞부분 파일만 읽는다 — 제목·컬럼·앞 20행·전체 행수면 충분하다. 전체 파일을
            # 다시 파싱하면 그동안 GIL 이 잡혀 서버 전체가 멈춘다(qai_utils.common 참고).
            tabs = await asyncio.to_thread(load_result_head, result_id)
            if tabs is None:
                tabs = await load_service_tabs(result_id)
            meta = await append_tool_execution(
                reference_id=reference_id,
                tool_name=TOOL_NAME,
                result_id=result_id,
                tabs=tabs,
                input_summary=args_summary({"question": question}),
                output_meanings={title: f"'{question}' 에 대한 조회 결과"},
            )
        except Exception as e:
            # 카드는 이미 떴다 — 크로스턴 등록 실패로 답변 자체를 막을 이유는 없다.
            print(f"[MCP][sql] 크로스턴 등록 실패(무시) result_id={result_id!r}: {e!r}",
                  flush=True)
    else:
        # 카드가 안 뜨는 이유를 로그로 남긴다 — "파일은 있는데 화면엔 없다" 를
        # 추측으로 쫓지 않게. (표 없음 / 하드 실패 중 어느 쪽인지 여기서 갈린다)
        print(f"[MCP][sql] 카드 생략 result_id={result_id!r} "
              f"reason={result.get('termination_reason')!r} error={result.get('error')!r}",
              flush=True)

    out = {
        "reference_id": reference_id,
        # 다른 툴과 같은 키·같은 문구(공통 래퍼가 붙이는 것과 동일) — 맨 앞에 둔다.
        **({"row_cap_warning": row_cap_warning(int(capped))} if capped else {}),
        "answer": result.get("final_answer"),
        "final_sql": result.get("final_sql"),
        "termination_reason": result.get("termination_reason"),
        "error": result.get("error"),
    }
    if meta is not None:
        # outputs[].data_ref: qai_find_sources/source_refs 로 다음 턴에 이 결과를
        # 다시 집어가는 손잡이(reference_store 체계). ref 는 analyze_result 용
        # 손잡이(_shared 체계) — 둘은 다른 체계라 값이 다르다.
        out["outputs"] = meta["outputs"]
    if not failed:
        # ref/title/rows 는 **카드가 뜬 결과에만** 붙인다.
        # 실패한 조회의 ref 를 주면 에이전트가 analyze_result 나 supersedes 에
        # 그 값을 넣게 되는데, 가리킬 카드도 쓸 만한 표도 없다.
        # 결과가 여러 개일 때 어느 것인지 고르는 근거이기도 하다(title/rows).
        out.update({"ref": ref, "title": title, "rows": rows, "result_id": result_id})
        # 표 샘플을 싣는다 — **다른 툴과 같은 모양**이다(_tabs_sample: 컬럼 이름,
        # row_count, 앞 20행, 잘렸으면 경고까지).
        #
        # 이 툴만 이게 없었다. 우리 화면에는 표가 카드로 따로 뜨니 아쉬울 게 없지만,
        # 외부 MCP 클라이언트에는 카드가 없어서 **조회 결과를 한 줄도 못 봤다** —
        # 링크만 받고 내용을 몰라 요약도 연계도 못 하는 상태가 여기서 나왔다.
        if tabs:
            out["summary"] = _tabs_sample(tabs, 20)
    return json.dumps(out, ensure_ascii=False, default=str)


def register(server) -> None:
    server.tool(
        _cancel.cancellable(query_quality_data),   # 정지 지원(등록 전에 감싼다)
        name=TOOL_NAME,
        tags={"sql", "quality"},
        description=_DESCRIPTION,
    )
