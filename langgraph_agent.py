from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from typing import Annotated, Any, AsyncGenerator, List, Optional
from dotenv import load_dotenv
from datetime import datetime, timedelta, timezone
from pathlib import Path
from decimal import Decimal

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition
from typing_extensions import TypedDict

# ── 파일 의존 임포트 ─────────────────────────────────
from langchain_openai import ChatOpenAI
import pandas as pd
import yaml
from config import API_BASE_URL, CREDENTIAL_KEY, LLM_MODEL, SEND_SYSTEM_NAME
from tools.calculator import calculator
from tools.get_lot_info import get_lot_info
from tools.audit_alarm_tool import audit_alarm_tool
from tools.cpk_ppk_calculation import calculate_cpk_ppk_tool
from tools.spc_grade_item import get_spc_grade_item_tool
from tools.spc_integrated_setting import get_spc_integrated_setting_tool
from tools.execute_bigdataquery import execute_bigdataquery_tool
from utils.csv_history import csv_manager
from utils.rag_api_utils import APIHubEmbeddings, Config, search_ragaas_docs
from sql_agent_graph import run_sql_agent_graph, get_progress_queue
from utils.json_encoder import SafeEncoder as _SafeEncoder
from utils.common import save_result as _save_result
from utils.llm_diag import llm_timing_handler
from utils.domain_context import common_context, capabilities, apply_grounding, domain_overview
from utils.result_analyzer import analyze_result
# ── 설정 ──────────────────────────────────────────────────────────────────────

NODE_LABELS = {
    "recall_router": ("psychology",    "질문 분석 중"),
    "route":         ("alt_route",     "라우팅 중"),
    "csv_selector":  ("table_chart",   "이전 결과 탐색 중"),
    "tool":          ("build",         "Tool 실행 중"),
    "sql":           ("database",      "데이터 조회 중"),
    "rag":           ("auto_stories",  "문서 검색 중"),
    "normal":        ("chat",          "답변 생성 중"),
    "multi_agent":   ("account_tree",  "다중 에이전트 실행 중"),
    "aggregator":    ("merge",         "결과 통합 중"),
    "composer":      ("edit_note",     "답변 정리 중"),
    "clarify":       ("help",          "확인 중"),
    "agent":         ("psychology",    "LLM 추론 중"),
    "tools":         ("handyman",      "도구 실행 중"),
    # SQL Agent 내부 노드 (asyncio.Queue로 흘려들어오는 progress 이벤트)
    "keyword_collector":   ("key",           "키워드 추출 중"),
    "selector":            ("table_view",    "테이블 선정 중"),
    "table_validator":     ("fact_check",    "테이블 검증 중"),
    "selector_retry_all":  ("replay",        "테이블 재탐색 중"),
    "column_selector":     ("view_column",   "컬럼 선정 중"),
    "generator":           ("code",          "SQL 생성 중"),
    "validator":           ("rule",          "SQL 검증 중"),
    "patcher":             ("build_circle",  "SQL 수정 중"),
    "executor":            ("play_circle",   "빅데이터쿼리 실행 중"),
    "result_evaluator":    ("fact_check",    "결과 평가 중"),
    "concluder":           ("summarize",     "결과 정리 중"),
}

# 개별 tool 노드(ToolNode) 실행 중 어떤 tool이 호출됐는지 보여주기 위한 라벨
TOOL_LABELS: dict[str, tuple[str, str]] = {
    "calculator":                    ("calculate",     "계산 중"),
    "get_lot_info":                  ("inventory",     "Lot 정보 조회 중"),
    "calculate_cpk_ppk_tool":        ("query_stats",    "CPK/PPK 계산 중"),
    "audit_alarm_tool":              ("warning",       "설비 알람 조회 중"),
    "get_spc_grade_item_tool":       ("grade",         "SPC GRADE 항목 조회 중"),
    "get_spc_integrated_setting_tool": ("settings",     "SPC 통합 기준정보 조회 중"),
    "execute_bigdataquery_tool":     ("database",      "SQL 실행 중"),
}

# ── State ─────────────────────────────────────────────────────────────────────

class State(TypedDict, total=False):
    question:            str
    route:               str
    sql:                 str
    answer:              str
    sql_error:           str
    payload:             dict
    t0:                  float
    model:               str
    messages:            Annotated[list[BaseMessage], add_messages]
    skill:               Optional[List[str]]
    schema_context:      Optional[str]
    use_previous_result: bool | None
    recall_route:        Optional[str]
    clarify_question:    Optional[str]
    selected_csv_paths:  Optional[List[str]]
    thread_id:           str | None
    tool_calls:          Optional[list]



# ── OpenAI LLM 설정 ──────────────────────────────────────────
load_dotenv()

os.environ['OPENAI_API_KEY'] = 'api_key'
RAG_API_KEY = os.getenv("RAG_API_KEY")
CREDENTIAL_KEY = os.getenv("CREDENTIAL_KEY")
DEFAULT_MODEL = os.getenv("DEFAULT_MODEL")

def _get_llm(model: str):

    if model == 'GaussO4.1' :
        API_BASE_URL = os.getenv("API_BASE_URL_GAUSSO4.1")
        LLM_MODEL =  os.getenv("LLM_MODEL_GAUSSO4.1")

    else :
        API_BASE_URL = os.getenv("API_BASE_URL_GPT_OSS")
        LLM_MODEL =  os.getenv("LLM_MODEL_GPT_OSS")

    USER_ID = os.getenv('USER_ID')
    SEND_SYSTEM_NAME = os.getenv('SEND_SYSTEM_NAME')

    llm = ChatOpenAI(
        base_url=API_BASE_URL,
        model=LLM_MODEL,
        max_retries=int(os.getenv("LLM_MAX_RETRIES", "5")),  # 게이트웨이 504 등 일시 오류 재시도
        callbacks=[llm_timing_handler],  # LLM 호출 소요시간 진단 로깅
        default_headers={"x-dep-ticket": CREDENTIAL_KEY or "",
                        'Send-System-Name': SEND_SYSTEM_NAME or "",  # 전달받은 Send-System-Name
                        "User-Id": USER_ID or "",
                        "User-Type": USER_ID or "",  # 유저 AD ID
                        "Prompt-Msg-Id": str(uuid.uuid4()),
                        "Completion-Msg-Id": str(uuid.uuid4()),
                        }
    )
    return llm

router_llm = _get_llm(DEFAULT_MODEL).with_config(temperature=0)


# config = Config()
# embeddings = APIHubEmbeddings(
#     api_url=os.getenv('EMBEDDING_URL'),
#     api_token=os.getenv('X_DEP_TICKET'),  # 필요 없으면 None
# )

# ── 공통 유틸 ─────────────────────────────────────────────────────────────────

RESULT_DIR = Path(__file__).resolve().parent / "qai_result"
RESULT_DIR.mkdir(exist_ok=True)


def _col_label(field: str) -> str:
    return " ".join(w.capitalize() for w in field.replace("_", " ").split())


def _record_result_history(
    result_id: str,
    thread_id: str,
    *,
    description: str = "",
    sql: str = "",
    table_name: str = "",
    question: str = "",
    answer: str = "",
    tabs_summary: list | None = None,
    max_count: int = 10,
) -> None:
    if not (result_id and thread_id):
        return
    result_file = str(RESULT_DIR / f"{result_id}.json")
    csv_manager.add_record(
        file_path=result_file,
        sql=sql,
        description=description,
        table_name=table_name,
        question=question,
        answer=answer,
        thread_id=thread_id,
        tabs_summary=tabs_summary,
    )
    csv_manager.trim_history(thread_id=thread_id, max_count=max_count)

# ── 1. Tool Agent ──────────────────────────────────────────────────
_tool_list = [calculator, get_lot_info, calculate_cpk_ppk_tool, audit_alarm_tool, get_spc_grade_item_tool, get_spc_integrated_setting_tool, execute_bigdataquery_tool]
_tool_node  = ToolNode(_tool_list)

SYSTEM_PROMPT_TOOL = (
    "너는 한국어로만 대답하는 최고의 Tool Agent다. "
    "사용자 요청에 맞는 Tool을 골라 사용하고, 항상 정확하고 자신감 있게 한국어로 답변한다."
    "과거 데이터가 있다면 과거 데이터를 tool의 input으로 사용하는 걸 적극 고려한다."
)


