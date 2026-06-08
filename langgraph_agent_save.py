from __future__ import annotations
import asyncio
import json
import os
import re
import time
import uuid
from typing import Annotated, Any, AsyncGenerator, List, Optional
from dotenv import load_dotenv
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition
from typing_extensions import TypedDict

# ── [DISABLED] 미설치/미존재 파일 의존 임포트 ─────────────────────────────────────
from langchain_openai import ChatOpenAI
import pandas as pd
import yaml
from config import API_BASE_URL, CREDENTIAL_KEY, LLM_MODEL, SEND_SYSTEM_NAME, USER_ID
from tools.calculator import calculator
from tools.get_lot_info import get_lot_info
from tools.web_search import web_search
from utils.csv_history import csv_manager
from utils.rag_api_utils import APIHubEmbeddings, Config, search_ragaas_docs
from sql_agent_node import sql_agent_node, SQLAgentState

# ── 설정 ──────────────────────────────────────────────────────────────────────
NODE_DELAY_SEC = 0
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
    use_previous_result: bool | None  # recall_router 판단 결과
    selected_csv_paths:  Optional[List[str]]
    thread_id:           str | None
    tool_calls:          Optional[list]

# ── OpenAI LLM 설정 ────────────────────────────────────────────────────────────
os.environ['OPENAI_API_KEY'] = 'api_key'
llm = ChatOpenAI(
    base_url=API_BASE_URL,
    model=LLM_MODEL,
    default_headers={
        "x-dep-ticket":      CREDENTIAL_KEY,
        'Send-System-Name':  SEND_SYSTEM_NAME,  # 전달받은 Send-System-Name
        "User-Id":           USER_ID,
        "User-Type":         USER_ID,           # 유저 AD ID
        "Prompt-Msg-Id":     str(uuid.uuid4()),
        "Completion-Msg-Id": str(uuid.uuid4()),
    }
)
router_llm = llm.with_config(temperature=0)  # 라우터는 100% 결정적

config     = Config()
embeddings = APIHubEmbeddings(
    api_url=config.EMBEDDING_URL,
    api_token=config.X_DEP_TICKET,  # 필요 없으면 None
)

# ── 공통 유틸 ─────────────────────────────────────────────────────────────────
async def _delay():
    if NODE_DELAY_SEC and NODE_DELAY_SEC > 0:
        await asyncio.sleep(NODE_DELAY_SEC)

def _col_label(field: str) -> str:
    return " ".join(w.capitalize() for w in field.replace("_", " ").split())

# ── 1. Tool Agent ──────────────────────────────────────────────────────────────
_tool_list = [calculator, get_lot_info]
_tool_node  = ToolNode(_tool_list)
_llm_tool   = llm.bind_tools(_tool_list)

SYSTEM_PROMPT_TOOL = (
    "너는 한국어로만 대답하는 최고의 Tool Agent다. "
    "사용자 요청에 맞는 Tool을 골라 사용하고, 항상 정확하고 자신감 있게 한국어로 답변한다."
)

async def tool_agent(state: State) -> dict:
    messages = list(state["messages"])
    if not any(isinstance(m, SystemMessage) for m in messages):
        messages.insert(0, SystemMessage(content=SYSTEM_PROMPT_TOOL))
    response = _llm_tool.invoke(messages)
    if getattr(response, "tool_calls", None):
        return {"messages": [response]}
    elapsed = int((time.monotonic() - state.get("t0", time.monotonic())) * 1000)
    answer  = response.content
    payload = {
        "status":   {"label": "Q:AI · Tool", "detail": f"Tool 활용 응답 · {elapsed}ms", "latency_ms": elapsed},
        "insights": [answer],
    }
    return {"messages": [response], "answer": answer, "payload": payload}

tool_graph = StateGraph(State)
tool_graph.add_node("agent", tool_agent)
tool_graph.add_node("tools", _tool_node)
tool_graph.set_entry_point("agent")
tool_graph.add_conditional_edges("agent", tools_condition)
tool_graph.add_edge("tools", "agent")
tool_app = tool_graph.compile()

