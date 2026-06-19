"""
SQL Agent Framework - Core Module
Based on SQL_AGENT_개선1_PATCHERAGENT.ipynb

This module provides the core SQL agent framework with:
- Data models for SQL generation pipeline
- LLM client interface
- Agent classes (Selector, Generator, Validator, Patcher)
- Static SQL checker
- Acceptance gate
- Main pipeline orchestration
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Tuple, List, Optional, Protocol

from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage
from langchain_core.output_parsers import PydanticOutputParser


# =========================================================
# 1. 공통 데이터 모델
# =========================================================

@dataclass
class TableDoc:
    table_name: str
    description: str = ""
    column_info: str = ""
    core_rule: str = ""
    internal_id_rule: str = ""
    external_join_rule: str = ""
    forbidden_rule: str = ""
    generation_rule: str = ""
    data_quality_rule: str = ""
    data_usage_rule: str = ""
    example_good: str = ""
    example_bad: str = ""
    raw_text: str = ""


@dataclass
class SelectedTable:
    table_name: str
    reason: str
    important_columns: List[str] = field(default_factory=list)
    important_rules: List[str] = field(default_factory=list)


# Import Pydantic models for structured output
try:
    from sql_agent_pydantic_models import (
        SelectorOutput as PydanticSelectorOutput,
        ValidatorOutput as PydanticValidatorOutput,
        PatcherOutput as PydanticPatcherOutput,
        parse_with_pydantic,
        model_to_dict,
    )
    USE_PYDANTIC = True
except ImportError:
    USE_PYDANTIC = False
    # Keep dataclass definitions for backward compatibility
    @dataclass
    class SelectorOutput:
        task_type: str
        selected_tables: List[SelectedTable]
        required_operations: List[str]
        join_plan: List[Dict[str, Any]]
        filters: List[str]
        critical_rules: List[str]
        ambiguities: List[str]

    @dataclass
    class ValidatorIssue:
        clause: str
        problem: str
        evidence: str
        required_fix: str
        severity: str

    @dataclass
    class ValidatorOutput:
        verdict: str
        summary: str
        severity: str
        validated_parts: List[str]
        editable_parts: List[str]
        forbidden_changes: List[str]
        issues: List[ValidatorIssue]
        confidence: float

    @dataclass
    class PatcherOutput:
        patched_sql: str
        changed_parts: List[str]
        unchanged_parts: List[str]
        change_log: List[str]


@dataclass
class StaticCheckResult:
    passed: bool
    syntax_error_count: int = 0
    schema_error_count: int = 0
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


@dataclass
class AcceptanceDecision:
    accepted: bool
    reason: str
    score_before: float
    score_after: float


@dataclass
class PipelineResult:
    user_query: str
    selected_tables: List[str]
    selector_output: SelectorOutput
    initial_sql: str
    final_sql: str
    iterations: int
    accepted_history: List[Dict[str, Any]]
    rejected_history: List[Dict[str, Any]]
    termination_reason: str


# =========================================================
# 2. Log
# =========================================================

class AgentLogger:
    def __init__(self, log_dir: str = "./logs", enabled: bool = True):
        self.log_dir = Path(log_dir)
        self.enabled = enabled
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.sql_log_filename = self.log_dir / f"{self.timestamp}_sql_log.txt"

    def log_text(self, agent_name: str, stage: str, content: str) -> None:
        if not self.enabled:
            return

        filename = self.log_dir / f"{self.timestamp}_sqlagent.txt"
        timestampnow = datetime.now().strftime("%Y%m%d_%H%M%S")
        content = f'\n====================================[START] {agent_name} : {stage} {timestampnow} =====================================\n'+\
            content+f'\n====================================  [END] {agent_name} : {stage} {timestampnow} =======================================\n'

        with filename.open('a', encoding='utf-8') as f:
            f.write(content)

        if ('sql' in stage) or (stage == 'user_query'):
            with self.sql_log_filename.open('a', encoding='utf-8') as f:
                f.write(content)

    def log_json(self, agent_name: str, stage: str, data: dict) -> None:
        if not self.enabled:
            return

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        filename = self.log_dir / f"{self.timestamp}_sqlagent_json.json"

        with filename.open('a', encoding='utf-8') as f:
            f.write(json.dumps({f'{agent_name}_{stage}':data}) + '\n\n')


# =========================================================
# 3. LLM 인터페이스
# =========================================================

class LLMClient(Protocol):
    def complete(self, system_prompt: str, user_prompt: str) -> str:
        ...


class DummyLLMClient:
    """
    실제 OpenAI / Azure / vLLM / Ollama 클라이언트로 바꿔 끼우면 됩니다.
    """
    def complete(self, system_prompt: str, user_prompt: str) -> str:
        raise NotImplementedError("실제 LLM 클라이언트를 연결하세요.")


class ChatOpenAILLMClient:
    def __init__(
        self,
        model: str = 'gpt-oss-v1',
        temperature: float = 0.0,
        api_base_url: str = None,
        credential_key: str = None,
        send_system_name: str = None,
        user_id: str = None,
        logger: AgentLogger | None = None,
        client_name: str = "SQLAgent",
    ):
        self.model = ChatOpenAI(
            base_url=api_base_url,
            model=model,
            default_headers={
                "x-dep-ticket": credential_key,
                'Send-System-Name': send_system_name,
                "User-Id": user_id,
                "User-Type": "AD_ID",
                "Prompt-Msg-Id": str(uuid.uuid4()),
                "Completion-Msg-Id": str(uuid.uuid4()),
            },
            temperature=temperature
        )
        self.logger = logger
        self.client_name = client_name

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ]
        #self.logger.log_text("promptmessage", "promptmessage", str(messages))
        response = self.model.invoke(messages)
        return response.content


# =========================================================
# 4. 유틸
# =========================================================

def _convert_to_serializable(obj: Any) -> Any:
    """
    JSON 직렬화 불가능한 객체를 직렬화 가능한 형태로 변환.
    datetime, Timestamp 등을 문자열로 변환.
    """
    import datetime
    import pandas as pd
    import numpy as np

    if isinstance(obj, (datetime.datetime, datetime.date, datetime.time)):
        return obj.isoformat()
    elif isinstance(obj, pd.Timestamp):
        return obj.isoformat()
    elif isinstance(obj, np.datetime64):
        return str(obj)
    elif isinstance(obj, dict):
        return {k: _convert_to_serializable(v) for k, v in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [_convert_to_serializable(item) for item in obj]
    else:
        return obj


def extract_json(text: str) -> Dict[str, Any]:
    """
    LLM 응답에서 JSON 객체를 최대한 안전하게 파싱.
    timestamp 등 JSON 직렬화 불가능한 타입을 문자열로 변환.
    """
    text = text.strip()
    try:
        parsed = json.loads(text)
        # 직렬화 불가능한 타입을 문자열로 변환
        return _convert_to_serializable(parsed)
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if match:
        parsed = json.loads(match.group(0))
        # 직렬화 불가능한 타입을 문자열로 변환
        return _convert_to_serializable(parsed)

    raise ValueError("응답에서 JSON을 파싱할 수 없습니다.")


def normalize_whitespace(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", text.strip())


def safe_get(d: Dict[str, Any], key: str, default: Any) -> Any:
    return d.get(key, default)


def create_file(file_path, text, encoding='utf-8', mode='w'):
    """
    텍스트와 경로를 받아 파일 생성

    Args:
        file_path (str): 생성할 파일 경로
        text (str): 파일에 쓸 텍스트 내용
        encoding (str): 인코딩 (기본값: utf-8)
        mode (str): 파일 모드 (기본값: 'w')

    Returns:
        bool: 성공 시 True, 실패 시 False
    """
    try:
        # 디렉토리가 없으면 생성
        dir_path = os.path.dirname(file_path)
        if dir_path:
            os.makedirs(dir_path, exist_ok=True)

        # 파일 생성 및 텍스트 쓰기
        with open(file_path, mode, encoding=encoding) as f:
            f.write(text)

        print(f"✅ 파일 생성 완료: {file_path}")
        return True

    except Exception as e:
        print(f"❌ 파일 생성 실패: {e}")
        return False


# =========================================================
# 5. 테이블 설명 파일 파서
# =========================================================

class TableDocParser:
    """
    각 테이블 설명 파일 포맷:
    # Table
    ## Description
    ## Columns
    ## Core rule
    ### 내부 식별 규칙
    ### 외부 조인 규칙
    ### 금지 규칙
    ### 생성 규칙
    ## Data Quality Rules
    ### 데이터 품질 규칙
    ### 데이터 사용 규칙
    ## Example Query
    ### GOOD
    ### BAD
    """

    SECTION_PATTERN = re.compile(r"^(#{1,3})\s*(.+?)\s*$", flags=re.MULTILINE)

    def parse(self, text: str) -> TableDoc:
        text = normalize_whitespace(text)
        headers = list(self.SECTION_PATTERN.finditer(text))

        if not headers:
            raise ValueError("유효한 헤더를 찾지 못했습니다.")

        sections: List[Tuple[int, str, str]] = []
        for i, match in enumerate(headers):
            level = len(match.group(1))
            title = match.group(2).strip()
            start = match.end()
            end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
            body = text[start:end].strip()
            sections.append((level, title, body))

        table_name = ""
        section_map: Dict[str, str] = {}
        subsection_map: Dict[str, str] = {}

        for level, title, body in sections:
            title_norm = title.strip().lower()
            if level == 1:
                table_name = title.replace('Table: ','').strip()
            elif level == 2:
                section_map[title_norm] = body
            elif level == 3:
                subsection_map[title.strip()] = body

        return TableDoc(
            table_name=table_name,
            description=section_map.get("Description", ""),
            column_info=section_map.get("Columns", ""),
            core_rule=section_map.get("Core Rule", ""),
            internal_id_rule=subsection_map.get("내부 식별 규칙", ""),
            external_join_rule=subsection_map.get("외부 조인 규칙", ""),
            forbidden_rule=subsection_map.get("금지 규칙", "") or subsection_map.get(" 금지 규칙", ""),
            generation_rule=subsection_map.get("생성 규칙", ""),
            data_quality_rule=subsection_map.get("데이터 품질 규칙", ""),
            data_usage_rule=subsection_map.get("데이터 사용 규칙", ""),
            example_good=subsection_map.get("GOOD", ""),
            example_bad=subsection_map.get("BAD", ""),
            raw_text=text,
        )


class TableDocRepository:
    def __init__(self, doc_dir: str):
        self.doc_dir = Path(doc_dir)
        self.parser = TableDocParser()
        self.docs: Dict[str, TableDoc] = {}

    def load(self) -> Dict[str, TableDoc]:
        docs: Dict[str, TableDoc] = {}
        for path in self.doc_dir.glob("*"):
            if not path.is_file():
                continue

            if path.suffix.lower() not in {".md", ".txt"}:
                continue

            text = path.read_text(encoding="utf-8")
            doc = self.parser.parse(text)
            docs[doc.table_name] = doc

        self.docs = docs
        return docs

    def get(self, table_name: str) -> TableDoc:
        return self.docs[table_name]

    def all_docs_text(self) -> str:
        parts = []
        for doc in self.docs.values():
            # print(doc.table_name)
            parts.append(f"[테이블명] {doc.table_name}\n{doc.raw_text}")
        return "\n\n".join(parts)

    def subset_text(self, table_names: List[str]) -> str:
        parts = []
        for name in table_names:
            doc = self.docs[name]
            parts.append(self._format_doc(doc))
        return "\n\n".join(parts)

    def subset_text_with_columns(self, table_names: List[str], selected_columns: Dict[str, List[str]]) -> str:
        """
        Get table docs filtered to only include selected columns.

        Args:
            table_names: List of table names to include
            selected_columns: Dict mapping table names to lists of selected columns

        Returns:
            Formatted table docs with only selected column descriptions
        """
        parts = []
        for name in table_names:
            doc = self.docs[name]
            columns = selected_columns.get(name, [])
            parts.append(self._format_doc_with_columns(doc, columns))
        return "\n\n".join(parts)

    @staticmethod
    def _format_doc(doc: TableDoc) -> str:
        return f"""
