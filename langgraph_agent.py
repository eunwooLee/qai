from __future__ import annotations
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

RESULT_DIR = Path(__file__).resolve().parent / "qai_result"
RESULT_DIR.mkdir(exist_ok=True)


from utils.json_encoder import SafeEncoder as _SafeEncoder


def _save_result(tabs: list[dict], node: str = "sql") -> str:
    """
    tabs = [{"title": str, "columns": [...], "rows": [...]}, ...]
    qai_result/{node}_{timestamp}_{uuid}.json 에 저장하고 파일명(확장자 제외)을 반환.
    """
    rid = str(uuid.uuid4())
    KST = timezone(timedelta(hours=9))
    ts  = datetime.now(KST).strftime("%Y%m%d_%H%M%S")
    filename = f"{node}_{ts}_{rid}"
    (RESULT_DIR / f"{filename}.json").write_text(
        json.dumps({"tabs": tabs}, ensure_ascii=False, cls=_SafeEncoder), encoding="utf-8"
    )
    return filename
from typing import Any, AsyncGenerator, List, Optional
from dotenv import load_dotenv
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition
from typing_extensions import Annotated, TypedDict
import pandas as pd
from tools.calculator import calculator
from tools.get_lot_info import get_lot_info
from tools.web_search import web_search
from utils.csv_history import csv_manager
from utils.rag_api_utils import search_ragaas_docs
from sql_agent_node import sql_agent_node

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
    "agent":         ("psychology",    "LLM 추론 중"),
    "tools":         ("handyman",      "도구 실행 중"),
}

# ── State ─────────────────────────────────────────────────────────────────────
class State(TypedDict, total=False):
    question:            str
    route:               str
    sql:                 str
    answer:              str
    rows:                list
    columns:             list
    sql_error:           str
    payload:             dict
    t0:                  float
    model:               str
    messages:            Annotated[list[BaseMessage], add_messages]
    skill:               Optional[List[str]]
    schema_context:      Optional[str]
    use_previous_result: bool | None
    selected_csv_paths:  Optional[List[str]]
    thread_id:           str | None
    tool_calls:          Optional[list]

# ── Gemini LLM 설정 ───────────────────────────────────────────────────────────
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

_API_KEY = os.getenv("GOOGLE_API_KEY")

_llm_flash = ChatGoogleGenerativeAI(model="gemini-2.5-flash",      google_api_key=_API_KEY)
_llm_lite  = ChatGoogleGenerativeAI(model="gemini-2.5-flash-lite", google_api_key=_API_KEY)

_MODEL_MAP = {
    "GPT-OSS": _llm_lite,
    "GaussO4": _llm_flash,
}

def _get_llm(model: str):
    return _MODEL_MAP.get(model, _llm_lite)

router_llm = _llm_lite

# ── 공통 유틸 ─────────────────────────────────────────────────────────────────
def _col_label(field: str) -> str:
    return " ".join(w.capitalize() for w in field.replace("_", " ").split())

# ── 1. Tool Agent ──────────────────────────────────────────────────────────────
_tool_list = [calculator, get_lot_info]
_tool_node  = ToolNode(_tool_list)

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


SYSTEM_PROMPT_TOOL = (
    "너는 한국어로만 대답하는 최고의 Tool Agent다. "
    "사용자 요청에 맞는 Tool을 골라 사용하고, 항상 정확하고 자신감 있게 한국어로 답변한다."
)


def _trim_tool_messages(messages: list) -> list:
    """LLM 호출 전 ToolMessage의 rows를 요약으로 교체해 컨텍스트 절약."""
    from langchain_core.messages import ToolMessage
    trimmed = []
    for m in messages:
        if isinstance(m, ToolMessage):
            try:
                data = json.loads(m.content)
                if isinstance(data, dict) and data.get("tabs"):
                    summary = {
                        "content": data.get("content", ""),
                        "tabs": [
                            {
                                "title": t["title"],
                                "row_count": len(t.get("rows", [])),
                                "columns": [c["field"] for c in t.get("columns", [])]
                            }
                            for t in data["tabs"]
                        ]
                    }
                    m = ToolMessage(
                        content=json.dumps(summary, ensure_ascii=False),
                        tool_call_id=m.tool_call_id,
                        name=m.name,
                    )
            except (json.JSONDecodeError, TypeError):
                pass
        trimmed.append(m)
    return trimmed


