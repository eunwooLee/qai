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
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

# ── [DISABLED] 미설치/미존재 파일 의존 임포트 ─────────────────────────────────
# from langchain_openai import ChatOpenAI
# from langgraph.prebuilt import ToolNode, tools_condition
# import pandas as pd
# import yaml
# from config import API_BASE_URL, CREDENTIAL_KEY
# from tools.calculator import calculator
# from tools.generate_sql import generate_sql
# from tools.get_lot_info import get_lot_info
# from tools.run_sql import run_sql
# from tools.validate_sql import validate_sql
# from tools.web_search import web_search
# from utils.csv_history import csv_manager
# from utils.rag_api_utils import APIHubEmbeddings, Config, search_ragaas_docs

load_dotenv()

# ── 설정 ──────────────────────────────────────────────────────────────────────

NODE_DELAY_SEC = 0

NODE_LABELS = {
    "recall_router": ("psychology",   "질문 분석 중"),
    "route":         ("alt_route",    "라우팅 중"),
    "csv_selector":  ("table_chart",  "이전 결과 탐색 중"),
    "tool":          ("build",        "Tool 실행 중"),
    "sql":           ("database",     "데이터 조회 중"),
    "rag":           ("auto_stories", "문서 검색 중"),
    "normal":        ("chat",         "답변 생성 중"),
    "multi_agent":   ("account_tree", "다중 에이전트 실행 중"),
    "aggregator":    ("merge",        "결과 통합 중"),
}

# ── State ─────────────────────────────────────────────────────────────────────

class State(TypedDict, total=False):
    question: str
    route: str
    sql: str
    answer: str
    rows: list
    columns: list
    sql_error: str
    payload: dict
    t0: float
    model: str
    messages: Annotated[list[BaseMessage], add_messages]
    skill: Optional[List[str]]
    schema_context: Optional[str]
    use_previous_result: Optional[bool]
    selected_file_paths: Optional[List[str]]
    thread_id: Optional[str]
    tool_calls: Optional[list]

# ── LLM 초기화 (Gemini) ───────────────────────────────────────────────────────

llm = ChatGoogleGenerativeAI(
    model="gemini-2.0-flash",
    google_api_key=os.environ.get("GOOGLE_API_KEY"),
)
router_llm = llm

# ── [DISABLED] 기존 OpenAI LLM 설정 ──────────────────────────────────────────
# llm = ChatOpenAI(
#     base_url=API_BASE_URL,
#     model="openai/gpt-oss-120b",
#     default_headers={
#         "x-dep-ticket": CREDENTIAL_KEY,
#         "Send-System-Name": "SF_Quality_Archive",
#         "User-Id": "eunwooo.lee",
#         "User-Type": "eunwooo.lee",
#         "Prompt-Msg-Id": str(uuid.uuid4()),
#         "Completion-Msg-Id": str(uuid.uuid4()),
#     },
# )
# router_llm = llm.with_config({"temperature": 0})
# config = Config()
# embeddings = APIHubEmbeddings(api_url=config.EMBEDDING_URL, api_token=config.X_DEP_TICKET)

# ── 공통 유틸 ─────────────────────────────────────────────────────────────────

async def _delay():
    if NODE_DELAY_SEC and NODE_DELAY_SEC > 0:
        await asyncio.sleep(NODE_DELAY_SEC)


def _col_label(field: str) -> str:
    return " ".join(w.capitalize() for w in field.replace("_", " ").split())