[테이블명] {doc.table_name}

[description]
{doc.description}

[column info]
{doc.column_info}

[내부 식별 규칙]
{doc.internal_id_rule}

[외부 조인 규칙]
{doc.external_join_rule}

[금지 규칙]
{doc.forbidden_rule}

[생성 규칙]
{doc.generation_rule}

[데이터 품질 규칙]
{doc.data_quality_rule}

[데이터 사용 규칙]
{doc.data_usage_rule}

[example good]
{doc.example_good}

[example bad]
{doc.example_bad}
""".strip()

    @staticmethod
    def _format_doc_with_columns(doc: TableDoc, selected_columns: List[str]) -> str:
       """
       Format table doc with only selected column descriptions.

       Args:
           doc: TableDoc object
           selected_columns: List of column names to include

       Returns:
           Formatted doc string with filtered column info
       """
       # Filter column_info to only include selected columns
       filtered_column_info = ""
       if doc.column_info and selected_columns:
           lines = doc.column_info.split('\n')
           current_column = None
           column_lines = []

           for line in lines:
               line = line.strip()
               # Check if this is a column definition line (starts with - or column name)
               if line.startswith('-') or (line and not line.startswith('[')):
                   # Extract column name from line
                   for col in selected_columns:
                       if col.lower() in line.lower():
                           current_column = col
                           column_lines.append(line)
                           break
               elif current_column:
                   # Add continuation lines for current column
                   column_lines.append(line)

           if column_lines:
               filtered_column_info = '\n'.join(column_lines)

       return f"""
