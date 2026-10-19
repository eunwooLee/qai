"""
SQL Agent Graph for LangGraph Integration
New Architecture with Result Evaluator and Retry Loop

This module provides a LangGraph-based implementation of the SQL agent pipeline
with the following architecture:
- Selector → Generator → Validator → Patcher → Executor → Result Evaluator
- Intelligent routing based on evaluator decision
- Retry loop with max_trial limit
- Concluder for final answer generation
"""

import os
import json
import uuid
import traceback
import re
import shutil
from typing import Dict, Any, TypedDict, Annotated, List, Optional
from operator import add
import time
import asyncio
from datetime import datetime
from dotenv import load_dotenv
import pandas as pd
# from config import API_BASE_URL, CREDENTIAL_KEY, LLM_MODEL
import bigdataquery as bdq
from pathlib import Path

from langgraph.graph import StateGraph, END, START
from langgraph.types import Send
from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage, AIMessage
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import ChatPromptTemplate
from qai_utils.llm_diag import llm_timing_handler

from sql_agent import (
    TableDocRepository,
    ChatOpenAILLMClient,
    AgentLogger,
    asdict,
    extract_json,
)

from qai_utils.common import _clip_cell, _clip_rows, release_memory, save_df_result
from qai_utils.csv_history import CSVHistoryManager
csv_manager = CSVHistoryManager()

from sql_agent_pydantic_models import (
    KeywordCollectorOutput as PydanticKeywordCollectorOutput,
    SelectorOutput as PydanticSelectorOutput,
    ColumnSelectorOutput as PydanticColumnSelectorOutput,
    TableValidatorOutput as PydanticTableValidatorOutput,
    ValidatorOutput as PydanticValidatorOutput,
    PatcherOutput as PydanticPatcherOutput,
    ResultEvaluation,
    ConcluderInstructions,
    ConcluderOutput,
    parse_with_pydantic,
    model_to_dict,
    GotchasUpdate,
    GotchasCompactize,
)

from sql_agent_prompt_loader import (
    PromptLoader,
    load_selector_prompt,
    load_generator_prompt,
    load_validator_prompt,
    load_patcher_prompt,
    load_result_evaluator_prompt,
    load_concluder_prompt,
    load_column_selector_prompt,
    load_table_validator_prompt,
    load_gotchas_updater_system_prompt,
    load_gotchas_compactizer_system_prompt,
)

from bigdataquery_func import bdq_getData

LOG_DIR = Path('.graph_agent_logs')
LOG_DIR.mkdir(exist_ok=True)
LOG_CSV_ROWS = 200      # 로그 CSV 에 남기는 행 수(앞부분) — GraphAgentLogger.save_dataframe
WORKING_GUIDE_FILE_PATH = '.prompts/working_guide.md'

MAX_TRIAL = 4
MAX_EXECUTION_TIME = 180  # 3 minutes max per query

# ── 모델 접속 설정 ───────────────────────────────────────────────────────────
# 실제 정의는 qai_utils/llm_conn.py 에 있다. 직접 LLM 을 부르는 곳(여기, RAG 리랭킹)이
# 각자 헤더를 박아 두면 모델을 바꿀 때 한쪽만 고쳐진다 — 조용히 어긋나서 아무도 모른다.
# 이름은 예전 그대로 두어 여기를 import 하던 코드가 계속 동작하게 한다.
from qai_utils.llm_conn import (            # noqa: E402  (파일 상단 상수 자리에 둔다)
    MODEL_ENV,
    DEFAULT_MODEL_NAME,
    build_llm_kwargs,
)

# Core and Common table definitions from core_table_hierarchy.md
CORE_TABLES = [
    'oneq_fdy.foqpls_vw_f_fa_fab_lst',  # 사고 리스트
    'mos_kh_smi.lmimes_mi_app_code',     # 제품
    'fab.eqp_info',                      # 설비기준정보
    'fab.f_mi_equipment',                # 설비상태정보
    'fab.f_wip_current',                 # 재공
    'fab.f_fab_wf_met',                  # 계측
    'fab.f_fab_lot_tracking',            # 진행이력(MOVING)
    'fab.f_interlock',                   # 인터락
    'fab.f_dcspec',                      # SPC GRADE
    'fab.f_step',                        # step_seq
    'fab.spot_master_info',              # FDC 센서
    'eds.f_eds_bin',                     # EDS
    'oneq_fdy.foqpls_vw_f_fa_lot_lst',  # 사고 LOT
]

COMMON_TABLES = [
    'fab.f_dss_eqp_step_arrg',           # 호환설비
    'fab.f_fab_step_met_prc',            # YMS FAB TREND
    'fab.f_fab_tracking',                # YMS FAB TREND
    'ees_ds_eai.spc_spcinterlock',       # SPC SPEC 기준정보
    'fab.f_chartclass',                  # SPC SPEC 기준정보
    'ees_ds_eai.spc_prcdat_spec',        # SPC SPEC 기준정보
    'mos_kh_smi.espec_layer',            # LAYER ID
    'fab.f_mi_eqp_hist',                 # 설비 down 이력
    'ees_ds_eai.summary_one_erd_param_spec_info',  # SENSOR SPEC
    'eds.f_eds_chip_bin',                # EDS CHIP MAP
    'oneq_fdy.foqpls_vw_f_fa_occur_lst', # 팀별 사고 집계
]

CORE_AND_COMMON_TABLES = list(set(CORE_TABLES + COMMON_TABLES))
class GraphAgentLogger:
    """Logger for SQL Agent Graph execution."""

    def __init__(self, question: str, thread_id: str = None):
        """Initialize logger with a unique session ID and thread_id."""
        self.question = question
        self.thread_id = thread_id
        self.session_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")

        # Create thread-specific directory if thread_id is provided
        if thread_id:
            self.log_dir = LOG_DIR / f"{self.session_id[:8]}_{thread_id}"
            self.log_dir.mkdir(parents=True, exist_ok=True)
        else:
            self.log_dir = LOG_DIR

        self.log_file = self.log_dir / f"graph_agent_{self.session_id}.log"
        self.json_file = self.log_dir / f"graph_agent_{self.session_id}.json"
        self.sql_file = self.log_dir / f"graph_agent_{self.session_id}.sql"
        self.executed_sql_file = self.log_dir / f"graph_agent_{self.session_id}_executed.sql"
        self.logs = []

    def log(self, node: str, event: str, data: Any = None):
        """Log an event."""
        timestamp = datetime.now().isoformat()
        log_entry = {
            "timestamp": timestamp,
            "node": node,
            "event": event,
            "data": data
        }
        self.logs.append(log_entry)

        # Write to log file
        with open(self.log_file, 'a', encoding='utf-8') as f:
            f.write(f"[{timestamp}] [{node}] {event}\n")
            if data is not None:
                f.write(f"  Data: {json.dumps(data, ensure_ascii=False, indent=2, default=str)}\n")

    def get_timestamp(self) -> str:
        """Get current timestamp in ISO format."""
        return datetime.now().isoformat()

    def save_json(self):
        """Save all logs as JSON."""
        with open(self.json_file, 'w', encoding='utf-8') as f:
            json.dump({
                "question": self.question,
                "session_id": self.session_id,
                "logs": self.logs
            }, f, ensure_ascii=False, indent=2, default=str)

    def save_sql(self, sql: str, node: str):
        """Save SQL query to SQL file."""
        with open(self.sql_file, 'w', encoding='utf-8') as f:
            f.write(f"-- Generated by: {node}\n")
            f.write(f"-- Timestamp: {self.get_timestamp()}\n")
            f.write(f"-- Question: {self.question}\n")
            f.write("\n")
            f.write(sql)

    def save_executed_sql(self, sql: str, node: str):
        """Save SQL query to SQL file."""
        with open(self.executed_sql_file, 'w', encoding='utf-8') as f:
            f.write(f"-- Generated by: {node}\n")
            f.write(f"-- Timestamp: {self.get_timestamp()}\n")
            f.write(f"-- Question: {self.question}\n")
            f.write("\n")
            f.write(sql)

    def read_sql(self) -> str:
        """Read SQL query from SQL file."""
        if self.executed_sql_file.exists():
            with open(self.executed_sql_file, 'r', encoding='utf-8') as f:
                return f.read()
        if self.sql_file.exists():
            with open(self.sql_file, 'r', encoding='utf-8') as f:
                return f.read()
        return ""
    def save_dataframe(self, df: pd.DataFrame, node: str):
        """조회 결과의 **앞부분만** CSV 로 남긴다(디버깅용 — 어떤 모양이 왔나 보는 데 충분하다).

        예전엔 표 전체를 썼다 — 조회·재시도마다 100만 행이면 수백 MB 가 이 폴더에 쌓였고
        지우는 곳도 없었다(지금은 retention 이 함께 쓸어낸다). 결과 본체는 qai_result 에 있다.
        """
        if df is None or df.empty:
            return

        csv_file = self.log_dir / f"graph_agent_{self.session_id}.csv"
        df.head(LOG_CSV_ROWS).to_csv(csv_file, index=False, encoding='utf-8')

        # Log the save operation
        self.log(node, "dataframe_saved", {
            "file": str(csv_file),
            "rows": len(df),
            "saved_rows": min(len(df), LOG_CSV_ROWS),
            "columns": list(df.columns)
        })

    def read_dataframe(self) -> pd.DataFrame:
        """Read DataFrame from CSV file."""
        csv_file = self.log_dir / f"graph_agent_{self.session_id}.csv"
        if csv_file.exists():
            try:
                return pd.read_csv(csv_file)
            except Exception as e:
                self.log("logger", "dataframe_read_error", {"error": str(e)})
        return None

# =========================================================
# 1. State Definition
# =========================================================
def no_update(x, y):
    """Reducer that keeps the first non-empty value."""
    if x is None or x == "":
        return y
    return x  # 항상 원래 값 유지


def replace_operator(x, y):
    """Reducer function that replaces the value if y is not None."""
    if y is not None:
        return y
    return x


def append_list(x, y):
    """Reducer function that appends items to a list."""
    if x is None:
        return y if isinstance(y, list) else [y]
    if y is None:
        return x
    # If both are lists, concatenate them
    if isinstance(x, list) and isinstance(y, list):
        return x + y
    # If x is a list and y is not, append y to x
    if isinstance(x, list):
        return x + [y]
    # If y is a list and x is not, prepend x to y
    if isinstance(y, list):
        return [x] + y
    # Neither are lists, return as a list
    return [x, y]


class SQLAgentGraphState(TypedDict):
    """State for the SQL agent graph in LangGraph"""
    # Input
    question: Annotated[str, no_update]

    # Pipeline State
    current_trial: int
    max_trial: int
    start_node: str
    sql_agent_start_time: float

    # Keyword Collector Output
    keyword_collector_output: Dict[str, Any] | None

    # Selector Output
    selector_count: int
    selector_output: Dict[str, Any] | None

    # Table Validator Output
    table_validator_output: Dict[str, Any] | None
    use_core_tables: bool  # Flag to indicate if using core/common tables only

    # SQL Generation
    sql_query: str
    initial_sql: str

    # Validation
    validator_output: Dict[str, Any] | None

    # Patcher
    patcher_output: Dict[str, Any] | None

    # Execution
    execution_success: bool
    execution_error: str | None
    dataframe: pd.DataFrame | None
    data_profile: Dict[str, Any]

    # Result Evaluator
    result_eval: Dict[str, Any] | None
    result_evaluator_count: int  # Track result_evaluator calls

    # Trial History
    trial_history: List[Dict[str, Any]]

    # Failure Pattern Tracking
    failure_history: List[str]  # Track error messages from previous trials
    issues_fixed: List[str]  # Track which issues have been fixed

    # Progress Tracking
    previous_validation_errors: List[str]  # Track previous validation errors

    # Final Output
    conclude_reason: str
    final_sql: str
    selected_tables: List[str]
    termination_reason: str
    final_answer: str | None
    title: str | None

    # Error
    error: str | None

    # Logger
    logger: GraphAgentLogger | None

    # Thread Context
    thread_id: str | None
    selected_csv_paths: List[str] | None
    csv_column_values: Dict[str, List[str]] | None

    # Dependencies (for async graph)
    llm: ChatOpenAI
    validator_llm: ChatOpenAI
    selector_repo: TableDocRepository
    table_repo: TableDocRepository
    business_background: str
    dialect: str

    # Gotchas 업데이트 관련
    target_gotchas: Annotated[str | None, replace_operator]           # 업데이트 대상 gotchas 파일
    gotchas_updated: Annotated[bool, replace_operator]               # gotchas 업데이트 여부
    gotchas_file: Annotated[str | None, replace_operator]            # 업데이트된 파일 경로
    gotchas_content: Annotated[str | None, replace_operator]         # 추가된 gotchas 내용
    error_hash: Annotated[str | None, replace_operator]              # 오류 해시

    # Gotchas 정보 저장 (retry 시 누적)
    gotchas_info_list: Annotated[List[Dict[str, Any]], append_list]     # 여러 gotchas 정보 누적
    current_gotchas_info: Dict[str, Any] | None                      # 현재 처리 중인 gotchas 정보

    # Gotchas 압축 관련
    compactized: Annotated[bool, replace_operator]                   # 압축 여부
    original_size: Annotated[int | None, replace_operator]           # 원본 크기
    compactized_size: Annotated[int | None, replace_operator]        # 압축 후 크기
    removed_count: Annotated[int | None, replace_operator]           # 제거된 항목 수
    merged_count: Annotated[int | None, replace_operator]            # 병합된 항목 수
# =========================================================
# 2. Structured Output LLM Setup
# =========================================================

def create_structured_llm(base_llm: ChatOpenAI, pydantic_model: type) -> ChatOpenAI:
    """
    Create an LLM instance with structured output capability.

    Args:
        base_llm: Base ChatOpenAI instance
        pydantic_model: Pydantic model class for structured output

    Returns:
        ChatOpenAI instance configured for structured output

    ⚠️ 구조화 출력 방식은 **게이트웨이마다 다르다.** CodeLLM 은 response_format 의
       json_schema 를 제한적으로만 받아서, 우리 스키마의 열린 dict
       (KeywordCollectorOutput.keyword 등)를 400 으로 거절한다.
       판단은 qai_utils.llm_conn.structured_output_method 가 한다(사유는 그쪽 주석).

    ⚠️ 구조화 출력이 필요하면 **반드시 이 함수를 거칠 것.** llm.with_structured_output
       을 직접 부르면 그 노드만 옛 방식으로 나가 그 모델에서만 터진다.
    """
    from qai_utils.llm_conn import structured_output_method

    # 모델 이름이 아니라 주소로 고른다 — 여러 질의가 서로 다른 모델로 동시에 돈다.
    base_url = getattr(base_llm, "openai_api_base", None) or getattr(base_llm, "base_url", None)
    method = structured_output_method(str(base_url) if base_url else "")
    if method:
        return base_llm.with_structured_output(pydantic_model, method=method)
    return base_llm.with_structured_output(pydantic_model)


def _response_text(response) -> str:
    """LLM 평문 응답에서 텍스트를 뽑는다.

    generator 만 구조화 출력이 아니라 평문을 받는데, message.content 는 게이트웨이에
    따라 문자열이 아닐 수 있다 — 블록 배열([{"type":"text","text":...}, ...])로 오는
    경우가 있다. 그때 `.strip()` 을 바로 부르면 AttributeError 가 나고, 로그에는
    "'list' object has no attribute 'strip'" 만 남아 SQL 이 왜 없는지 알 수 없다.
    """
    content = getattr(response, "content", None)

    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                # text 키가 표준이고, 일부 게이트웨이는 content 키를 쓴다
                text = block.get("text") or block.get("content")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)

    return "" if content is None else str(content)


# =========================================================
# 3. Prompt Factory
# =========================================================

class PromptFactory:
    """Factory for generating prompts for each agent."""

    @staticmethod
    def selector_system_prompt() -> str:
        """Load selector system prompt."""
        try:
            return load_selector_prompt()
        except Exception:
            # Fallback to file-based loading
            prompt_path = Path(".prompts/sql_agent/selector_system.md")
            if prompt_path.exists():
                return prompt_path.read_text(encoding="utf-8")
            return """You are a table selector for Text-to-SQL tasks."""

    @staticmethod
    def generator_system_prompt() -> str:
        """Load generator system prompt."""
        try:
            return load_generator_prompt()
        except Exception:
            # Fallback to file-based loading
            prompt_path = Path(".prompts/sql_agent/generator_system.md")
            if prompt_path.exists():
                return prompt_path.read_text(encoding="utf-8")
            return """You are a SQL generator for Text-to-SQL tasks."""

    @staticmethod
    def validator_system_prompt() -> str:
        """Load validator system prompt."""
        try:
            return load_validator_prompt()
        except Exception:
            # Fallback to file-based loading
            prompt_path = Path(".prompts/sql_agent/validator_system.md")
            if prompt_path.exists():
                return prompt_path.read_text(encoding="utf-8")
            return """You are a SQL validator for Text-to-SQL tasks."""

    @staticmethod
    def patcher_system_prompt() -> str:
        """Load patcher system prompt."""
        try:
            return load_patcher_prompt()
        except Exception:
            # Fallback to file-based loading
            prompt_path = Path(".prompts/sql_agent/patcher_system.md")
            if prompt_path.exists():
                return prompt_path.read_text(encoding="utf-8")
            return """You are a SQL patcher for Text-to-SQL tasks."""

    @staticmethod
    def result_evaluator_system_prompt() -> str:
        """Load result evaluator system prompt."""
        try:
            return load_result_evaluator_prompt()
        except Exception:
            # Fallback to file-based loading
            prompt_path = Path(".prompts/sql_agent/result_evaluator_system.md")
            if prompt_path.exists():
                return prompt_path.read_text(encoding="utf-8")
            return """You are a result evaluator for Text-to-SQL tasks."""

    @staticmethod
    def concluder_system_prompt() -> str:
        """Load concluder system prompt."""
        try:
            return load_concluder_prompt()
        except Exception:
            # Fallback to file-based loading
            prompt_path = Path(".prompts/sql_agent/concluder_system.md")
            if prompt_path.exists():
                return prompt_path.read_text(encoding="utf-8")
            return """You are a concluder for Text-to-SQL tasks."""