async def tool_agent(state: State) -> dict:
    from langchain_core.messages import ToolMessage
    messages = list(state["messages"])
    if not any(isinstance(m, SystemMessage) for m in messages):
        messages.insert(0, SystemMessage(content=SYSTEM_PROMPT_TOOL))
    llm_tool = _get_llm(state.get("model", "")).bind_tools(_tool_list)
    response = await llm_tool.ainvoke(_trim_tool_messages(messages))
    if getattr(response, "tool_calls", None):
        return {"messages": [response]}
    elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
    answer  = response.content

    tabs = []
    tool_names = []
    for m in state["messages"]:
        if isinstance(m, ToolMessage):
            if m.name:
                tool_names.append(m.name)
            try:
                data = json.loads(m.content)
                if isinstance(data, dict) and data.get("tabs"):
                    tabs.extend(data["tabs"])
            except (json.JSONDecodeError, TypeError):
                pass

    result_id   = _save_result(tabs, node="tool") if tabs else None
    thread_id   = state.get("thread_id")
    human_msgs  = [m for m in state["messages"] if isinstance(m, HumanMessage)]
    question    = human_msgs[-1].content if human_msgs else ""
    description = ", ".join(tool_names) if tool_names else "Tool 조회 결과"
    tabs_summary = [
        {"title": t["title"], "row_count": len(t.get("rows", [])), "columns": [c["field"] for c in t.get("columns", [])]}
        for t in tabs
    ]

    _record_result_history(
        result_id, thread_id,
        description=description,
        question=question,
        answer=answer,
        tabs_summary=tabs_summary,
    )

    payload = {
        "status":   {"label": "Q:AI · Tool", "detail": f"Tool 활용 응답 · {elapsed}s", "latency_ms": elapsed},
        "insights": [answer],
    }
    if result_id:
        payload["result_id"] = result_id
    return {"messages": [response], "answer": answer, "payload": payload}

tool_graph = StateGraph(State)
tool_graph.add_node("agent", tool_agent)
tool_graph.add_node("tools", _tool_node)
tool_graph.set_entry_point("agent")
tool_graph.add_conditional_edges("agent", tools_condition)
tool_graph.add_edge("tools", "agent")
tool_app = tool_graph.compile()