# ── 2. SQL Agent ───────────────────────────────────────────────────────────────
async def sql_agent_wrapper(state):
    elapsed = int((time.monotonic() - state.get("t0", time.monotonic())) * 1000)
    ts      = time.strftime('%H:%M:%S')
    print(f'[{ts}] [sql_agent_wrapper] === SQL Agent 시작 ===')

    question           = state["messages"][-1].content
    print(f'[{ts}] [sql_agent_wrapper] 질문: {question[:100]}...')

    schema_context     = state.get("schema_context", "")
    selected_csv_paths = state.get("selected_csv_paths", [])
    use_previous       = state.get("use_previous_result", False)
    print(f'[{ts}] [sql_agent] 지난 데이터 사용 여부: {use_previous}')

    csv_context = ""
    if use_previous and selected_csv_paths:
        csv_sections = []
        for idx, csv_path in enumerate(selected_csv_paths):
            if os.path.exists(csv_path):
                try:
                    df = pd.read_excel(csv_path)
                    csv_sections.append(f"""
### 이전 결과 {idx+1}: {csv_path}
데이터 샘플 (최대 5 행):
{df.head().to_string()}
컬럼: {list(df.columns)}
""")
                except Exception as e:
                    print(f"Warning: Could not read {csv_path}: {e}")
        if csv_sections:
            csv_context = "\n".join(csv_sections)
            print(f'[{ts}] [sql_agent_wrapper] 지난 데이터 확인: {csv_sections}...')

    result          = sql_agent_node({"question": question})
    print(f'[{ts}] [sql_agent_wrapper] Call SQL Agent: {result}...')

    final_sql       = result.get("final_sql", "")
    data            = result.get("data", pd.DataFrame())
    rows, columns   = [], []
    if data is not None and not data.empty:
        rows    = [
            {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in row.items()}
            for row in data.to_dict(orient="records")
        ]
        columns = list(data.columns)
    selected_tables = result.get("selected_tables", [])
    error           = result.get("error")
    print(f'[{ts}] [sql_agent_wrapper] Return data: {data}...')

    if error:
        print(f'[{ts}] [sql_agent_wrapper] 오류 발생: {error}')
        return {"messages": [AIMessage(content=f"SQL 생성 중 오류 발생: {error}")]}

    print(f'[{ts}] [sql_agent_wrapper] SQL 생성 완료')
    print(f'[{ts}] [sql_agent_wrapper] 선택된 테이블: {selected_tables}')

    response_content = f"""SQL 쿼리가 생성되었습니다: data shape : {data.shape}
```sql
{final_sql}
```
**선택된 테이블:** {', '.join(selected_tables) if selected_tables else '없음'}
"""
    response = AIMessage(content=response_content)

    messages = list(state.get("messages", []))
    for msg in messages:
        if isinstance(msg, HumanMessage):
            question = msg.content
            break

    explain_prompt = (
        f"사용자 질문: {question}\n"
        f"실행된 SQL:\n{final_sql}\n\n"
        f"조회 결과: 총 {len(rows)}개 행, 컬럼: {', '.join(columns)}\n\n"
        f"위 SQL 실행 결과를 한국어로 2~3문장으로 간결하게 설명해줘."
    )
    try:
        response    = await llm.ainvoke([HumanMessage(content=explain_prompt)])
        explanation = response.content.strip()
    except Exception:
        explanation = f"SQL 실행 완료: 총 {len(rows)}개 행이 조회되었습니다."

    payload = {
        "status": {
            "label":      "Q:AI · SQL",
            "detail":     f"SQL 데이터 응답 · {elapsed}ms",
            "latency_ms": elapsed,
        },
        "insights": [explanation],
        "table": {
            "title":    'test',
            "subtitle": f"총 {len(rows)}개 결과",
            "columns":  [{"field": c, "label": _col_label(c)} for c in columns],
            "rows":     rows,
            "csv_name": "query_result.csv",
        },
        "sql": final_sql,
    }
    print(f'👌payload :{payload}')
    return {
        "messages": [AIMessage(content=explanation)],
        "answer":   explanation,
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
    # "spotfire": {
    #     "index": ...,
    #     "name":  "TIBCO Spotfire 사용자 가이드",
    # },
    "standard": {
        "index": "fdry_qa_standard_m3_v20250729",
        "name":  "Foundry 표준문서",
    },
}

