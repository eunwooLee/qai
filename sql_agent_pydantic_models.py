"""
SQL Agent Pydantic Models for LangGraph Integration
This module provides Pydantic models for structured output parsing
to replace JSON-based parsing and reduce decode errors.
"""

from typing import List, Dict, Any, Optional, Literal, Union
from pydantic import BaseModel, Field, field_validator


# =========================================================
# 0. Keyword Collector Output Models
# =========================================================

class KeywordCollectorOutput(BaseModel):
    """Model for keyword collector agent output."""
    keyword: Dict[str, Union[List[str], str]] = Field(
        default_factory=dict,
        description="Extracted keywords from the question"
    )
    group_by: List[str] = Field(
        default_factory=list,
        description="Columns to group by"
    )
    want_to_know: List[str] = Field(
        default_factory=list,
        description="Business Data themes the user wants to know"
    )
    intent_type: Literal['lookup', 'aggregation', 'comparison', 'latest_status', 'trend', 'anomaly_check', 'unknown'] = Field(
        default="unknown",
        description="Intent logic type of the question to obtain proper answer by data from SQL"
    )
    # REMOVED: keyword_probability - Only used for internal confidence calculation, not by downstream components


# =========================================================
# 1. Selector Output Models
# =========================================================

class SelectedTable(BaseModel):
    """Model for a selected table with metadata."""
    table_name: str = Field(description="Name of the selected table")
    reason: str = Field(description="Reason for selecting this table")
    important_columns: List[str] = Field(default_factory=list, description="Important columns for this query")
    important_rules: List[str] = Field(default_factory=list, description="Important rules to follow")


class JoinPlan(BaseModel):
    """Model for a join plan between tables."""
    left_table: str = Field(description="Left table in the join")
    right_table: str = Field(description="Right table in the join")
    join_keys: List[str] = Field(default_factory=list, description="Keys used for joining")
    reason: str = Field(description="Reason for this join")


class SelectorOutput(BaseModel):
    """Model for selector agent output."""
    selected_tables: List[SelectedTable] = Field(default_factory=list, description="List of selected tables")
    required_operations: List[str] = Field(default_factory=list, description="Required operations (e.g., 'aggregation', 'filter')")
    join_plan: List[Dict[str, Any]] = Field(default_factory=list, description="Plan for joining tables")
    filters: List[str] = Field(default_factory=list, description="Filters to apply")
    critical_rules: List[str] = Field(default_factory=list, description="Critical rules that must be followed")
    # REMOVED: task_type - Redundant with intent_type and required_operations
    # REMOVED: ambiguities - Only for debugging


# =========================================================
# 1.5. Table Validator Output Models
# =========================================================

class QuestionComponent(BaseModel):
    """Model for a single component of the question breakdown."""
    component: str = Field(description="The question component (e.g., 'get lot information', 'filter by date')")
    required_columns: List[str] = Field(default_factory=list, description="Columns needed for this component")
    matched_tables: List[str] = Field(default_factory=list, description="Tables that have these columns")
    is_matched: bool = Field(description="Whether this component is fully matched")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Confidence score for this component match")


class TableValidatorOutput(BaseModel):
    """Model for table validator agent output."""
    is_sufficient: bool = Field(description="Whether the selected tables are sufficient to answer the question")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Confidence score in the sufficiency assessment")
    missing_tables: List[str] = Field(default_factory=list, description="List of tables that might be needed if not sufficient")
    reduced_tables: List[str] = Field(default_factory=list, description="Suggested reduced tables if overly sufficient, required to select tables among given selected tables. required to have less element than given selected tables. If properly selected, return []")
    can_answer_with_current: bool = Field(description="Whether the question can be answered with current tables (even if not optimal)")
    question_breakdown: List[QuestionComponent] = Field(default_factory=list, description="Breakdown of question into components with matching details")
    overall_match_summary: str = Field(description="Summary of which components are matched and which are not")
    reasoning: str = Field(default="", description="Reasoning for the sufficiency assessment")
    # REMOVED: reasoning - Only for debugging (kept for backward compatibility, will be removed in future)
    # REMOVED: question_breakdown - Only for debugging (HIGH RISK - verify no usage first, kept for now)
    # REMOVED: overall_match_summary - Only for debugging (kept for backward compatibility, will be removed in future)