# ── 2. SQL Agent ───────────────────────────────────────────────────────────────
async def sql_agent_wrapper(state: State) -> dict:
    """
    Wrapper to integrate sql_agent_node with existing state format.
    This function calls the new SQL agent node and formats the output.
    """
    elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
    ts = time.strftime('%H:%M:%S')
    print(f'[{ts}] [sql_agent_wrapper] === SQL Agent 시작 ===')

    question = state["messages"][-1].content
    print(f'[{ts}] [sql_agent_wrapper] 질문: {question[:100]}...')

    use_previous       = state.get("use_previous_result", False)
    selected_csv_paths = state.get("selected_csv_paths", [])
    print(f'[{ts}] [sql_agent] 지난 데이터 사용 여부: {use_previous}')

    if use_previous and selected_csv_paths:
        csv_sections = []
        for idx, csv_path in enumerate(selected_csv_paths):
            if os.path.exists(csv_path):
                try:
                    df = pd.read_excel(csv_path)
                    csv_sections.append(f"### 이전 결과 {idx+1}: {csv_path}\n{df.head().to_string()}")
                except Exception as e:
                    print(f"Warning: {csv_path} 읽기 실패 - {e}")
        if csv_sections:
            print(f'[{ts}] [sql_agent_wrapper] 지난 데이터 확인: {csv_sections}...')

    model             = state.get("model", "GPT-OSS")
    thread_id         = state.get("thread_id")
    result            = await run_sql_agent_graph(question, model=model, thread_id=thread_id, selected_csv_paths=selected_csv_paths)
    print(f'[{ts}] [sql_agent_wrapper] Call SQL Agent: {result.get("final_answer", "")}...')

    final_sql      = result.get("final_sql", "")
    final_answer   = result.get("final_answer", "")
    title          = result.get("title", "")
    log_file_path  = result.get("log_file_path", "")
    conclude_reason = result.get("conclude_reason", "")
    keywords       = result.get("keywords", {})

    print(f'[{ts}] [sql_agent_wrapper] Call SQL Agent({log_file_path})\n{title}\n{final_answer}\n{final_sql}\n{conclude_reason}...')

    if conclude_reason == "time_limit_exceeded":
        final_answer['answer'] = '[Generation Interrupted(time limit reached): SQL이 완전하지 않을 수 있음. 주의 필요]\n' + final_answer['answer']
    elif conclude_reason == "max_trial_exceeded":
        final_answer['answer'] = '[Generation Interrupted(trial threshold reached): SQL이 완전하지 않을 수 있음. 주의 필요]\n' + final_answer['answer']

    data = result.get("dataframe", pd.DataFrame())
    if data is None:
        data = pd.DataFrame()
    rows, columns = [], []
    if not data.empty:
        rows    = data.replace({float('inf'): None, float('-inf'): None}).where(data.notna(), None).to_dict(orient="records")
        columns = list(data.columns)

    selected_tables = result.get("selected_tables", [])
    error           = result.get("error")

    print(f'[{ts}] [sql_agent_wrapper] Return data: {data.shape[0]} rows, {data.shape[1]} columns...')

    if error:
        print(f'[{ts}] [sql_agent_wrapper] 오류 발생: {error}')
        print(result.get("traceback", ""))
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
                "status":       {"label": "Q:AI · SQL Error", "detail": f"SQL 생성 중 오류 발생 · {elapsed}s", "latency_ms": elapsed},
                "insights":     [error_answer],
                "sql":          final_sql,
                "table":        None,
                "log_file_path": str(log_file_path),
            },
        }

    print(f'[{ts}] [sql_agent_wrapper] SQL 생성 완료')
    print(f'[{ts}] [sql_agent_wrapper] 선택된 테이블: {selected_tables}')

    tabs = [
        {
            "title":   title or "쿼리 결과",
            "columns": [{"field": c, "label": _col_label(c)} for c in columns],
            "rows":    rows,
        }
    ] if rows else []
    result_id = _save_result(tabs, node="sql") if tabs else None

    # 히스토리에 기록
    _record_result_history(
        result_id, thread_id,
        sql=final_sql,
        description=title or "쿼리 결과",
        table_name=", ".join(selected_tables) if selected_tables else "",
    )

    last_sql_summary = (
        final_answer['answer']
        + '\n\n[Keywords]\n' + str(keywords)
        + '\n\n[Risk point] ' + '\n*'.join(final_answer['caveats'])
    )
    payload = {
        "status":    {"label": "Q:AI · SQL", "detail": f"SQL 데이터 응답 · {elapsed}s", "latency_ms": elapsed},
        "insights":  [last_sql_summary],
        "tabs":      tabs,
        "result_id": result_id,
        "sql":           final_sql,
        "log_file_path": str(log_file_path),
        "keywords":      keywords,
    }

    print(f'👌payload insight:{payload["insights"]} \n👌payload logfile path:{payload["log_file_path"]}')
    return {
        "messages": [AIMessage(content=last_sql_summary)],
        "answer":   last_sql_summary,
        "payload":  payload,
        "rows":     rows,
        "columns":  columns,
        "sql":      final_sql,
    }


sql_graph = StateGraph(State)
sql_graph.add_node("agent", sql_agent_wrapper).set_entry_point("agent").add_edge("agent", END)
sql_app = sql_graph.compile()

# ── 3. RAG Agent ───────────────────────────────────────────────────────────────
RAG_CONFIG = {
    "standard": {
        "index": "fdry_qa_standard_m3_v20250729",
        "name":  "Foundry 표준문서",
    },
}

async def rag_agent(state: State) -> dict:
    if not RAG_CONFIG:
        return {"messages": [AIMessage(content="문서 DB 가 없습니다.")]}

    q = state["messages"][-1].content

    chosen = await (
        ChatPromptTemplate.from_template(
            "질문: {q}\n가능한 키: {options}\n위 질문에 맞는 키 하나만 출력 (설명 없이):"
        ) | router_llm
    ).ainvoke({"q": q, "options": ", ".join(RAG_CONFIG.keys())})

    db_key = next(
        (k for k in RAG_CONFIG if k.lower() in chosen.content.strip().lower()),
        list(RAG_CONFIG)[0],
    )

    n_num    = 5
    doc_text = search_ragaas_docs(RAG_CONFIG[db_key]["index"], "", "", q, n_num)
    context  = "\n\n".join([
        doc_text["hits"]["hits"][i]["_source"]["merge_title_content"]
        for i in range(n_num)
    ])

    llm      = _get_llm(state.get("model", ""))
    response = await llm.ainvoke([
        SystemMessage(content=f"너는 {RAG_CONFIG[db_key]['name']} 전문가다. 아래 문서만 보고 한국어로 정확히 답해."),
        HumanMessage(content=q),
        SystemMessage(content=f"참고 문서:\n{context}"),
    ])

    elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
    answer  = response.content
    payload = {
        "status":   {"label": f"Q:AI · {RAG_CONFIG[db_key]['name']}", "detail": f"문서 검색 완료 · {elapsed}s", "latency_ms": elapsed},
        "insights": [answer],
    }
    return {"messages": [response], "answer": answer, "payload": payload}