_TABLE_RE = re.compile(r"\b(?:FROM|JOIN)\s+([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)


def _extract_tables(sql: str) -> list[str]:
    seen: list[str] = []
    for m in _TABLE_RE.finditer(sql or ""):
        name = m.group(1)
        if name.lower() not in {t.lower() for t in seen}:
            seen.append(name)
    return seen


def _auto_insights(question: str, columns: list, rows: list) -> list[str]:
    if not rows:
        return ["조회 조건에 맞는 데이터가 없습니다."]
    insights = [f"총 {len(rows)}개 결과가 조회되었습니다."]
    num_cols = [c for c in columns if isinstance(rows[0].get(c), (int, float))]
    for col in num_cols[:2]:
        vals = [r[col] for r in rows if r.get(col) is not None]
        if vals:
            total = sum(vals)
            label = _col_label(col)
            if len(vals) > 1:
                insights.append(f"{label} 합계: {total:,.0f} / 평균: {total / len(vals):,.0f}")
            else:
                insights.append(f"{label}: {vals[0]:,.0f}")
    return insights[:3]

# ── [DISABLED] 1. Tool Agent ──────────────────────────────────────────────────
# _tool_list = [calculator, get_lot_info]
# _tool_node = ToolNode(_tool_list)
# _llm_tool = llm.bind_tools(_tool_list)
#
# SYSTEM_PROMPT_TOOL = (
#     "너는 한국어로만 대답하는 최고의 Tool Agent다. "
#     "사용자 요청에 맞는 Tool을 골라 사용하고, 항상 정확하고 자신감 있게 한국어로 답변한다."
# )
#
# async def tool_agent(state: State) -> dict:
#     messages = list(state["messages"])
#     if not any(isinstance(m, SystemMessage) for m in messages):
#         messages.insert(0, SystemMessage(content=SYSTEM_PROMPT_TOOL))
#     response = _llm_tool.invoke(messages)
#     if getattr(response, "tool_calls", None):
#         return {"messages": [response]}
#     elapsed = int((time.monotonic() - state.get("t0", time.monotonic())) * 1000)
#     answer = response.content
#     payload = {
#         "status": {"label": "Q:AI · Tool", "detail": f"Tool 활용 응답 · {elapsed}ms", "latency_ms": elapsed},
#         "insights": [answer],
#     }
#     return {"messages": [response], "answer": answer, "payload": payload}
#
# tool_graph = StateGraph(State)
# tool_graph.add_node("agent", tool_agent)
# tool_graph.add_node("tools", _tool_node)
# tool_graph.set_entry_point("agent")
# tool_graph.add_conditional_edges("agent", tools_condition)
# tool_graph.add_edge("tools", "agent")
# tool_app = tool_graph.compile()

# ── [DISABLED] 2. SQL Agent ───────────────────────────────────────────────────
# def load_skill_headers(skill_dir: str = "skills") -> list[dict]: ...
# def select_skill(...): ...
# def skill_router(...): ...
# def extract_schema_file_from_skill(...): ...
# def load_schema_descriptions(...): ...
# def schema_selector(...): ...
# _sql_tools = [generate_sql, validate_sql, run_sql]
# _sql_tool_node = ToolNode(_sql_tools)
# _llm_sql = llm.bind_tools(_sql_tools, tool_choice="required")
# async def sql_agent(...): ...
# async def explain_agent(...): ...
# def agent_router(...): ...
# sql_graph = ...
# sql_app = sql_graph.compile()

# ── [DISABLED] 3. RAG Agent ───────────────────────────────────────────────────
# RAG_CONFIG = {"standard": {...}}
# async def rag_agent(...): ...
# rag_graph = ...
# rag_app = rag_graph.compile()

# ── 4. Normal Agent ───────────────────────────────────────────────────────────

WEAK_KEYWORDS = ["모르", "모름", "모르겠", "알 수 없"]


async def normal_agent(state: State) -> dict:
    q = state["messages"][-1].content
    messages = list(state["messages"])

    if not any(isinstance(m, SystemMessage) for m in messages):
        messages.insert(0, SystemMessage(
            content="너는 친절하고 재치 있는 한국어 AI 어시스턴트야. 자연스럽게 대화하고, 3문장 이상으로 답변해."
        ))

    try:
        response = llm.invoke(messages)
        response_content = response.content.strip() if hasattr(response, "content") else str(response)

        elapsed = int((time.monotonic() - state.get("t0", time.monotonic())) * 1000)
        payload = {
            "status": {"label": "Q:AI · Conversation", "detail": f"일반 응답 · {elapsed}ms", "latency_ms": elapsed},
            "insights": [response_content],
        }
        return {"messages": [response], "answer": response_content, "payload": payload}

    except Exception as e:
        # ── [DISABLED] 웹검색 폴백 (web_search 미설치) ────────────────────────
        # try:
        #     search_result = web_search.invoke({"query": q})
        #     ...
        # except Exception as e2:
        #     ...
        answer = f"응답 생성 중 오류가 발생했습니다: {e}"
        elapsed = int((time.monotonic() - state.get("t0", time.monotonic())) * 1000)
        payload = {
            "status": {"label": "Q:AI · Conversation", "detail": f"오류 · {elapsed}ms", "latency_ms": elapsed},
            "insights": [answer],
        }
        return {"messages": [AIMessage(content=answer)], "answer": answer, "payload": payload}


normal_graph = StateGraph(State)
normal_graph.add_node("web", normal_agent)
normal_graph.set_entry_point("web")
normal_graph.add_edge("web", END)
normal_app = normal_graph.compile()

# ── [DISABLED] 5. Aggregator ──────────────────────────────────────────────────
# def aggregator(state: State) -> dict: ...

# ── 메인 라우터 ───────────────────────────────────────────────────────────────

recall_router_prompt = ChatPromptTemplate.from_template(
    "사용자 질문에 이전 쿼리 결과(테이블/CSV)가 필요한지 판단하라.\n"
    "Y: '이어서', '그 중에서', '필터링', '비교', '상위 N개' 등 재가공/참조 표현\n"
    "N: 완전히 새로운 주제, 독립적 조회\n\n"
    "질문: {q}\n"
    "답변 (Y 또는 N만):"
) | router_llm


def recall_router_node(state: State) -> dict:
    question = state["messages"][-1].content
    try:
        recall = recall_router_prompt.invoke({"q": question}).content.strip().upper()
        use_previous = "Y" in recall and "N" not in recall
    except Exception as e:
        print(f"[recall_router] 오류: {e}")
        use_previous = False
    return {"use_previous_result": use_previous}


def csv_selector(state: State) -> dict:
    # ── [DISABLED] csv_manager 미설치 ─────────────────────────────────────────
    # question = state["messages"][-1].content
    # thread_id = state.get("thread_id", "default")
    # all_csv_info = csv_manager.get_all_paths(thread_id=thread_id)
    # ...
    return {"selected_file_paths": []}


def should_use_csv(state: State) -> str:
    return "csv_selector" if state.get("use_previous_result") else "route"


def route(state: State) -> str:
    # 현재는 normal만 활성화 — 추후 tool/sql/rag 복구 시 LLM 라우팅 재활성화
    # ── [DISABLED] LLM 라우팅 ──────────────────────────────────────────────────
    # try:
    #     ans = main_router.invoke({"q": state["messages"][-1].content}).content.strip().lower()
    # except Exception as e:
    #     print(f"[route] 오류: {e}")
    #     ans = "normal"
    # selected = [a for a in ["tool", "sql", "rag", "normal"] if a in ans]
    # if not selected:
    #     selected = ["normal"]
    # return selected[0] if len(selected) == 1 else "multi_agent"
    return "normal"


# ── [DISABLED] multi_agent_executor ───────────────────────────────────────────
# def multi_agent_executor(state: State) -> dict: ...

# ── 메인 그래프 ───────────────────────────────────────────────────────────────

def _build_graph():
    graph = StateGraph(State)
    graph.add_node("recall_router", recall_router_node)
    graph.add_node("csv_selector", csv_selector)
    graph.add_node("route", lambda s: s)
    graph.add_node("normal", normal_app)

    # ── [DISABLED] tool/sql/rag/multi_agent/aggregator 노드 ───────────────────
    # graph.add_node("tool", tool_app)
    # graph.add_node("sql", sql_app)
    # graph.add_node("rag", rag_app)
    # graph.add_node("multi_agent", multi_agent_executor)
    # graph.add_node("aggregator", aggregator)

    graph.set_entry_point("recall_router")
    graph.add_conditional_edges("recall_router", should_use_csv, {
        "csv_selector": "csv_selector",
        "route": "route",
    })
    graph.add_edge("csv_selector", "route")
    graph.add_conditional_edges("route", route, {
        "normal": "normal",
        # ── [DISABLED] ─────────────────────────────────────────────────────────
        # "tool": "tool",
        # "sql": "sql",
        # "rag": "rag",
        # "multi_agent": "multi_agent",
    })
    graph.add_edge("normal", END)

    # ── [DISABLED] ─────────────────────────────────────────────────────────────
    # graph.add_edge("multi_agent", "aggregator")
    # graph.add_edge("aggregator", END)

    return graph.compile()


_graph = _build_graph()

# ── 공개 API ──────────────────────────────────────────────────────────────────

async def run_agent(question: str, model: str = "GPT-OSS") -> tuple[str, dict[str, Any]]:
    initial = {
        "question": question,
        "messages": [HumanMessage(content=question)],
        "t0": time.monotonic(),
        "model": model,
    }
    state = await _graph.ainvoke(initial)
    return state.get("answer", ""), state.get("payload", {})


async def stream_agent(question: str, model: str = "GPT-OSS") -> AsyncGenerator[dict, None]:
    initial = {
        "question": question,
        "messages": [HumanMessage(content=question)],
        "t0": time.monotonic(),
        "model": model,
    }
    accumulated: dict = dict(initial)
    last_node: str | None = None

    async for event in _graph.astream(initial, stream_mode="updates"):
        for node_name, partial in event.items():
            icon, label = NODE_LABELS.get(node_name, ("auto_awesome", node_name))
            yield {"event": "stage", "node": node_name, "icon": icon, "label": label}
            if isinstance(partial, dict):
                accumulated.update(partial)
            last_node = node_name

    yield {
        "event": "done",
        "answer": accumulated.get("answer", ""),
        "payload": accumulated.get("payload", {}),
        "last_node": last_node,
    }