async def rag_agent(state):
    if not RAG_CONFIG:
        return {"messages": [AIMessage(content="문서 DB 가 없습니다.")]}

    q = state["messages"][-1].content

    chosen = (
        ChatPromptTemplate.from_template(
            "질문: {q}\n가능한 키: {options}\n위 질문에 맞는 키 하나만 출력 (설명 없이):"
        ) | router_llm
    ).invoke({
        "q":       q,
        "options": ", ".join(RAG_CONFIG.keys()),
    }).content.strip().lower()

    db_key   = next((k for k in RAG_CONFIG if k.lower() in chosen), list(RAG_CONFIG)[0])
    n_num    = 5
    doc_text = search_ragaas_docs(
        RAG_CONFIG[db_key]['index'], config.X_DEP_TICKET, config.RAG_API_KEY, q, n_num
    )
    context = "\n\n".join([
        doc_text["hits"]["hits"][i]['_source']['merge_title_content']
        for i in range(n_num)
    ])

    response = llm.invoke([
        SystemMessage(content=f"너는 {RAG_CONFIG[db_key]['name']} 전문가다. 아래 문서만 보고 한국어로 정확히 답해."),
        HumanMessage(content=q),
        SystemMessage(content=f"참고 문서:\n{context}"),
    ])
    response.additional_kwargs = {
        **response.additional_kwargs,
        "agent":      "rag_agent",
        "agent_name": "RAG",
    }

    elapsed = int((time.monotonic() - state.get("t0", time.monotonic())) * 1000)
    answer  = response.content
    payload = {
        "status":   {"label": f"Q:AI · {RAG_CONFIG[db_key]['name']}", "detail": f"문서 검색 완료 · {elapsed}ms", "latency_ms": elapsed},
        "insights": [answer],
    }
    return {"messages": [response], "answer": answer, "payload": payload}

rag_graph = StateGraph(State)
rag_graph.add_node("rag", rag_agent).set_entry_point("rag").add_edge("rag", END)
rag_app = rag_graph.compile()

# ── 4. Normal Agent ────────────────────────────────────────────────────────────
WEAK_KEYWORDS = ["모르", "모름", "모르겠", "웹 검색", "구글 검색", "인터넷", "검색",
                 "뉴스", "알 수 없", "확인", "ㅠ", "ㅋ", "ㅎ"]

async def normal_agent(state):
    q        = state["messages"][-1].content
    messages = list(state["messages"])
    if not any(isinstance(m, SystemMessage) for m in messages):
        messages.insert(0, SystemMessage(
            content="너는 친절하고 재치 있는 한국어 AI 어시스턴트야. 자연스럽게 대화하고, 3문장 이상으로 답변해."
        ))
    try:
        response         = llm.invoke(messages)
        response.content = response.content.strip()
        response.additional_kwargs = {
            **response.additional_kwargs,
            "agent":      "normal_agent",
            "agent_name": "Normal",
        }
        if any(kw in response.content.lower() for kw in WEAK_KEYWORDS):
            raise Exception("약한 답변 감지")
        elapsed = int((time.monotonic() - state.get("t0", time.monotonic())) * 1000)
        answer  = response.content
        payload = {
            "status":   {"label": "Q:AI · Conversation", "detail": f"일반 응답 · {elapsed}ms", "latency_ms": elapsed},
            "insights": [answer],
        }
        return {"messages": [response], "answer": answer, "payload": payload}
    except Exception:
        print("Normal → 웹검색 폴백")
        try:
            search_result = web_search.invoke({"query": q})
            prompt        = f"""사용자 질문: {q}

아래는 실시간 검색 결과입니다:
{search_result}

이 결과를 보고:
1. 가장 신뢰할 만한 정보 2~3개만 요약
2. 핵심 결론
3. 출처 링크 포함
4. 자연스럽고 친절한 한국어로 답변:"""
            response         = llm.invoke(prompt)
            response.additional_kwargs = {
                **response.additional_kwargs,
                "agent":      "normal_agent",
                "agent_name": "Web",
            }
            response.content += "\n\n**참고 링크**:\n" + str(search_result)
            elapsed = int((time.monotonic() - state.get("t0", time.monotonic())) * 1000)
            answer  = response.content
            payload = {
                "status":   {"label": "Q:AI · Web Search", "detail": f"웹검색 응답 · {elapsed}ms", "latency_ms": elapsed},
                "insights": [answer],
            }
            return {"messages": [response], "answer": answer, "payload": payload}
        except Exception as e:
            answer = f"검색 중 오류: {e}"
            return {"messages": [AIMessage(content=answer)], "answer": answer, "payload": {}}