rag_graph = StateGraph(State)
rag_graph.add_node("rag", rag_agent)
rag_graph.set_entry_point("rag")
rag_graph.add_edge("rag", END)
rag_app = rag_graph.compile()

# ── 4. Normal Agent ────────────────────────────────────────────────────────────
WEAK_KEYWORDS = ["모르", "모름", "모르겠", "웹 검색", "구글 검색", "인터넷", "검색",
                 "뉴스", "알 수 없", "확인", "ㅠ", "ㅋ", "ㅎ"]

async def normal_agent(state: State) -> dict:
    q        = state["messages"][-1].content
    messages = list(state["messages"])
    if not any(isinstance(m, SystemMessage) for m in messages):
        messages.insert(0, SystemMessage(
            content="너는 친절하고 재치 있는 한국어 AI 어시스턴트야. 자연스럽게 대화하고, 3문장 이상으로 답변해."
        ))
    llm = _get_llm(state.get("model", ""))
    try:
        response         = await llm.ainvoke(messages)
        response.content = response.content.strip()
        if any(kw in response.content for kw in WEAK_KEYWORDS):
            raise Exception("약한 답변 감지")
        elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
        answer  = response.content
        payload = {
            "status":   {"label": "Q:AI · Conversation", "detail": f"일반 응답 · {elapsed}s", "latency_ms": elapsed},
            "insights": [answer],
        }
        return {"messages": [response], "answer": answer, "payload": payload}
    except Exception:
        print("Normal → 웹검색 폴백")
        try:
            search_result = web_search.invoke({"query": q})
            prompt = (
                f"사용자 질문: {q}\n\n"
                f"아래는 실시간 검색 결과입니다:\n{search_result}\n\n"
                f"이 결과를 보고:\n"
                f"1. 가장 신뢰할 만한 정보 2~3개만 요약\n"
                f"2. 핵심 결론\n"
                f"3. 출처 링크 포함\n"
                f"4. 자연스럽고 친절한 한국어로 답변:"
            )
            response         = await llm.ainvoke(prompt)
            response.content += "\n\n**참고 링크**:\n" + str(search_result)
            elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
            answer  = response.content
            payload = {
                "status":   {"label": "Q:AI · Web Search", "detail": f"웹검색 응답 · {elapsed}s", "latency_ms": elapsed},
                "insights": [answer],
            }
            return {"messages": [response], "answer": answer, "payload": payload}
        except Exception as e:
            answer = f"검색 중 오류: {e}"
            elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
            payload = {
                "status":   {"label": "Q:AI · 오류", "detail": f"응답 생성 실패 · {elapsed}s", "latency_ms": elapsed},
                "insights": [answer],
            }
            return {"messages": [AIMessage(content=answer)], "answer": answer, "payload": payload}

normal_graph = StateGraph(State)
normal_graph.add_node("web", normal_agent)
normal_graph.set_entry_point("web")
normal_graph.add_edge("web", END)
normal_app = normal_graph.compile()

# ── 5. Aggregator ──────────────────────────────────────────────────────────────
async def aggregator(state: State) -> dict:
    messages = state.get("messages", [])
    if not messages:
        answer = "결과가 없습니다."
        return {"messages": [AIMessage(content=answer)], "answer": answer, "payload": {
            "status":   {"label": "Q:AI · 오류", "detail": "에이전트 결과 없음"},
            "insights": [answer],
        }}

    results = [
        {
            "agent_type": msg.additional_kwargs.get("agent", "unknown"),
            "agent_name": msg.additional_kwargs.get("agent_name", "Unknown"),
            "content":    msg.content,
        }
        for msg in messages if isinstance(msg, AIMessage)
    ]

    original_question = state["messages"][-1].content
    results_text = "\n\n".join([
        f"=== {r['agent_name']} Agent 결과 ===\n{r['content']}"
        for r in results
    ])
    prompt = (
        f"사용자 질문: {original_question}\n\n"
        f"아래는 여러 에이전트가 제공한 결과입니다:\n{results_text}\n\n"
        f"이 결과들을 종합하여:\n"
        f"1. 각 에이전트의 핵심 정보를 요약\n"
        f"2. 정보 간의 연관성을 찾아 통합\n"
        f"3. 중복되는 내용은 정리\n"
        f"4. 사용자 질문에 대한 완전한 답변 제공\n"
        f"5. 자연스럽고 친절한 한국어로 답변\n\n"
        f"답변:"
    )
    llm            = _get_llm(state.get("model", ""))
    final_response = await llm.ainvoke(prompt)
    final_response.additional_kwargs = {
        "agent":      "aggregator",
        "agent_name": "Multi-Agent",
        "sources":    results,
    }

    elapsed = round(time.monotonic() - state.get("t0", time.monotonic()), 1)
    answer  = final_response.content
    payload = {
        "status":   {"label": "Q:AI · Multi-Agent", "detail": f"다중 에이전트 통합 · {elapsed}s", "latency_ms": elapsed},
        "insights": [answer],
        "sources":  results,
    }
    return {"messages": [final_response], "answer": answer, "payload": payload}