async def tool_agent(state: State) -> dict:

    messages = list(state["messages"])
    if not any(isinstance(m, SystemMessage) for m in messages):
        # 그라운딩은 앞단(recall_router)이 질문에 이미 반영하므로 specialist엔 넣지 않는다.
        # 단, 도메인 배경지식은 "이전 데이터에서 공법 값을 뽑아 tool에 넣기" 류에 필요해 함께 준다.
        _sys_tool = SYSTEM_PROMPT_TOOL
        _dom = domain_overview()
        if _dom:
            _sys_tool += "\n\n" + _dom
        messages.insert(0, SystemMessage(content=_sys_tool))

    # 이전 결과 컨텍스트 주입 (최초 LLM 호출 전, tool 루프 중간이 아닐 때만)
    use_previous       = state.get("use_previous_result", False)
    selected_csv_paths = state.get("selected_csv_paths", [])
    has_tool_calls_pending = any(isinstance(m, ToolMessage) for m in messages)

    print('status : ',use_previous,selected_csv_paths,has_tool_calls_pending)
    if use_previous and selected_csv_paths and not has_tool_calls_pending:
        # 결과 JSON 파일 읽기(동기)라 크면 루프를 막으므로 스레드로 offload.
        ctx = await asyncio.to_thread(csv_manager.load_context_for_prompt, selected_csv_paths, 10)
        print('ctx : ',ctx)
        if ctx:
            for i in range(len(messages) - 1, -1, -1):
                if isinstance(messages[i], HumanMessage):
                    messages[i] = HumanMessage(
                        content=f"{messages[i].content}\n\n[이전 관련 쿼리 결과 참고]\n{ctx}"
                    )
                    break


    # [방어 캡] 일부 tool이 결과 데이터를 통째로 ToolMessage에 담아 리턴하면(수십만 자)
    # 다음 LLM 호출이 컨텍스트 한계를 넘어 죽는다. 실제 데이터는 파일/표(result_id)로 가므로
    # LLM엔 요약만 있으면 된다 → 거대한 ToolMessage는 잘라서 넣는다.
    _TOOLMSG_CAP = 8000
    _capped_msgs = []
    for _m in messages:
        _c = _m.content
        if isinstance(_m, ToolMessage) and isinstance(_c, str) and len(_c) > _TOOLMSG_CAP:
            _new = ToolMessage(
                content=(_c[:_TOOLMSG_CAP]
                         + f"\n…(툴 결과가 커서 {len(_c) - _TOOLMSG_CAP}자 생략. 전체 데이터는 result_id/표를 참조)"),
                tool_call_id=getattr(_m, "tool_call_id", ""),
                name=getattr(_m, "name", None),
            )
            print(f"[LLMSIZE][cap] ToolMessage {len(_c)} → {_TOOLMSG_CAP}자로 잘림")
            _capped_msgs.append(_new)
        else:
            _capped_msgs.append(_m)
    messages = _capped_msgs

    # [LLMSIZE] 각 메시지 크기(문자수)를 찍어 어느 메시지가 컨텍스트를 폭발시키는지 진단.
    try:
        _sizes = []
        for _m in messages:
            _c = _m.content
            _len = len(_c) if isinstance(_c, str) else len(str(_c))
            _kwlen = len(str(getattr(_m, "additional_kwargs", "") or ""))  # tool_calls args 등
            _sizes.append(f"{type(_m).__name__}={_len}" + (f"(+kw{_kwlen})" if _kwlen > 200 else ""))
        _total = sum(len(_m.content) if isinstance(_m.content, str) else len(str(_m.content)) for _m in messages)
        print(f"[LLMSIZE][tool_agent] total_chars={_total} | " + " ".join(_sizes))
    except Exception as _e:
        print(f"[LLMSIZE][tool_agent] 측정 오류: {_e}")

    llm_tool = _get_llm(state.get("model", "")).bind_tools(_tool_list)
    response = await llm_tool.ainvoke(messages)
    if getattr(response, "tool_calls", None):
        return {"messages": [response]}
    elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
    answer  = response.content

    # tool이 이미 파일 저장 후 result_id를 ToolMessage에 담아 전달
    result_id  = None
    tool_names = []
    tabs_summary = []
    for m in state["messages"]:
        if isinstance(m, ToolMessage):
            if m.name:
                tool_names.append(m.name)
            try:
                data = json.loads(m.content)
                if isinstance(data, dict):
                    if data.get("result_id"):
                        result_id = data["result_id"]
                    if data.get("summary"):
                        tabs_summary.extend(data["summary"])
            except (json.JSONDecodeError, TypeError):
                pass

    thread_id   = state.get("thread_id")
    human_msgs  = [m for m in state["messages"] if isinstance(m, HumanMessage)]
    question    = human_msgs[-1].content if human_msgs else ""
    description = ", ".join(tool_names) if tool_names else "Tool 조회 결과"

    _record_result_history(
        result_id, thread_id,
        description=description or "Tool 조회 결과",
        question=question,
        answer=answer,
        tabs_summary=tabs_summary,
    )

    raw_data = None
    if hasattr(response, 'additional_kwargs') and 'tool_calls' in response.additional_kwargs:
        tool_results = response.additional_kwargs.get('tool_calls', [])
        for tool_result in tool_results:
            if tool_result.get('name') == 'calculate_cpk_ppk_tool':
                # Handle CPK/PPK tool output
                result_data = tool_result.get('result', {})
                if isinstance(result_data, dict):
                    raw_data = result_data.get('raw_data')

    payload = {
        "status":   {"label": "Q:AI · Tool", "detail": f"Tool 활용 응답 · {elapsed}s", "latency_ms": elapsed, "model": state.get("model", "")},
        "insights": [answer],
        "cpk_ppk_raw_data": raw_data.to_dict(orient='records') if raw_data is not None and not raw_data.empty else None,
    }

    if result_id:
        payload["result_id"] = result_id
    print('resultid',result_id)

    return {"messages": [response], "answer": answer, "payload": payload}

tool_graph = StateGraph(State)
tool_graph.add_node("agent", tool_agent)
tool_graph.add_node("tools", _tool_node)
tool_graph.set_entry_point("agent")
tool_graph.add_conditional_edges("agent", tools_condition)
tool_graph.add_edge("tools", "agent")
tool_app = tool_graph.compile()

# ── 2. SQL Agent (Mock 데이터) ─────────────────────────────────────────────────

async def sql_agent_wrapper(state):
    """
    Wrapper to integrate sql_agent_node with existing state format.
    This function calls the new SQL agent node and formats the output.
    """
    ts = time.strftime('%H:%M:%S')
    print(f'[{ts}] [sql_agent_wrapper] === SQL Agent 시작 ===')

    question = state["messages"][-1].content
    print(f'[{ts}] [sql_agent_wrapper] 질문: {question[:100]}...')

    selected_csv_paths = state.get("selected_csv_paths", [])
    use_previous = state.get("use_previous_result", False)
    print(f'[{ts}] [sql_agent] 지난 데이터 사용 여부: {use_previous}')

    if use_previous and selected_csv_paths:
        # 결과 JSON 파일 읽기(동기)라 크면 루프를 막으므로 스레드로 offload.
        ctx = await asyncio.to_thread(csv_manager.load_context_for_prompt, selected_csv_paths, 10)
        if ctx:
            print(f'[{ts}] [sql_agent_wrapper] 이전 결과 컨텍스트 로드: {len(selected_csv_paths)}개 파일')
            # question에 컨텍스트를 붙여서 SQL Agent에 전달
            question = (
                f"{question}\n\n"
                f"[이전 관련 쿼리 결과 참고]\n{ctx}"
            )

    # Call the SQL agent node
    model = state.get("model","GPT-OSS")
    thread_id = state.get("thread_id")
    selected_csv_paths = state.get("selected_csv_paths")
    result = await run_sql_agent_graph(question, model=model, thread_id=thread_id, selected_csv_paths=selected_csv_paths)
    elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
    ### result = sql_agent_node({"question": question})
    print(f'[{ts}] [sql_agent_wrapper] Call SQL Agent: {result.get("final_answer","")}...')

    # Extract results
    ### CHANGE POINT : ADDED
    final_sql = result.get("final_sql", "")
    # final_answer는 보통 {"answer","caveats",...} dict지만, SQL 그래프가 concluder 없이
    # 종료(route=stop 등)하면 None일 수 있다 → None/비-dict 방어 (아래서 [...] 접근 크래시 방지).
    final_answer = result.get("final_answer") or {}
    if not isinstance(final_answer, dict):
        final_answer = {"answer": str(final_answer)}
    title = result.get("title", "")
    log_file_path = result.get("log_file_path", "")
    conclude_reason = result.get("conclude_reason", "")
    keywords = result.get("keywords", {})

    print(f'[{ts}] [sql_agent_wrapper] Call SQL Agent({log_file_path})\n{title}\n{final_answer}\n{final_sql}\n{conclude_reason}...) :')

    if conclude_reason in ["time_limit_exceeded"]:
        final_answer['answer'] = '[Generation Interrupted(time limit reached): SQL이 완전하지 않을 수 있음. 주의 필요]\n' + final_answer.get('answer', '')
    elif conclude_reason in ["max_trial_exceeded"]:
        final_answer['answer'] = '[Generation Interrupted(trial threshold reached): SQL이 완전하지 않을 수 있음. 주의 필요]\n' + final_answer.get('answer', '')

    result_id = result.get("result_id", "")

    selected_tables = result.get("selected_tables", [])
    error = result.get("error")

    print(f'[{ts}] [sql_agent_wrapper] Return qai_result path: {result_id}')

    if error:
        print(f'[{ts}] [sql_agent_wrapper] 오류 발생: {error}')
        print(result.get("traceback",""))
        # 에러 메시지 생성
        error_answer = f"""[Generation Interrupted: SQL이 완전하지 않을 수 있음. 주의 필요]

**에러 발생:**
{error}

**미완성 SQL:**

```sql
{final_sql}
```

미완성 SQL을 제공합니다. 수정하여 사용하세요."""
        return {
            "messages": [AIMessage(content=error_answer)],
            "answer":   error_answer,
            "sql":      final_sql,
            "payload":  {
                "status":       {"label": "Q:AI · SQL Error", "detail": f"SQL 생성 중 오류 발생 · {elapsed}s", "latency_ms": elapsed, "model": model},
                "insights":     [error_answer],
                "sql":          final_sql,
                "table":        None,
                "log_file_path": str(log_file_path),
            },
        }

    print(f'[{ts}] [sql_agent_wrapper] SQL 생성 완료')
    print(f'[{ts}] [sql_agent_wrapper] 선택된 테이블: {selected_tables}')


    last_sql_summary = (
        (final_answer.get('answer', '') or '')
        + '\n\n[Keywords]\n' + str(keywords)
        + '\n\n[Risk point] ' + '\n*'.join(final_answer.get('caveats', []) or [])
    )

    # 히스토리에 기록 (질문 + 해석 포함)
    _record_result_history(
        result_id, thread_id,
        sql=final_sql,
        description=title or "쿼리 결과",
        table_name=", ".join(selected_tables) if selected_tables else "",
    )



    payload = {
        "status":    {"label": "Q:AI · SQL", "detail": f"SQL 데이터 응답 · {elapsed}s", "latency_ms": elapsed, "model": model},
        "insights":  [last_sql_summary],
        "result_id": result_id,
        "sql": final_sql,
        "log_file_path": str(log_file_path),
        "keywords": keywords,  # Add keywords to payload for UI display
    }
    # print(f'👌payload :{payload}')

    print(f'👌payload insight:{payload["insights"]} \n👌payload logfile path:{payload["log_file_path"]}')
    return {
        "messages": [AIMessage(content=last_sql_summary)],
        "answer": last_sql_summary, # AI INTERPRETATION
        "payload": payload, # Table, 코드블럭 생성용
        "sql": final_sql,
    }