# =========================================================
# 4. Helper Functions
# =========================================================

# 결과 요약(profile_dataframe) 표본·예시값의 셀 최대 글자 수. 툴 응답 표본(500자)보다 넉넉히 —
# concluder 가 긴 텍스트 컬럼(사고 내용 등)을 읽고 답을 쓰는 자리라서.
PROFILE_CELL_MAX_CHARS = int(os.environ.get("QAI_PROFILE_CELL_CHARS", "1000") or "1000")


def profile_dataframe(df: Optional[pd.DataFrame]) -> Dict[str, Any]:
    """Profile a DataFrame and return summary statistics.

    이 결과는 result_evaluator·concluder 프롬프트에 JSON 으로 통째로 들어간다.
      · 표본(sample_rows)·예시값(categorical_examples)의 긴 셀은 PROFILE_CELL_MAX_CHARS 에서
        자른다 — 셀에 문서 원문이 든 표는 20행만으로도 수십 MB 라 프롬프트가 터진다.
      · 같은 전체 계산을 두 번 하지 않는다 — 예전엔 duplicated() 3번·isna() 2번을 돌았다
        (100만 행이면 각각 수 초).
    """
    if df is None:
        return {"exists": False}

    n = len(df)
    nulls = df.isna().sum()
    sample_rows, _ = _clip_rows(df.head(20).to_dict(orient="records"), PROFILE_CELL_MAX_CHARS)
    profile: Dict[str, Any] = {
        "exists": True,
        "row_count": int(n),
        "column_count": int(len(df.columns)),
        "columns": list(df.columns),
        "dtypes": {col: str(dtype) for col, dtype in df.dtypes.items()},
        "null_counts": nulls.astype(int).to_dict(),
        "null_percentages": (nulls / n * 100).round(2).to_dict(),
        "sample_rows": sample_rows,
    }

    # Numeric summary
    numeric_df = df.select_dtypes(include="number")
    if not numeric_df.empty:
        profile["numeric_summary"] = numeric_df.describe().replace(
            {pd.NA: None, float('nan'): None}
        ).to_dict()
    else:
        profile["numeric_summary"] = {}

    # Categorical examples — 고유값을 먼저 뽑고 문자열로 바꾼다(컬럼 전체를 문자열로
    # 바꾸면 행 수만큼 새 문자열이 생긴다). dict·list 처럼 해시가 안 되는 값이면 예전처럼.
    unique_summary = {}
    for col in df.columns:
        dtype = df[col].dtype
        if (dtype == "object" or str(dtype).startswith("category")
                or pd.api.types.is_string_dtype(dtype)):      # pandas 3 은 문자열이 str dtype
            values = df[col].dropna()
            try:
                values = values.unique()[: 20]
            except TypeError:
                values = values.astype(str).unique()[: 20]
            unique_summary[col] = [_clip_cell(str(v), PROFILE_CELL_MAX_CHARS)[0] for v in values]
    profile["categorical_examples"] = unique_summary

    # Duplicate detection (한 번만 센다)
    try:
        duplicate_count = int(df.duplicated().sum())
    except TypeError:            # 해시가 안 되는 값(dict·list)이 든 컬럼
        duplicate_count = 0
    profile["duplicate_count"] = duplicate_count
    profile["duplicate_percentage"] = round(duplicate_count / n * 100, 2) if n else 0.0

    # 중복 비율 추가 (gotchas 업데이트용)
    profile["duplicate_ratio"] = duplicate_count / n if n else 0.0

    return profile


def extract_csv_column_values(csv_paths: List[str]) -> Dict[str, List[str]]:
    """
    Extract unique values from qai_result JSON files using CSVHistoryManager.

    Args:
        csv_paths: List of qai_result JSON file paths

    Returns:
        Dict mapping column names to lists of unique values
    """
    csv_column_values = {}

    for file_path in csv_paths:
        print(f"[extract_csv_column_values] Processing file: {file_path}")

        # Use CSVHistoryManager to extract unique values
        result = csv_manager.load_result_data_with_unique_values(file_path)

        if result is None:
            print(f"[extract_csv_column_values] Failed to read file: {file_path}")
            continue

        # Merge results from this file
        for column_name, unique_values in result.items():
            print(f"[extract_csv_column_values] Column extracted: {column_name}")
            print(f"[extract_csv_column_values] Column values: {unique_values}")

            # Add to dict (merge if column already exists)
            if column_name in csv_column_values:
                # Merge unique values
                existing_values = set(csv_column_values[column_name])
                new_values = set(unique_values)
                csv_column_values[column_name] = list(existing_values.union(new_values))
            else:
                csv_column_values[column_name] = unique_values

    print(f"[extract_csv_column_values] Final result: {csv_column_values}")
    return csv_column_values


# =========================================================
# 4.5. Gotchas Helper Functions
# =========================================================

def generate_error_hash(error_message: str, sql_query: str) -> str:
    """
    Generate a hash for error deduplication.

    Args:
        error_message: The error message
        sql_query: The SQL query that caused the error

    Returns:
        MD5 hash string
    """
    import hashlib
    combined = f"{error_message}|{sql_query}"
    return hashlib.md5(combined.encode()).hexdigest()


# File lock for concurrent access to gotchas files
_gotchas_file_lock = asyncio.Lock()


async def acquire_file_lock() -> asyncio.Lock:
    """
    Acquire the file lock for gotchas operations.

    Returns:
        The file lock
    """
    return _gotchas_file_lock


def create_gotchas_updater_user_prompt(
    question: str,
    sql_query: str,
    error_message: str,
    selected_tables: List[str],
    working_guide: str,
    node_name: str
) -> str:
    """
    Create user prompt for gotchas updater LLM.

    Args:
        question: The original question
        sql_query: The SQL query that failed
        error_message: The error message
        selected_tables: List of selected tables
        working_guide: Working guide content
        node_name: Name of the node where error occurred

    Returns:
        Formatted user prompt string
    """
    prompt = f"""# Question
{question}

# SQL Query

```sql
{sql_query}
```

# Error Message
{error_message}

# Selected Tables
{', '.join(selected_tables) if selected_tables else 'None'}

# Working Guide
{working_guide}

# Node Name
{node_name}

Please analyze this error and determine if it should be added to the gotchas file.
"""
    return prompt


async def update_gotchas_file_with_tracking(
    file_path: str,
    new_entry: str,
    error_hash: str,
    is_duplicate: bool = False
) -> Dict[str, Any]:
    """
    Update gotchas file with tracking data.

    Args:
        file_path: Path to the gotchas file
        new_entry: New entry to add
        error_hash: Hash of the error for deduplication
        is_duplicate: Whether this is a duplicate error

    Returns:
        Dictionary with update results
    """
    import json
    import re
    from datetime import datetime

    result = {
        "success": False,
        "updated": False,
        "file_path": file_path,
        "error_hash": error_hash,
        "is_duplicate": is_duplicate,
        "timestamp": datetime.now().isoformat()
    }

    try:
        # Acquire file lock
        lock = await acquire_file_lock()
        async with lock:
            # Read existing content
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    content = f.read()
            except FileNotFoundError:
                content = ""

            # Extract tracking data from end of file
            tracking_data = {}
            tracking_pattern = r'<!-- TRACKING_DATA:\s*(\{.*?\})\s*-->'
            tracking_match = re.search(tracking_pattern, content, re.DOTALL)

            if tracking_match:
                try:
                    tracking_data = json.loads(tracking_match.group(1))
                    # Remove tracking data from content
                    content = re.sub(tracking_pattern, '', content, flags=re.DOTALL)
                except json.JSONDecodeError:
                    pass

            # Initialize tracking data structure
            if "error_hashes" not in tracking_data:
                tracking_data["error_hashes"] = {}
            if "last_updated" not in tracking_data:
                tracking_data["last_updated"] = {}

            # Check if this is a duplicate and update count
            if is_duplicate and error_hash in tracking_data["error_hashes"]:
                # Update existing entry count and timestamp
                tracking_data["error_hashes"][error_hash]["count"] += 1
                tracking_data["error_hashes"][error_hash]["last_seen"] = datetime.now().isoformat()

                # Find and update the entry in content
                # Pattern to match the entry with this hash
                entry_pattern = rf'(<!-- ERROR_HASH:\s*{re.escape(error_hash)}\s*-->.*?<!-- COUNT:\s*(\d+)\s*-->)'

                def update_count(match):
                    old_count = int(match.group(2))
                    new_count = old_count + 1
                    return match.group(1).replace(f"<!-- COUNT: {old_count} -->", f"<!-- COUNT: {new_count} -->")

                content = re.sub(entry_pattern, update_count, content, flags=re.DOTALL)

                result["updated"] = True
                result["count"] = tracking_data["error_hashes"][error_hash]["count"]
            else:
                # Add new entry
                if not content.endswith('\n'):
                    content += '\n'
                content += new_entry + '\n'

                # Add to tracking data
                tracking_data["error_hashes"][error_hash] = {
                    "count": 1,
                    "first_seen": datetime.now().isoformat(),
                    "last_seen": datetime.now().isoformat()
                }

                result["updated"] = True
                result["count"] = 1

            # Update last_updated timestamp
            tracking_data["last_updated"]["file"] = datetime.now().isoformat()

            # Write back content with tracking data
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(content)
                f.write(f'\n<!-- TRACKING_DATA: {json.dumps(tracking_data, ensure_ascii=False)} -->\n')

            result["success"] = True

    except Exception as e:
        result["error"] = str(e)

    return result


async def archive_old_gotchas(
    file_path: str,
    reason: str = "compactize"
) -> Dict[str, Any]:
    """
    Archive old gotchas file to .prompts/old/ folder.

    Args:
        file_path: Path to the gotchas file to archive
        reason: Reason for archiving (e.g., "compactize")

    Returns:
        Dictionary with archive results
    """
    import shutil
    from datetime import datetime
    from pathlib import Path

    result = {
        "success": False,
        "original_path": file_path,
        "archived_path": None,
        "line_count": 0,
        "timestamp": datetime.now().isoformat(),
        "reason": reason
    }

    try:
        # Read original file to count lines
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
            line_count = len(content.splitlines())

        result["line_count"] = line_count

        # Create archive directory if it doesn't exist
        file_path_obj = Path(file_path)
        archive_dir = file_path_obj.parent / "old"
        archive_dir.mkdir(exist_ok=True)

        # Generate archive filename
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        original_name = file_path_obj.stem
        archive_name = f"{original_name}_{timestamp}_{line_count}.md"
        archive_path = archive_dir / archive_name

        # Copy file to archive
        shutil.copy2(file_path, archive_path)

        result["archived_path"] = str(archive_path)
        result["success"] = True

    except Exception as e:
        result["error"] = str(e)

    return result


# =========================================================
# 5. Graph Nodes
# =========================================================

async def keyword_collector_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Keyword Collector node: Extract keywords from the question."""
    # Extract dependencies from state
    llm = state["llm"]
    question = state["question"]
    logger = state.get("logger")

    if logger:
        logger.log("keyword_collector", "start", {"question": question})

    # Load system prompt
    prompt_path = Path(".prompts/sql_agent/keyword_collector_system.md")
    if prompt_path.exists():
        system_prompt = prompt_path.read_text(encoding="utf-8")
    else:
        system_prompt = """You are a keyword extraction expert for semiconductor manufacturing domain."""

    # Add CSV column values context if available
    csv_context = ""
    csv_column_values = state.get("csv_column_values")
    if csv_column_values:
        csv_context = "\n\n[이전 결과기반 선수조건]\n"
        for col, values in csv_column_values.items():
            values_ = [str(v) for v in values]
            csv_context += f"- {col}: {', '.join(values_[:20])}{'...' if len(values_) > 20 else ''}\n"
    print(csv_context)
    user_prompt = f"""
[사용자 질문]
{question}
{csv_context}
위 "사용자 질문"과 "이전 결과기반 선수조건"에서 답변을 위한 반도체 제조 관련 키워드를 추출하여 JSON 형식으로 출력하세요.
""".strip()

    try:
        if logger:
            logger.log("keyword_collector", "llm_invoke", {"prompt_length": len(system_prompt)})

        # Create structured LLM for keyword collector
        keyword_collector_llm = create_structured_llm(llm, PydanticKeywordCollectorOutput)

        # Invoke with structured output
        keyword_collector_output_pydantic = await keyword_collector_llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])

        if logger:
            logger.log("keyword_collector", "llm_response", {"response_type": type(keyword_collector_output_pydantic).__name__})

        # Convert to dictionary for state management
        keyword_collector_output = model_to_dict(keyword_collector_output_pydantic)

        # Log raw LLM output before filtering
        if logger:
            logger.log("keyword_collector", "raw_llm_output", keyword_collector_output)

        # Filter keywords: keep only keywords with non-empty values
        raw_keywords = keyword_collector_output.get("keyword", {})
        filtered_keywords = {}

        for key, value in raw_keywords.items():
            # Skip empty values
            if not value or (isinstance(value, list) and len(value) == 0):
                continue
            if key == 'UNCLASSIFIED': continue
            # Keep all keywords that have values
            filtered_keywords[key] = value

        # Update keyword field with filtered keywords
        keyword_collector_output["keyword"] = filtered_keywords

        print("="*5 + f'SELECTED KEYWORDS: \n{filtered_keywords}' + "="*5)
        print("="*5 + f'FULL OUTPUT: \n{keyword_collector_output}' + "="*5)

        if logger:
            logger.log("keyword_collector", "full_output", keyword_collector_output)
        if logger:
            logger.log("keyword_collector", "success", {
                "keyword": keyword_collector_output.get("keyword", {}),
                "group_by": keyword_collector_output.get("group_by", []),
                "want_to_know": keyword_collector_output.get("want_to_know", []),
                "intent_type": keyword_collector_output.get("intent_type", "unknown")
            })

        return {
            **state,
            "keyword_collector_output": keyword_collector_output,
        }
    except Exception as e:
        if logger:
            logger.log("keyword_collector", "error", {"error": str(e), "traceback": traceback.format_exc()})
        return {
            **state,
            "keyword_collector_output": {
                "keyword": {},
                "group_by": [],
                "want_to_know": [],
                "intent_type": "unknown"
            },
        }
async def selector_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Selector node: Select relevant tables for the query."""
    # Extract dependencies from state
    llm = state["llm"]
    selector_repo = state["selector_repo"]
    business_background = state["business_background"]

    question = state["question"]
    logger = state.get("logger")
    use_core_tables = state.get("use_core_tables", True)  # Default to True for first attempt
    print('sql_agent_start_time', state.get("sql_agent_start_time"))
    print('update test',abs(state.get("sql_agent_start_time") - 0.0) < 1e-6)
    if abs(state.get("sql_agent_start_time") - 0.0) < 1e-6:
        sql_agent_start_time = time.time()
    else:
        sql_agent_start_time = state.get("sql_agent_start_time")
    print('updated sql_agent_start_time', sql_agent_start_time)

    selector_count = state.get("selector_count")
    if logger:
        logger.log("selector", "start", {"question": question, "selector_count": selector_count, "use_core_tables": use_core_tables})

    validator_feedback = ""
    if state.get("validator_output"):
        validator_output = state["validator_output"]
        if validator_output.get('severity') == 'critical':
            feedback_parts = []
            if validator_output.get("forbidden_changes"):
                feedback_parts.append(f"### forbidden_changes\n{validator_output['forbidden_changes']}")
            if validator_output.get("issues"):
                issues = validator_output['issues']
                for issue in issues:
                    if issue.get('severity') == 'critical':
                        feedback_parts.append(f"### critical issues\n{issue}")
            if feedback_parts:
                validator_feedback = "\n\n".join(feedback_parts)

    # Get evaluator feedback if available
    evaluator_feedback = ""
    if state.get("result_eval"):
        result_eval = state["result_eval"]
        if result_eval.get("route") == "selector":
            feedback_parts = []
            if result_eval.get("retry_instruction"):
                feedback_parts.append(f"### Retry Instruction\n{result_eval['retry_instruction']}")
            if result_eval.get("failure_type"):
                feedback_parts.append(f"### Failure Type\n{result_eval['failure_type']}")
            if result_eval.get("reasoning"):
                feedback_parts.append(f"### Reasoning\n{result_eval['reasoning']}")
            if feedback_parts:
                evaluator_feedback = "\n\n".join(feedback_parts)

    # Load prompt with placeholders
    system_prompt = load_selector_prompt(
        validator_feedback=validator_feedback,
        evaluator_feedback=evaluator_feedback
    )

    # Get keyword collector output
    keyword_collector_output = state.get("keyword_collector_output", {})
    keyword_context = ""
    if keyword_collector_output:
        keyword_context = f"""
[추출된 키워드 정보]
- 키워드: {json.dumps(keyword_collector_output.get('keyword', {}), ensure_ascii=False)}
- 그룹화 대상: {keyword_collector_output.get('group_by', [])}
- 알고 싶은 데이터: {keyword_collector_output.get('want_to_know', [])}
- 의도 타입: {keyword_collector_output.get('intent_type', 'unknown')}

**중요**: 위 키워드 정보를 반드시 테이블 선택 및 조건 설정에 활용하세요.
"""

    # Add CSV column values context if available
    csv_context = ""
    csv_column_values = state.get("csv_column_values")
    if csv_column_values:
        csv_context = "\n\n[CSV 컬럼 값 참조]\n"
        for col, values in csv_column_values.items():
            values_ = [str(v) for v in values]
            csv_context += f"- {col}: {', '.join(values_[:20])}{'...' if len(values_) > 20 else ''}\n"

    # Build table context based on use_core_tables flag
    if use_core_tables:
        # Filter to show only core and common tables
        table_context = ""
        for table_name in CORE_AND_COMMON_TABLES:
            if table_name in selector_repo.docs:
                doc = selector_repo.docs[table_name]
                table_context += f"\n[테이블명] {doc.table_name}\n{doc.raw_text}\n"
        table_info = f"[Core & Common Tables Only (First Attempt)]\n{table_context}"
    else:
        # Show all tables
        table_info = f"[사용 가능한 테이블 context]\n{selector_repo.all_docs_text()}"

    user_prompt = f"""
[사용자 질문]
{question}

{keyword_context}

{table_info}

[비즈니스 배경]
{business_background}
{csv_context}
""".strip()

    try:
        if logger:
            logger.log("selector", "llm_invoke", {"prompt_length": len(system_prompt)})

        # Create structured LLM for selector
        selector_llm = create_structured_llm(llm, PydanticSelectorOutput)

        input_chars = len(system_prompt) + len(user_prompt)
        max_attempts = 2
        for attempt in range(1, max_attempts + 1):
            # Invoke with structured output
            _t0 = time.monotonic()
            selector_output_pydantic = await selector_llm.ainvoke([
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt)
            ])
            _llm_time = time.monotonic() - _t0

            if logger:
                logger.log("selector", "llm_response", {"response_type": type(selector_output_pydantic).__name__})

            # Convert to dictionary for state management
            selector_output = model_to_dict(selector_output_pydantic)
            _output_chars = len(json.dumps(selector_output, ensure_ascii=False, default=str))
            print(f"[PROGRESS][measure] node=selector attempt={attempt} "
                  f"input_chars={input_chars} llm_time={_llm_time:.2f}s output_chars={_output_chars}")

            # 존재하지 않는(환각) 테이블명만 걸러내고, 실존 테이블은 그대로 유지한다.
            valid_table_names = set(selector_repo.docs.keys())
            hallucinated = [
                t.get("table_name", "") for t in selector_output["selected_tables"]
                if t.get("table_name", "") not in valid_table_names
            ]
            if hallucinated:
                if logger:
                    logger.log("selector", "filtered_hallucinated_tables", {"removed": hallucinated, "attempt": attempt})
                selector_output["selected_tables"] = [
                    t for t in selector_output["selected_tables"]
                    if t.get("table_name", "") in valid_table_names
                ]

            selected_table_names = [t.get("table_name", "") for t in selector_output["selected_tables"]]
            print(selected_table_names)

            # 유효한 테이블이 하나라도 남으면 재호출하지 않고 그대로 진행한다.
            if selected_table_names or attempt == max_attempts:
                break


        if logger:
            logger.log("selector", "success", {
                "selected_tables": selected_table_names,
                "required_operations": selector_output["required_operations"],
                "join_plan": selector_output["join_plan"]
            })

        # If this is a retry (use_core_tables is False), keep it False
        # Otherwise, set it to True for the next attempt
        new_use_core_tables = use_core_tables

        return {
            **state,
            "selector_output": selector_output,
            "selector_count": selector_count + 1,
            "selected_tables": selected_table_names,
            "sql_agent_start_time": sql_agent_start_time,
            "use_core_tables": new_use_core_tables,
        }
    except Exception as e:
        if logger:
            logger.log("selector", "error", {"error": str(e), "traceback": traceback.format_exc()})
        return {
            **state,
            "error": f"Selector error: {str(e)}",
            "selector_output": None,
            "selector_count": selector_count + 1,
            "sql_agent_start_time": sql_agent_start_time,
        }