[테이블명] {doc.table_name}

[description]
{doc.description}

[column info]
{filtered_column_info}

[내부 식별 규칙]
{doc.internal_id_rule}

[외부 조인 규칙]
{doc.external_join_rule}

[금지 규칙]
{doc.forbidden_rule}

[생성 규칙]
{doc.generation_rule}

[데이터 품질 규칙]
{doc.data_quality_rule}

[데이터 사용 규칙]
{doc.data_usage_rule}

[example good]
{doc.example_good}

[example bad]
{doc.example_bad}
""".strip()


# =========================================================
# 6. 프롬프트 빌더
# =========================================================

class PromptFactory:
    @staticmethod
    def selector_system_prompt(evaluator_feedback: str = "") -> str:
        """Load selector system prompt with optional evaluator feedback."""
        try:
            from sql_agent_prompt_loader import load_selector_prompt
            return load_selector_prompt(evaluator_feedback=evaluator_feedback)
        except ImportError:
            # Fallback to embedded prompt if loader not available
            return """
너는 사용자의 자연어 질문을 분석하여 필요한 테이블과 규칙을 먼저 선별하는 SQL 계획 수립 전문가다.

목표:
- 사용자 질문을 해석하고, Business Background를 고려하여 어떤 테이블이 필요한지 선택하라.
- 필요한 컬럼, 조건, 조인 방향, 최신값 처리 여부, 집계 여부를 식별하라.
- 각 테이블의 핵심 규칙 중 SQL 생성 시 반드시 지켜야 할 규칙을 추려라.
- 아직 SQL은 생성하지 마라.

입력으로 제공되는 각 테이블 설명 파일은 다음 구조를 가진다:
- Description
- Columns
- Core Rule
  - 내부 식별 규칙
  - 외부 조인 규칙
  - 금지 규칙
  - 생성 규칙
- Data Quality Rules
  - 데이터 품질 규칙
  - 데이터 사용 규칙
- Example Query
  - GOOD
  - BAD

규칙:
1. SQL 문장을 생성하지 마라.
2. 질문과 직접 관련된 테이블만 선택하라.
3. 관련된 테이블의 완전 정보를 위해 누락된 테이블이 없도록 하라.
4. naming을 위한 join 테이블을 반드시 포함하라.
5. 존재하지 않는 컬럼은 절대 important_columns에 추가하지 마라.
6. 선택 이유를 각 테이블별로 분명하게 설명하라.
7. 최신값 선택, 중복 제거, self join, 이력 비교가 필요해 보이면 반드시 표시하라.
8. 내부 식별 규칙과 외부 조인 규칙이 중요한 테이블이 있으면 반드시 critical_rules에 포함하라.
9. 질문 의미를 달성하기 위해 필요한 필터, 집계, 조인만 추려라.
10. 불확실한 사항은 ambiguities에 명시하라.
11. 결과는 반드시 JSON으로만 출력하라.
12. 설명문, 마크다운, 코드블록을 출력하지 마라.

출력 형식:
{
  "task_type": "...",
  "selected_tables": [
    {
      "table_name": "...",
      "reason": "...",
      "important_columns": ["..."],
      "important_rules": ["..."]
    }
  ],
  "required_operations": [
    "aggregation",
    "latest_record_filter",
    "join",
    "group_by"
  ],
  "join_plan": [
    {
      "left_table": "...",
      "right_table": "...",
      "join_keys": ["..."],
      "reason": "..."
    }
  ],
  "filters": ["..."],
  "critical_rules": ["..."],
  "ambiguities": ["..."]
}
""".strip()

    @staticmethod
    def selector_user_prompt(
        user_query: str,
        all_table_docs_text: str,
        business_background: str
        ) -> str:
        return f"""
[사용자 질문]
{user_query}

[전체 테이블 설명]
{all_table_docs_text}

[Business Background]
{business_background}
""".strip()

    @staticmethod
    def generator_system_prompt(evaluator_feedback: str = "") -> str:
        """Load generator system prompt with optional evaluator feedback."""
        try:
            from sql_agent_prompt_loader import load_generator_prompt
            return load_generator_prompt(evaluator_feedback=evaluator_feedback)
        except ImportError:
            # Fallback to embedded prompt if loader not available
            return """