# Simple SQL graph using the new agent
sql_graph = StateGraph(State)
sql_graph.add_node("agent", sql_agent_wrapper).set_entry_point("agent").add_edge("agent", END)
sql_app = sql_graph.compile()

# ── 3. RAG Agent ───────────────────────────────────────────────────
RAG_CONFIG = {
    "standard": {
        "index": "fdry_qa_standard_m3_v20250729",
        "name": "Foundry 표준문서"
    },
}

async def rag_agent(state):
    if not RAG_CONFIG:
        return {"messages": [AIMessage(content="문서 DB 가 없습니다.")]}

    q = state["messages"][-1].content
    llm  = _get_llm(state.get("model", ""))

    # 키만 뽑기
    chosen_resp = await (ChatPromptTemplate.from_template(
        "질문: {q}\n가능한 키: {options}\n위 질문에 맞는 키 하나만 출력 (설명 없이):"
    ) | router_llm).ainvoke({
        "q": q,
        "options": ", ".join(RAG_CONFIG.keys())
    })
    chosen = chosen_resp.content.strip().lower()

    # 키 매칭
    db_key = next((k for k in RAG_CONFIG if k.lower() in chosen),
                  list(RAG_CONFIG)[0])

    n_num = 5
    # search_ragaas_docs는 동기(blocking) HTTP 호출이므로 스레드로 offload해
    # 검색 동안 이벤트 루프(=다른 사용자 스트림)가 멈추지 않게 한다.
    doc_text = await asyncio.to_thread(
        search_ragaas_docs, RAG_CONFIG[db_key]['index'], CREDENTIAL_KEY, RAG_API_KEY, q, n_num
    )
    print('🤩')
    print(doc_text)
    context = "\n\n".join([doc_text["hits"]["hits"][i]['_source']['merge_title_content'] for i in range(n_num)])


    # 최종 답변
    response = await llm.ainvoke([
        SystemMessage(content=f"너는 {RAG_CONFIG[db_key]['name']} 전문가다. 아래 문서만 보고 한국어로 정확히 답해."),
        HumanMessage(content=q),
        SystemMessage(content=f"참고 문서:\n{context}")
    ])

    response.additional_kwargs = {**response.additional_kwargs,"agent": "rag_agent", "agent_name": "RAG"}

    # answer 와 payload 생성
    elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)

    answer = response.content
    payload = {
        "status": {"label": f"Q:AI · {RAG_CONFIG[db_key]['name']}", "detail": f"문서 검색 완료 · {elapsed}s", "latency_ms": elapsed, "model": state.get("model", "")},
        "insights": [answer],
    }
    print(f'👌payload :{payload}')

    return {"messages": [response], "answer": answer, "payload": payload}

rag_graph = StateGraph(State)
rag_graph.add_node("rag", rag_agent)
rag_graph.set_entry_point("rag")
rag_graph.add_edge("rag", END)
rag_app = rag_graph.compile()

# ── 4. Normal Agent ───────────────────────────────────────────────────────────

WEAK_KEYWORDS = ["모르", "모름", "모르겠", "웹 검색", "구글 검색", "인터넷", "검색","뉴스", "알 수 없", "확인", "ㅠ", "ㅋ", "ㅎ"]

def _build_text_answer_context(paths, per_col: int = 50) -> str:
    """TEXT 후속질문용 컨텍스트: 이전 결과의 컬럼별 고유값을 컴팩트하게.
    데이터 총량과 무관하게 크기가 고정된다(컬럼당 최대 per_col개)."""
    lines = []
    for p in paths or []:
        try:
            uv = csv_manager.load_result_data_with_unique_values(p)
        except Exception:
            uv = None
        if not uv:
            continue
        for col, vals in uv.items():
            sv = [str(v) for v in vals]
            more = " ..." if len(sv) > per_col else ""
            lines.append(f"- {col}: {', '.join(sv[:per_col])}{more}")
    return "\n".join(lines)


async def normal_agent(state):
    q = state["messages"][-1].content
    messages = list(state["messages"])  # 🔥 복사

    # ✅ SystemMessage는 처음에만
    #    normal은 "사용법/가능한 데이터/뭘 할 수 있어" 류 안내 질문도 담당하므로
    #    기능·데이터 안내(capabilities)와 공통 그라운딩 규칙을 함께 준다.
    if not any(isinstance(m, SystemMessage) for m in messages):
        _sys = (
            "너는 친절하고 재치 있는 한국어 AI 어시스턴트야. 자연스럽게 대화하고, 3문장 이상으로 답변해.\n"
            "Q:AI의 기능·사용법·가능한 데이터에 대한 질문이면 아래 안내 내용을 근거로 정확히 답해.\n\n"
            + common_context()
        )
        _dom = domain_overview()
        if _dom:
            _sys += "\n\n" + _dom
        _cap = capabilities()
        if _cap:
            _sys += "\n\n" + _cap
        messages.insert(0, SystemMessage(content=_sys))

    # [TEXT 경로] 이미 뽑아둔 이전 결과 데이터를 주입해 재조회 없이 답하게 한다.
    # (recall_router가 text로 판단하고 최신 결과 경로를 실어준 경우만)
    # 데이터가 아무리 커도 프롬프트가 커지지 않도록, raw 100행이 아니라
    # 컬럼별 '고유값'(중복 제거·컬럼당 상한)만 주입한다. "공법명이 뭐야" 류에 최적.
    if state.get("recall_route") == "text":
        sel = state.get("selected_csv_paths") or []
        if sel:
            # 우선순위: ① 집계·필터(코드 계산) → ② 설명(SQL/해석 메타) → ③ 값 조회(고유값)
            _ql = str(q).lower()
            _agg = await asyncio.to_thread(analyze_result, sel, q)  # 집계/필터/그룹별

            # 집계 의도인데 컬럼이 애매하면([확인]), LLM 추측 없이 컬럼 예시로 바로 되묻는다.
            if _agg and _agg.startswith("[확인]"):
                _clar = _agg[len("[확인]"):].strip()
                elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
                print(f"[NORMAL][clarify-col] 컬럼 애매 → 되물음")
                return {
                    "answer": _clar,
                    "payload": {"status": {"label": "Q:AI · 확인",
                                           "detail": f"확인 필요 · {elapsed}s",
                                           "model": state.get("model", "")},
                                "insights": [_clar]},
                }

            _is_explain = any(w in _ql for w in ["왜", "어떻게", "설명", "의미", "뜻", "sql", "쿼리", "근거"])
            if _agg:
                ctx = _agg
                _hdr = "[집계·필터 결과 — 전체 데이터로 코드가 계산한 정확한 값. 새로 조회하지 말고 이 값으로 답하라]"
            elif _is_explain:
                ctx = await asyncio.to_thread(csv_manager.load_context_for_prompt, sel, 10)
                _hdr = "[직전 결과의 질문·해석·SQL — 새로 조회하지 말고 이걸 근거로 설명하라]"
            else:
                ctx = await asyncio.to_thread(_build_text_answer_context, sel)
                _hdr = ("[이미 조회된 이전 결과의 컬럼별 '고유값' 목록 — 여기서 값을 찾아 답하라.\n"
                        " 주의: 이건 고유값일 뿐 전체 데이터가 아니다. 평균·표준편차·합계·빈도 등 "
                        "전체를 세거나 계산해야 하는 값은 여기서 알 수 없으니 절대 지어내지 말고, "
                        "'그 계산은 전체 데이터로 재조회가 필요하다'고 솔직히 답하라.]")
            if ctx:
                for i in range(len(messages) - 1, -1, -1):
                    if isinstance(messages[i], HumanMessage):
                        messages[i] = HumanMessage(
                            content=(
                                f"{messages[i].content}\n\n"
                                f"{_hdr}\n"
                                f"{ctx}"
                            )
                        )
                        break

    llm = _get_llm(state.get("model", ""))

    try:
        response = await llm.ainvoke(messages)
        response.content = response.content.strip()
        response.additional_kwargs = {
            **response.additional_kwargs,
            "agent": "normal_agent",
            "agent_name": "Normal"
        }

        # # 🔥 약한 답변 필터
        # if any(kw in response.content.lower() for kw in WEAK_KEYWORDS):
        #     raise Exception("약한 답변 감지")

        # payload 생성
        elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
        answer = response.content

        payload = {
            "status": {"label": "Q:AI · Conversation", "detail": f"일반 응답 · {elapsed}s", "latency_ms": elapsed, "model": state.get("model", "")},
            "insights": [answer],
        }

        # 🔥 핵심: response 그대로 넣기
        return {
            "messages": [response],   # ❗ AIMessage 새로 만들지 마라
            "answer": answer,
            "payload": payload
        }

    except Exception:
        print("Normal 답변 부족")