async def table_validator_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Table Validator node: Validate if selected tables are sufficient to answer the question."""
    # Extract dependencies from state
    llm = state["llm"]
    selector_repo = state["selector_repo"]
    business_background = state["business_background"]

    question = state["question"]
    selector_output = state.get("selector_output")
    keyword_collector_output = state.get("keyword_collector_output", {})
    logger = state.get("logger")
    use_core_tables = state.get("use_core_tables", True)

    if logger:
        logger.log("table_validator", "start", {"question": question, "use_core_tables": use_core_tables})

    if not selector_output:
        # selector_output 이 None 인 것은 selector 가 **예외로 죽었다**는 뜻이다
        # (성공 경로는 테이블을 하나도 못 찾아도 dict 를 돌려준다). 그 예외 메시지가
        # state["error"] 에 있으므로 덮지 않는다 — 덮으면 "No selector output
        # available" 만 남아, 원인이 인증 오류인지 토큰 초과인지 알 수 없다.
        upstream_error = state.get("error")
        if logger:
            logger.log("table_validator", "error", {
                "error": "No selector output available",
                "upstream_error": upstream_error,
            })
        return {
            **state,
            "error": upstream_error or "No selector output available",
        }

    # Get selected tables
    selected_table_names = [t.get("table_name", "") for t in selector_output.get("selected_tables", [])]

    # Get keyword context
    keyword_context = ""
    if keyword_collector_output:
        keyword_context = f"""
[추출된 키워드 정보]
- 키워드: {json.dumps(keyword_collector_output.get('keyword', {}), ensure_ascii=False)}
- 그룹화 대상: {keyword_collector_output.get('group_by', [])}
- 알고 싶은 데이터: {keyword_collector_output.get('want_to_know', [])}
- 의도 타입: {keyword_collector_output.get('intent_type', 'unknown')}
"""

    # Get selected table context
    selected_table_docs_text = ""
    for table_name in selected_table_names:
        if table_name in selector_repo.docs:
            doc = selector_repo.docs[table_name]
            selected_table_docs_text += f"\n[테이블명] {doc.table_name}\n{doc.raw_text}\n"

    # Load system prompt from file
    system_prompt = load_table_validator_prompt()

    user_prompt = f"""
[사용자 질문]
{question}

{keyword_context}

[선택된 테이블]
{', '.join(selected_table_names)}

[선택된 테이블 스키마 정보]
{selected_table_docs_text}

[비즈니스 배경]
{business_background}

위 정보를 바탕으로 선택된 테이블이 질문에 답변하기에 충분한지 평가하세요.

## 평가 방법

1. 질문을 SQL 작업과 컬럼 의미 관점에서 여러 개의 논리적 단위로 쪼개세요
   - 예: "lot 정보 조회", "날짜로 필터링", "평균 계산" 등

2. 각 단위별로 필요한 컬럼을 식별하세요

3. 선택된 테이블에서 해당 컬럼이 있는지 확인하세요

4. 모든 단위가 매칭되면 is_sufficient = True, 아니면 False

5. 각 단위별로 confidence score를 매기고 전체 confidence는 평균으로 계산하세요

6. 쪼갠 결과와 테이블/컬럼 매칭 정보를 question_breakdown에 상세히 기록하세요

## 중요: 긍정적으로 평가하세요

- 불확실하다면 sufficient로 판단하세요
- SQL의 유연성(JOIN, 집계, 변환 등)을 고려하세요
- selector가 이미 선택한 테이블이므로 신뢰하세요
- 무한 루프를 방지하기 위해 너무 보수적이지 마세요
""".strip()

    try:
        if logger:
            logger.log("table_validator", "llm_invoke", {"prompt_length": len(system_prompt)})

        # Create structured LLM for table validator
        table_validator_llm = create_structured_llm(llm, PydanticTableValidatorOutput)

        # Invoke with structured output
        _input_chars = len(system_prompt) + len(user_prompt)
        _t0 = time.monotonic()
        table_validator_output_pydantic = await table_validator_llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])
        _llm_time = time.monotonic() - _t0

        if logger:
            logger.log("table_validator", "llm_response", {"response_type": type(table_validator_output_pydantic).__name__})

        # Convert to dictionary for state management
        table_validator_output = model_to_dict(table_validator_output_pydantic)
        _output_chars = len(json.dumps(table_validator_output, ensure_ascii=False, default=str))
        print(f"[PROGRESS][measure] node=table_validator "
              f"input_chars={_input_chars} llm_time={_llm_time:.2f}s output_chars={_output_chars}")

        if logger:
            logger.log("table_validator", "success", {
                "is_sufficient": table_validator_output.get("is_sufficient"),
                "confidence": table_validator_output.get("confidence"),
                "can_answer_with_current": table_validator_output.get("can_answer_with_current"),
                "reasoning": table_validator_output.get("reasoning"),
                "question_breakdown": table_validator_output.get("question_breakdown"),
            })

        return {
            **state,
            "table_validator_output": table_validator_output,
        }
    except Exception as e:
        if logger:
            logger.log("table_validator", "error", {"error": str(e), "traceback": traceback.format_exc()})
        # On error, default to proceeding with current selection
        return {
            **state,
            "table_validator_output": {
                "is_sufficient": True,
                "confidence": 0.5,
                "reasoning": f"Error during validation: {str(e)}. Proceeding with current selection.",
                "missing_tables": [],
                "suggested_tables": [],
                "can_answer_with_current": True,
            },
        }
async def selector_retry_all_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Helper node to update state when retrying selector with all tables."""
    return {
        **state,
        "use_core_tables": False,  # Switch to all tables
    }
async def column_selector_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Column Selector node: Select columns for each table based on question and context."""
    # Extract dependencies from state
    llm = state["llm"]
    table_repo = state["table_repo"]
    business_background = state["business_background"]

    question = state["question"]
    selector_output = state["selector_output"]
    # 초기 state 에 None 으로 들어 있는 키라 get 의 기본값({})이 먹지 않는다.
    # table_validator 를 건너뛴 패스에서는 None 그대로 와 아래 reduced_tables 조회가
    # 터진다(가드가 없는 유일한 자리다).
    table_validator_output = state.get("table_validator_output") or {}
    keyword_collector_output = state.get("keyword_collector_output", {})
    validator_output = state.get("validator_output", {})
    result_evaluator_output = state.get("result_evaluator_output", {})
    logger = state.get("logger")

    if logger:
        logger.log("column_selector", "start", {"question": question})

    if not selector_output:
        # selector 가 예외로 죽었다는 뜻이다 — 그 원인을 덮지 않는다(table_validator
        # 의 같은 가드 주석 참고).
        upstream_error = state.get("error")
        if logger:
            logger.log("column_selector", "error", {
                "error": "No selector output available",
                "upstream_error": upstream_error,
            })
        return {
            **state,
            "error": upstream_error or "No selector output available",
        }

    # Get selected tables - use reduced_tables if available, otherwise use all selected tables
    reduced_tables = table_validator_output.get("reduced_tables", [])
    if reduced_tables and len(reduced_tables) > 0:
        # Use reduced tables from table validator
        selected_table_names = reduced_tables
        if logger:
            logger.log("column_selector", "using_reduced_tables", {"reduced_tables": reduced_tables})
    else:
        # Use all selected tables
        selected_table_names = [t.get("table_name", "") for t in selector_output.get("selected_tables", [])]

    # Get table context for selected tables
    selected_table_docs_text = table_repo.subset_text(selected_table_names)

    # Get working guide
    working_guide = ""
    if Path(WORKING_GUIDE_FILE_PATH).exists():
        working_guide = Path(WORKING_GUIDE_FILE_PATH).read_text(encoding="utf-8")

    # Get keyword context
    keyword_context = ""
    if keyword_collector_output:
        keyword_context = f"""
[추출된 키워드 정보]
- 키워드: {json.dumps(keyword_collector_output.get('keyword', {}), ensure_ascii=False)}
- 그룹화 대상: {keyword_collector_output.get('group_by', [])}
- 알고 싶은 데이터: {keyword_collector_output.get('want_to_know', [])}
- 의도 타입: {keyword_collector_output.get('intent_type', 'unknown')}
"""

    # Get join plan context
    join_plan_context = ""
    join_plan = selector_output.get("join_plan", [])
    if join_plan:
        join_plan_context = f"""
[JOIN PLAN]
{json.dumps(join_plan, ensure_ascii=False, indent=2)}
"""

    # Build validator feedback
    validator_feedback = ""
    if validator_output:
        critical_issues = validator_output.get("critical_issues", [])
        if critical_issues:
            validator_feedback = f"""
## Validator Critical Issues
{json.dumps(critical_issues, ensure_ascii=False, indent=2)}
"""

    # Build result evaluator feedback
    evaluator_feedback = ""
    if result_evaluator_output:
        retry_instruction = result_evaluator_output.get("retry_instruction", "")
        if retry_instruction:
            evaluator_feedback = f"""
## Result Evaluator Feedback
{retry_instruction}
"""

    # Load system prompt from file
    system_prompt = load_column_selector_prompt(
        validator_feedback=validator_feedback,
        evaluator_feedback=evaluator_feedback
    )

    user_prompt = f"""
[사용자 질문]
{question}

{keyword_context}

[선택된 테이블]
{', '.join(selected_table_names)}

[JOIN PLAN]
{join_plan_context}

[테이블 스키마 정보]
{selected_table_docs_text}

[비즈니스 배경]
{business_background}

[Working Guide]
{working_guide}

위 정보를 바탕으로 각 테이블에서 SELECT, WHERE, JOIN 카테고리별로 필요한 컬럼들을 선택하세요.
JOIN이나 계산을 위해 필요한 변환 컬럼도 포함하세요.
반드시 SELECTED TABLE별로 그 테이블에 존재하는 컬럼만 선택합니다.
""".strip()

    try:
        if logger:
            logger.log("column_selector", "llm_invoke", {"prompt_length": len(system_prompt)})

        # Create structured LLM for column selector
        column_selector_llm = create_structured_llm(llm, PydanticColumnSelectorOutput)

        # Invoke with structured output
        _input_chars = len(system_prompt) + len(user_prompt)
        _t0 = time.monotonic()
        column_selector_output_pydantic = await column_selector_llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])
        _llm_time = time.monotonic() - _t0

        if logger:
            logger.log("column_selector", "llm_response", {"response_type": type(column_selector_output_pydantic).__name__})

        # Convert to dictionary for state management
        column_selector_output = model_to_dict(column_selector_output_pydantic)
        _output_chars = len(json.dumps(column_selector_output, ensure_ascii=False, default=str))
        print(f"[PROGRESS][measure] node=column_selector "
              f"input_chars={_input_chars} llm_time={_llm_time:.2f}s output_chars={_output_chars}")

        if logger:
            logger.log("column_selector", "success", {
                "column_selections": column_selector_output.get("column_selections", {}),
                "reasoning": column_selector_output.get("reasoning", ""),
                "transformations": column_selector_output.get("transformations", [])
            })

        return {
            **state,
            "column_selector_output": column_selector_output,
            # 재시도 성공 시 이전 column_selector 실패가 최종 결과에 남지 않게 한다.
            "error": None,
        }
    except Exception as e:
        if logger:
            logger.log("column_selector", "error", {"error": str(e), "traceback": traceback.format_exc()})
        return {
            **state,
            "error": f"Column selector error: {str(e)}",
        }
async def generator_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Generator node: Generate SQL query."""
    # Extract dependencies from state
    llm = state["llm"]
    table_repo = state["table_repo"]
    business_background = state["business_background"]
    dialect = state["dialect"]

    question = state["question"]
    selector_output = state["selector_output"]
    logger = state.get("logger")

    if logger:
        logger.log("generator", "start", {"question": question})

    if not selector_output:
        # selector 가 예외로 죽었다는 뜻이다 — 그 원인을 덮지 않는다(table_validator
        # 의 같은 가드 주석 참고).
        upstream_error = state.get("error")
        if logger:
            logger.log("generator", "error", {
                "error": "No selector output available",
                "upstream_error": upstream_error,
            })
        return {
            **state,
            "error": upstream_error or "No selector output available",
        }

    print('sql_agent_start_time', state.get("sql_agent_start_time"))

    selected_table_names = [t.get("table_name", "") for t in selector_output.get("selected_tables", [])]

    # Get column selector output to limit table context
    column_selector_output = state.get("column_selector_output", {})
    column_selections = column_selector_output.get("column_selections", {})

    # Build column context string for generator prompt
    column_context = ""
    if column_selections:
        column_context = "\n[컬럼 선택 정보]\n"
        for table_name, categories in column_selections.items():
            column_context += f"\n{table_name}:\n"
            if categories.get("select"):
                column_context += f"  SELECT: {', '.join(categories['select'])}\n"
            if categories.get("where"):
                column_context += f"  WHERE: {', '.join(categories['where'])}\n"
            if categories.get("join"):
                column_context += f"  JOIN: {', '.join(categories['join'])}\n"

    # Build limited table context based on selected columns
    if column_selections:
        # Flatten column selections for subset_text_with_columns
        flattened_selections = {}
        for table_name, categories in column_selections.items():
            all_columns = []
            all_columns.extend(categories.get("select", []))
            all_columns.extend(categories.get("where", []))
            all_columns.extend(categories.get("join", []))
            flattened_selections[table_name] = all_columns

        # Use new method to get filtered table docs with only selected columns
        selected_table_docs_text = table_repo.subset_text_with_columns(selected_table_names, flattened_selections)
    else:
        # Fallback to full table context if no column selections
        selected_table_docs_text = table_repo.subset_text(selected_table_names)

    # Get evaluator feedback if available
    evaluator_feedback = ""
    if state.get("result_eval"):
        result_eval = state["result_eval"]
        if result_eval.get("route") == "generator":
            feedback_parts = []
            if result_eval.get("retry_instruction"):
                feedback_parts.append(f"### Retry Instruction\n{result_eval['retry_instruction']}")
            if result_eval.get("failure_type"):
                feedback_parts.append(f"### Failure Type\n{result_eval['failure_type']}")
            if result_eval.get("reasoning"):
                feedback_parts.append(f"### Reasoning\n{result_eval['reasoning']}")
            if feedback_parts:
                evaluator_feedback = "\n\n".join(feedback_parts)

    # Load prompt with placeholders
    system_prompt = load_generator_prompt(evaluator_feedback=evaluator_feedback)

    # Get keyword collector output
    keyword_collector_output = state.get("keyword_collector_output", {})
    keyword_context = ""
    if keyword_collector_output:
        keyword_context = f"""
[추출된 키워드 정보]
- 키워드: {json.dumps(keyword_collector_output.get('keyword', {}), ensure_ascii=False)}
- 그룹화 대상: {keyword_collector_output.get('group_by', [])}
- 알고 싶은 데이터: {keyword_collector_output.get('want_to_know', [])}
- 의도 타입: {keyword_collector_output.get('intent_type', 'unknown')}

**중요**: 위 키워드 정보를 반드시 SQL WHERE 조건에 활용하세요. 추측 판단 없이 반드시 이 키워드를 사용해서 SQL을 만들어야 합니다.
"""

    # Add CSV column values context if available
    csv_context = ""
    csv_column_values = state.get("csv_column_values")
    if csv_column_values:
        csv_context = "\n\n[CSV 컬럼 값 참조]\n"
        for col, values in csv_column_values.items():
            values_ = [str(v) for v in values]
            csv_context += f"- {col}: {', '.join(values_[:20])}{'...' if len(values_) > 20 else ''}\n"

    user_prompt = f"""
[사용자 질문]
{question}

{keyword_context}

[선택된 테이블 정보]
{json.dumps(selector_output, ensure_ascii=False, indent=2)}

{column_context}

[사용 가능한 테이블 context]
{selected_table_docs_text}

[SQL Dialect]
{dialect}

[비즈니스 배경]
{business_background}
{csv_context}

**중요**: 위 [컬럼 선택 정보]에 지정된 컬럼들만 사용하여 SQL을 생성하세요.
각 카테고리(SELECT, WHERE, JOIN)에 지정된 컬럼만 해당 SQL 절에서 사용하세요.
""".strip()

    try:
        if logger:
            logger.log("generator", "llm_invoke", {"prompt_length": len(system_prompt)})

        response = await llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])

        # 이 노드만 구조화 출력이 아니라 평문을 받는다. content 가 문자열이 아닐 수
        # 있어(게이트웨이가 블록 배열로 주는 경우) 텍스트를 뽑아낸다 — 예전엔
        # .strip() 이 바로 터져 "Generator error: 'list' object has no attribute
        # 'strip'" 으로만 남았다.
        sql = _response_text(response).strip()

        # 빈 응답을 조용히 넘기지 않는다. 예전엔 sql="" 이 그대로 state 에 들어가
        # (로그에도 success 로 찍혔다) 뒤의 executor 가 "No SQL query available" 로
        # 실패했다. 그러면 사용자에게 남는 것은 SQL 이 없다는 증상뿐이고, 정작
        # LLM 이 빈 답을 줬다는 사실은 어디에도 없다.
        if not sql:
            if logger:
                logger.log("generator", "empty_response", {
                    "error": "LLM 이 빈 SQL 을 돌려줬다",
                    "raw_content": repr(getattr(response, "content", None))[:500],
                    "finish_reason": (getattr(response, "response_metadata", None) or {}).get("finish_reason"),
                })
            return {
                **state,
                "error": "Generator error: LLM 이 빈 SQL 을 돌려줬다(응답 본문이 비어 있음)",
            }

        if logger:
            logger.log("generator", "llm_response", {"sql_length": len(sql)})
            logger.log("generator", "success", {"sql": sql})
            # Save SQL to file
            logger.save_sql(sql, "generator")

        # Save initial SQL if not set
        initial_sql = state.get("initial_sql", sql)

        return {
            **state,
            "sql_query": sql,
            "initial_sql": initial_sql,
        }
    except Exception as e:
        if logger:
            logger.log("generator", "error", {"error": str(e), "traceback": traceback.format_exc()})
        return {
            **state,
            "error": f"Generator error: {str(e)}",
        }