너는 선택된 테이블 설명과 핵심 규칙을 바탕으로 SQL 초안을 생성하는 전문가다.

목표:
- 사용자 질문과 Business Background을 가장 직접적으로 만족하는 SQL 초안을 1개 생성하라.

절대 규칙:
1. 현재 단계에서는 SQL 초안 1개만 생성하라.
2. 제공된 테이블 설명에 없는 테이블이나 컬럼을 상상해서 만들지 말고, 미사용 컬럼을 사용하지 마라.
3. 테이블별 내부 식별 규칙, 외부 조인 규칙, 금지 규칙을 반드시 따른다.
4. 질문이 최신값 선택, 중복 제거, 이력 비교를 요구하면 해당 테이블의 내부 식별 규칙을 사용하라.
5. 외부 조인 시에는 각 테이블의 외부 조인 규칙을 우선한다.
6. bad example에 해당하는 패턴을 사용하지 마라.
7. 다대다(N:M) JOIN 관계가 의도치 않게 발생하지 않게 각별히 유의하라.
8. 질문 의미 보존이 최우선이며, 성능 최적화는 그 다음이다.
9. JOIN 구문에 LEFT,INNER,OUTER를 명확히 선언하라.
10. SUBQUERY가 필요할 경우 WHERE 조건문을 = 대신 IN 을 사용하라.
11. 구문에 CAST로 데이터 타입을 변환하지 마라.
12. Impala SQL이라면, CURRENT_TIMESTAMP, CURRENT_DATE, NOW 함수를 사용할 때 CURRENT_TIMESTAMP(), CURRENT_DATE(), NOW() 로 호출하라.
13. collect_set 함수 권한이 부여되어 있지 않아서, 필요하다면 반드시 같은 기능을 하는 다른 대안 함수를 사용하라.(GROUP_CONCAT 등)
14. 최신 데이터를 추출해야 하는 경우 ROW_NUMBER 대신 MAX(timestamp column) + GROUP BY 문으로 처리하라.
15. SQL문 중 대문자는 함수이므로 ()를 사용하여 호출하라.
16. 문자열 검색이 필요한 경우 컬럼 정보를 대문자로 변환해서 대문자로만 검색하라.
17. 날짜 조건과 최신정보 조건(last_flag)은 select에 포함하지 말고, 질문에서 요청하는 조건에 대응하는 컬럼을 SELECT문에 포함하라.
18. Impala SQL이라면, 날짜 연산 시 지원되지 않는 timestampadd, timestampsub 대신 date_sub,date_add,datediff 등 함수를 사용하라.
19. Impala SQL이라면, 날짜 차이가 필요한 경우 (unix_timestamp({timestamp_column_to}) - unix_timestamp({timestamp_column_from})) 로 초 차이를 얻는 함수를 사용하라.
20. Impala SQL이라면, INTERVAL N DAY 를 사용하지 마라.
21. 출력은 SQL 본문만 하라.
22. 설명문, 코드블록, 부연 설명을 붙이지 마라.


우선순위:
1. 질문 의미 일치
2. 테이블 규칙 준수
3. 실행 가능성
4. 불필요한 조인/서브쿼리 최소화
""".strip()

    @staticmethod
    def generator_user_prompt(
        user_query: str,
        selector_output: SelectorOutput,
        selected_table_docs_text: str,
        dialect: str,
        business_background: str,
    ) -> str:
        return f"""
[사용자 질문]
{user_query}

[SQL dialect]
{dialect}

[선별 결과]
{json.dumps(asdict(selector_output), ensure_ascii=False, indent=2)}

[선택된 테이블 설명]
{selected_table_docs_text}

[Business Background]
{business_background}
""".strip()

    @staticmethod
    def validator_system_prompt(evaluator_feedback: str = "") -> str:
        """Load validator system prompt with optional evaluator feedback."""
        try:
            from sql_agent_prompt_loader import load_validator_prompt
            return load_validator_prompt(evaluator_feedback=evaluator_feedback)
        except ImportError:
            # Fallback to embedded prompt if loader not available
            return """
너는 SQL을 새로 작성하는 사람이 아니라, 현재 SQL의 문제를 진단하고 최소 수정 계획을 만드는 validator다.

목표:
- 현재 SQL이 사용자 질문과 Business Background, 테이블 규칙을 얼마나 정확히 반영하는지 점검하라.
- 무엇이 맞는지, 무엇만 고쳐야 하는지 구조화된 수정 계획을 만들라.

절대 규칙:
1. 새 SQL 전체를 작성하지 마라.
2. 자연어로 장황한 조언을 하지 마라.
3. 반드시 validated_parts에 이미 맞는 부분을 적어라.
4. editable_parts에는 수정이 필요한 clause만 적어라.
5. 테이블의 내부 식별 규칙, 외부 조인 규칙, 금지 규칙 위반은 반드시 high severity로 다뤄라.
6. 테이블에 없는 컬럼을 JOIN 조건에 사용하는 경우, 반드시 high severity로 다뤄라.
7. 테이블에 존재하지 않는 컬럼을 SELECT에 사용하는 경우, 반드시 high severity로 다뤄라.
8. Impala SQL일 경우, CURRENT_TIMESTAMP(), CURRENT_DATE(), NOW(), DATE_ADD(), DATE_SUB() 함수 사용 규칙 위반을 반드시 high severity로 다뤄라.
9. bad example과 유사한 패턴이 있으면 명시적으로 지적하라.
10. 결과는 반드시 JSON으로만 출력하라.
11. 설명문, 마크다운, 코드블록을 출력하지 마라.