# =========================================================
# 2. Column Selector Output Models
# =========================================================

class TableColumnCategories(BaseModel):
    """Model for column categories for a specific table."""
    select: List[str] = Field(default_factory=list, description="Columns to use in SELECT clause")
    where: List[str] = Field(default_factory=list, description="Columns to use in WHERE clause")
    join: List[str] = Field(default_factory=list, description="Columns to use in JOIN conditions")


class ColumnSelectorOutput(BaseModel):
    """Model for column selector agent output."""
    column_selections: Dict[str, TableColumnCategories] = Field(
        default_factory=dict,
        description="Dictionary mapping table names to column categories (select, where, join)"
    )
    transformations: List[str] = Field(default_factory=list, description="List of column transformations applied")
    # REMOVED: reasoning - Only for debugging


# =========================================================
# 3. Validator Output Models
# =========================================================

class ValidatorIssue(BaseModel):
    """Model for a validator issue."""
    clause: str = Field(description="SQL clause where the issue occurs")
    problem: str = Field(description="Description of the problem")
    evidence: str = Field(description="Evidence of the problem")
    required_fix: str = Field(description="Required fix for the problem")
    severity: Literal['critical', 'high', 'medium', 'low'] = Field(description="Severity level: 'critical', 'high', 'medium', or 'low'")


class ValidatorOutput(BaseModel):
    """Model for validator agent output."""
    verdict: Literal['accept', 'needs_patch', 'reject'] = Field(
        description="Verdict indicating the validation result. 'accept' = SQL is correct and ready to execute, 'needs_patch' = SQL has issues that need fixing, 'reject' = SQL is fundamentally wrong and needs complete rewrite"
    )
    severity: Literal['critical', 'high', 'medium', 'low'] = Field(description="Overall severity: 'critical', 'high', 'medium', or 'low'")
    validated_parts: List[str] = Field(default_factory=list, description="Parts that are validated as correct")
    editable_parts: List[str] = Field(default_factory=list, description="Parts that can be edited")
    forbidden_changes: List[str] = Field(default_factory=list, description="Changes that are forbidden")
    issues: List[ValidatorIssue] = Field(default_factory=list, description="List of issues found")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Confidence score")
    # REMOVED: summary - Redundant with issues list


# =========================================================
# 4. Patcher Output Models
# =========================================================

class PatcherOutput(BaseModel):
    """Model for patcher agent output."""
    patched_sql: str = Field(description="The patched SQL query")
    changed_parts: List[str] = Field(default_factory=list, description="Parts that were changed")
    unchanged_parts: List[str] = Field(default_factory=list, description="Parts that remained unchanged")
    change_log: List[str] = Field(default_factory=list, description="Log of changes made")


# =========================================================
# 5. Result Evaluator Output Models
# =========================================================

class ConcluderInstructions(BaseModel):
    """Model for concluder instructions."""
    must_mention: List[str] = Field(default_factory=list, description="Points that must be mentioned")
    caveats: List[str] = Field(default_factory=list, description="Caveats to mention")
    focus_columns: List[str] = Field(default_factory=list, description="Columns to focus on")
    avoid_claims: List[str] = Field(default_factory=list, description="Claims to avoid")


class ResultEvaluation(BaseModel):
    """Model for result evaluator output."""
    status: Literal['success', 'uncertain', 'fail'] = Field(description="Status: 'success', 'uncertain', or 'fail'")
    route: Literal['concluder', 'stop', 'selector', 'generator', 'validator', 'patcher'] = Field(description="Next route: 'concluder', 'stop', 'selector', 'generator', 'validator', or 'patcher'")
    failure_type: str = Field(default="none", description="Type of failure if any")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Confidence score")
    is_answerable: bool = Field(default=True, description="Whether the question is answerable")
    does_result_match_question: bool = Field(default=True, description="Whether the result matches the question")
    issues: List[Dict[str, Any]] = Field(default_factory=list, description="List of issues")
    retry_instruction: str = Field(default="", description="Instruction for retry")
    concluder_instructions: ConcluderInstructions = Field(default_factory=ConcluderInstructions, description="Instructions for concluder")
    # REMOVED: recommended_action - Redundant with route