async def validator_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Validator node: Validate SQL query."""
    # Extract dependencies from state
    llm = state["validator_llm"]
    table_repo = state["table_repo"]
    business_background = state["business_background"]
    dialect = state["dialect"]

    question = state["question"]
    sql_query = state["sql_query"]
    selector_output = state["selector_output"]
    column_selector_output = state.get("column_selector_output", {})
    logger = state.get("logger")

    if logger:
        logger.log("validator", "start", {"sql_query": sql_query})

    if not selector_output or not sql_query:
        # 앞 노드가 남긴 원인을 덮지 않는다(table_validator 의 같은 가드 주석 참고).
        upstream_error = state.get("error")
        if logger:
            logger.log("validator", "error", {
                "error": "No selector output or SQL query available",
                "upstream_error": upstream_error,
            })
        return {
            **state,
            "error": upstream_error or "No selector output or SQL query available",
        }

    selected_table_names = [t.get("table_name", "") for t in (selector_output.get("selected_tables") or [])]
    selected_table_docs_text = table_repo.subset_text(selected_table_names)

    # Get evaluator feedback if available
    evaluator_feedback = ""
    if state.get("result_eval"):
        result_eval = state["result_eval"]
        if result_eval.get("route") == "validator":
            feedback_parts = []
            if result_eval.get("retry_instruction"):
                feedback_parts.append(f"### Retry Instruction\n{result_eval['retry_instruction']}")
            if result_eval.get("failure_type"):
                feedback_parts.append(f"### Failure Type\n{result_eval['failure_type']}")
            if result_eval.get("reasoning"):
                feedback_parts.append(f"### Reasoning\n{result_eval['reasoning']}")
            if feedback_parts:
                evaluator_feedback = "\n\n".join(feedback_parts)

    # Load prompt with placeholders
    system_prompt = load_validator_prompt(evaluator_feedback=evaluator_feedback)

    # Add column selector context to user prompt
    column_selector_context = ""
    if column_selector_output:
        column_selections = column_selector_output.get("column_selections", {})
        if column_selections:
            column_selector_context = "\n[컬럼 선택 정보]\n"
            for table_name, categories in column_selections.items():
                column_selector_context += f"\n{table_name}:\n"
                if categories.get("select"):
                    column_selector_context += f"  SELECT: {', '.join(categories['select'])}\n"
                if categories.get("where"):
                    column_selector_context += f"  WHERE: {', '.join(categories['where'])}\n"
                if categories.get("join"):
                    column_selector_context += f"  JOIN: {', '.join(categories['join'])}\n"

    user_prompt = f"""
[사용자 질문]
{question}

[선택된 테이블 정보]
{json.dumps(selector_output, ensure_ascii=False, indent=2)}

{column_selector_context}

[생성된 SQL]
{sql_query}

[테이블/비즈니스 규칙 context]
{selected_table_docs_text}

[SQL Dialect]
{dialect}

[비즈니스 배경]
{business_background}
**중요**: 위 [컬럼 선택 정보]에 지정된 컬럼들이 SQL에 제대로 반영되었는지 점검하세요.
selector의 테이블/조인 플랜과 column_selector의 선택된 컬럼이 제대로 반영되었는지 확인하세요.
이게 제대로 반영 안되었으면 critical issue로 표시하세요.
**중요**: 위 [컬럼 선택 정보]에 없는 컬럼들이 SQL에 포함되었는지 점검하세요.
없는 컬럼들이 포함되었으면 patcher에서 반드시 지우게 하세요.

""".strip()

    try:
        if logger:
            logger.log("validator", "llm_invoke", {
                "system_prompt_length": len(system_prompt),
                "user_prompt_length": len(user_prompt),
                "column_selector_context_length": len(column_selector_context),
                "column_selector_output": column_selector_output
            })

        # Validate prompt sizes
        if len(user_prompt) > 100000:  # 100k characters limit
            if logger:
                logger.log("validator", "error", {
                    "error": "User prompt too large",
                    "user_prompt_length": len(user_prompt)
                })
            return {
                **state,
                "error": f"User prompt too large: {len(user_prompt)} characters",
            }

        # Create structured LLM for validator
        validator_llm = create_structured_llm(llm, PydanticValidatorOutput)

        if logger:
            logger.log("validator", "structured_llm_created", {
                "llm_type": type(validator_llm).__name__,
                "pydantic_model": "PydanticValidatorOutput"
            })

        # Invoke with structured output
        try:
            validator_output_pydantic = await validator_llm.ainvoke([
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt)
            ])
        except Exception as llm_error:
            if logger:
                logger.log("validator", "llm_invoke_error", {
                    "error_type": type(llm_error).__name__,
                    "error_message": str(llm_error),
                    "error_details": str(llm_error.__dict__) if hasattr(llm_error, '__dict__') else None
                })
            raise

        if logger:
            logger.log("validator", "llm_response", {"response_type": type(validator_output_pydantic).__name__})

        # Convert to dictionary for state management
        validator_output = model_to_dict(validator_output_pydantic)

        # Determine next node based on specific routing rules
        next_node = "executor"  # Default

        if validator_output["verdict"] == "needs_patch":
            issues = validator_output.get("issues", [])
            critical_issues = validator_output.get("critical_issues", [])

            # Check for column selector routing conditions (must route to column_selector)
            column_selector_keywords = [
                "missing column", "column missing", "column not found",
                "column does not exist", "no such column", "unknown column",
                "invalid column name", "wrong column name", "column name error",
                "requested column not included", "required column missing",
                "question meaning not satisfied", "incomplete result"
            ]

            # Check for patcher routing conditions (should route to patcher)
            patcher_keywords = [
                "additional column", "add column", "include more columns",
                "helpful information", "additional information", "product info",
                "equipment info", "nice to have", "optional column"
            ]

            # Check for executor routing conditions (must route to executor)
            executor_keywords = [
                "internal identifier", "internal id rule", "identification rule",
                "internal rule", "unrelated to question meaning", "business rule"
            ]

            # Check critical issues first (highest priority)
            for issue in critical_issues:
                problem = issue.get("problem", "").lower()
                if any(keyword in problem for keyword in column_selector_keywords):
                    next_node = "column_selector"
                    if logger:
                        logger.log("validator", "critical_column_selector_route", {
                            "issue": issue,
                            "reason": "Critical column issue detected"
                        })
                    break

            # If not routed by critical issues, check regular issues
            if next_node == "executor":
                for issue in issues:
                    problem = issue.get("problem", "").lower()

                    # Check for column selector conditions
                    if any(keyword in problem for keyword in column_selector_keywords):
                        next_node = "column_selector"
                        if logger:
                            logger.log("validator", "column_selector_route", {
                                "issue": issue,
                                "reason": "Column selector condition met"
                            })
                        break

                    # Check for patcher conditions
                    elif any(keyword in problem for keyword in patcher_keywords):
                        next_node = "patcher"
                        if logger:
                            logger.log("validator", "patcher_route", {
                                "issue": issue,
                                "reason": "Patcher condition met"
                            })
                        break

                    # Check for executor conditions
                    elif any(keyword in problem for keyword in executor_keywords):
                        next_node = "executor"
                        if logger:
                            logger.log("validator", "executor_route", {
                                "issue": issue,
                                "reason": "Executor condition met"
                            })
                        break
# Default to patcher if no specific condition matched
                if next_node == "executor" and issues:
                    next_node = "patcher"

        if logger:
            logger.log("validator", "success", {
                "verdict": validator_output["verdict"],
                "summary": validator_output.get("summary", ""),
                "confidence": float(validator_output.get("confidence", 0.0)),
                "severity": validator_output.get("severity", ""),
                "forbidden_changes": validator_output.get("forbidden_changes", []),
                "issues_count": len(validator_output.get("issues", [])),
                "issues": validator_output.get("issues", []),
                "next_node": next_node,
            })

        # Add to trial history
        trial_entry = {
            "node": "validator",
            "verdict": validator_output["verdict"],
            "summary": validator_output.get("summary", ""),
            "severity": validator_output.get("severity", ""),
            "issues_count": len(validator_output.get("issues", [])),
            "sql_query": sql_query,
            "next_node": next_node,
            "timestamp": logger.get_timestamp() if logger else None,
        }
        trial_history = state.get("trial_history", [])
        trial_history.append(trial_entry)

        return {
            **state,
            "validator_output": validator_output,
            "trial_history": trial_history,
        }
    except Exception as e:
        error_msg = str(e)
        if logger:
            logger.log("validator", "error", {
                "error": error_msg,
                "error_type": type(e).__name__,
                "sql_query": sql_query,
                "traceback": traceback.format_exc(),
            })

        # Check if it's a validation error for verdict
        if "verdict" in error_msg.lower() and "validation error" in error_msg.lower():
            # LLM returned an invalid verdict, try to extract it and provide guidance
            import re
            match = re.search(r"got: (\w+)", error_msg)
            if match:
                invalid_verdict = match.group(1)
                logger.log("validator", "error", {
                    "invalid_verdict": invalid_verdict,
                    "hint": f"LLM returned invalid verdict '{invalid_verdict}'. Valid verdicts are: accept, needs_patch, reject"
                })

        return {
            **state,
            "error": f"Validator error: {error_msg}",
        }
async def patcher_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Patcher node: Fix SQL query based on validator output."""
    # Extract dependencies from state
    llm = state["llm"]
    table_repo = state["table_repo"]
    business_background = state["business_background"]
    dialect = state["dialect"]

    question = state["question"]
    sql_query = state["sql_query"]
    validator_output = state["validator_output"]
    current_trial = state["current_trial"]
    logger = state.get("logger")

    if logger:
        logger.log("patcher", "start", {"sql_query": sql_query})

    if not sql_query:
        if logger:
            logger.log("patcher", "error", {"error": "No SQL query available"})
        return {
            **state,
            "error": "No SQL query available",
        }

    # Determine which feedback source to use (validator or result_evaluator)
    # Use trial_history to find the most recent feedback
    trial_history = state.get("trial_history", [])
    feedback_source = None
    feedback_content = None

    if trial_history:
        # Check the last entry to see which node was called most recently
        last_entry = trial_history[-1]
        last_node = last_entry.get("node")

        if last_node == "result_evaluator":
            # Use result_evaluator output
            result_eval = state.get("result_eval")
            if result_eval:
                feedback_source = "result_evaluator"
                # Map result_eval to validator_output structure
                feedback_content = {
                    "verdict": "needs_patch",
                    "summary": result_eval.get("recommended_action") or result_eval.get("retry_instruction") or "SQL needs patching based on execution result",
                    "severity": "high" if result_eval.get("failure_type") else "medium",
                    "validated_parts": [],
                    "editable_parts": ["SELECT", "WHERE"],
                    "forbidden_changes": [],
                    "issues": result_eval.get("issues", []) or [{
                        "clause": "unknown",
                        "problem": result_eval.get("failure_type") or "Execution issue",
                        "evidence": result_eval.get("retry_instruction") or "",
                        "required_fix": result_eval.get("recommended_action") or "Review and fix the query",
                        "severity": "high"
                    }],
                    "confidence": result_eval.get("confidence", 0.5)
                }
                if logger:
                    logger.log("patcher", "feedback_source", {"source": feedback_source})
        elif last_node == "validator":
            # Use validator_output
            if validator_output:
                feedback_source = "validator"
                feedback_content = validator_output
                if logger:
                    logger.log("patcher", "feedback_source", {"source": feedback_source})

    # Fallback: if no recent feedback found, use whichever is available
    if not feedback_content:
        if validator_output:
            feedback_source = "validator"
            feedback_content = validator_output
            if logger:
                logger.log("patcher", "feedback_source", {"source": feedback_source, "reason": "fallback to validator_output"})
        elif state.get("result_eval"):
            result_eval = state["result_eval"]
            feedback_source = "result_evaluator"
            feedback_content = {
                "verdict": "needs_patch",
                "summary": result_eval.get("recommended_action") or result_eval.get("retry_instruction") or "SQL needs patching based on execution result",
                "severity": "high" if result_eval.get("failure_type") else "medium",
                "validated_parts": [],
                "editable_parts": ["SELECT", "WHERE", "GROUP BY", "HAVING", "ORDER BY"],
                "forbidden_changes": [],
                "issues": result_eval.get("issues", []) or [{
                    "clause": "unknown",
                    "problem": result_eval.get("failure_type") or "Execution issue",
                    "evidence": result_eval.get("retry_instruction") or "",
                    "required_fix": result_eval.get("recommended_action") or "Review and fix the query",
                    "severity": "high"
                }],
                "confidence": result_eval.get("confidence", 0.5)
            }
            if logger:
                logger.log("patcher", "feedback_source", {"source": feedback_source, "reason": "fallback to result_eval"})
        else:
            if logger:
                logger.log("patcher", "error", {"error": "No validator output or result_eval available"})
            return {
                **state,
                "error": "No validator output or result_eval available",
            }

    selected_table_names = state.get("selected_tables", [])
    selected_table_docs_text = table_repo.subset_text(selected_table_names)

    # Load prompt with placeholders (no evaluator_feedback needed since we use feedback_content)
    system_prompt = load_patcher_prompt(evaluator_feedback="")

    user_prompt = f"""
[사용자 질문]
{question}

[기존 SQL]
{sql_query}

[피드백 출처: {feedback_source}]
{json.dumps(feedback_content, ensure_ascii=False, indent=2)}

[선택된 테이블 정보]
{selected_table_docs_text}

[SQL Dialect]
{dialect}
[비즈니스 배경]
{business_background}
""".strip()

    try:
        if logger:
            logger.log("patcher", "llm_invoke", {"prompt_length": len(system_prompt)})

        # Create structured LLM for patcher
        patcher_llm = create_structured_llm(llm, PydanticPatcherOutput)

        # Invoke with structured output
        patcher_output_pydantic = await patcher_llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])

        if logger:
            logger.log("patcher", "llm_response", {"response_type": type(patcher_output_pydantic).__name__})

        # Convert to dictionary for state management
        patcher_output = model_to_dict(patcher_output_pydantic)

        patched_sql = patcher_output["patched_sql"]

        if logger:
            logger.log("patcher", "success", {
                "patched_sql": patched_sql,
                "changed_parts": patcher_output["changed_parts"]
            })
            # Save SQL to file
            logger.save_sql(patched_sql, "patcher")

        # Add to trial history
        trial_entry = {
            "node": "patcher",
            "original_sql": sql_query,
            "patched_sql": patched_sql,
            "changed_parts": patcher_output["changed_parts"],
            "next_node": "validator",
            "timestamp": logger.get_timestamp() if logger else None,
        }
        trial_history = state.get("trial_history", [])
        trial_history.append(trial_entry)

        return {
            **state,
            "sql_query": patched_sql,
            "patcher_output": patcher_output,
            "trial_history": trial_history,
            "current_trial": current_trial + 1,
        }
    except Exception as e:
        if logger:
            logger.log("patcher", "error", {"error": str(e), "traceback": traceback.format_exc()})
        return {
            **state,
            "error": f"Patcher error: {str(e)}",
        }