#         try:
#             search_result = await web_search.ainvoke({"query": q})

#             prompt = f"""사용자 질문: {q}

# 아래는 실시간 검색 결과입니다:

# {search_result}

# 이 결과를 보고:
# 1. 가장 신뢰할 만한 정보 2~3개만 요약
# 2. 핵심 결론
# 3. 출처 링크 포함
# 4. 자연스럽고 친절한 한국어로

# 답변:"""

#             response = await llm.ainvoke(prompt)
#             response.additional_kwargs = {
#                 **response.additional_kwargs,
#                 "agent": "normal_agent",
#                 "agent_name": "Web"
#             }

#             response.content += "\n\n**참고 링크**:\n" + str(search_result)

#             elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
#             answer = response.content

#             payload = {
#                 "status": {"label": "Q:AI · Web Search", "detail": f"웹검색 응답 · {elapsed}s", "latency_ms": elapsed},
#                 "insights": [answer],
#             }

#             return {
#                 "messages": [response],
#                 "answer": answer,
#                 "payload": payload
#             }

#         except Exception as e:
#             answer = f"검색 중 오류: {e}"
#             return {
#                 "messages": [AIMessage(content=answer)],
#                 "answer": answer,
#                 "payload": {}
#             }

normal_graph = StateGraph(State)
normal_graph.add_node("normal", normal_agent).set_entry_point("normal").add_edge("normal", END)
normal_app = normal_graph.compile()

# ── 5. Aggregator ──────────────────────────────────────────────────
async def aggregator(state):
    """여러 에이전트의 결과를 합쳐서 최종 답변 생성"""
    messages = state.get("messages", [])

    print('aggregator!!')
    print(messages)

    if not messages:
        return {"messages": [AIMessage(content="결과가 없습니다.")], "answer": "결과가 없습니다.", "payload": {}}

    # 각 에이전트 결과 추출
    results = []
    for msg in messages:
        if isinstance(msg, AIMessage):
            agent_type = msg.additional_kwargs.get("agent", "unknown")
            agent_name = msg.additional_kwargs.get("agent_name", "Unknown")
            content = msg.content
            results.append({
                "agent_type": agent_type,
                "agent_name": agent_name,
                "content": content
            })

    # 결과 합치기 프롬프트
    original_question = state["messages"][-1].content

    results_text = "\n\n".join([
        f"=== {r['agent_name']} Agent 결과 ===\n{r['content']}"
        for r in results
    ])

    prompt = f"""사용자 질문: {original_question}

아래는 여러 에이전트가 제공한 결과입니다:

{results_text}

이 결과들을 종합하여:
1. 각 에이전트의 핵심 정보를 요약
2. 정보 간의 연관성을 찾아 통합
3. 중복되는 내용은 정리
4. 사용자 질문에 대한 완전한 답변 제공
5. 자연스럽고 친절한 한국어로 답변

답변:"""
    llm = _get_llm(state.get("model", ""))

    final_response = await llm.ainvoke(prompt)
    final_response.additional_kwargs = {
        "agent": "aggregator",
        "agent_name": "Multi-Agent",
        "sources": results
    }

    # answer 와 payload 생성
    elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
    answer = final_response.content
    payload = {
        "status": {"label": "Q:AI · Multi-Agent", "detail": f"다중 에이전트 통합 · {elapsed}s", "latency_ms": elapsed, "model": state.get("model", "")},
        "insights": [answer],
        "sources": results,
    }

    return {"messages": [final_response], "answer": answer, "payload": payload}

# ── 메인 라우터 ───────────────────────────────────────────────────────────────

main_router = (ChatPromptTemplate.from_template(
    """다음 질문을 분류하여 필요한 에이전트를 선택하세요. 여러 에이전트를 선택해도 됩니다.

[tool] - 다음 경우에 선택:
- 설비 Alarm/알람 요약 정보 또는 전체 데이터
- 계산 요청 (예: "100+200 계산", "(50*3)/2")
- Lot, LOT, 랏 정보
- CPK/PPK 계산
- SPC 특정 GRADE 항목, ITEM 요청
- SPC 통합 기준정보 요청
- SQL문 자체가 들어와서 실행을 요청
- "Tool로 조회" 요청할 때

[sql] - 다음 경우에 선택:
- 데이터베이스 조회 요청
- 테이블 데이터 검색
- SQL 쿼리 관련 질문
- "데이터로 추출" 요청
- "SQL로 추출" 요청


[rag] - 다음 경우에 선택:
- 표준 문서기반 요청
- Foundry 표준문서 관련 질문
- 가이드, 매뉴얼 관련 질문
- 반드시 "표준(문서)/매뉴얼/가이드" 를 명시적으로 물을 때만.
- **주의: "스펙/규격/한계 값"을 물으면 그건 문서가 아니라 데이터다 "문서" 단어가 없으면 rag를 고르지 마라.**

[normal] - 다음 경우에 선택:
- 일반 대화
- 날씨, 뉴스, 시사 등 웹 검색 필요한 질문
- Q:AI 사용법·기능·"뭘 할 수 있어"·"어떤 데이터/테이블이 있어" 등 안내성 질문
- 위 카테고리에 속하지 않는 모든 질문

질문: {q}

답변 (필요한 에이전트를 쉼표로 구분하여 선택, 예: tool,sql 또는 rag 또는 normal):"""
) | router_llm)