# ── 메인 라우터 ────────────────────────────────────────────────────────────────
main_router = (ChatPromptTemplate.from_template(
    """다음 질문을 분류하여 필요한 에이전트를 선택하세요. 여러 에이전트를 선택해도 됩니다.

[tool] - 다음 경우에 선택:
- 계산 요청 (예: "100+200 계산", "(50*3)/2")
- 수학 수식 계산
- Lot, LOT, 랏 정보 조회

[sql] - 다음 경우에 선택:
- 데이터베이스 조회 요청
- 테이블 데이터 검색
- master list, fra, 설비 등 데이터 조회

[rag] - 다음 경우에 선택:
- 문서 검색 요청
- Foundry 표준문서 관련 질문
- QSS, BOB, WOW 기준 등 문서 내용 질문
- 가이드, 매뉴얼 관련 질문

[normal] - 다음 경우에 선택:
- 일반 대화
- 날씨, 뉴스, 시사 등 웹 검색이 필요한 질문
- 위 카테고리에 속하지 않는 모든 질문

질문: {q}

답변 (필요한 에이전트를 쉼표로 구분, 예: tool,sql 또는 rag 또는 normal):"""
) | router_llm)

recall_router_prompt = (ChatPromptTemplate.from_template(
    """사용자 질문을 분석하여 이전 쿼리 결과 (테이블/CSV)가 필요한지 판단하라.

[Y라고 판단하는 경우]
- "이어서", "그 중에서", "위 결과에서" 등 참조 표현
- "정렬만 다시", "필터링해서", "추출해서" 등 재가공 요청
- "비교해줘", "차이점이 뭐야", "변화량이 얼마야" 등 비교 분석
- "1위만", "상위 10개만", "조건에 맞는 것만" 등 추가 필터링

[N라고 판단하는 경우]
- 완전히 새로운 주제
- 독립적인 조회 요청
- 이전 결과와 무관한 질문

질문: {q}

답변 (Y 또는 N 만):"""
) | router_llm)


async def recall_router_node(state: State) -> dict:
    question = state["messages"][-1].content
    try:
        response = await recall_router_prompt.ainvoke({"q": question})
        recall   = response.content.strip().upper()
        if "Y" in recall and "N" not in recall:
            use_previous = True
        elif "N" in recall and "Y" not in recall:
            use_previous = False
        else:
            use_previous = False
        print(f"[recall_router] '{question[:50]}' → {recall} → {'이전 결과 사용' if use_previous else '새 조회'}")
    except Exception as e:
        print(f"[recall_router] 오류: {e}")
        use_previous = False
    return {"use_previous_result": use_previous}


async def csv_selector(state: State) -> dict:
    question  = state["messages"][-1].content
    thread_id = state.get("thread_id", "default")

    count = csv_manager.get_history_count(thread_id=thread_id)
    print(f"[csv_selector] thread_id={thread_id}, 이전 결과 {count}개")
    if count == 0:
        return {"selected_csv_paths": []}

    try:
        selected_paths = csv_manager.select_relevant(
            question=question,
            top_n=3,
            llm=_llm_lite,
            thread_id=thread_id,
        )
    except Exception as e:
        print(f"[csv_selector] 오류: {e}")
        selected_paths = []
    print(f"[csv_selector] 선택된 경로: {selected_paths}")
    return {"selected_csv_paths": selected_paths}


def should_use_csv(state: State) -> str:
    return "csv_selector" if state.get("use_previous_result") else "route"