async def executor_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Executor node: Execute SQL query against database."""
    sql_query = state["sql_query"]
    logger = state.get("logger")

    if logger:
        logger.log("executor", "start", {"sql_query": sql_query})

    if not sql_query:
        # SQL 이 없다는 것은 결과가 아니라 증상이다 — 앞 노드(selector·generator 등)가
        # 이미 error 에 진짜 원인을 적어 두었으면 그것을 덮지 않는다. 덮어쓰면
        # "No SQL query available" 만 사용자에게 도달해, 400·인증 오류 같은 원인이
        # 답변과 로그 양쪽에서 사라진다.
        upstream_error = state.get("error")
        if logger:
            logger.log("executor", "error", {
                "error": "No SQL query available",
                "upstream_error": upstream_error,
            })
        return {
            **state,
            "error": upstream_error or "No SQL query available",
            "execution_success": False,
            "execution_error": f"No SQL query ({upstream_error})" if upstream_error else "No SQL query",
            "dataframe": None,
            "data_profile": {"exists": False},
        }

    try:
        if logger:
            logger.log("executor", "execute_sql", {"sql_length": len(sql_query)})
            # Save SQL to file
            logger.save_sql(sql_query, "executor")

        # Use asyncio.to_thread() to run synchronous bdq.getData in async context

        # mode_flag = os.getenv('stage', 'dev')
        # print(mode_flag)
        # if mode_flag == 'dev':
        #     df = await asyncio.to_thread(bdq.getData, sql_query, convert_type=True)
        # else:
        #     df = await asyncio.to_thread(bdq.getData, sql_query, convert_type=True, user_name='fqa1')
        # 행 수 상한 — 상한을 넘는 결과는 앞부분만 받는다(qai_utils/row_cap.py).
        # ⚠️ 실측: 1,600만 행(4GB)을 두 번 받아 저장 단계에서 48GB 를 다 먹고 서버가 죽었다.
        from qai_utils.row_cap import SQL_MAX_ROWS
        df = await bdq_getData(sql_query, convert_type=True, max_rows=SQL_MAX_ROWS)
        data_profile = await asyncio.to_thread(profile_dataframe, df)
        capped = (getattr(df, "attrs", None) or {}).get("row_capped")
        if capped:
            # 평가·결론 LLM 이 읽는 자리(data_profile)에 남긴다 — 전체인 줄 알고 건수·합계를
            # 말하지 않게, 필요하면 집계 SQL 로 다시 짜게.
            data_profile["row_capped"] = capped
            data_profile["row_cap_note"] = (
                f"결과가 행 수 상한({capped:,}행)을 넘어 앞 {capped:,}행만 받았다. 실제 결과는 더 많다. "
                "전체 건수·합계·최대/최소를 이 표로 말하지 말 것. 전체가 필요하면 GROUP BY 집계나 "
                "조건(기간·라인·항목)을 좁힌 SQL 로 다시 조회한다."
            )

        # NEW: Save DataFrame to file
        if logger and df is not None and not df.empty:
            await asyncio.to_thread(logger.save_dataframe, df, "executor")
            logger.save_executed_sql(sql_query, "executor")

        if logger:
            logger.log("executor", "success", {
                "row_count": data_profile.get("row_count", 0),
                "column_count": data_profile.get("column_count", 0)
            })

        return {
            **state,
            "execution_success": True,
            "execution_error": None,
            # DB 실행까지 성공했다면 앞선 선택/생성 단계의 오류는 복구된 오류다.
            # 남겨두면 MCP가 정상 표를 실패 결과로 판단해 카드를 생략한다.
            "error": None,
            "dataframe": df,
            "data_profile": data_profile,
        }
    except Exception as e:
        error_msg = str(e)
        if logger:
            logger.log("executor", "error", {"error": error_msg, "traceback": traceback.format_exc()})
        return {
            **state,
            "execution_success": False,
            "execution_error": error_msg,
            "dataframe": pd.DataFrame(),
            "data_profile": {"exists": False},
        }
async def result_evaluator_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Result Evaluator node: Evaluate SQL execution results and determine next action."""
    # Extract dependencies from state
    llm = state["validator_llm"]
    business_background = state["business_background"]

    question = state["question"]
    selector_output = state["selector_output"]
    sql_query = state["sql_query"]
    validator_output = state["validator_output"]
    patcher_output = state["patcher_output"]
    execution_success = state["execution_success"]
    execution_error = state["execution_error"]
    data_profile = state["data_profile"]
    trial_history = state["trial_history"]
    current_trial = state["current_trial"]
    max_trial = state["max_trial"]
    result_evaluator_count = state.get("result_evaluator_count", 0)
    logger = state.get("logger")

    # Check result_evaluator limit (max 5 calls, same as max_trial)
    if result_evaluator_count + current_trial >= max_trial:
        if logger:
            logger.log("result_evaluator", "limit_reached", {
                "result_evaluator_count": result_evaluator_count,
                "trial_count": current_trial,
                "reason": f"Max trial limit reached ({max_trial} calls)"
            })
        # Route to concluder to stop
        return {
            **state,
            "result_eval": {
                "status": "limit_reached",
                "route": "concluder",
                "failure_type": "result_evaluator_limit",
                "confidence": 0.0,
                "is_answerable": False,
                "does_result_match_question": False,
                "issues": [{
                    "severity": "critical",
                    "category": "limit",
                    "message": f"Result evaluator limit reached ({max_trial} calls). Unable to resolve the issue.",
                    "evidence": f"Result evaluator called {result_evaluator_count} times",
                }],
                "recommended_action": "Stop and provide explanation",
                "retry_instruction": "",
                "concluder_instructions": {
                    "must_mention": [
                        "Unable to generate a working SQL query after multiple attempts",
                        "The system encountered repeated execution errors",
                        "Please check the table schema and column names"
                    ],
                    "caveats": [
                        "The query may contain incorrect column references",
                        "Consider verifying the exact column names in the database"
                    ],
                    "focus_columns": [],
                    "avoid_claims": []
                }
            },
            "termination_reason": "max_trial_limit_reached",
        }

    if logger:
        logger.log("result_evaluator", "start", {
            "current_trial": current_trial,
            "result_evaluator_count": result_evaluator_count,
            "execution_success": execution_success,
            "row_count": data_profile.get("row_count", 0)
        })

    # Build trial history summary
    history_summary = []
    for trial in trial_history:
        history_summary.append({
            "trial": trial.get("trial_number", 0),
            "start_node": trial.get("start_node", ""),
            "sql": trial.get("sql_query", ""),
            "validator_verdict": trial.get("validator_output", {}).get("verdict", ""),
            "execution_success": trial.get("execution_success", False),
            "execution_error": trial.get("execution_error"),
            "row_count": trial.get("data_profile", {}).get("row_count", 0),
            "evaluator_route": trial.get("result_eval", {}).get("route", ""),
            "evaluator_failure_type": trial.get("result_eval", {}).get("failure_type", ""),
        })

    # Load prompt with placeholders
    system_prompt = load_result_evaluator_prompt()

    user_prompt = f"""
[사용자 질문]
{question}

[선택된 테이블 정보]
{json.dumps(selector_output, ensure_ascii=False, indent=2) if selector_output else "{}"}
[실행된 SQL]
{sql_query}

[검증 결과]
- verdict: {validator_output.get('verdict', '') if validator_output else ''}
- summary: {validator_output.get('summary', '') if validator_output else ''}
- severity: {validator_output.get('severity', '') if validator_output else ''}
- issues: {validator_output.get('issues', []) if validator_output else []}

[Patcher 출력]
{json.dumps(patcher_output, ensure_ascii=False, indent=2) if patcher_output else "사용되지 않음"}

[DB 실행 성공 여부]
{execution_success}

[DB 실행 오류]
{execution_error or "없음"}

[DataFrame 프로파일]
{json.dumps(data_profile, ensure_ascii=False, indent=2, default=str)}

[시도 이력 (Trial History)]
{json.dumps(history_summary, ensure_ascii=False, indent=2, default=str)}

[현재 시도 정보]
- 현재 시도: {current_trial}
- 최대 시도: {max_trial}
- 남은 시도: {max_trial - current_trial}

[비즈니스 배경]
{business_background}
""".strip()

    try:
        if logger:
            logger.log("result_evaluator", "llm_invoke", {"prompt_length": len(system_prompt)})

        # Create structured LLM for result evaluator
        result_evaluator_llm = create_structured_llm(llm, ResultEvaluation)

        # Invoke with structured output
        result_eval_pydantic = await result_evaluator_llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])

        if logger:
            logger.log("result_evaluator", "llm_response", {"response_type": type(result_eval_pydantic).__name__})

        # Convert to dictionary for state management
        result_eval = model_to_dict(result_eval_pydantic)

        # Check for column-related errors and route to column_selector
        if result_eval.get("route") in ["generator", "validator", "patcher"]:
            # Check if the error is column-related
            error_text = ""
            if execution_error:
                error_text = str(execution_error).lower()
            elif validator_output:
                issues = validator_output.get("issues", [])
                for issue in issues:
                    if issue.get("problem"):
                        error_text += " " + issue.get("problem").lower()

            # Column-related error keywords
            # column_error_keywords = [
            #     "column", "field", "invalid column", "unknown column",
            #     "column does not exist", "no such column", "ambiguous column",
            #     "invalid identifier", "invalid name"
            # ]

            # if any(keyword in error_text for keyword in column_error_keywords):
            #     if logger:
            #         logger.log("result_evaluator", "column_error_detected", {
            #             "original_route": result_eval.get("route"),
            #             "new_route": "column_selector",
            #             "error_text": error_text
            #         })
            #     # Override route to column_selector
            #     result_eval["route"] = "column_selector"
            #     result_eval["failure_type"] = "column_error"
            #     result_eval["recommended_action"] = "Re-select columns for the tables"
            #     result_eval["retry_instruction"] = "The selected columns are incorrect. Please re-select the appropriate columns for each table."

        if logger:
            logger.log("result_evaluator", "success", {
                "status": result_eval.get("status"),
                "route": result_eval.get("route"),
                "failure_type": result_eval.get("failure_type"),
                "recommended_action": result_eval.get("recommended_action"),
                "retry_instruction": result_eval.get("retry_instruction"),
                "confidence": result_eval.get("confidence"),
                "does_result_match_question": result_eval.get("does_result_match_question"),
                "is_answerable": result_eval.get("is_answerable"),
            })

        # Track failure pattern
        current_error = get_error_summary(state)
        failure_history = state.get("failure_history", [])
        failure_history.append(current_error)

        # Check if same error occurred 3+ times
        error_count = failure_history.count(current_error)
        if error_count >= 3:
            if logger:
                logger.log("result_evaluator", "repeated_failure", {
                    "error_count": error_count,
                    "error": current_error,
                    "reason": "Same error occurred 3+ times, terminating"
                })
            # Override route to concluder
            result_eval["route"] = "concluder"
            result_eval["failure_type"] = "repeated_failure"
            result_eval["recommended_action"] = "Stop due to repeated failure"
            result_eval["concluder_instructions"] = {
                "must_mention": [
                    "Unable to resolve the issue after multiple attempts",
                    f"The same error occurred {error_count} times",
                    "Please check the table schema and column names"
                ],
                "caveats": [
                    "The query may contain incorrect column references",
                    "Consider verifying the exact column names in the database"
                ],
                "focus_columns": [],
                "avoid_claims": []
            }

        # Track progress
        progress = track_progress(state)
        if logger:
            logger.log("result_evaluator", "progress", {
                "fixed_errors": len(progress["fixed_errors"]),
                "new_errors": len(progress["new_errors"]),
                "recurring_errors": len(progress["recurring_errors"]),
                "progress_made": progress["progress_made"]
            })

        # Check if no progress is being made after 2 trials
        if (not progress["progress_made"]) and (current_trial >= 2):
            if logger:
                logger.log("result_evaluator", "no_progress", {
                    "current_trial": current_trial,
                    "reason": "No progress made after 2 trials, terminating"
                })
            # Override route to concluder
            result_eval["route"] = "concluder"
            result_eval["failure_type"] = "no_progress"
            result_eval["recommended_action"] = "Stop due to no progress"
            result_eval["concluder_instructions"] = {
                "must_mention": [
                    "Unable to make progress after multiple attempts",
                    "The same issues keep recurring",
                    "Please check the table schema and column names"
                ],
                "caveats": [
                    "The query may contain incorrect column references",
                    "Consider verifying the exact column names in the database"
                ],
                "focus_columns": [],
                "avoid_claims": []
            }

        # Store current validation errors for next iteration
        current_validation_errors = []
        if validator_output and isinstance(validator_output, dict):
            issues = validator_output.get("issues", [])
            for issue in issues:
                msg = issue.get("message", "")
                severity = issue.get("severity", "")
                current_validation_errors.append(f"{severity}: {msg}")

        # Add to trial history
        trial_entry = {
            "node": "result_evaluator",
            "route": result_eval.get("route"),
            "failure_type": result_eval.get("failure_type"),
            "confidence": result_eval.get("confidence"),
            "is_answerable": result_eval.get("is_answerable"),
            "does_result_match_question": result_eval.get("does_result_match_question"),
            "sql_query": sql_query,
            "execution_success": execution_success,
            "row_count": data_profile.get("row_count", 0),
            "next_node": result_eval.get("route"),
            "timestamp": logger.get_timestamp() if logger else None,
        }
        trial_history = state.get("trial_history", [])
        trial_history.append(trial_entry)

        out = {
            **state,
            "result_eval": result_eval,
            "result_evaluator_count": result_evaluator_count + 1,
            "trial_history": trial_history,
            "failure_history": failure_history,
            "previous_validation_errors": current_validation_errors,
            "current_trial": current_trial,
        }
        # 다시 조회하러 가면 이전 결과를 지금 버린다 — 안 버리면 새 조회를 받는 동안
        # 이전 결과와 새 결과 두 벌이 동시에 메모리에 있다(실측: 1,600만 행 × 2).
        # 결론(concluder)·종료로 가면 그 결과가 답이므로 그대로 둔다.
        if result_eval.get("route") not in ("concluder", "stop", None):
            out["dataframe"] = None
        return out
    except Exception as e:
        if logger:
            logger.log("result_evaluator", "error", {"error": str(e), "traceback": traceback.format_exc()})
        # On error, route to stop
        return {
            **state,
            "result_eval": {
                "status": "fail",
                "route": "stop",
                "failure_type": "evaluator_error",
                "confidence": 0.0,
                "is_answerable": False,
                "does_result_match_question": False,
                "issues": [{
                    "severity": "critical",
                    "category": "execution",
                    "message": f"Result evaluator error: {str(e)}",
                    "evidence": traceback.format_exc(),
                }],
                "recommended_action": "Stop due to evaluator error",
                "retry_instruction": "",
                "concluder_instructions": {},
            },
        }
async def concluder_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Concluder node: Generate final answer based on SQL execution results."""
    # Extract dependencies from state
    llm = state["llm"]
    business_background = state["business_background"]

    question = state["question"]
    sql_query = state["sql_query"]
    data_profile = state["data_profile"]
    result_eval = state["result_eval"]
    logger = state.get("logger")
    result_evaluator_count = state.get("result_evaluator_count", 0)
    current_trial = state.get("current_trial", 0)
    max_trial = state.get("max_trial", MAX_TRIAL)

    if logger:
        logger.log("concluder", "start", {
            "sql_query": sql_query,
            "row_count": data_profile.get("row_count", 0)
        })


    if not result_eval:
        if logger:
            logger.log("concluder", "error", {"error": "No result evaluation available"})
        return {
            **state,
            "error": "No result evaluation available",
        }

    # Load prompt with placeholders
    system_prompt = load_concluder_prompt()

    # Get keyword collector output
    keyword_collector_output = state.get("keyword_collector_output", {})
    keyword_context = ""
    if keyword_collector_output:
        keyword_context = f"""
[추출된 키워드 정보]
- 키워드: {json.dumps(keyword_collector_output.get('keyword', {}), ensure_ascii=False)}
- 그룹화 대상: {keyword_collector_output.get('group_by', [])}
- 알고 싶은 데이터: {keyword_collector_output.get('want_to_know', [])}
- 의도 타입: {keyword_collector_output.get('intent_type', 'unknown')}
"""

    user_prompt = f"""