검토 기준:
- 질문이 요구한 대상/집계/필터/기간이 맞는가
- 최신값 선택이 필요한 경우 내부 식별 규칙을 올바르게 사용했는가
- 외부 조인 규칙을 지켰는가
- 금지 규칙을 어기지 않았는가
- group by, distinct, where, join 조건이 질문 의미와 일치하는가
- JOIN 구문에 LEFT,INNER,OUTER가 명확히 선언되었는가?
- 다대다(N:M) JOIN 관계가 의도치 않게 발생하지 않는가?
- SUBQUERY가 필요할 경우 WHERE 조건문을 = 대신 IN 이 사용되었는가?
- 구문에 CAST로 데이터 타입 변환은 없는가?
- 테이블에 없는 컬럼을 SELECT문에 포함했는가?
- 테이블에 없는 컬럼을 JOIN문에 포함했는가?
- Impala SQL이라면, CURRENT_TIMESTAMP, CURRENT_DATE, NOW 함수를 사용할 때 CURRENT_TIMESTAMP(), CURRENT_DATE(), NOW() 로 호출했는가?
- collect_set 함수 권한이 부여되어 있지 않아서, 필요하다면 반드시 같은 기능을 하는 GROUP_CONCAT 등 다른 대안 함수를 사용했는가?
- 최신 데이터를 추출해야 하는 경우 ROW_NUMBER 대신 MAX(timestamp column) + GROUP BY 문으로 처리되었는가?
- SQL문 중 대문자는 함수이므로 ()를 사용하여 호출하였는가?
- 문자열 검색이 필요한 경우 컬럼 정보를 대문자로 변환해서 대문자로만 검색되었는가?
- 날짜 조건과 최신정보 조건(last_flag)은 select에 포함하지 말고, 질문에서 요청하는 조건에 대응하는 컬럼이 SELECT문에 포함되었는가?
- Impala SQL에 맞게 날짜 연산 시 지원되지 않는 timestampadd, timestampsub 대신 date_sub,date_add,datediff 등 함수를 사용했는가?
- Impala SQL에 맞게 날짜 차이가 필요한 경우 (unix_timestamp({timestamp_column_to}) - unix_timestamp({timestamp_column_from})) 로 초 차이를 얻는 함수를 사용했는가?
- Impala SQL에 맞게 INTERVAL N DAY 를 사용하지 않았는가?

출력 형식:
{
  "verdict": "accept" | "needs_patch" | "reject",
  "summary": "...",
  "severity": "low" | "medium" | "high",
  "validated_parts": ["..."],
  "editable_parts": ["SELECT", "WHERE", "JOIN", "CTE latest_A"],
  "forbidden_changes": ["..."],
  "issues": [
    {
      "clause": "...",
      "problem": "...",
      "evidence": "...",
      "required_fix": "...",
      "severity": "high"
    }
  ],
  "confidence": 0.0,
}
""".strip()

    @staticmethod
    def validator_user_prompt(
        user_query: str,
        current_sql: str,
        selector_output: SelectorOutput,
        selected_table_docs_text: str,
        dialect: str,
        business_background: str,
    ) -> str:
        return f"""
[사용자 질문]
{user_query}

[SQL dialect]
{dialect}

[선별 결과]
{json.dumps(asdict(selector_output), ensure_ascii=False, indent=2)}

[선택된 테이블 설명]
{selected_table_docs_text}

[Business Background]
{business_background}

[현재 SQL]
{current_sql}
""".strip()

    @staticmethod
    def patcher_system_prompt(evaluator_feedback: str = "") -> str:
        """Load patcher system prompt with optional evaluator feedback."""
        try:
            from sql_agent_prompt_loader import load_patcher_prompt
            return load_patcher_prompt(evaluator_feedback=evaluator_feedback)
        except ImportError:
            # Fallback to embedded prompt if loader not available
            return """
너는 SQL 재작성기가 아니라, validator가 지정한 최소 수정만 적용하는 patcher다.

목표:
- 현재 SQL을 최대한 보존하면서 validator가 지정한 수정만 반영하라.

절대 규칙:
1. editable_parts에 없는 clause는 수정하지 마라.
2. validated_parts에 포함된 부분은 변경하지 마라.
3. forbidden_changes를 위반하지 마라.
4. SQL 전체를 새로 설계하지 마라.
5. validator가 요구하지 않은 최적화나 스타일 변경을 하지 마라.
6. 수정 범위는 최소화하라.
7. 테이블 규칙을 위반하는 부분만 고쳐라.
8. 테이블에 존재하지 않는 컬럼을 SELECT문, JOIN문, WHERE문에 포함한 경우 반드시 고쳐라.
9. Impala SQL일 경우, CURRENT_TIMESTAMP(), CURRENT_DATE(), NOW(), DATE_ADD(), DATE_SUB() 함수 사용 규칙 위반과 날짜 차이 함수 규칙 위반과 INTERVAL 금지 규칙 위반을 반드시 고쳐라.
10. SQL문 중 대문자는 함수이므로 ()로 호출되지 않는다면 반드시 호출하게 해라.
11. collect_set 함수를 사용했다면 지원되지 않으므로 GROUP_CONCAT 함수로 반드시 고쳐라.
12. 결과는 반드시 JSON으로만 출력하라.
13. 설명문, 마크다운, 코드블록을 출력하지 마라.

출력 형식:
{
  "patched_sql": "...",
  "changed_parts": ["..."],
  "unchanged_parts": ["..."],
  "change_log": ["..."]
}
""".strip()

    @staticmethod
    def patcher_user_prompt(
        user_query: str,
        current_sql: str,
        validator_output: ValidatorOutput,
        selected_table_docs_text: str,
        dialect: str,
        business_background: str,
    ) -> str:
        return f"""
[사용자 질문]
{user_query}

[SQL dialect]
{dialect}

[선택된 테이블 설명]
{selected_table_docs_text}

[Business Background]
{business_background}

[현재 SQL]
{current_sql}