recall_router_prompt = (ChatPromptTemplate.from_template(
"""
사용자 질문과 직전 대화를 분석해, 아래 4가지 중 하나로 분류하라.

[가장 중요한 판단 원리 — 예시보다 이걸 먼저 적용하라]
현재 질문을 직전 대화를 전부 지운 채 "홀로" 놓고 판단하라:
  · 이 문장 하나만으로 "무엇을 / 어떤 조건으로" 조회할지 다 정해지는가?
    → 그렇다(자기 완결). 앞 대화가 필요 없다. → NEW
  · 문장에 대상이 비어 있어(무엇의? 어디서?), 답하려면 반드시
    바로 위 결과를 끌어와야 하는가?
    → 그렇다(참조 질문). 그 값이 이미 위 데이터 표 안에 있으면 → TEXT
       위 결과를 조건으로 삼아 DB를 새로 타야만 나오면 → DATA

핵심: "결과중 / 위에서 / 방금" 같은 참조 단어가 있느냐로 판단하지 마라.
그런 단어가 전혀 없어도("총 몇 건이야?", "그럼 공정명은?", "가장 많은 건?")
문장의 대상이 비어 있으면 그건 앞 결과를 가리키는 참조 질문이다.
반대로 참조 단어가 있어도 문장이 자기 완결이면("위 설비 말고 S02 알람 뽑아줘")
NEW/DATA일 수 있다. 단어가 아니라 "이 문장이 홀로 실행 가능한가"로 판단하라.

[TEXT] 이미 뽑아둔 이전 결과(답변 텍스트 + 조회된 데이터 표)만으로 답할 수 있어, DB를 새로 조회할 필요가 없는 경우
- 예: "방금 중복이라고 한 게 뭐야?", "위에서 첫 번째가 뭐였어?", "몇 개라고 했지?", "그 결과 요약해줘"
- 예: "위 결과에서 공법명은 뭐야?", "그럼 공정명은?", "거기 값 중 제일 큰 건?" — 답이 **이미 조회된 표 안**에 있으면 TEXT
- 이전 답변/이전 데이터 표를 참조·확인·요약·재설명하거나, 그 표 안에서 값을 찾기만 하면 되는 질문 (새 DB 조회 불필요)
- **핵심: 값이 이미 화면에 뽑혀 있는 데이터 표 안에 있으면, 절대 DATA로 보내지 마라. TEXT다.**

[DATA] 이전 결과에 **없는** 데이터를 새로 조회하거나, 다른 테이블/기간으로 확장·재가공해야 하는 경우
- 예: "그 값들로 다른 테이블 알람 이력 조회해줘", "위 lot들로 계측 이력 3일치 뽑아줘", "그 공정으로 수율 다시 조회"
- 이미 뽑은 표에는 없어서 DB를 새로 타야만 답이 나오는 참조 + 새 조회

[NEW] 이전 결과와 무관한 완전히 새로운 독립 질문

[ASK] 위 셋 중 어느 것인지 "정말로" 애매해서, 추측하면 엉뚱한 답이 나갈 위험이 큰 경우에만
- 예: "상위 5개만" → 이미 나온 결과에서 그대로 보여달라는 건지(TEXT), 전체를 새로 정렬·조회하라는 건지(DATA) 불명확
- 예: 어떤 이전 결과를 가리키는지 모호할 때
- **주의: ASK는 최소한으로.** 웬만하면 TEXT/DATA/NEW 중 하나로 판단하고, 정말 갈리는 소수 경우에만 ASK.

판단 팁:
- 답이 이미 이전 답변 글에 쓰여 있으면 → TEXT
- 이전 걸 가져다 새로 조회/추출/정렬/필터/비교해야 하면 → DATA
- 이전과 상관없으면 → NEW
- 셋이 진짜 안 갈리면 → ASK

아래 형식으로만 답하라(다른 말 없이):
분류: <TEXT|DATA|NEW|ASK>
확인질문: <ASK인 경우에만, 사용자에게 되물을 짧고 구체적인 한 문장. 아니면 빈칸>

{domain}

[직전 대화]
{history}

[현재 질문]
{q}
"""
) | router_llm)