[사용자 질문]
{question}

{keyword_context}

[실행된 SQL]
{sql_query}

[DataFrame 프로파일]
{json.dumps(data_profile, ensure_ascii=False, indent=2, default=str)}

[Result Evaluator 판단]
{json.dumps(result_eval, ensure_ascii=False, indent=2)}

[Concluder 지시사항]
- 반드시 언급해야 할 내용: {result_eval.get('concluder_instructions', {}).get('must_mention', [])}
- 주의사항 (Caveats): {result_eval.get('concluder_instructions', {}).get('caveats', [])}
- 집중해야 할 컬럼: {result_eval.get('concluder_instructions', {}).get('focus_columns', [])}
- 피해야 할 주장: {result_eval.get('concluder_instructions', {}).get('avoid_claims', [])}

[비즈니스 배경]
{business_background}
""".strip()
    try:
        if logger:
            elapsed_time_after_table_select = time.time() - state.get('sql_agent_start_time')
            if (result_evaluator_count + current_trial >= max_trial):
                reason = "max_trial_exceeded"
                logger.log("concluder", {
                        "prompt_length": len(system_prompt),
                        "current_trial": current_trial,
                        "result_evaluator_count": result_evaluator_count,
                        "max_trial": max_trial,
                        "conclude_reason": reason,
                })
            elif elapsed_time_after_table_select > MAX_EXECUTION_TIME:
                reason = "time_limit_exceeded"
                logger.log("concluder", {
                        "prompt_length": len(system_prompt),
                        "current_trial": current_trial,
                        "result_evaluator_count": result_evaluator_count,
                        "elapsed_time": elapsed_time_after_table_select,
                        "conclude_reason": reason,
                })
            else:
                reason = "result_evaluator_passed"
                logger.log("concluder", "llm_invoke", {
                    "prompt_length": len(system_prompt),
                    "conclude_reason": reason,
                })

        # Use structured output with ConcluderOutput pydantic model
        structured_llm = create_structured_llm(llm, ConcluderOutput)
        concluder_output = await structured_llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])

        # Convert pydantic model to dict
        final_answer_dict = model_to_dict(concluder_output)

        # Add keyword information to final answer
        if keyword_collector_output:
            final_answer_dict["keywords"] = keyword_collector_output.get("keyword", {})

        # Add sql_query to the output
        final_answer_dict["sql_query"] = sql_query

        if logger:
            logger.log(
                "concluder", "success",
                {"answer_length": len(final_answer_dict.get("answer", "")),
                 "final_answer": final_answer_dict,
                 "conclude_reason": reason,
                 "keywords": keyword_collector_output.get("keyword", {}) if keyword_collector_output else {},
                 })

        return {
            **state,
            "final_answer": final_answer_dict,
            "final_sql": sql_query,
            "conclude_reason": reason,
            "title": final_answer_dict.get("title", "SQL Agent Result"),
        }
    except Exception as e:
        if logger:
            logger.log("concluder", "error", {"error": str(e), "traceback": traceback.format_exc(),})
        return {
            **state,
            "final_sql": state.get("sql_query", ""),
            "error": f"Concluder error: {str(e)}",
            "title": "SQL Agent Error",
            "traceback": traceback.format_exc(),
        }


async def route_after_evaluator_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """
    Pass-through node for main path routing after result evaluator.

    This node returns an empty dict to prevent state merging issues
    when running in parallel with the gotchas path.
    The state is already available from the previous node (result_evaluator).
    """
    return {}


# =========================================================
# 5.5. Gotchas Nodes
# =========================================================

async def gotchas_router_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """
    Gotchas Router node: Determine which gotchas file to update.

    This node processes gotchas_info_list and determines which gotchas file to update.
    Processes all items in gotchas_info_list sequentially.
    """
    gotchas_info_list = state.get("gotchas_info_list", [])
    current_gotchas_info = state.get("current_gotchas_info")
    logger = state.get("logger")

    if logger:
        logger.log("gotchas_router", "start", {
            "gotchas_info_list_count": len(gotchas_info_list),
            "has_current_gotchas_info": current_gotchas_info is not None
        })

    # If current_gotchas_info is set, use it
    if current_gotchas_info:
        target_gotchas = current_gotchas_info.get("target_gotchas")
        if logger:
            logger.log("gotchas_router", "use_current_gotchas_info", {
                "target_gotchas": target_gotchas
            })
        return {
            "target_gotchas": target_gotchas,
        }

    # If gotchas_info_list is not empty, process the first item
    if gotchas_info_list:
        gotchas_info = gotchas_info_list[0]
        target_gotchas = gotchas_info.get("target_gotchas")

        if logger:
            logger.log("gotchas_router", "process_gotchas_info_list", {
                "target_gotchas": target_gotchas,
                "gotchas_count": len(gotchas_info_list),
                "current_index": 0
            })

        return {
            "target_gotchas": target_gotchas,
            "current_gotchas_info": gotchas_info,
            "gotchas_info_list": gotchas_info_list[1:],  # Remove first item from list
        }

    # No gotchas info to process
    if logger:
        logger.log("gotchas_router", "no_gotchas_info", {
            "reason": "No gotchas information to process"
        })

    return {
        "target_gotchas": None,
    }


async def gotchas_updater_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """
    Gotchas Updater node: Update gotchas file with error information.

    This node processes current_gotchas_info and updates the gotchas file.
    On failure, logs the error to .graph_agent_logs/gotchas_update/ with timestamp.
    """
    target_gotchas = state.get("target_gotchas")
    current_gotchas_info = state.get("current_gotchas_info")
    logger = state.get("logger")

    if not target_gotchas or not current_gotchas_info:
        if logger:
            logger.log("gotchas_updater", "no_gotchas_info", {
                "reason": "No target_gotchas or current_gotchas_info"
            })
        return {
            "gotchas_updated": False,
            "gotchas_file": None,
            "gotchas_content": None,
            "error_hash": None,
            "current_gotchas_info": None,
        }

    # Extract information from current_gotchas_info
    question = state.get("question", "")
    execution_error = current_gotchas_info.get("execution_error", "")
    sql_query = current_gotchas_info.get("sql_query", "")
    selected_tables = current_gotchas_info.get("selected_tables", [])
    working_guide = state.get("working_guide", "")
    node_name = current_gotchas_info.get("route", "unknown")
    llm = state.get("llm")

    if logger:
        logger.log("gotchas_updater", "start", {
            "target_gotchas": target_gotchas,
            "node_name": node_name
        })

    try:
        # Generate error hash
        error_hash = generate_error_hash(execution_error, sql_query)

        # Create user prompt for LLM
        user_prompt = create_gotchas_updater_user_prompt(
            question=question,
            sql_query=sql_query,
            error_message=execution_error,
            selected_tables=selected_tables,
            working_guide=working_guide,
            node_name=node_name
        )

        # Load system prompt
        system_prompt = load_gotchas_updater_system_prompt()

        # Use structured output with GotchasUpdate pydantic model
        structured_llm = create_structured_llm(llm, GotchasUpdate)
        gotchas_update = await structured_llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])

        # Convert pydantic model to dict
        gotchas_update_dict = model_to_dict(gotchas_update)

        if logger:
            logger.log("gotchas_updater", "llm_response", {
                "should_update": gotchas_update_dict.get("should_update"),
                "category": gotchas_update_dict.get("category"),
                "is_duplicate": gotchas_update_dict.get("is_duplicate"),
                "error_hash": gotchas_update_dict.get("error_hash")
            })

        # Check if LLM recommends update
        if not gotchas_update_dict.get("should_update"):
            if logger:
                logger.log("gotchas_updater", "skip", {"reason": "LLM recommended not to update"})
            return {
                "gotchas_updated": False,
                "gotchas_file": target_gotchas,
                "gotchas_content": None,
                "error_hash": error_hash,
                "current_gotchas_info": None,
            }

        # Build gotchas entry
        from datetime import datetime
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        gotchas_entry = f"""<!-- ERROR_HASH: {gotchas_update_dict.get('error_hash', error_hash)} -->
<!-- COUNT: 1 -->
<!-- LAST_UPDATED: {timestamp} -->

## {gotchas_update_dict.get('title', 'Untitled Error')}

**카테고리:** {gotchas_update_dict.get('category', 'Unknown')}

**발생 시점:** {timestamp}

**발생 횟수:** 1

**비즈니스 컨텍스트:**
{question}

**선택된 테이블:**
{', '.join(selected_tables) if selected_tables else 'None'}

**SQL 쿼리:**

```sql
{sql_query}
```

**오류 메시지:**

```
{execution_error}
```

**내용:**
{gotchas_update_dict.get('content', '')}

**이유:**
{gotchas_update_dict.get('reason', '')}

---
"""

        # Determine file path
        if target_gotchas == "expanded_join_gotchas.md":
            file_path = ".prompts/sql_agent/expanded_join_gotchas.md"
        else:
            file_path = f".prompts/sql_agent/{target_gotchas}"

        # Update gotchas file with tracking
        update_result = await update_gotchas_file_with_tracking(
            file_path=file_path,
            new_entry=gotchas_entry,
            error_hash=gotchas_update_dict.get('error_hash', error_hash),
            is_duplicate=gotchas_update_dict.get('is_duplicate', False)
        )

        if logger:
            logger.log("gotchas_updater", "file_update", {
                "success": update_result.get("success"),
                "updated": update_result.get("updated"),
                "is_duplicate": update_result.get("is_duplicate"),
                "count": update_result.get("count", 1)
            })

        return {
            "gotchas_updated": update_result.get("updated", False),
            "gotchas_file": file_path,
            "gotchas_content": gotchas_entry,
            "error_hash": error_hash,
            "current_gotchas_info": None,  # Clear current_gotchas_info
        }

    except Exception as e:
        # Log failure to .graph_agent_logs/gotchas_update/
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        failure_log_dir = Path(".graph_agent_logs/gotchas_update")
        failure_log_dir.mkdir(parents=True, exist_ok=True)

        failure_log_file = failure_log_dir / f"gotchas_update_failure_{timestamp}.json"
        failure_data = {
            "timestamp": timestamp,
            "target_gotchas": target_gotchas,
            "current_gotchas_info": current_gotchas_info,
            "error": str(e),
            "traceback": traceback.format_exc(),
        }

        with open(failure_log_file, "w", encoding="utf-8") as f:
            json.dump(failure_data, f, indent=2, ensure_ascii=False)

        if logger:
            logger.log("gotchas_updater", "error", {
                "error": str(e),
                "failure_log_file": str(failure_log_file)
            })

        # Continue processing even on failure
        return {
            "gotchas_updated": False,
            "gotchas_file": target_gotchas,
            "gotchas_content": None,
            "error_hash": None,
            "current_gotchas_info": None,  # Clear current_gotchas_info
        }


async def gotchas_compactizer_node(state: SQLAgentGraphState) -> Dict[str, Any]:
    """
    Gotchas Compactizer node: Compactize gotchas file when duplicates accumulate.

    This node uses LLM to analyze the gotchas file and generate a compactized version,
    then archives the old file and writes the new compactized content.
    """
    target_gotchas = state.get("target_gotchas")
    llm = state.get("llm")
    logger = state.get("logger")

    if not target_gotchas:
        if logger:
            logger.log("gotchas_compactizer", "skip", {"reason": "No target gotchas file"})
        return {
            **state,
            "compactized": False,
        }

    if logger:
        logger.log("gotchas_compactizer", "start", {
            "target_gotchas": target_gotchas
        })

    try:
        # Determine file path
        if target_gotchas == "expanded_join_gotchas.md":
            file_path = ".prompts/sql_agent/expanded_join_gotchas.md"
        else:
            file_path = f".prompts/sql_agent/{target_gotchas}"

        # Read gotchas file content
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                gotchas_content = f.read()
        except FileNotFoundError:
            if logger:
                logger.log("gotchas_compactizer", "skip", {"reason": "File not found"})
            return {
                **state,
                "compactized": False,
            }

        # Count lines
        original_size = len(gotchas_content.splitlines())

        # Load system prompt
        system_prompt = load_gotchas_compactizer_system_prompt()

        # Create user prompt
        user_prompt = f"""# Gotchas File Content
{gotchas_content}

Please analyze this gotchas file and determine if it needs compactization.
If there are many duplicate or similar entries, merge them and create a compactized version.
"""

        # Use structured output with GotchasCompactize pydantic model
        structured_llm = create_structured_llm(llm, GotchasCompactize)
        compactize_result = await structured_llm.ainvoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])

        # Convert pydantic model to dict
        compactize_dict = model_to_dict(compactize_result)

        if logger:
            logger.log("gotchas_compactizer", "llm_response", {
                "should_compactize": compactize_dict.get("should_compactize"),
                "removed_count": compactize_dict.get("removed_count"),
                "merged_count": compactize_dict.get("merged_count"),
                "archived_count": compactize_dict.get("archived_count")
            })

        # Check if LLM recommends compactization
        if not compactize_dict.get("should_compactize"):
            if logger:
                logger.log("gotchas_compactizer", "skip", {"reason": "LLM recommended not to compactize"})
            return {
                **state,
                "compactized": False,
                "original_size": original_size,
            }

        # Archive old gotchas file
        archive_result = await archive_old_gotchas(
            file_path=file_path,
            reason="compactize"
        )

        if logger:
            logger.log("gotchas_compactizer", "archive", {
                "success": archive_result.get("success"),
                "archived_path": archive_result.get("archived_path"),
                "line_count": archive_result.get("line_count")
            })

        # Write compactized content
        compactized_content = compactize_dict.get("compactized_content", "")
        compactized_size = len(compactized_content.splitlines())

        with open(file_path, 'w', encoding='utf-8') as f:
            f.write(compactized_content)

        if logger:
            logger.log("gotchas_compactizer", "success", {
                "original_size": original_size,
                "compactized_size": compactized_size,
                "removed_count": compactize_dict.get("removed_count"),
                "merged_count": compactize_dict.get("merged_count"),
                "archived_count": compactize_dict.get("archived_count")
            })

        return {
            "compactized": True,
            "original_size": original_size,
            "compactized_size": compactized_size,
            "removed_count": compactize_dict.get("removed_count"),
            "merged_count": compactize_dict.get("merged_count"),
            "archived_count": compactize_dict.get("archived_count"),
        }

    except Exception as e:
        if logger:
            logger.log("gotchas_compactizer", "error", {
                "error": str(e),
                "traceback": traceback.format_exc()
            })
        return {
            "compactized": False,
            "error": f"Gotchas compactizer error: {str(e)}",
        }


# =========================================================
# 6. Conditional Routing Functions
# =========================================================

def get_error_summary(state: SQLAgentGraphState) -> str:
    """Get a summary of the current error for failure pattern tracking."""
    error_parts = []

    # Add execution error if present
    if state.get("execution_error"):
        error_parts.append(f"EXEC: {state['execution_error'][:100]}")

    # Add validation errors if present
    validator_output = state.get("validator_output")
    if validator_output and isinstance(validator_output, dict):
        issues = validator_output.get("issues", [])
        if issues:
            # Get first 2 issues for summary
            for issue in issues[:2]:
                msg = issue.get("message", "")[:80]
                severity = issue.get("severity", "")
                error_parts.append(f"VAL[{severity}]: {msg}")

    # Add result evaluator failure type if present
    result_eval = state.get("result_eval")
    if result_eval and isinstance(result_eval, dict):
        failure_type = result_eval.get("failure_type", "")
        if failure_type:
            error_parts.append(f"FAIL: {failure_type}")

    return " | ".join(error_parts) if error_parts else "UNKNOWN_ERROR"


def track_progress(state: SQLAgentGraphState) -> Dict[str, Any]:
    """Track which issues have been fixed and which remain."""
    previous_errors = state.get("previous_validation_errors", [])

    # Get current validation errors
    current_errors = []
    validator_output = state.get("validator_output")
    if validator_output and isinstance(validator_output, dict):
        issues = validator_output.get("issues", [])
        for issue in issues:
            msg = issue.get("message", "")
            severity = issue.get("severity", "")
            current_errors.append(f"{severity}: {msg}")

    # Identify which errors were fixed
    fixed_errors = [e for e in previous_errors if e not in current_errors]

    # Identify which errors are new or recurring
    new_errors = [e for e in current_errors if e not in previous_errors]
    recurring_errors = [e for e in current_errors if e in previous_errors]

    return {
        "fixed_errors": fixed_errors,
        "new_errors": new_errors,
        "recurring_errors": recurring_errors,
        "progress_made": len(fixed_errors) > 0,
    }


def should_retry_selector(state: SQLAgentGraphState) -> str:
    """Check if selector should retry."""
    if state.get("selector_count") >=2 :
        return "generator"

    # selector_output이 없거나 에러가 있으면 다시 selector로
    if not state.get("selector_output"):
        return "selector"

    # 선택된 테이블이 없으면 다시 selector로
    # (초기 state 에 None 으로 깔려 있어 get 기본값 {} 는 먹지 않는다 — 위 가드가
    #  이미 걸러주지만, 패턴 자체를 남기지 않는다.)
    selector_output = state.get("selector_output") or {}
    selected_tables = selector_output.get("selected_tables") or []
    if not selected_tables:
        return "selector"

    # selector 재시도 횟수 체크 (선택 사항)
    selector_retry_count = state.get("selector_retry_count", 0)
    if selector_retry_count >= 2:  # 최대 2회 재시도
        return "generator"

    return "generator"
def should_validate_tables(state: SQLAgentGraphState) -> str:
    """Decide whether to proceed to column_selector or retry selector with all tables."""
    table_validator_output = state.get("table_validator_output")
    use_core_tables = state.get("use_core_tables", True)

    if not table_validator_output:
        # If no validator output, proceed to column_selector
        return "column_selector"

    is_sufficient = table_validator_output.get("is_sufficient", True)
    can_answer_with_current = table_validator_output.get("can_answer_with_current", True)

    # If using core tables and not sufficient, retry with all tables
    if use_core_tables and not is_sufficient:
        return "selector_retry_all"

    # If can answer with current tables, proceed to column_selector
    if can_answer_with_current:
        return "column_selector"

    # Otherwise, retry with all tables
    return "selector_retry_all"


def should_execute_one_table_sql(state: SQLAgentGraphState) -> str:
    """Decide not validate and directly execute for one table sql"""
    # selector 가 실패하면 selector_output 이 None 인 채로 여기까지 온다
    # (column_selector·generator 는 각자 가드로 error 만 남기고 state 를 그대로
    # 흘려보낸다). 예전엔 그 None 에 .get() 을 걸어 라우터가 터졌고, 그래프 전체가
    # "Graph execution error: 'NoneType' object has no attribute 'get'" 로 끝났다.
    # SQL 이 없으니 executor 로 보낸다 — executor 가 빈 SQL 을 정상적으로 걸러
    # result_evaluator → concluder 로 이어지고, 사용자는 진짜 원인(selector 오류)을
    # 답으로 받는다.
    selector_output = state.get("selector_output")
    if not isinstance(selector_output, dict):
        return 'executor'

    selected_table_names = [t.get("table_name", "") for t in (selector_output.get("selected_tables") or [])]
    if len(selected_table_names)==1 :
        return 'executor'

    return 'validator'


def should_patch(state: SQLAgentGraphState) -> str:
    """Decide whether to patch SQL based on validator output."""
    # Check for error state first
    print('patch_gate_node',time.time() - state.get("sql_agent_start_time"),'time elapsed')
    if time.time() - state.get("sql_agent_start_time") > MAX_EXECUTION_TIME:
        return "executor"

    if state.get("error"):
        return "executor"  # Let executor handle the error

    # Check trial history for column_selector routing
    trial_history = state.get("trial_history", [])
    if trial_history:
        last_trial = trial_history[-1]
        if last_trial.get("node") == "validator" and last_trial.get("next_node") == "column_selector":
            return "column_selector"

    # If SQL executed successfully, don't patch for performance issues
    # if state.get("execution_success"):
    #     validator_output = state.get("validator_output")
    #     if validator_output and isinstance(validator_output, dict):
    #         severity = validator_output.get("severity", "")
    #         # Skip patching for medium/low severity if execution succeeded
    #         if severity in ["medium", "low"]:
    #             return "executor"

    # Check trial count to prevent excessive patching
    current_trial = state.get("current_trial", 0)
    max_trial = state.get("max_trial", MAX_TRIAL)

    # If we're close to the limit, stop patching
    if current_trial >= max_trial - 1:
        return "executor"

    validator_output = state.get("validator_output")

    # If validator_output is None or not a dict, default to executor
    if not validator_output or not isinstance(validator_output, dict):
        return "executor"

    verdict = validator_output.get("verdict", "")
    severity = validator_output.get("severity", "")
    confidence = validator_output.get("confidence", 0.0)

    if severity == "critical":
        return "selector"
    # Only patch if high severity AND high confidence
    if verdict == "needs_patch" and severity == "high" and confidence <= 0.9:
        return "patcher"
    return "executor"


def route_after_evaluator(state: SQLAgentGraphState) -> str:
    """Route based on result evaluator decision."""
    # Check for error state first
    print('after_eval_router_gate_node',time.time() - state.get("sql_agent_start_time"),'time elapsed')
    if time.time() - state.get('sql_agent_start_time') > MAX_EXECUTION_TIME:
        return "concluder"
    if state.get("error"):
        return "end"

    result_eval = state.get("result_eval")

    # If result_eval is None or not a dict, default to end
    if not result_eval or not isinstance(result_eval, dict):
        return "end"

    route = result_eval.get("route", "stop")

    if route == "concluder":
        return "concluder"
    elif route == "stop":
        return "end"
    elif route == "selector":
        return "selector"
    elif route == "column_selector":
        return "column_selector"
    elif route == "generator":
        return "generator"
    elif route == "validator":
        return "validator"
    elif route == "patcher":
        return "patcher"
    else:
        return "end"
def check_trial_limit(state: SQLAgentGraphState) -> str:
    """Check if we've reached the trial limit."""
    current_trial = state.get("current_trial", 0)
    max_trial = state.get("max_trial", MAX_TRIAL)

    if current_trial >= max_trial:
        return "concluder"
    return "continue"