normal_graph = StateGraph(State)
normal_graph.add_node("web", normal_agent).set_entry_point("web").add_edge("web", END)
normal_app = normal_graph.compile()

# ── 5. Aggregator ──────────────────────────────────────────────────────────────
def aggregator(state):
    """여러 에이전트의 결과를 합쳐서 최종 답변 생성"""
    messages = state.get("messages", [])
    print('aggregator!!')
    print(messages)
    if not messages:
        return {"messages": [AIMessage(content="결과가 없습니다.")], "answer": "결과가 없습니다.", "payload": {}}

    results = []
    for msg in messages:
        if isinstance(msg, AIMessage):
            agent_type = msg.additional_kwargs.get("agent", "unknown")
            agent_name = msg.additional_kwargs.get("agent_name", "Unknown")
            content    = msg.content
            results.append({
                "agent_type": agent_type,
                "agent_name": agent_name,
                "content":    content,
            })

    original_question = state["messages"][-1].content
    results_text      = "\n\n".join([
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
    final_response = llm.invoke(prompt)
    final_response.additional_kwargs = {
        "agent":      "aggregator",
        "agent_name": "Multi-Agent",
        "sources":    results,
    }

    elapsed = int((time.monotonic() - state.get("t0", time.monotonic())) * 1000)
    answer  = final_response.content
    payload = {
        "status":   {"label": "Q:AI · Multi-Agent", "detail": f"다중 에이전트 통합 · {elapsed}ms", "latency_ms": elapsed},
        "insights": [answer],
        "sources":  results,
    }
    return {"messages": [final_response], "answer": answer, "payload": payload}

# ── 메인 라우터 ────────────────────────────────────────────────────────────────
main_router = (ChatPromptTemplate.from_template(
    """다음 질문을 분류하여 필요한 에이전트를 선택하세요. 여러 에이전트를 선택해도 됩니다.

[tool] - 다음 경우에 선택:
- 주식 차트 요청 (예: "삼성전자 차트", "TSLA 차트", "비트코인 차트")
- 계산 요청 (예: "100+200 계산", "(50*3)/2")
- 주식/코인 관련 질문
- Lot, LOT, 랏 정보

[sql] - 다음 경우에 선택:
- 데이터베이스 조회 요청
- 테이블 데이터 검색
- SQL 쿼리 관련 질문
- master list, fra 등 데이터 조회

[rag] - 다음 경우에 선택:
- 문서 검색 요청
- Foundry 표준문서 관련 질문
- QSS, BOB, WOW 기준 등 문서 내용 질문
- 가이드, 매뉴얼 관련 질문

[normal] - 다음 경우에 선택:
- 일반 대화
- 날씨, 뉴스, 시사 등 웹 검색 필요한 질문
- 위 카테고리에 속하지 않는 모든 질문

질문: {q}

답변 (필요한 에이전트를 쉼표로 구분하여 선택, 예: tool,sql 또는 rag 또는 normal):"""
) | router_llm)

recall_router_prompt = (ChatPromptTemplate.from_template(
    """사용자 질문을 분석하여 이전 쿼리 결과 (테이블/CSV) 가 필요한지 판단하라.

[Y 라고 판단하는 경우]
- "이어서", "그 중에서", "위 결과에서" 등 참조 표현
- "정렬만 다시", "필터링해서", "추출해서" 등 재가공 요청
- "비교해줘", "차이점이 뭐야", "변화량이 얼마야" 등 비교 분석
- "1 위만", "상위 10 개만", "조건에 맞는 것만" 등 추가 필터링

[N 라고 판단하는 경우]
- 완전히 새로운 주제
- 독립적인 조회 요청
- 이전 결과와 무관한 질문

질문: {q}

답변 (Y 또는 N 만):"""
) | router_llm)


def recall_router_node(state):
    """[메인 라우터] 이전 결과 필요 여부만 빠르게 판단"""
    print(state["messages"])
    question = state["messages"][-1].content
    try:
        response = recall_router_prompt.invoke({"q": question})
        recall   = response.content.strip().upper()
        if "Y" in recall and "N" not in recall:
            use_previous = True
        elif "N" in recall and "Y" not in recall:
            use_previous = False
        else:
            use_previous = False
        print(f"[recall_router] 질문: {question[:50]}... → 응답: '{recall}' → {'Y (이전 결과 사용)' if use_previous else 'N (새로운 조회)'}")
    except Exception as e:
        print(f"[recall_router] 오류: {e}")
        use_previous = False
    return {"use_previous_result": use_previous}


def csv_selector(state):
    """[메인 라우터] 실제로 필요할 때만 CSV 선택 (Y 일 때만 호출됨)"""
    question  = state["messages"][-1].content
    thread_id = state.get("thread_id", "default")

    all_csv_info = csv_manager.get_all_paths(thread_id=thread_id)
    print(f"[csv_selector] thread_id: {thread_id}, 사용 가능한 이전 결과: {len(all_csv_info)}개")
    if not all_csv_info:
        print("[csv_selector] 이전 결과 없음 → 빈 목록 반환")
        return {"selected_csv_paths": []}

    recent_csv_info = all_csv_info[-5:] if len(all_csv_info) > 5 else all_csv_info
    history_text    = "\n".join([
        f"[{i+1}] 경로: {info['path']}\n 테이블: {info.get('table_name', 'N/A')}\n SQL: {info.get('sql', 'N/A')[:150]}..."
        for i, info in enumerate(recent_csv_info)
    ])
    prompt = f"""사용자 질문: {question}

사용 가능한 이전 쿼리 결과 (최근 5 개):
{history_text}

위 목록 중 사용자 질문에 가장 관련 있는 파일 경로를 최대 3 개 선택하세요.
없으면 빈 배열 반환.
JSON 배열 형식으로 경로만 반환 (예: ["query_results/query_result_20250101_120000.xlsx"])
다른 설명 없이 JSON 만 출력하세요.
"""
    try:
        result         = llm.invoke(prompt)
        print(f"[csv_selector] LLM 응답: {result.content[:200]}")
        selected_paths = json.loads(result.content.strip())
        if not isinstance(selected_paths, list):
            print(f"[csv_selector] 경고: 리스트가 아님 → {type(selected_paths)}")
            selected_paths = []
        print(f"[csv_selector] 선택된 파일: {len(selected_paths)}개 → {selected_paths}")
    except json.JSONDecodeError as e:
        print(f"[csv_selector] JSON 파싱 오류: {e}")
        print(f"[csv_selector] 원본 응답: {result.content}")
        selected_paths = []
    except Exception as e:
        print(f"[csv_selector] 오류: {e}")
        selected_paths = []
    return {"selected_csv_paths": selected_paths}


def should_use_csv(state):
    """조건부 라우팅: 이전 결과 사용 여부로 분기"""
    return "csv_selector" if state.get("use_previous_result") else "route"


def route(state):
    """라우터: 질문에 따라 적절한 에이전트 (들) 로 라우팅"""
    try:
        ans = main_router.invoke({"q": state["messages"][-1].content}).content.strip().lower()
        print(f"[route] 라우팅 결과: {ans}")
    except Exception as e:
        print(f"[route] 라우팅 오류: {e}")
        ans = "normal"

    selected_agents = []
    if "tool"   in ans: selected_agents.append("tool")
    if "sql"    in ans: selected_agents.append("sql")
    if "rag"    in ans: selected_agents.append("rag")
    if "normal" in ans: selected_agents.append("normal")

    print('selected_agents!!')
    print(selected_agents)
    if not selected_agents:
        selected_agents = ["normal"]
    if len(selected_agents) == 1:
        return selected_agents[0]
    return "multi_agent"


# ── multi_agent_executor ───────────────────────────────────────────────────────
def multi_agent_executor(state):
    """여러 에이전트를 병렬로 실행하고 결과 수집"""
    question        = state["messages"][-1].content
    ans             = main_router.invoke({"q": question}).content.strip().lower()
    selected_agents = []
    if "tool"   in ans: selected_agents.append("tool")
    if "sql"    in ans: selected_agents.append("sql")
    if "rag"    in ans: selected_agents.append("rag")
    if "normal" in ans: selected_agents.append("normal")

    print('multi_agent!!')
    print(selected_agents)
    if not selected_agents:
        selected_agents = ["normal"]

    agent_results = []
    last_answer   = None
    last_payload  = None
    for agent_type in selected_agents:
        if   agent_type == "tool":   result = tool_app.invoke(state)
        elif agent_type == "sql":    result = sql_app.invoke(state)
        elif agent_type == "rag":    result = rag_app.invoke(state)
        elif agent_type == "normal": result = normal_app.invoke(state)
        agent_results.extend(result.get("messages", []))
        last_answer  = result.get("answer")
        last_payload = result.get("payload")

    update = {"messages": agent_results}
    if last_answer:  update["answer"]  = last_answer
    if last_payload: update["payload"] = last_payload
    return update


# ── 메인 그래프 ────────────────────────────────────────────────────────────────
def _build_graph():
    graph = StateGraph(State)
    graph.add_node("recall_router", recall_router_node)  # 1단계: 이전 결과 필요 여부 판단
    graph.add_node("csv_selector",  csv_selector)        # 2단계: 관련 CSV 선택 (선택적)
    graph.add_node("route",         lambda s: s)         # 에이전트 라우팅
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
        {
            "csv_selector": "csv_selector",  # Y: CSV 선택 후 route
            "route":        "route",          # N: 바로 라우팅
        }
    )
    graph.add_edge("csv_selector", "route")
    graph.add_conditional_edges(
        "route",
        route,
        {
            "tool":        "tool",
            "sql":         "sql",
            "rag":         "rag",
            "normal":      "normal",
            "multi_agent": "multi_agent",
        }
    )
    for n in ["tool", "sql", "rag", "normal"]:
        graph.add_edge(n, END)
    graph.add_edge("multi_agent", "aggregator")
    graph.add_edge("aggregator",  END)
    return graph.compile()

_graph = _build_graph()

# ── 공개 API ───────────────────────────────────────────────────────────────────
async def run_agent(question: str, model: str = "GPT-OSS") -> tuple[str, dict[str, Any]]:
    print("🔥 run_agent 진입", flush=True)
    state = await _graph.ainvoke({"question": question, "t0": time.monotonic(), "model": model})
    return state.get("answer", ""), state.get("payload", {})


async def stream_agent(question: str, model: str = "GPT-OSS") -> AsyncGenerator[dict, None]:
    """Yield stage events for each node, then a final done event."""
    print("🔥 run_agent 진입", flush=True)
    initial = {
        "question": question,
        "messages": [HumanMessage(content=question)],
        "t0":       time.monotonic(),
        "model":    model,
    }
    accumulated: dict     = dict(initial)
    last_node: str | None = None

    async for event in _graph.astream(initial, stream_mode="updates"):
        print("🔥 event 결과", flush=True)
        print(event)
        for node_name, partial in event.items():
            print("🔥 node name", flush=True)
            print(node_name)
            icon, label = NODE_LABELS.get(node_name, ("auto_awesome", node_name))
            yield {"event": "stage", "node": node_name, "icon": icon, "label": label}
            if isinstance(partial, dict):
                accumulated.update(partial)
            last_node = node_name

    print('🔥 누적!!!')
    print(accumulated)
    yield {
        "event":     "done",
        "answer":    accumulated.get("answer", ""),
        "payload":   accumulated.get("payload", {}),
        "last_node": last_node,
    }