async def recall_router_node(state):
    """
    [메인 라우터] 이전 결과 필요 여부만 빠르게 판단
    SQL 그래프 진입 전에 메인 그래프에서 먼저 실행됨
    """
    print(state["messages"])
    orig_last = state["messages"][-1].content
    question = orig_last

    # 직전 대화 맥락을 프롬프트에 넣어야 "그러면 공정명은?" 같은 후속참조를 판단할 수 있다.
    # (그래프에 checkpointer가 없어 state["messages"]에 이미 이전 턴이 들어있음)
    hist_msgs = [m for m in state.get("messages", []) if isinstance(m, (HumanMessage, AIMessage))]
    hist_lines = []
    for m in hist_msgs[-5:-1]:  # 현재 질문(마지막) 제외한 최근 몇 턴
        role = "사용자" if isinstance(m, HumanMessage) else "assistant"
        hist_lines.append(f"{role}: {str(m.content)[:400]}")
    history_text = "\n".join(hist_lines) if hist_lines else "(이전 대화 없음)"

    # [clarify 답변 완성] 직전 assistant가 '되물음/제안(질문)'이고 현재 답이 짧으면,
    # 완전한 의도로 재구성한다. 이때 "무엇을 해야 하는지"는 보통 사용자의 원 질문보다
    # assistant의 확인/제안("공법 코드 주시면 매핑 알려드릴게요")에 담겨 있으므로 그것을 함께 넣는다.
    # (예: 원질문 "공법이 뭐야?" + assistant "코드 주시면 매핑 알려줄게요?" + "KIK"
    #      → "KIK 공법 매핑 알려줘"에 해당하는 완전한 의도)
    clarify_filled = False
    clarify_from_analyzer = False   # 되물음이 '집계 컬럼/기준' 확인이었나(→ TEXT로 되돌림)
    def _looks_like_question(t: str) -> bool:
        t = (t or "").strip()
        return t.endswith("?") or any(k in t for k in
            ["말씀", "알려주", "무엇", "어떤", "선택", "골라", "입력", "주실래", "주세요", "해드릴까", "볼까요", "무엇인지"])
    # 현재 발화가 '빈칸 채우는 조각'이 아니라 '그 자체로 완결된 후속 질문'이면
    # clarify-fill(이전 요청과 병합) 대상이 아니다. (예: "여기서 가장많은 reason code는 뭐야"
    # → 채우는 값이 아니라 스스로 묻는 집계 질문 → 병합 금지, 아래 TEXT 가드가 처리)
    def _is_own_question(t: str) -> bool:
        t = (t or "").strip()
        return t.endswith("?") or any(k in t for k in
            ["뭐야", "뭔데", "뭐냐", "뭐임", "뭐예요", "가장", "제일", "몇 ", "몇건", "몇개",
             "최대", "최소", "최다", "평균", "합계", "총합", "분포", "순위", "개수", "건수",
             "많은", "큰 ", "작은", "높은", "낮은", "보여줘", "알려줘"])
    if len(hist_msgs) >= 2 and len(question.strip()) <= 40 and not _is_own_question(question):
        prev = hist_msgs[-2]
        if isinstance(prev, AIMessage) and _looks_like_question(str(prev.content)):
            answer = question
            orig_req = ""
            for m in reversed(hist_msgs[:-2]):
                if isinstance(m, HumanMessage):
                    orig_req = str(m.content)
                    break
            prev_ai = str(prev.content).strip()
            # 되물음이 집계/필터의 '컬럼·기준' 확인이었나(analyzer가 낸 것)
            clarify_from_analyzer = any(k in prev_ai for k in
                ["현재 결과 표의 컬럼", "어느 컬럼", "비교할 컬럼", "OOS", "OOC", "계산해 드릴게요", "기준으로 할지"])
            if clarify_from_analyzer:
                # 컬럼/기준 확인의 답 → 원 요청에 '기준'만 덧붙인다.
                # (assistant의 컬럼목록 텍스트를 넣으면 모든 컬럼명이 섞여 컬럼매칭이 오염됨)
                question = (f"{orig_req} [기준: {answer}]" if orig_req else answer)
            else:
                question = (
                    (f"[이전 요청: {orig_req}]\n" if orig_req else "")
                    + f"[직전 assistant 확인/제안: {prev_ai[:300]}]\n"
                    + f"[사용자 답변: {answer}]\n"
                    + "→ assistant의 확인/제안 내용을 사용자 답변으로 채워, 완성된 요청으로 처리하라."
                )
            clarify_filled = True
            print(f"[RECALL][clarify-fill] 병합{'(집계기준)' if clarify_from_analyzer else ''} → {question[:120]}")

    # [정정 처리] "아니 그거 말고 X" 처럼 직전 요청을 고치는 발화면, 새 질문이 아니라
    # 직전 사용자 요청 + 정정 지시를 합쳐 '고쳐진 완성 요청'으로 만든다.
    corrected = False
    if not clarify_filled:
        _corr = ["말고", "그게 아니라", "그거 아니라", "그게아니라", "정정", "아니라", "다시 해줘", "다시해줘", "잘못"]
        ql0 = question.strip()
        if ql0.startswith("아니") or any(w in ql0 for w in _corr):
            prev_req = ""
            for m in reversed(hist_msgs[:-1]):
                if isinstance(m, HumanMessage):
                    prev_req = str(m.content)
                    break
            if prev_req and prev_req != ql0:
                question = (
                    f"[직전 요청: {prev_req}]\n[정정 지시: {ql0}]\n"
                    "→ 정정 지시를 반영해 직전 요청을 다시 수행하라."
                )
                corrected = True
                print(f"[RECALL][correction] 정정 병합 → {question[:120]}")

    clarify_question = ""
    try:
        response = await recall_router_prompt.ainvoke(
            {"q": question, "history": history_text, "domain": domain_overview()})
        raw = response.content.strip()
        up = raw.upper()

        # TEXT / DATA / NEW / ASK 4-way 분류 (ASK를 먼저 체크)
        if "ASK" in up:
            recall_route = "ask"     # 애매 → 되묻기(clarify)
            for line in raw.splitlines():
                if "확인질문" in line:
                    clarify_question = line.split(":", 1)[-1].strip()
                    break
            if not clarify_question:
                clarify_question = "방금 결과에서 바로 보여드릴까요, 아니면 새로 조회해 드릴까요?"
        elif "TEXT" in up:
            recall_route = "text"    # 이전 답변 텍스트에 답 있음 → normal 즉답
        elif "DATA" in up:
            recall_route = "data"    # 이전 데이터로 새 작업 → csv 컨텍스트 + SQL/Tool
        else:
            recall_route = "new"     # 새 독립 질문 → 일반 라우팅

        # [가드레일] 약한 모델의 오분류를 코드로 교정.
        # 핵심 신호는 '직전 턴이 실제로 표(데이터 결과)를 냈나'(_last_was_table). 이게 참이면
        # 참조어에 의존하지 않고, 조회·집계·필터 의도이고 재조회 동사만 없으면 TEXT로 본다.
        # (참조 표현은 무한하므로 리스트로 쫓지 않고, '직전이 표'라는 강한 신호를 우선한다.)
        if recall_route in ("data", "new"):
            ql = question
            _requery = ["조회", "뽑아", "추출", "이력", "가져와", "필터", "정렬", "다시 검색", "기간",
                        "일치", "3일", "테이블", "수율", "알람", "계측", "다른 "]
            # 뽑은 데이터로 답 가능한 의도(값조회 + 집계 + 필터)
            _intent = ["뭐야", "뭔데", "뭐냐", "뭐임", "무엇", "몇 개", "몇개", "몇 건", "몇건", "개수", "건수",
                       "알려줘", "보여줘", "어떤 값", "가장 많", "가장 큰", "가장 높", "가장 작", "가장 낮",
                       "최대", "최소", "최다", "평균", "합계", "총합", "종류", "유니크", "분포", "중복",
                       "몇 종류", "넘는", "초과", "미만", "이하", "스펙", "규격", "oos", "ooc", "비교"]
            # 참조 표현(있으면 보조 신호. 없어도 _last_was_table이면 충분)
            _ref = ["여기", "위 ", "위결과", "위 결과", "위에서", "그 결과", "이 결과", "그중", "그 중",
                    "방금", "아까", "이전", "저 결과", "결과중", "결과 중", "결과에서", "이 중"]

            _nq = lambda s: re.sub(r"\s", "", str(s or ""))
            _prev_user = next((str(m.content) for m in reversed(hist_msgs[:-1])
                               if isinstance(m, HumanMessage)), "")
            _latest = csv_manager.get_latest_path(thread_id=state.get("thread_id", "default"))
            _lq = _nq(_latest.get("question")) if _latest else ""
            # 직전 답이 표였나 = 최신 저장결과의 질문이 '직전 사용자 질문'과 일치
            _last_was_table = bool(_lq and _prev_user and
                                   (_lq in _nq(_prev_user) or _nq(_prev_user) in _lq))

            _has_intent = any(w in ql for w in _intent)
            _has_requery = any(w in ql for w in _requery)
            _has_ref = any(w in ql for w in _ref)
            print(f"[RECALL][guard][DIAG] intent={_has_intent} requery={_has_requery} "
                  f"ref={_has_ref} last_was_table={_last_was_table} | "
                  f"prev_user='{_prev_user[:40]}' lq='{_lq[:40]}'")
            # 직전이 표면 참조어 없이도, 아니면 명시적 참조어가 있을 때만.
            if _has_intent and not _has_requery and (_last_was_table or _has_ref):
                _why = "직전이 표" if _last_was_table else "참조어"
                print(f"[RECALL][guard] {recall_route.upper()} → TEXT ({_why} + 조회/집계 의도)")
                recall_route = "text"

        # [설명 요청] "왜 그렇게/어떻게 계산/이 SQL 뭐야/방금 거 설명" 처럼 직전 '답변·SQL 자체'를
        # 설명해 달라는 건 새 조회가 아니라 이전 결과로 답하는 것 → TEXT(normal이 맥락으로 설명).
        if not clarify_filled and not corrected and recall_route in ("data", "new"):
            _explain = ["왜 그렇게", "왜 이렇게", "왜 나왔", "왜 이런", "어떻게 계산", "어떻게 나온",
                        "이 sql", "이 쿼리", "쿼리 설명", "sql 설명", "이거 설명", "방금 설명",
                        "무슨 의미", "무슨 뜻", "어떤 의미", "설명해줘", "설명해 줘"]
            has_prev2 = csv_manager.get_history_count(thread_id=state.get("thread_id", "default")) > 0
            if has_prev2 and any(w in question.lower() for w in _explain):
                print(f"[RECALL][guard] {recall_route.upper()} → TEXT (직전 답/SQL 설명 요청)")
                recall_route = "text"

        # clarify 답변/정정을 병합해 '완성된 새 요청'이 됐으면 라우팅 결정:
        # - 집계 '컬럼/기준' 확인의 답이면 → TEXT(뽑은 데이터로 재계산, analyzer 재실행)
        # - 그 외(매핑 알려줘 등)면 → NEW(main_router가 normal/sql 판단)
        if clarify_filled or corrected:
            if clarify_from_analyzer:
                recall_route = "text"
                print("[RECALL][clarify-fill] → TEXT (집계 컬럼 지정 답 → 뽑은 데이터로 재계산)")
            else:
                recall_route = "new"
                _why = "clarify-fill" if clarify_filled else "correction"
                print(f"[RECALL][{_why}] → NEW 라우팅(완성된 의도를 main_router가 판단)")

        print(f"[RECALL] 질문: {question[:50]}... → {recall_route.upper()}"
              + (f" | 확인질문: {clarify_question}" if recall_route == "ask" else ""))
    except Exception as e:
        print(f"[RECALL] 오류: {e}")
        recall_route = "new"  # 오류 시 새 질문으로 처리

    updates = {
        "recall_route": recall_route,
        "clarify_question": clarify_question,
        # 하위 호환: DATA일 때만 이전 결과 컨텍스트 주입(sql/tool agent가 참조)
        "use_previous_result": recall_route == "data",
    }

    # [TEXT] 이미 뽑아둔 데이터로 답하는 경로. normal이 재조회 없이 답하도록
    # 최신 결과 경로를 실어준다(값이 표 안에 있는 후속질문 → SQL 재실행 방지).
    if recall_route == "text":
        latest = csv_manager.get_latest_path(thread_id=state.get("thread_id", "default"))
        latest_path = latest.get("path") if latest else None
        if latest_path and os.path.exists(latest_path):
            updates["selected_csv_paths"] = [latest_path]
            print(f"[RECALL] TEXT → 이전 결과 주입(재조회 없이 답): {latest_path}")

    # [그라운딩 소유 = 앞단] 용어집 매핑을 여기서 1회 확정 적용(코드, 무LLM).
    # 정규화된 질문을 같은 메시지 id로 교체하면 downstream specialist 전부가
    # "SNOW(스노우)"를 그대로 받는다. (화면/DB의 원본 사용자 메시지는 그래프 실행 전
    #  이미 저장돼 있어 영향 없음)
    # 그라운딩 + clarify 병합이 반영된 최종 질문을 같은 메시지 id로 교체한다.
    # 원본 마지막 메시지 내용(orig_last)과 달라졌으면(병합됐거나 치환됐으면) 교체.
    grounded_q = apply_grounding(question)
    last = state["messages"][-1]
    last_id = getattr(last, "id", None)
    # id가 있어야 add_messages가 '교체'로 동작(없으면 중복 추가 위험 → 건너뜀)
    if grounded_q != orig_last and last_id:
        updates["messages"] = [HumanMessage(content=grounded_q, id=last_id)]
        _tag = "MERGE" if question != orig_last else "GROUNDING"
        print(f"[RECALL][{_tag}] '{orig_last}' → '{grounded_q}'")

    return updates


async def clarify_node(state):
    """애매한 참조 질문에 대해, 추측하지 않고 사용자에게 되묻고 턴을 종료한다.
    사용자가 답하면 다음 턴에서 그 내용을 포함해 다시 분류된다."""
    q = state.get("clarify_question") or "말씀을 조금 더 구체적으로 해주시겠어요?"
    elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
    payload = {
        "status": {"label": "Q:AI · 확인", "detail": f"확인 필요 · {elapsed}s", "model": state.get("model", "")},
        "insights": [q],
    }
    return {"answer": q, "payload": payload}