def route_after_evaluator_with_send(state: SQLAgentGraphState) -> List[Send]:
    """
    Route after result evaluator with Send for parallel execution.

    Logic:
    - If route == "concluder": Send to both concluder and gotchas_router (parallel)
    - If route in retry nodes: Send to retry node only (sequential)
    - If route == "stop": Send to "graph_end" node (special node that ends execution)

    Gotchas info accumulation:
    - When gotchas update is needed, store route, error message, and fix suggestion
    - Exclude "concluder" and "stop" routes from gotchas update targets
    - Exclude "queue full" errors (not LLM errors)
    """
    # 초기 state 에 이 키들이 None 으로 들어 있어 get 의 기본값({})이 먹지 않는다.
    # 라우터에서 터지면 그래프 전체가 죽으므로 dict 가 아니면 빈 dict 로 받는다.
    result_eval = state.get("result_eval") or {}
    route = result_eval.get("route", "stop")
    execution_error = state.get("execution_error", "")
    data_profile = state.get("data_profile") or {}
    execution_success = state.get("execution_success", False)
    logger = state.get("logger")

    # Check for join duplication (high duplicate ratio + execution success)
    duplicate_ratio = data_profile.get("duplicate_ratio", 0)

    # Determine if gotchas update is needed
    # Exclude "queue full" errors (not LLM errors)
    is_queue_full_error = execution_error and "queue full" in execution_error.lower()
    needs_gotchas_update = (execution_error and not is_queue_full_error) or (execution_success and duplicate_ratio > 0.5)

    # Prepare gotchas info
    gotchas_info = None
    if needs_gotchas_update and route not in ["concluder", "stop"]:
        # Only store gotchas info for retry nodes, not for "concluder" or "stop"
        if execution_success and duplicate_ratio > 0.5:
            target_gotchas = "expanded_join_gotchas.md"
        else:
            # Use the route to determine which node's gotchas to update
            target_gotchas = f"{route}_gotchas.md"

        gotchas_info = {
            "target_gotchas": target_gotchas,
            "route": route,
            "execution_error": execution_error,
            "failure_type": result_eval.get("failure_type", ""),
            "recommended_action": result_eval.get("recommended_action", ""),
            "retry_instruction": result_eval.get("retry_instruction", ""),
            "sql_query": state.get("sql_query", ""),
            "selected_tables": state.get("selected_tables", []),
            # 표본·예시값은 뺀다 — gotchas_info_list 에 시도마다 쌓이고 updater 는 안 읽는다.
            "data_profile": {k: data_profile.get(k) for k in
                             ("row_count", "column_count", "columns", "duplicate_ratio",
                              "row_capped") if k in data_profile},
            "timestamp": datetime.now().isoformat(),
        }

        if logger:
            logger.log("route_after_evaluator", "gotchas_info_prepared", {
                "target_gotchas": target_gotchas,
                "route": route,
                "needs_gotchas_update": needs_gotchas_update,
                "is_queue_full_error": is_queue_full_error
            })

    # Main path routing
    if route == "concluder":
        # Parallel execution: concluder and gotchas update
        # Check if there are accumulated gotchas info
        gotchas_info_list = state.get("gotchas_info_list", [])
        has_pending_gotchas = len(gotchas_info_list) > 0

        if has_pending_gotchas:
            if logger:
                logger.log("route_after_evaluator", "parallel_execution", {
                    "nodes": ["concluder", "gotchas_router"],
                    "reason": "Concluder with pending gotchas updates",
                    "pending_gotchas_count": len(gotchas_info_list)
                })
            return [
                Send("concluder", state),
                Send("gotchas_router", state),
            ]
        else:
            if logger:
                logger.log("route_after_evaluator", "single_execution", {
                    "node": "concluder",
                    "reason": "Concluder without pending gotchas updates"
                })
            return [Send("concluder", state)]
    elif route == "stop":
        # Send to "graph_end" node which will end the graph
        if logger:
            logger.log("route_after_evaluator", "stop_execution", {
                "reason": "Stop"
            })
        return [Send("graph_end", state)]
    elif route in ["selector", "column_selector", "generator", "validator", "patcher"]:
        # Sequential execution: only to retry node
        # Store gotchas info for later update when concluder is reached
        if gotchas_info:
            if logger:
                logger.log("route_after_evaluator", "sequential_with_gotchas", {
                    "node": route,
                    "gotchas_info_stored": True
                })
            # Add gotchas_info to gotchas_info_list for accumulation
            # The append_list reducer will handle appending to the list
            return [Send(route, {"gotchas_info_list": gotchas_info, **state})]
        else:
            if logger:
                logger.log("route_after_evaluator", "sequential_execution", {
                    "node": route,
                    "gotchas_info_stored": False
                })
            return [Send(route, state)]
    else:
        # Send to "graph_end" node which will end the graph
        if logger:
            logger.log("route_after_evaluator", "stop_execution", {
                "reason": "Unknown route"
            })
        return [Send("graph_end", state)]


def should_route_to_gotchas_updater(state: SQLAgentGraphState) -> str:
    """
    Determine if should route to gotchas_updater or END.

    Args:
        state: Current graph state

    Returns:
        "gotchas_updater" if target_gotchas is set, otherwise "end"
    """
    target_gotchas = state.get("target_gotchas")
    logger = state.get("logger")

    if target_gotchas:
        if logger:
            logger.log("gotchas_router", "route_decision", {
                "target_gotchas": target_gotchas,
                "route": "gotchas_updater"
            })
        return "gotchas_updater"
    else:
        if logger:
            logger.log("gotchas_router", "route_decision", {
                "reason": "No target_gotchas",
                "route": "end"
            })
        return "end"


def should_compactize(state: SQLAgentGraphState) -> str:
    """
    Determine if gotchas should be compactized.

    Only compactize if:
    1. Gotchas file exists
    2. File size is large (> 500 lines)
    3. Duplicate ratio is high (> 0.3)

    Args:
        state: Current graph state

    Returns:
        "gotchas_compactizer" if conditions met, otherwise "end"
    """
    target_gotchas = state.get("target_gotchas")
    if not target_gotchas:
        return "end"

    # Determine file path
    if target_gotchas == "expanded_join_gotchas.md":
        file_path = ".prompts/sql_agent/expanded_join_gotchas.md"
    else:
        file_path = f".prompts/sql_agent/{target_gotchas}"

    gotchas_file = Path(file_path)
    if not gotchas_file.exists():
        return "end"

    # Check file size
    line_count = len(gotchas_file.read_text(encoding="utf-8").splitlines())
    if line_count < 500:
        return "end"

    # Check duplicate ratio
    try:
        content = gotchas_file.read_text(encoding="utf-8")
        tracking_data = extract_tracking_data(content)
        if not tracking_data:
            return "end"

        error_hashes = tracking_data.get("error_hashes", {})
        total_errors = sum(h.get("count", 0) for h in error_hashes.values())
        duplicate_count = sum(1 for h in error_hashes.values() if h.get("count", 0) > 1)
        duplicate_ratio = duplicate_count / total_errors if total_errors > 0 else 0

        if duplicate_ratio < 0.3:
            return "end"
    except Exception as e:
        return "end"

    return "gotchas_compactizer"


# =========================================================
# 7. Graph Builder
# =========================================================

def build_sql_agent_graph(
    llm: ChatOpenAI,
    validator_llm: ChatOpenAI,
    selector_repo: TableDocRepository,
    table_repo: TableDocRepository,
    business_background: str = "",
    dialect: str = "impala SQL",
    max_trial: int = MAX_TRIAL,
) -> StateGraph:
    """
    Build the SQL agent graph with LangGraph.

    Args:
        llm: ChatOpenAI instance
        selector_repo: TableDocRepository for selector
        table_repo: TableDocRepository for other agents
        business_background: Business context string
        dialect: SQL dialect
        max_trial: Maximum number of trials

    Returns:
        StateGraph: Compiled LangGraph
    """

    # Create graph
    graph = StateGraph(SQLAgentGraphState)

    # Add nodes (dependencies are now extracted from state)
    graph.add_node("keyword_collector", keyword_collector_node)
    graph.add_node("selector", selector_node)
    graph.add_node("table_validator", table_validator_node)
    graph.add_node("selector_retry_all", selector_retry_all_node)
    graph.add_node("column_selector", column_selector_node)
    graph.add_node("generator", generator_node)
    graph.add_node("validator", validator_node)
    graph.add_node("patcher", patcher_node)
    graph.add_node("executor", executor_node)
    graph.add_node("result_evaluator", result_evaluator_node)
    graph.add_node("route_after_evaluator", route_after_evaluator_node)
    graph.add_node("concluder", concluder_node)
    graph.add_node("graph_end", lambda state: None)  # Special node to end graph execution

    # Add gotchas nodes
    graph.add_node("gotchas_router", gotchas_router_node)
    graph.add_node("gotchas_updater", gotchas_updater_node)
    graph.add_node("gotchas_compactizer", gotchas_compactizer_node)

    # Add edges
    graph.set_entry_point("keyword_collector")

    # Keyword Collector → Selector
    graph.add_edge("keyword_collector", "selector")

    # Selector → Table Validator (전체 테이블 재탐색 패스에서는 validator를 건너뛴다.
    # use_core_tables=False면 승급 분기(core→all)가 더 이상 의미가 없으므로
    # LLM 호출 1회를 절약할 수 있다.)
    graph.add_conditional_edges(
        "selector",
        lambda state: "table_validator" if state.get("use_core_tables", True) else "column_selector",
        {
            "table_validator": "table_validator",
            "column_selector": "column_selector",
        }
    )

    # Table Validator → Column Selector or Selector (retry with all tables)
    graph.add_conditional_edges(
        "table_validator",
        should_validate_tables,
        {
            "column_selector": "column_selector",
            "selector_retry_all": "selector_retry_all",
        }
    )

    # Selector Retry All → Selector (with use_core_tables=False)
    graph.add_edge("selector_retry_all", "selector")

    # Column Selector → Generator
    graph.add_edge("column_selector", "generator")

    # Generator → Validator or Executor
    graph.add_conditional_edges(
        "generator",
        should_execute_one_table_sql,
        {
            "validator": "validator",
            "executor": "executor",
        }
    )

    # Validator → Patcher, Executor, Column Selector, or Selector
    graph.add_conditional_edges(
        "validator",
        should_patch,
        {
            "patcher": "patcher",
            "executor": "executor",
            "selector": "selector",
            "column_selector": "column_selector",
        }
    )

    # Patcher → Validator
    graph.add_edge("patcher", "validator")

    # Executor → Result Evaluator
    graph.add_edge("executor", "result_evaluator")

    # Result Evaluator → Route decision (gotchas path or main path)
    # Note: When using Send, the mapping dict is not needed
    graph.add_conditional_edges(
        "result_evaluator",
        route_after_evaluator_with_send
    )

    # Gotchas Router → Gotchas Updater or END
    graph.add_conditional_edges(
        "gotchas_router",
        should_route_to_gotchas_updater,
        {
            "gotchas_updater": "gotchas_updater",
            "end": END,
        }
    )

    # Gotchas Updater → Gotchas Router (for more gotchas) or Gotchas Compactizer or END
    # This creates a loop to process all items in gotchas_info_list
    def route_after_gotchas_updater(state: SQLAgentGraphState) -> str:
        """
        Route after gotchas updater.

        If there are more items in gotchas_info_list, go back to gotchas_router.
        Otherwise, check if compactization is needed or end.
        """
        gotchas_info_list = state.get("gotchas_info_list", [])
        logger = state.get("logger")

        if gotchas_info_list:
            if logger:
                logger.log("gotchas_updater", "route_to_router", {
                    "remaining_gotchas": len(gotchas_info_list)
                })
            return "gotchas_router"
        else:
            # No more gotchas to process, check if compactization is needed
            return should_compactize(state)

    graph.add_conditional_edges(
        "gotchas_updater",
        route_after_gotchas_updater,
        {
            "gotchas_router": "gotchas_router",
            "gotchas_compactizer": "gotchas_compactizer",
            "end": END,
        }
    )

    # Gotchas Compactizer → END (gotchas path ends independently)
    graph.add_edge("gotchas_compactizer", END)

    # Concluder → END (main path ends here)
    graph.add_edge("concluder", END)

    # Graph End → END (special node to end graph execution)
    graph.add_edge("graph_end", END)

    return graph.compile()


# =========================================================
# 8. Initialization and Execution
# =========================================================