async def route(state: State) -> str:
    try:
        ans = (await main_router.ainvoke({"q": state["messages"][-1].content})).content.strip().lower()
        print(f"[route] 라우팅 결과: {ans}")
    except Exception as e:
        print(f"[route] 오류: {e}")
        ans = "normal"

    selected = []
    if "tool"   in ans: selected.append("tool")
    if "sql"    in ans: selected.append("sql")
    if "rag"    in ans: selected.append("rag")
    if "normal" in ans: selected.append("normal")
    if not selected:
        selected = ["normal"]

    return selected[0] if len(selected) == 1 else "multi_agent"


# ── multi_agent_executor ───────────────────────────────────────────────────────
async def multi_agent_executor(state: State) -> dict:
    question = state["messages"][-1].content
    ans      = (await main_router.ainvoke({"q": question})).content.strip().lower()

    selected_agents = []
    if "tool"   in ans: selected_agents.append("tool")
    if "sql"    in ans: selected_agents.append("sql")
    if "rag"    in ans: selected_agents.append("rag")
    if "normal" in ans: selected_agents.append("normal")
    if not selected_agents:
        selected_agents = ["normal"]

    print(f"[multi_agent] 실행 에이전트: {selected_agents}")

    agent_results            = []
    last_answer: str | None  = None
    last_payload: dict | None = None

    for agent_type in selected_agents:
        if   agent_type == "tool":   result = await tool_app.ainvoke(state)
        elif agent_type == "sql":    result = await sql_app.ainvoke(state)
        elif agent_type == "rag":    result = await rag_app.ainvoke(state)
        elif agent_type == "normal": result = await normal_app.ainvoke(state)
        else:                        continue
        agent_results.extend(result.get("messages", []))
        last_answer  = result.get("answer")
        last_payload = result.get("payload")

    update: dict = {"messages": agent_results}
    if last_answer:  update["answer"]  = last_answer
    if last_payload: update["payload"] = last_payload
    return update


# ── 메인 그래프 ────────────────────────────────────────────────────────────────
def _build_graph():
    graph = StateGraph(State)
    graph.add_node("recall_router", recall_router_node)
    graph.add_node("csv_selector",  csv_selector)
    graph.add_node("route",         lambda s: s)
    graph.add_node("tool",          tool_app)
    graph.add_node("sql",           sql_app)
    graph.add_node("rag",           rag_app)
    graph.add_node("normal",        normal_app)
    graph.add_node("multi_agent",   multi_agent_executor)
    graph.add_node("aggregator",    aggregator)

    graph.set_entry_point("recall_router")
    graph.add_conditional_edges(
        "recall_router",
        should_use_csv,
        {"csv_selector": "csv_selector", "route": "route"},
    )
    graph.add_edge("csv_selector", "route")
    graph.add_conditional_edges(
        "route",
        route,
        {"tool": "tool", "sql": "sql", "rag": "rag", "normal": "normal", "multi_agent": "multi_agent"},
    )
    for n in ["tool", "sql", "rag", "normal"]:
        graph.add_edge(n, END)
    graph.add_edge("multi_agent", "aggregator")
    graph.add_edge("aggregator",  END)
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


async def stream_agent(
    question: str,
    model: str = "GPT-OSS",
    history: list | None = None,
    thread_id: str = "default",
) -> AsyncGenerator[dict, None]:
    """각 노드 진행 stage 이벤트를 yield하고 마지막에 done 이벤트를 yield한다."""
    initial = {
        "question":  question,
        "messages":  _build_messages(history or [], question),
        "t0":        time.monotonic(),
        "model":     model,
        "thread_id": thread_id,
    }
    accumulated: dict     = dict(initial)
    last_node: str | None = None

    async for namespace, mode, data in _graph.astream(initial, stream_mode=["updates", "debug"], subgraphs=True):
        if mode == "debug" and isinstance(data, dict) and data.get("type") == "task":
            node_name = data["payload"]["name"]
            last_node = node_name
            if node_name in NODE_LABELS:
                icon, label = NODE_LABELS[node_name]
                yield {"event": "stage", "node": node_name, "icon": icon, "label": label}

        elif mode == "updates" and isinstance(data, dict) and not namespace:
            for partial in data.values():
                if isinstance(partial, dict):
                    accumulated.update(partial)

    yield {
        "event":     "done",
        "answer":    accumulated.get("answer", ""),
        "payload":   accumulated.get("payload", {}),
        "last_node": last_node,
    }