async def csv_selector(state: State) -> dict:
    question  = state["messages"][-1].content
    thread_id = state.get("thread_id", "default")

    count = csv_manager.get_history_count(thread_id=thread_id)
    print(f"[csv_selector] thread_id={thread_id}, 이전 결과 {count}개")
    if count == 0:
        return {"selected_csv_paths": []}

    try:
        selected_paths = await csv_manager.select_relevant_async(
            question=question,
            top_n=1,
            llm = _get_llm(state.get("model", "")),
            thread_id=thread_id,
        )
    except Exception as e:
        print(f"[csv_selector] 오류: {e}")
        selected_paths = []

    # recall이 DATA로 확정했는데 셀렉터 LLM이 빈손이면, 컨텍스트를 버리지 말고
    # '가장 최근 결과'로 폴백한다(약한 모델의 선택 실패 방어).
    if not selected_paths:
        latest = csv_manager.get_latest_path(thread_id=thread_id)
        latest_path = latest.get("path") if latest else None
        if latest_path and os.path.exists(latest_path):
            selected_paths = [latest_path]
            print(f"[CSV_SELECT] 셀렉터 빈손 → 최신 결과로 폴백: {latest_path}")

    if selected_paths:
        print(f"[CSV_SELECT] 최종 선택 {len(selected_paths)}개 → 이전 결과 컨텍스트 주입 예정")
    else:
        print(f"[CSV_SELECT][WARN] 선택된 이전 결과 없음 → 이전 결과 없이 진행 (recall=Y 였지만 무효)")
    print(f"[csv_selector] 선택된 경로: {selected_paths}")
    return {"selected_csv_paths": selected_paths}


def should_use_csv(state):
    """recall 3-way 분기:
    - text → 이전 답변 텍스트로 답 가능 → normal 직행(새 조회 없음)
    - data → 이전 데이터로 새 작업 → csv_selector로 컨텍스트 로드 후 라우팅
    - new  → 새 독립 질문 → 일반 라우팅
    """
    rr = state.get("recall_route", "new")
    if rr == "ask":
        return "clarify"
    if rr == "text":
        return "normal"
    if rr == "data":
        return "csv_selector"
    return "route"

async def route(state):
    """라우터: 질문에 따라 적절한 에이전트 (들) 로 라우팅"""
    try:
        response = await main_router.ainvoke({"q": state["messages"][-1].content})
        ans = response.content.strip().lower()
        print(f"[route] 라우팅 결과: {ans}")
    except Exception as e:
        print(f"[route] 라우팅 오류: {e}")
        ans = "normal"  # 오류 시 기본값

    # 여러 에이전트 선택 지원
    selected_agents = []

    if "tool" in ans:   selected_agents.append("tool")
    if "sql" in ans:    selected_agents.append("sql")
    if "rag" in ans:    selected_agents.append("rag")
    if "normal" in ans: selected_agents.append("normal")

    print('selected_agents!!')
    print(selected_agents)

    # 선택된 에이전트가 없으면 normal 로 기본
    if not selected_agents:
        selected_agents = ["normal"]

    # # 단일 에이전트인 경우 직접 라우팅
    # if len(selected_agents) == 1:
    #     return selected_agents[0]

    # # 다중 에이전트인 경우 multi_agent 로 라우팅
    # return "multi_agent"

    #우선 단일로 고정
    return selected_agents[0]


# ── multi_agent_executor ───────────────────────────────────────────
async def multi_agent_executor(state):
    """여러 에이전트를 병렬로 실행하고 결과 수집"""
    question = state["messages"][-1].content
    ans = await main_router.ainvoke({"q": question}).content.strip().lower()

    selected_agents = []
    if "tool" in ans:   selected_agents.append("tool")
    if "sql" in ans:    selected_agents.append("sql")
    if "rag" in ans:    selected_agents.append("rag")
    if "normal" in ans: selected_agents.append("normal")

    print('multi_agent!!')
    print(selected_agents)
    if not selected_agents:
        selected_agents = ["normal"]

    # 각 에이전트 실행 (state 에는 use_previous_result, selected_csv_paths 가 포함됨)
    agent_results = []
    last_answer = None
    last_payload = None

    for agent_type in selected_agents:
        if agent_type == "tool":
            result = await tool_app.ainvoke(state)
            agent_results.extend(result.get("messages", []))
            last_answer = result.get("answer")
            last_payload = result.get("payload")
        elif agent_type == "sql":
            result = await sql_app.ainvoke(state)
            agent_results.extend(result.get("messages", []))
            last_answer = result.get("answer")
            last_payload = result.get("payload")
        elif agent_type == "rag":
            result = await rag_app.ainvoke(state)
            agent_results.extend(result.get("messages", []))
            last_answer = result.get("answer")
            last_payload = result.get("payload")
        elif agent_type == "normal":
            result = await normal_app.ainvoke(state)
            agent_results.extend(result.get("messages", []))
            last_answer = result.get("answer")
            last_payload = result.get("payload")

    update = {"messages": agent_results}
    if last_answer:
        update["answer"] = last_answer
    if last_payload:
        update["payload"] = last_payload

    return update

# ── 메인 그래프 ───────────────────────────────────────────────────────────────


# ── Answer Composer ───────────────────────────────────────────────────────────
# 전문 에이전트(SQL/Tool/RAG)가 만든 raw 결과를 대화 맥락에 맞춰 사람 말처럼 정리하는
# 공통 최종 노드. 표/데이터(payload.result_id/sql 등)는 보존하고 자연어 텍스트만 재작성한다.
COMPOSER_SYSTEM_PROMPT = (
    "너는 Q:AI의 최종 답변 정리 담당(Answer Composer)이다.\n"
    "전문 에이전트(SQL/Tool/RAG)가 만든 '해석 결과'와 대화 맥락을 받아, 품질팀 실무자가 읽기 좋게 "
    "한국어로 자연스럽고 간결하게 다시 정리한다.\n\n"
    "매우 중요한 전제:\n"
    "- 실제 데이터 표와 SQL 코드는 화면에 이미 별도로 표시되어 있다. 사용자는 그것을 이미 보고 있다.\n"
    "- 따라서 SQL 코드블록은 절대 다시 출력하지 마라.\n"
    "- '실제 데이터 값이 제공되지 않았다', '조회 결과를 확인해 보라' 같은 말을 하지 마라. "
    "결과는 이미 실제 데이터를 반영한 것이다.\n\n"
    "규칙:\n"
    "- 핵심 결론을 먼저 말하고, 그다음 근거/수치를 짚는다.\n"
    "- 주어진 해석 결과에 없는 내용을 지어내지 않는다.\n"
    "- 너는 오직 '해석·요약·핵심 정리'만 자연어로 쓴다.\n"
    "- 정말로 결과 자체가 비어있거나 오류일 때만 그 사실을 담백하게 알린다(억지 caveat 금지).\n"
    "- 이전 대화 맥락이 있으면 자연스럽게 이어서 답한다.\n"
    "- 과장/사족 없이, 실무자가 바로 이해할 수 있게 쓴다."
)


async def composer_node(state):
    """Answer Composer: 전문 에이전트 결과를 자연어로 최종 정리. payload 데이터는 보존."""
    answer = state.get("answer")
    payload = state.get("payload") or {}

    # 에러이거나 정리할 답이 없으면 그대로 통과(불필요한 LLM 호출·에러 왜곡 방지)
    if state.get("error") or not answer:
        return {}

    # 현재 질문과 이전 대화 맥락 추출
    question = ""
    for m in reversed(state.get("messages", [])):
        if isinstance(m, HumanMessage):
            question = m.content
            break

    history_msgs = [m for m in state.get("messages", []) if isinstance(m, (HumanMessage, AIMessage))]
    # 마지막 항목(방금 전문 에이전트가 넣은 raw 답)은 아래 raw로 따로 주므로 맥락에선 제외
    context_lines = []
    for m in history_msgs[-7:-1]:
        role = "사용자" if isinstance(m, HumanMessage) else "assistant"
        context_lines.append(f"{role}: {str(m.content)[:500]}")
    context = "\n".join(context_lines)

    # SQL/표는 화면에 이미 표시되므로 Composer 프롬프트에는 넣지 않는다(중복 출력 방지).
    user_prompt = (
        f"[사용자 질문]\n{question}\n\n"
        f"[이전 대화 맥락]\n{context or '(없음)'}\n\n"
        f"[전문 에이전트가 만든 해석 결과]\n{answer}\n\n"
        "위 해석 결과를 사용자 질문과 맥락에 맞게 자연스럽게 다시 정리해 최종 답변만 출력하세요. "
        "SQL 코드나 데이터 표는 다시 출력하지 마세요."
    )

    # 결과를 사람 말로 해석할 때 도메인을 알아야 정확하므로 배경지식을 함께 준다.
    _composer_sys = COMPOSER_SYSTEM_PROMPT
    _dom = domain_overview()
    if _dom:
        _composer_sys += "\n\n" + _dom

    llm = _get_llm(state.get("model", ""))
    try:
        response = await llm.ainvoke([
            SystemMessage(content=_composer_sys),
            HumanMessage(content=user_prompt),
        ])
        composed = (response.content or "").strip()
    except Exception as e:
        print(f"[composer] error: {e}")
        return {}  # 실패 시 전문 에이전트 원본 답변을 그대로 유지

    if not composed:
        return {}

    # 데이터(payload)는 보존하고 자연어 텍스트만 교체
    new_payload = dict(payload)
    new_payload["insights"] = [composed]
    return {"answer": composed, "payload": new_payload}