def initialize_sql_agent_graph(model: str = DEFAULT_MODEL_NAME):
    """
    Initialize the SQL agent graph with configuration with dynamic model selection.

    Args:
        model: LLM model to use

    Returns:
        tuple: (StateGraph, dict) - Compiled graph instance and dependencies dict
    """
    # ── OpenAI LLM 설정 ──────────────────────────────────────────
    # Load environment variables
    os.environ['OPENAI_API_KEY'] = 'api_key'
    load_dotenv(override=True)

    # 구조화 출력을 못 하는 모델(CodeLLMFast)이면 여기서 기본 모델로 바꾼다.
    # 그대로 두면 노드마다 400 을 받아 결과가 통째로 비고, 사용자에겐 "데이터가
    # 없다" 처럼 보인다. 사유는 qai_utils/llm_conn.py 의 sql_model 주석.
    from qai_utils.llm_conn import sql_model
    model = sql_model(model)

    # Load table documentation
    selector_repo = TableDocRepository(doc_dir=".tableinfo_reduced")
    selector_repo.load()
    table_repo = TableDocRepository(doc_dir=".tableinfo")
    table_repo.load()

    # Load business background
    file_path = WORKING_GUIDE_FILE_PATH
    try:
        with open(file_path, 'r', encoding='utf-8') as file:
            working_info = file.readlines()
        working_info = ''.join(working_info)
    except FileNotFoundError:
        working_info = ""
        print(f"Warning: {file_path} not found. Using empty business background.")


    # Get API configuration based on model
    #
    # 모델을 추가할 곳은 qai_utils/llm_conn.py 의 MODEL_ENV **한 곳**이다. 전에는
    # if/elif 사슬이라 모델을 늘릴 때마다 분기를 손으로 붙여야 했고, 빠뜨리면 조용히
    # else 로 떨어져 **엉뚱한 모델로 답했다**(에러가 안 나서 아무도 모른다).
    #
    # llm 과 validator_llm 을 따로 만드는 이유는 Prompt-Msg-Id 를 서로 다르게 두기
    # 위해서다(같은 헤더를 공유하면 두 호출이 한 요청으로 보인다). build_llm_kwargs 를
    # 두 번 부르면 uuid 도 새로 생긴다.
    llm_kwargs = build_llm_kwargs(model)
    print(llm_kwargs["model"], llm_kwargs["base_url"])

    # 주소나 모델 이름이 비어 있으면 **여기서 멈춘다.** 그대로 두면 base_url=None 인
    # ChatOpenAI 가 만들어져 사내 게이트웨이가 아니라 api.openai.com 으로 나가고,
    # 모든 노드가 인증 오류로 실패한다. 그 결과 사용자에게 도달하는 것은 "SQL 이
    # 없다" 는 증상뿐이다 — 정작 원인(.env 변수 누락)은 프로세스당 한 번 찍히는
    # 경고에만 있어서, 서버를 띄운 뒤 한참 지나 조회하면 아무 흔적도 남지 않는다.
    if not llm_kwargs.get("base_url") or not llm_kwargs.get("model"):
        from qai_utils.llm_conn import MODEL_ENV, resolve
        cfg = MODEL_ENV[resolve(model)]
        need = cfg["base_url_env"] + (f" / {cfg['model_env']}" if cfg.get("model_env") else "")
        raise RuntimeError(
            f"{resolve(model)} 접속 설정이 비어 있다 — .env 에 {need} 이 필요하다"
            f"(base_url={llm_kwargs.get('base_url')!r}, model={llm_kwargs.get('model')!r}). "
            f"이 값이 없으면 사내 게이트웨이가 아니라 api.openai.com 으로 나간다."
        )

    llm = ChatOpenAI(**llm_kwargs)
    validator_llm = ChatOpenAI(**build_llm_kwargs(model))

    # Build graph
    graph = build_sql_agent_graph(
        llm=llm,
        validator_llm=validator_llm,
        selector_repo=selector_repo,
        table_repo=table_repo,
        business_background=working_info,
        dialect="impala SQL",
        max_trial=MAX_TRIAL,
    )

    # Return graph and dependencies for state initialization
    dependencies = {
        "llm": llm,
        "validator_llm": validator_llm,
        "selector_repo": selector_repo,
        "table_repo": table_repo,
        "business_background": working_info,
        "dialect": "impala SQL",
    }

    return graph, dependencies

    return graph


# =========================================================
# SQL Agent internal progress queue (for UI stage streaming)
# =========================================================
_progress_queues: Dict[str, asyncio.Queue] = {}


def get_progress_queue(thread_id: str) -> asyncio.Queue:
    """Get or create the progress queue for a given thread_id."""
    if thread_id not in _progress_queues:
        _progress_queues[thread_id] = asyncio.Queue()
    return _progress_queues[thread_id]


def _close_progress_queue(thread_id: str) -> None:
    """Push the termination sentinel and drop the queue from the registry."""
    queue = _progress_queues.get(thread_id)
    if queue is not None:
        queue.put_nowait(None)
    _progress_queues.pop(thread_id, None)


# Global graph instance
_graph_instance = None
def get_or_initialize_graph():
    """
    Get or initialize the global graph instance.

    Returns:
        StateGraph: The graph instance
    """
    global _graph_instance
    if _graph_instance is None:
        _graph_instance = initialize_sql_agent_graph()
    return _graph_instance


async def run_sql_agent_graph(question: str, model: str = DEFAULT_MODEL_NAME,
                       thread_id: str = None, selected_csv_paths: List[str] = None,
                       progress_key: str = None) -> Dict[str, Any]:
    """
    Run the SQL agent graph with a question.

    Args:
        question: User's natural language question
        model: LLM model to use
        thread_id: Thread ID for log directory organization
        selected_csv_paths: List of CSV file paths to extract column values from
        progress_key: Progress-queue key. Defaults to thread_id.
            한 질문(턴)에서 이 그래프가 **동시에 두 번 이상** 돌 수 있다(에이전트가
            query_quality_data 를 병렬로 호출하는 경우). 큐 키가 thread_id 하나면
            두 실행이 같은 큐를 공유해 진행상황이 섞이고, 먼저 끝난 쪽의
            _close_progress_queue 가 나머지 쪽 큐까지 닫아버린다.
            호출부가 실행마다 고유한 키를 주면 그 문제가 사라진다.
            로그 디렉터리는 그대로 thread_id 로 묶인다(대화 단위 유지).

    Returns:
        Dict with final results including SQL, answer, and metadata
    """
    # Initialize logger with thread_id
    logger = GraphAgentLogger(question, thread_id=thread_id)
    logger.log("graph", "start", {"question": question, "thread_id": thread_id})

    # Progress queue key shared with the outer agent's stream_agent()
    progress_thread_id = progress_key or thread_id or "default"
    progress_queue = get_progress_queue(progress_thread_id)

    # Extract CSV column values if CSV paths are provided
    csv_column_values = None
    if selected_csv_paths:
        csv_column_values = extract_csv_column_values(selected_csv_paths)
        logger.log("graph", "csv_extraction", {
            "csv_paths": selected_csv_paths,
            "columns_extracted": list(csv_column_values.keys()) if csv_column_values else []
        })

    # Initialize state
    initial_state: SQLAgentGraphState = {
        "question": question,
        "current_trial": 0,
        "max_trial": MAX_TRIAL,
        "sql_agent_start_time": 0.0,
        "start_node": "keyword_collector",
        "keyword_collector_output": None,
        "selector_count": 0,
        "selector_output": None,
        "table_validator_output": None,
        "use_core_tables": True,  # Start with core/common tables only
        "sql_query": "",
        "initial_sql": "",
        "validator_output": None,
        "patcher_output": None,
        "execution_success": False,
        "execution_error": None,
        "dataframe": None,
        "data_profile": {"exists": False},
        "result_eval": None,
        "result_evaluator_count": 0,
        "trial_history": [],
        "failure_history": [],
        "issues_fixed": [],
        "previous_validation_errors": [],
        "final_sql": "",
        "selected_tables": [],
        "termination_reason": "",
        "final_answer": None,
        "error": None,
        "conclude_reason": "",
        "logger": logger,
        "thread_id": thread_id,
        "selected_csv_paths": selected_csv_paths,
        "csv_column_values": csv_column_values,
        # Gotchas 업데이트 관련 초기화
        "target_gotchas": None,
        "gotchas_updated": False,
        "gotchas_file": None,
        "gotchas_content": None,
        "error_hash": None,
        # Gotchas 정보 저장 초기화
        "gotchas_info_list": [],
        "current_gotchas_info": None,
        # Gotchas 압축 관련 초기화
        "compactized": False,
        "original_size": None,
        "compactized_size": None,
        "removed_count": None,
        "merged_count": None,
    }

    try:
        return await _run_sql_agent_graph_inner(
            question, model, thread_id, initial_state, logger, progress_queue
        )
    except asyncio.CancelledError:
        # 정지하면 정상 경로의 메모리 반납을 못 탄다 — 큰 조회를 멈춘 뒤에도 메모리가
        # 그대로 남았다. 취소 중이라 await 할 수 없으니 잠시 뒤 스레드에서 반납한다
        # (그래프 스트림이 정리돼 표 참조가 다 풀린 뒤에 돌게 1초 늦춘다).
        try:
            loop = asyncio.get_running_loop()
            loop.call_later(1.0, lambda: loop.run_in_executor(None, release_memory))
        except Exception:                                         # noqa: BLE001
            pass
        raise
    finally:
        _close_progress_queue(progress_thread_id)


async def _run_sql_agent_graph_inner(
    question: str,
    model: str,
    thread_id: Optional[str],
    initial_state: "SQLAgentGraphState",
    logger: "GraphAgentLogger",
    progress_queue: asyncio.Queue,
) -> Dict[str, Any]:
    final_state: Dict[str, Any] = dict(initial_state)
    try:
        # Get graph and dependencies
        graph, dependencies = initialize_sql_agent_graph(model)

        # Add dependencies to initial state
        initial_state.update(dependencies)

        # Run graph with timeout check, streaming internal node transitions
        # to the progress queue so the outer UI can show granular stages.
        async for mode, data in graph.astream(
            initial_state,
            stream_mode=["updates", "debug"],
            config={"recursion_limit": 100},
        ):
            if mode == "debug" and isinstance(data, dict) and data.get("type") == "task":
                node_name = data.get("payload", {}).get("name")
                if node_name:
                    progress_queue.put_nowait({"node": node_name})
            elif mode == "updates" and isinstance(data, dict):
                for node_name, partial in data.items():
                    # updates 모드의 key가 곧 방금 실행된 노드 이름이므로
                    # debug 이벤트가 안 잡혀도 진행 단계를 보낼 수 있다.
                    if node_name:
                        progress_queue.put_nowait({"node": node_name})
                    if isinstance(partial, dict):
                        final_state.update(partial)

        # Extract results
        # Filter keywords to only include valid ones (with non-empty values)
        raw_keywords = (final_state.get("keyword_collector_output") or {}).get("keyword", {})
        valid_keywords = {k: v for k, v in raw_keywords.items() if v and
                           (((isinstance(v, list) and len(v) > 0)) or (isinstance(v, str)))
                           }

        result_id = await asyncio.to_thread(
            save_sql_result_data_with_result_id,
            final_state.get("title", ""), final_state.get("dataframe"))
        # 저장했으면 표는 더 쓸 데가 없다 — 놓고 메모리를 운영체제에 돌려준다.
        final_state["dataframe"] = None
        await asyncio.to_thread(release_memory)

        # 이전 버전에서 column_selector 오류가 state에 남은 채 DB 실행이
        # 성공한 결과가 저장될 수 있었다. executor가 정상적으로 지우지만,
        # 기존/병렬 state 병합에서도 정상 표가 누락되지 않도록 한 번 더 방어한다.
        final_error = final_state.get("error")
        if (
            final_state.get("execution_success")
            and isinstance(final_error, str)
            and final_error.startswith("Column selector error:")
        ):
            final_error = None

        result = {
            "question": question,
            "final_sql": final_state.get("final_sql", final_state.get("sql_query", "")),
            "initial_sql": final_state.get("initial_sql", ""),
            "selected_tables": final_state.get("selected_tables", []),
            "final_answer": final_state.get("final_answer"),
            "termination_reason": final_state.get("termination_reason", ""),
            "trial_history": final_state.get("trial_history", []),
            "result_id": result_id,
            #"dataframe": final_state.get("dataframe",pd.DataFrame()),
            "data_profile": final_state.get("data_profile"),
            "error": final_error,
            "log_file_path": logger.log_file,
            "conclude_reason": final_state.get("conclude_reason"),
            "keywords": valid_keywords,
            "title": final_state.get("title", ""),
        }

        # Save logs
        logger.log("graph", "end", {
            "final_sql": result["final_sql"],
            "final_answer": result["final_answer"],
            "termination_reason": result["termination_reason"],
            "error": result["error"],
            "log_file_path": logger.log_file,
            "conclude_reason": result["conclude_reason"],
        })
        logger.save_json()

        return result

    except asyncio.CancelledError:
        # 정지(취소) — 표를 놓고 나간다. 예외의 traceback 이 이 프레임을 붙잡고 있어서
        # 여기서 비우지 않으면 취소가 끝날 때까지 표가 남는다. 반납은 바깥(finally)이 한다.
        final_state["dataframe"] = None
        initial_state["dataframe"] = None
        raise
    except TimeoutError as e:
        logger.log("graph", "timeout", {"error": str(e)})
        logger.save_json()

        # Read SQL from file if available
        saved_sql = logger.read_sql()
        # 표는 상태에 있는 것을 쓴다(예전엔 로그 CSV 를 통째로 다시 읽어 한 벌 더 올렸다).
        saved_df, _saved_profile = _state_result(final_state)

        result_id = await asyncio.to_thread(
            save_sql_result_data_with_result_id,
            final_state.get("title", "SQL Agent Timeout") or "SQL Agent Timeout", saved_df)
        saved_df = final_state["dataframe"] = None
        await asyncio.to_thread(release_memory)

        # Filter keywords to only include valid ones (with non-empty values)
        raw_keywords = (initial_state.get("keyword_collector_output") or {}).get("keyword", {})
        valid_keywords = {k: v for k, v in raw_keywords.items() if v and (isinstance(v, list) and len(v) > 0)}

        return {
            "question": question,
            "error": f"Query timed out after {MAX_EXECUTION_TIME} seconds",
            "termination_reason": "timeout",
            "final_sql": saved_sql or initial_state.get("sql_query", ""),
            "final_answer": None,
            "result_id": result_id,  # NEW: Include DataFrame
            "data_profile": _saved_profile,
            "log_file_path": logger.log_file,
            "conclude_reason": "timeout",
            "keywords": valid_keywords,
            "title": final_state.get("title", ""),
        }
    except Exception as e:
        # traceback 을 함께 남긴다 — 이게 없으면 툴 응답에 남는 건 예외 메시지 한 줄뿐이라
        # ("'NoneType' object has no attribute 'get'") 어느 노드에서 터졌는지 추적할 수 없다.
        tb = traceback.format_exc()
        logger.log("graph", "error", {"error": str(e), "traceback": tb})
        print(f"[sql_agent_graph] 그래프 실행 중단: {e!r}\n{tb}", flush=True)
        logger.save_json()
        # Read saved SQL and DataFrame
        saved_sql = logger.read_sql()
        saved_df, _saved_profile = _state_result(final_state)

        result_id = await asyncio.to_thread(
            save_sql_result_data_with_result_id, "SQL Agent Error", saved_df)
        saved_df = final_state["dataframe"] = None
        await asyncio.to_thread(release_memory)
        # Filter keywords to only include valid ones (with non-empty values)
        raw_keywords = (initial_state.get("keyword_collector_output") or {}).get("keyword", {})
        valid_keywords = {k: v for k, v in raw_keywords.items() if v and (isinstance(v, list) and len(v) > 0)}

        return {
            "question": question,
            "error": f"Graph execution error: {str(e)}",
            "traceback": traceback.format_exc(),
            "final_sql": saved_sql or "",  # NEW: Include saved SQL
            #"dataframe": saved_df,  # NEW: Include DataFrame
            "result_id": result_id,
            "data_profile": _saved_profile,
            "log_file_path": logger.log_file,
            "termination_reason": "error brokes. see result.get(`error`)",
            "conclude_reason": "timeout",
            "keywords": valid_keywords,
            "title": final_state.get("title", ""),
        }


def _state_result(final_state: Dict[str, Any]) -> tuple:
    """(표, 프로파일) — 오류·타임아웃 때 저장할 것. 표가 없으면 (None, {"exists": False})."""
    df = final_state.get("dataframe")
    if df is None:
        return None, {"exists": False}
    return df, final_state.get("data_profile") or profile_dataframe(df)


def save_sql_result_data_with_result_id(title, result):
    """표를 저장하고 result_id 를 돌려준다. 행 dict 목록을 통째로 만들지 않고 나눠 쓴다
    (qai_utils.common.save_df_result — 파일은 예전과 같다)."""
    return save_df_result({title: result}, node="sql")
# =========================================================
# 9. LangGraph Node Function (for integration with existing graph.py)
# =========================================================

def sql_agent_graph_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    LangGraph node function for the SQL agent graph.

    This function takes a state containing a question and returns
    the updated state with the SQL result.

    Args:
        state: Current state with 'question' field

    Returns:
        Updated state with SQL results

    Example usage in LangGraph:
        from langgraph.graph import StateGraph, END
        from sql_agent_graph import sql_agent_graph_node

        graph = StateGraph(dict)
        graph.add_node("sql_agent", sql_agent_graph_node)
        graph.add_edge("sql_agent", END)
    """
    question = state.get("question", "")

    if not question:
        return {
            **state,
            "error": "No question provided"
        }

    # Run the SQL agent graph
    # run_sql_agent_graph 는 async 다 — 그냥 부르면 결과 대신 코루틴이 와서 아래
    # result.get 에서 터진다. 이 노드는 동기(LangGraph 동기 노드)라 asyncio.run 으로 돌린다.
    result = asyncio.run(run_sql_agent_graph(question))

    # Return updated state
    return {
        **state,
        "sql_result": result,
        "final_sql": result.get("final_sql", ""),
        "selected_tables": result.get("selected_tables", []),
        "final_answer": result.get("final_answer"),
        "error": result.get("error"),
    }