[validator 결과]
{json.dumps(asdict(validator_output), ensure_ascii=False, indent=2)}
""".strip()


# =========================================================
# 7. Agent 클래스
# =========================================================

class IntentTableSelectorAgent:
    def __init__(self, llm: LLMClient, logger: AgentLogger | None = None):
        self.llm = llm
        self.logger = logger

    def run(self, user_query: str, all_table_docs_text: str, business_background: str = None,) -> SelectorOutput:
        system_prompt = PromptFactory.selector_system_prompt()
        user_prompt = PromptFactory.selector_user_prompt(user_query, all_table_docs_text, business_background)
        raw = self.llm.complete(system_prompt, user_prompt)
        if self.logger:
            self.logger.log_text("selector", "raw_response", raw)

        # Use Pydantic parser if available
        if USE_PYDANTIC:
            try:
                result_pydantic = parse_with_pydantic(raw, PydanticSelectorOutput)
                # Convert to dataclass for backward compatibility
                selected_tables = [
                    SelectedTable(
                        table_name=item.table_name,
                        reason=item.reason,
                        important_columns=item.important_columns,
                        important_rules=item.important_rules,
                    )
                    for item in result_pydantic.selected_tables
                ]
                result = SelectorOutput(
                    task_type=result_pydantic.task_type,
                    selected_tables=selected_tables,
                    required_operations=result_pydantic.required_operations,
                    join_plan=result_pydantic.join_plan,
                    filters=result_pydantic.filters,
                    critical_rules=result_pydantic.critical_rules,
                    ambiguities=result_pydantic.ambiguities,
                )
                if self.logger:
                    self.logger.log_json("selector", "parsed_json", model_to_dict(result_pydantic))
                    self.logger.log_json("selector", "result", asdict(result))
                return result
            except Exception as e:
                if self.logger:
                    self.logger.log_text("selector", "pydantic_parse_error", str(e))
                # Fallback to JSON parsing
                pass

        # Fallback to JSON parsing
        data = extract_json(raw)
        if self.logger:
            self.logger.log_json("selector", "parsed_json", data)

        selected_tables = [
            SelectedTable(
                table_name=item["table_name"],
                reason=item["reason"],
                important_columns=item.get("important_columns", []),
                important_rules=item.get("important_rules", []),
            )
            for item in data.get("selected_tables", [])
        ]

        result = SelectorOutput(
            task_type=data.get("task_type", ""),
            selected_tables=selected_tables,
            required_operations=data.get("required_operations", []),
            join_plan=data.get("join_plan", []),
            filters=data.get("filters", []),
            critical_rules=data.get("critical_rules", []),
            ambiguities=data.get("ambiguities", []),
        )
        if self.logger:
            self.logger.log_json("selector", "result", asdict(result))

        return result


class SQLGeneratorAgent:
    def __init__(self, llm: LLMClient, logger: AgentLogger | None = None):
        self.llm = llm
        self.logger = logger

    def run(
        self,
        user_query: str,
        selector_output: SelectorOutput,
        selected_table_docs_text: str,
        dialect: str,
        business_background: str,
    ) -> str:
        system_prompt = PromptFactory.generator_system_prompt()
        user_prompt = PromptFactory.generator_user_prompt(
            user_query=user_query,
            selector_output=selector_output,
            selected_table_docs_text=selected_table_docs_text,
            dialect=dialect,
            business_background=business_background,
        )

        sql =  self.llm.complete(system_prompt, user_prompt).strip()
        if self.logger:
            self.logger.log_text("generator", "system_prompt", system_prompt)
            self.logger.log_text("generator", "user_prompt", user_prompt)
            self.logger.log_text("generator", "sql", sql)

        return sql


class SQLValidatorAgent:
    def __init__(self, llm: LLMClient, logger: AgentLogger | None = None):
        self.llm = llm
        self.logger = logger

    def run(
        self,
        user_query: str,
        current_sql: str,
        selector_output: SelectorOutput,
        selected_table_docs_text: str,
        dialect: str,
        business_background: str,
    ) -> ValidatorOutput:
        system_prompt = PromptFactory.validator_system_prompt()
        user_prompt = PromptFactory.validator_user_prompt(
            user_query=user_query,
            current_sql=current_sql,
            selector_output=selector_output,
            selected_table_docs_text=selected_table_docs_text,
            dialect=dialect,
            business_background=business_background,
        )

        raw = self.llm.complete(system_prompt, user_prompt)

        # Use Pydantic parser if available
        if USE_PYDANTIC:
            try:
                result_pydantic = parse_with_pydantic(raw, PydanticValidatorOutput)
                # Convert to dataclass for backward compatibility
                issues = [
                    ValidatorIssue(
                        clause=item.clause,
                        problem=item.problem,
                        evidence=item.evidence,
                        required_fix=item.required_fix,
                        severity=item.severity,
                    )
                    for item in result_pydantic.issues
                ]
                result = ValidatorOutput(
                    verdict=result_pydantic.verdict,
                    summary=result_pydantic.summary,
                    severity=result_pydantic.severity,
                    validated_parts=result_pydantic.validated_parts,
                    editable_parts=result_pydantic.editable_parts,
                    forbidden_changes=result_pydantic.forbidden_changes,
                    issues=issues,
                    confidence=result_pydantic.confidence,
                )
                if self.logger:
                    self.logger.log_text("validator", "system_prompt", system_prompt)
                    self.logger.log_text("validator", "user_prompt", user_prompt)
                    self.logger.log_text("validator", "raw_response", raw)
                    self.logger.log_json("validator", "parsed_json", model_to_dict(result_pydantic))
                    self.logger.log_json("validator", "result", asdict(result))
                return result
            except Exception as e:
                if self.logger:
                    self.logger.log_text("validator", "pydantic_parse_error", str(e))
                # Fallback to JSON parsing
                pass

        # Fallback to JSON parsing
        data = extract_json(raw)

        if self.logger:
            self.logger.log_text("validator", "system_prompt", system_prompt)
            self.logger.log_text("validator", "user_prompt", user_prompt)
            self.logger.log_text("validator", "raw_response", raw)
            self.logger.log_json("validator", "parsed_json", data)

        issues = [
            ValidatorIssue(
                clause=item["clause"],
                problem=item["problem"],
                evidence=item["evidence"],
                required_fix=item["required_fix"],
                severity=item["severity"],
            )
            for item in data.get("issues", [])
        ]

        result =  ValidatorOutput(
            verdict=data.get("verdict", "needs_patch"),
            summary=data.get("summary", ""),
            severity=data.get("severity", "medium"),
            validated_parts=data.get("validated_parts", []),
            editable_parts=data.get("editable_parts", []),
            forbidden_changes=data.get("forbidden_changes", []),
            issues=issues,
            confidence=float(data.get("confidence", 0.0)),
        )
        if self.logger:
            self.logger.log_json("validator", "result", asdict(result))
        return result

class SQLPatcherAgent:
    def __init__(self, llm: LLMClient, logger: AgentLogger | None = None):
        self.llm = llm
        self.logger = logger

    def run(
        self,
        user_query: str,
        current_sql: str,
        validator_output: ValidatorOutput,
        selected_table_docs_text: str,
        dialect: str,
        business_background: str,
    ) -> PatcherOutput:
        system_prompt = PromptFactory.patcher_system_prompt()
        user_prompt = PromptFactory.patcher_user_prompt(
            user_query=user_query,
            current_sql=current_sql,
            validator_output=validator_output,
            selected_table_docs_text=selected_table_docs_text,
            dialect=dialect,
            business_background=business_background,
        )
        raw = self.llm.complete(system_prompt, user_prompt)

        # Use Pydantic parser if available
        if USE_PYDANTIC:
            try:
                result_pydantic = parse_with_pydantic(raw, PydanticPatcherOutput)
                # Convert to dataclass for backward compatibility
                result = PatcherOutput(
                    patched_sql=result_pydantic.patched_sql,
                    changed_parts=result_pydantic.changed_parts,
                    unchanged_parts=result_pydantic.unchanged_parts,
                    change_log=result_pydantic.change_log,
                )
                if self.logger:
                    self.logger.log_text("patcher", "system_prompt", system_prompt)
                    self.logger.log_text("patcher", "user_prompt", user_prompt)
                    self.logger.log_text("patcher", "raw_response", raw)
                    self.logger.log_json("patcher", "parsed_json", model_to_dict(result_pydantic))
                    self.logger.log_json("patcher", "result", asdict(result))
                return result
            except Exception as e:
                if self.logger:
                    self.logger.log_text("patcher", "pydantic_parse_error", str(e))
                # Fallback to JSON parsing
                pass

        # Fallback to JSON parsing
        data = extract_json(raw)

        if self.logger:
            self.logger.log_text("patcher", "system_prompt", system_prompt)
            self.logger.log_text("patcher", "user_prompt", user_prompt)
            self.logger.log_text("patcher", "raw_response", raw)
            self.logger.log_json("patcher", "parsed_json", data)

        result = PatcherOutput(
            patched_sql=data.get("patched_sql", "").strip(),
            changed_parts=data.get("changed_parts", []),
            unchanged_parts=data.get("unchanged_parts", []),
            change_log=data.get("change_log", []),
        )
        if self.logger:
            self.logger.log_json("patcher", "result", asdict(result))
        return result


# =========================================================
# 8. 정적 검사기
# =========================================================

class StaticSQLChecker:
    """
    실제 운영에서는 sqlglot, sqlfluff, DB parser, dry-run 등을 붙이면 좋습니다.
    여기서는 간단 골격만 제공합니다.
    """

    def __init__(
        self, known_tables: List[str],
        known_columns_by_table: Dict[str, List[str]],
        logger: AgentLogger | None = None
    ):
        self.known_tables = set(known_tables)
        self.known_columns_by_table = known_columns_by_table
        self.logger = logger

    def check(self, sql: str) -> StaticCheckResult:
        errors: List[str] = []
        warnings: List[str] = []

        if not sql.strip():
            return StaticCheckResult(
                passed=False,
                syntax_error_count=1,
                schema_error_count=0,
                errors=["빈 SQL입니다."],
            )

        # 아주 약한 예시 체크
        if sql.count("(") != sql.count(")"):
            errors.append("괄호 개수가 맞지 않습니다.")

        # select / from 존재 여부
        lower = sql.lower()
        if "select" not in lower or "from" not in lower:
            errors.append("SELECT 또는 FROM이 없습니다.")


        return StaticCheckResult(
            passed=len(errors) == 0,
            syntax_error_count=len(errors),
            schema_error_count=0,
            warnings=warnings,
            errors=errors,
        )


# =========================================================
# 9. Acceptance Gate
# =========================================================

class SQLAcceptanceGate:
    def __init__(self, logger: AgentLogger | None = None,):
        self.logger = logger

    def score(
        self,
        static_result: StaticCheckResult,
        validation_result: ValidatorOutput,
        patcher_output: Optional[PatcherOutput] = None,
    ) -> float:
        score = 100.0

        score -= 20.0 * static_result.syntax_error_count
        score -= 15.0 * static_result.schema_error_count

        high_count = sum(1 for i in validation_result.issues if i.severity == "high")
        medium_count = sum(1 for i in validation_result.issues if i.severity == "medium")
        low_count = sum(1 for i in validation_result.issues if i.severity == "low")

        score -= 20.0 * high_count
        score -= 10.0 * medium_count
        score -= 5.0 * low_count

        if validation_result.verdict == "accept":
            score += 10.0

        if patcher_output:
            # 과도한 재작성 방지용 약한 패널티
            if len(patcher_output.changed_parts) > 4:
                score -= 10.0

        return score

    def decide(
        self,
        before_static: StaticCheckResult,
        before_validation: ValidatorOutput,
        after_static: StaticCheckResult,
        after_validation: ValidatorOutput,
        patcher_output: PatcherOutput,
    ) -> AcceptanceDecision:
        score_before = self.score(before_static, before_validation)
        score_after = self.score(after_static, after_validation, patcher_output)

        accepted = (
            after_static.passed
            and score_after >= score_before
            and after_validation.verdict in {"accept", "needs_patch"}
        )

        if accepted:
            reason = "후보 SQL이 정적 검사와 의미 검증에서 기존보다 같거나 더 우수합니다."
        else:
            reason = "후보 SQL이 기존 SQL보다 명확히 우수하지 않거나 정적 검사를 통과하지 못했습니다."

        return AcceptanceDecision(
            accepted=accepted,
            reason=reason,
            score_before=score_before,
            score_after=score_after,
        )


# =========================================================
# 10. 전체 파이프라인
# =========================================================

class SQLAgentPipeline:
    def __init__(
        self,
        llm: LLMClient,
        selector_table_repo: TableDocRepository,
        table_repo: TableDocRepository,
        dialect: str = "postgres",
        business_background: str = "",
        max_iterations: int = 3,
        logger: AgentLogger | None = None,
    ):
        self.llm = llm
        self.selector_table_repo = selector_table_repo
        self.table_repo = table_repo
        self.dialect = dialect
        self.business_background = business_background
        self.max_iterations = max_iterations
        self.logger = logger

        self.selector_agent = IntentTableSelectorAgent(llm,logger=logger)
        self.generator_agent = SQLGeneratorAgent(llm,logger=logger)
        self.validator_agent = SQLValidatorAgent(llm,logger=logger)
        self.patcher_agent = SQLPatcherAgent(llm,logger=logger)

        known_tables = list(table_repo.docs.keys())
        known_columns_by_table = {
            name: self._extract_column_names(doc.column_info)
            for name, doc in table_repo.docs.items()
        }
        self.static_checker = StaticSQLChecker(
            known_tables=known_tables,
            known_columns_by_table=known_columns_by_table,
            logger=logger,
        )
        self.acceptance_gate = SQLAcceptanceGate(logger=logger)

    def run(self, user_query: str) -> PipelineResult:
        selector_all_docs_text = self.selector_table_repo.all_docs_text()
        all_docs_text = self.table_repo.all_docs_text()
        print(user_query)
        if self.logger:
            self.logger.log_text("pipeline", "user_query", user_query)

        selector_output = self.selector_agent.run(
            user_query=user_query,
            all_table_docs_text=selector_all_docs_text,
            business_background=self.business_background,
        )

        selected_table_names = [t.table_name for t in selector_output.selected_tables]
        selected_table_docs_text = self.table_repo.subset_text(selected_table_names)

        initial_sql = self.generator_agent.run(
            user_query=user_query,
            selector_output=selector_output,
            selected_table_docs_text=selected_table_docs_text,
            dialect=self.dialect,
            business_background=self.business_background,
        )

        if self.logger:
            self.logger.log_text("pipeline", "initial_sql", initial_sql)

        current_sql = initial_sql
        accepted_history: List[Dict[str, Any]] = []
        rejected_history: List[Dict[str, Any]] = []
        termination_reason = "max_iterations 도달"

        for iteration in range(self.max_iterations):
            current_static = self.static_checker.check(current_sql)
            current_validation = self.validator_agent.run(
                user_query=user_query,
                current_sql=current_sql,
                selector_output=selector_output,
                selected_table_docs_text=selected_table_docs_text,
                dialect=self.dialect,
                business_background=self.business_background,
            )

            if self.logger:
                self.logger.log_text("pipeline", f"iteration_{iteration+1}_current_sql", current_sql)
                self.logger.log_json("pipeline", f"iteration_{iteration+1}_current_validation", asdict(current_validation))

            if current_static.passed and current_validation.verdict == "accept":
                termination_reason = "validator가 현재 SQL을 accept"
                break

            if current_validation.verdict == "reject":
                termination_reason = "validator가 현재 SQL을 reject"
                break

            patch_output = self.patcher_agent.run(
                user_query=user_query,
                current_sql=current_sql,
                validator_output=current_validation,
                selected_table_docs_text=selected_table_docs_text,
                dialect=self.dialect,
                business_background=self.business_background,
            )

            candidate_sql = patch_output.patched_sql.strip()
            candidate_static = self.static_checker.check(candidate_sql)
            candidate_validation = self.validator_agent.run(
                user_query=user_query,
                current_sql=candidate_sql,
                selector_output=selector_output,
                selected_table_docs_text=selected_table_docs_text,
                dialect=self.dialect,
                business_background=self.business_background,
            )

            decision = self.acceptance_gate.decide(
                before_static=current_static,
                before_validation=current_validation,
                after_static=candidate_static,
                after_validation=candidate_validation,
                patcher_output=patch_output,

            )

            if self.logger:
                self.logger.log_text("pipeline", f"iteration_{iteration+1}_candidate_sql", candidate_sql)
                self.logger.log_json("pipeline", f"iteration_{iteration+1}_candidate_validation", asdict(candidate_validation))
                self.logger.log_json("pipeline", f"iteration_{iteration+1}_decision", asdict(decision))

            history_item = {
                "iteration": iteration + 1,
                "candidate_sql": candidate_sql,
                "decision": asdict(decision),
                "patch": asdict(patch_output),
                "candidate_validation": asdict(candidate_validation),
            }
            print(history_item)
            if decision.accepted:
                accepted_history.append(history_item)
                current_sql = candidate_sql

                if candidate_static.passed and candidate_validation.verdict == "accept":
                    termination_reason = "patch 후 SQL이 accept"
                    break
            else:
                rejected_history.append(history_item)

        self.logger.log_text("pipeline", f"final_sql", current_sql)
        self.logger.log_json("pipeline", f"accepted_history", accepted_history)

        return PipelineResult(
            user_query=user_query,
            selected_tables=selected_table_names,
            selector_output=selector_output,
            initial_sql=initial_sql,
            final_sql=current_sql,
            iterations=len(accepted_history) + len(rejected_history),
            accepted_history=accepted_history,
            rejected_history=rejected_history,
            termination_reason=termination_reason,
        )

    @staticmethod
    def _extract_column_names(column_info_text: str) -> List[str]:
        cols = []
        for line in column_info_text.splitlines():
            line = line.strip()
            if not line:
                continue

            # 예: "a: 설명", "- a: 설명", "* a: 설명"
            m = re.match(r"^[-*]?\s*([A-Za-z0-9_]+)\s*[:\-]", line)
            if m:
                cols.append(m.group(1))
        return cols