# =========================================================
# 6. Concluder Output Models
# =========================================================

class ConcluderOutput(BaseModel):
    """Model for concluder agent output."""
    title: str = Field(description="Title of the answer")
    summary: str = Field(description="Summary of the answer")
    answer: str = Field(description="Detailed answer to the question")
    sql_query: str = Field(description="SQL query that was executed")
    data_summary: str = Field(default="", description="Summary of the data returned")
    caveats: List[str] = Field(default_factory=list, description="Caveats or limitations")
    keywords: Dict[str, Union[List[str], str]] = Field(default_factory=dict, description="Extracted keywords")


# =========================================================
# 6. Helper Functions for Pydantic Parsing
# =========================================================

def parse_with_pydantic(text: str, model_class: type[BaseModel]) -> BaseModel:
    """
    Parse text using Pydantic model with fallback to JSON extraction.

    Args:
        text: Raw text from LLM response
        model_class: Pydantic model class to parse into

    Returns:
        Parsed Pydantic model instance

    Raises:
        ValueError: If parsing fails
    """
    import json
    import re

    text = text.strip()

    # Try direct JSON parsing first
    try:
        data = json.loads(text)
        return model_class.model_validate(data)
    except json.JSONDecodeError:
        pass

    # Try to extract JSON from text
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            return model_class.model_validate(data)
        except (json.JSONDecodeError, ValueError) as e:
            raise ValueError(f"Failed to parse JSON and validate with {model_class.__name__}: {e}")

    raise ValueError(f"Could not extract valid JSON from text for {model_class.__name__}")


def model_to_dict(model: BaseModel) -> Dict[str, Any]:
    """
    Convert Pydantic model to dictionary.

    Args:
        model: Pydantic model instance

    Returns:
        Dictionary representation

    with_structured_output 은 항상 모델 인스턴스를 주지는 않는다:
      · 스키마를 채우지 못하면 **None** 을 돌려줄 수 있다 → .model_dump() 가 터져
        "'NoneType' object has no attribute 'model_dump'" 만 남는다. 무엇이 잘못됐는지
        (LLM 이 빈 답을 줬다는 사실이) 그 메시지에는 없다.
      · method 에 따라 **dict** 로 올 수도 있다 → 그때도 터진다.
    두 경우를 여기서 말이 되는 메시지로 바꾼다. 노드마다 같은 방어를 흩어 놓지 않는다.
    """
    if model is None:
        raise ValueError(
            "구조화 출력이 비어 있다 — LLM 이 스키마를 채우지 못했다"
            "(응답이 비었거나 스키마를 거절당했을 수 있다)"
        )
    if isinstance(model, dict):
        return model
    if not hasattr(model, "model_dump"):
        raise ValueError(
            f"구조화 출력이 모델 인스턴스가 아니다: {type(model).__name__}"
        )
    return model.model_dump()


# =========================================================
# 7. Gotchas Update Models
# =========================================================

class GotchasUpdate(BaseModel):
    """Model for gotchas update output."""
    should_update: bool = Field(
        description="Whether to update gotchas file (true if new pattern found)"
    )
    category: str = Field(
        description="Category of the error pattern"
    )
    title: str = Field(
        description="Title of the error pattern"
    )
    content: str = Field(
        description="Full gotchas entry content in markdown format"
    )
    reason: str = Field(
        description="Reason for this update (or why not updating)"
    )
    is_duplicate: bool = Field(
        description="Whether this pattern already exists in gotchas"
    )
    error_hash: str = Field(
        description="Hash of the error pattern for deduplication"
    )


class GotchasCompactize(BaseModel):
    """Model for gotchas compactize output."""
    should_compactize: bool = Field(
        description="Whether to compactize gotchas file"
    )
    compactized_content: str = Field(
        description="Compactized gotchas content"
    )
    removed_count: int = Field(
        description="Number of removed entries"
    )
    merged_count: int = Field(
        description="Number of merged entries"
    )
    archived_count: int = Field(
        description="Number of archived entries"
    )
    reason: str = Field(
        description="Reason for compactization (or why not)"
    )