def _build_graph():
    graph = StateGraph(State)
    # 노드 추가
    graph.add_node("recall_router", recall_router_node)    # 1 단계: 이전 결과 필요 여부 판단
    graph.add_node("csv_selector", csv_selector)           # 2 단계: 관련 CSV 선택 (선택적)
    graph.add_node("route", lambda s: s)                   # 에이전트 라우팅
    graph.add_node("tool",   tool_app)
    graph.add_node("sql",    sql_app)
    graph.add_node("rag",    rag_app)
    graph.add_node("normal", normal_app)
    graph.add_node("multi_agent", multi_agent_executor)
    graph.add_node("aggregator", aggregator)
    graph.add_node("composer", composer_node)  # 공통 최종 답변 정리 노드
    graph.add_node("clarify", clarify_node)    # 애매할 때 되묻는 노드

    # 진입점: recall_router 에서 시작
    graph.set_entry_point("recall_router")

    # 조건부 분기 (recall 4-way):
    #  ask → clarify(되묻고 종료) / text → normal 직행 / data → csv_selector / new → route
    graph.add_conditional_edges(
        "recall_router",
        should_use_csv,
        {
            "clarify": "clarify",
            "normal": "normal",
            "csv_selector": "csv_selector",
            "route": "route",
        }
    )
    # 되물음 → 턴 종료 (사용자 답변은 다음 턴에서 재분류)
    graph.add_edge("clarify", END)

    # CSV 선택 후 라우팅으로
    graph.add_edge("csv_selector", "route")

    # 라우팅에서 각 에이전트로
    graph.add_conditional_edges(
        "route",
        route,
        {
            "tool": "tool",
            "sql": "sql",
            "rag": "rag",
            "normal": "normal",
            "multi_agent": "multi_agent"
        }
    )

    # 데이터 계열 에이전트(tool/sql/rag)는 Composer를 거쳐 자연어로 정리 후 종료
    for n in ["tool", "sql", "rag"]:
        graph.add_edge(n, "composer")
    graph.add_edge("composer", END)

    # normal(일반 대화)은 이미 대화체이므로 Composer를 건너뛰고 바로 종료
    graph.add_edge("normal", END)

    # 다중 에이전트는 결과를 합친 후 종료 (현재 비활성 경로)
    graph.add_edge("multi_agent", "aggregator")
    graph.add_edge("aggregator", END)

    return graph.compile()

_graph = _build_graph()


# ── 공개 API ───────────────────────────────────────────────────────────────────
async def run_agent(question: str, model: str = "GPT-OSS") -> tuple[str, dict[str, Any]]:
    state = await _graph.ainvoke({
        "question": question,
        "messages": [HumanMessage(content=question)],
        "t0":       time.monotonic(),
        "model":    model,
    })
    return state.get("answer", ""), state.get("payload", {})


def _build_messages(history: list, question: str) -> list[BaseMessage]:
    msgs: list[BaseMessage] = []
    for m in history:
        role    = m.get("role", "")
        content = m.get("content", "")
        if role == "user":
            msgs.append(HumanMessage(content=content))
        elif role == "assistant":
            msgs.append(AIMessage(content=content))
    msgs.append(HumanMessage(content=question))
    return msgs


def _tool_stage_label(debug_task_data: dict) -> tuple[str, str]:
    """ToolNode가 시작될 때 debug task의 input messages에서 호출 예정인 tool 이름을 읽어
    구체적인 (icon, label)을 만든다. 추출에 실패하면 기존 일반 라벨로 degrade한다."""
    fallback_icon, fallback_label = NODE_LABELS["tools"]
    try:
        messages = debug_task_data["payload"]["input"]["messages"]
        last = messages[-1]
        tool_calls = getattr(last, "tool_calls", None) or []
        names = [tc.get("name") for tc in tool_calls if tc.get("name")]
        if not names:
            return fallback_icon, fallback_label
        labels = [TOOL_LABELS.get(n, (fallback_icon, n))[1] for n in names]
        icon = TOOL_LABELS.get(names[0], (fallback_icon, fallback_label))[0]
        return icon, " / ".join(labels)
    except (KeyError, IndexError, TypeError):
        return fallback_icon, fallback_label


_STREAM_DONE_SENTINEL = object()


async def _drain_outer_graph(initial: dict, event_queue: "asyncio.Queue") -> dict:
    """외부 그래프를 astream으로 돌면서 stage 이벤트를 event_queue로 흘려보내고,
    누적된 state를 반환한다."""
    accumulated: dict = dict(initial)
    last_node: str | None = None
    prev_node: str | None = None
    prev_ts: float = time.monotonic()

    async for namespace, mode, data in _graph.astream(initial, stream_mode=["updates", "debug"], subgraphs=True):
        if mode == "debug" and isinstance(data, dict) and data.get("type") == "task":
            node_name = data["payload"]["name"]
            now = time.monotonic()
            if prev_node is not None:
                print(f"[PROGRESS][timing][outer] node={prev_node} duration={now - prev_ts:.2f}s")
            prev_node = node_name
            prev_ts = now
            last_node = node_name
            if node_name == "tools":
                icon, label = _tool_stage_label(data)
                event_queue.put_nowait({"event": "stage", "node": node_name, "icon": icon, "label": label})
            elif node_name in NODE_LABELS:
                icon, label = NODE_LABELS[node_name]
                event_queue.put_nowait({"event": "stage", "node": node_name, "icon": icon, "label": label})

        elif mode == "updates" and isinstance(data, dict) and not namespace:
            for partial in data.values():
                if isinstance(partial, dict):
                    accumulated.update(partial)

    if prev_node is not None:
        print(f"[PROGRESS][timing][outer] node={prev_node} duration={time.monotonic() - prev_ts:.2f}s (final)")

    accumulated["_last_node"] = last_node
    return accumulated


async def _drain_sql_progress_queue(sql_queue: "asyncio.Queue", event_queue: "asyncio.Queue") -> None:
    """SQL Agent 내부 진행 큐를 읽어 event_queue로 릴레이한다.
    None sentinel을 받으면 종료한다."""
    prev_node: str | None = None
    prev_ts: float = time.monotonic()
    while True:
        ev = await sql_queue.get()
        if ev is None:
            if prev_node is not None:
                print(f"[PROGRESS][timing][sql] node={prev_node} duration={time.monotonic() - prev_ts:.2f}s (final)")
            return
        node_name = ev.get("node")
        now = time.monotonic()
        if prev_node is not None:
            print(f"[PROGRESS][timing][sql] node={prev_node} duration={now - prev_ts:.2f}s")
        prev_node = node_name
        prev_ts = now
        if node_name in NODE_LABELS:
            icon, label = NODE_LABELS[node_name]
            event_queue.put_nowait({"event": "stage", "node": node_name, "icon": icon, "label": label})


async def stream_agent(
    question: str,
    model: str = "GPT-OSS",
    history: list | None = None,
    thread_id: str = "default",
) -> AsyncGenerator[dict, None]:
    """각 노드 진행 stage 이벤트를 yield하고 마지막에 done 이벤트를 yield한다.

    외부 그래프의 진행 이벤트와 SQL Agent 내부 진행 이벤트(asyncio.Queue로 전달됨)를
    하나의 event_queue로 합쳐서(producer-consumer) 순서대로 yield한다.
    """
    # SQL Agent 쪽과 동일한 키 규칙(thread_id or "default")으로 정규화해야
    # 같은 progress 큐를 공유한다.
    thread_id = thread_id or "default"

    initial = {
        "question":  question,
        "messages":  _build_messages(history or [], question),
        "t0":        time.monotonic(),
        "model":     model,
        "thread_id": thread_id,
    }

    event_queue: asyncio.Queue = asyncio.Queue()
    sql_queue = get_progress_queue(thread_id)

    async def _run_outer_graph() -> dict:
        try:
            return await _drain_outer_graph(initial, event_queue)
        finally:
            event_queue.put_nowait(_STREAM_DONE_SENTINEL)

    outer_task = asyncio.create_task(_run_outer_graph())
    sql_task = asyncio.create_task(_drain_sql_progress_queue(sql_queue, event_queue))

    try:
        while True:
            item = await event_queue.get()
            if item is _STREAM_DONE_SENTINEL:
                break
            yield item
    finally:
        # 외부 그래프가 끝났으므로 SQL 진행 큐 relay도 정리한다.
        sql_task.cancel()
        try:
            await sql_task
        except asyncio.CancelledError:
            pass

    accumulated = await outer_task
    last_node = accumulated.pop("_last_node", None)

    yield {
        "event":     "done",
        "answer":    accumulated.get("answer", ""),
        "payload":   accumulated.get("payload", {}),
        "last_node": last_node,
    }
