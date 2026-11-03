"""
CPK/PPK Calculation Module for FAB Data
Calculates CPK and PPK metrics from fab_f_fab_tracking data
"""

import json
from qai_utils.common import _to_tabs, fmt_float, save_result_async, _tabs_sample
from qai_utils.sql_conditions import generate_like_or_condition
from qai_utils.line_converter import infer_line_id_from_process_prefix
import pandas as pd
from typing import Optional, List, Annotated
import re
from pydantic import BaseModel, Field
from bigdataquery_func import bdq_getData
import sys

from ..._common import finish_tool_execution, prepare_source_data
from .... import _cancel

# ------------------------------------------------------------------------
# Tool Metadata
# ------------------------------------------------------------------------

TOOL_NAME = "quality_metro_extract_cpk_ppk"
TOOL_DISPLAY_NAME = "CPK,PPK"
TOOL_DESCRIPTION = (
    "FAB 데이터를 추출하고, 추출된 데이터에서 CPK/PPK 지표를 계산하여 반환합니다."
    "조회 조건에 기준정보를 제공하면 내부 TOOL에서 데이터 추출 - 계산 작업까지 진행합니다."
    "이 함수는 fab.f_fab_wf_met 테이블에서 데이터를 조회하여, "
    "지정된 기간 동안의 CPK(단기공정능력지수)와 PPK(장기공정능력지수)를 계산합니다."
    ""
)

def preprocess_item_a(item_id: str) -> str:
    """
    Preprocess item_id to create item_a according to the rules:
    a) item_id starts with CD: If number after CD >= 150, subtract 150
    b) item_id contains TEG: Remove trailing _EG
    c) item_id contains _L[0-9]: Remove trailing _EG
    d) Otherwise: Keep item_id as is

    Args:
        item_id: Original item_id string

    Returns:
        Processed item_a string
    """
    if pd.isna(item_id):
        return item_id

    item_id = str(item_id)

    # a) item_id starts with CD
    if item_id.startswith('CD'):
        # Extract number after CD
        match = re.match(r'CD(\d+)', item_id)
        if match:
            num = int(match.group(1))
            if num >= 150:
                # Subtract 150 and reconstruct
                new_num = num - 150
                # Replace the number in the string
                item_id = re.sub(r'CD\d+', f'CD{new_num}', item_id)

    # b) item_id contains TEG - remove trailing _EG
    if '_TEG' in item_id and item_id.endswith('_EG'):
        item_id = item_id[:-3]

    # c) item_id contains _L[0-9] - remove trailing _EG
    elif re.search(r'_L\d+', item_id) and item_id.endswith('_EG'):
        item_id = item_id[:-3]

    # d) Otherwise keep as is
    return item_id


def main_to_edge_item_id(item_id: str) -> str:
    """
    Convert main item_id to edge item_id (reverse of preprocess_item_a).
    Rules:
    a) item_id starts with CD: Add 150 to the number
    b) item_id contains TEG: Add trailing _EG
    c) item_id contains _L[0-9]: Add trailing _EG
    d) Otherwise: Keep item_id as is

    Args:
        item_id: Main item_id string

    Returns:
        Edge item_id string
    """
    if pd.isna(item_id):
        return item_id

    item_id = str(item_id)

    # a) item_id starts with CD - add 150 to the number
    if item_id.startswith('CD'):
        # Extract number after CD
        match = re.match(r'CD(\d+)', item_id)
        if match:
            num = int(match.group(1))
            # Add 150 and reconstruct
            new_num = num + 150
            # Replace the number in the string
            item_id = re.sub(r'CD\d+', f'CD{new_num}', item_id)

    # b) item_id contains _TEG - add trailing _EG
    if '_TEG' in item_id:
        item_id = item_id + '_EG'

    # c) item_id contains _L[0-9] - add trailing _EG
    elif re.search(r'_L\d+', item_id):
        item_id = item_id + '_EG'

    # d) Otherwise keep as is
    return item_id


def filter_outliers_iqr(df: pd.DataFrame, value_col: str = 'fab_value',
                        group_cols: list = None) -> pd.DataFrame:
    """
    Filter outliers using IQR method (3*IQR bounds) per group

    Args:
        df: Input dataframe
        value_col: Column name for values to filter
        group_cols: List of column names for grouping

    Returns:
        Filtered dataframe
    """

    if group_cols is None:
        group_cols = ['line_id', 'process_id', 'step_seq', 'item_a']

    # 빈 프레임에 groupby().apply() 를 걸면 컬럼 없는 결과가 나와 호출부가 깨진다.
    # (예: SITE 행이 하나도 없는 조회)
    if df.empty:
        return df

    def filter_group(group):
        q1 = group[value_col].quantile(0.25)
        q3 = group[value_col].quantile(0.75)
        iqr = q3 - q1

        lower_bound = q1 - 3 * iqr
        upper_bound = q3 + 3 * iqr

        return group[(group[value_col] >= lower_bound) &
                    (group[value_col] <= upper_bound)]

    # Apply filtering per group
    filtered = df.groupby(group_cols, group_keys=False).apply(filter_group)

    return filtered

def count_process_per_group(
    df: pd.DataFrame,
    group_cols_pp: list[str] | None = None,
    label: str = 'n_wafers_by_process_id',
) -> pd.DataFrame:
    """
    Group by group_cols_pp, then aggregate process_id counts into a
    dictionary column `n_wafer_by_process_id`.

    Parameters
    ----------
    df : pd.DataFrame
        Input dataframe containing at least `process_id` and the
        group_cols_pp columns.
    group_cols_pp : list[str] | None
        Columns to group by (excluding process_id).
        If None, all columns except `process_id` are used.

    Returns
    -------
    pd.DataFrame
        Flat DataFrame with group_cols_pp as regular columns and a
        `n_wafer_by_process_id` column containing
        {process_id: row_count, ...}.
    """

    # All table columns
    group_cols = [
        "line_id",
        "process_id",
        "process_group_name",
        "step_seq",
        "item_a",
    ]

    # Default: all columns except process_id
    if group_cols_pp is None:
        group_cols_pp = [col for col in group_cols if col != "process_id"]

    # Keep only columns that actually exist in the dataframe
    group_cols_pp = [col for col in group_cols_pp if col in df.columns]

    # Group by group_cols_pp + process_id, count rows
    counts = df.groupby(group_cols_pp + ["process_id"]).size().reset_index(name="_cnt")

    # Aggregate into a dictionary per group
    def _to_dict(group):
        return dict(zip(group["process_id"], group["_cnt"]))

    result = counts.groupby(group_cols_pp).apply(_to_dict, include_groups=False).reset_index(name=label)
    result[label] = result[label].astype(str)
    return result


def calculate_cpk_ppk(df: pd.DataFrame, from_date: str, to_date: str, group_cols: list[str] = ['line_id','process_id','step_seq','item_a'], include_edge: bool = True) -> pd.DataFrame:
    """
    Calculate CPK and PPK metrics from fab_f_fab_tracking data

    Args:
        df: Input dataframe with columns: line_id, step_seq, item_id, process_id,
            subitem_id, data_class_type, fab_value, spec_high, spec_low, tkout_time
        from_date: Start date for filtering (YYYY-MM-DD format)
        to_date: End date for filtering (YYYY-MM-DD format)
        group_cols: Distinct unit for calculating cpk/ppk
        include_edge: If True, include edge items in calculation

    Returns:
        Dataframe with CPK/PPK results per group
    """

    # Convert date columns
    df['tkout_time'] = pd.to_datetime(df['tkout_time'])
    from_date_dt = pd.to_datetime(from_date)
    to_date_dt = pd.to_datetime(to_date)

    # Filter by date range
    df = df[(df['tkout_time'] >= from_date_dt) &
            (df['tkout_time'] <= to_date_dt)].sort_values('tkout_time',ascending=True).copy()

    # 0) Preprocess item_a
    df['item_a'] = df['item_id'].apply(preprocess_item_a)

    # 1) Define group columns based on split parameter
    # if split:
    #     group_cols = ['line_id', 'step_seq', 'item_a', 'process_id']
    # else:
    #     group_cols = ['step_seq', 'item_a']

    # 4) Filter outliers for SITE data
    site_data = df[df['data_class_type'] == 'SITE'].copy()
    site_filtered = filter_outliers_iqr(site_data, group_cols=group_cols)

    # 5) CPK sigma: average of fab_value where subitem_id='STD' (per group)
    std_data = df[df['subitem_id'] == 'STD'].copy()
    # if split:
    #     cpk_sigma = std_data.groupby(group_cols)['fab_value'].mean().reset_index()
    # else:
    #     # When split=False, aggregate CPK sigma across all line_id and process_id
    #     cpk_sigma = std_data.groupby(['step_seq', 'item_a'])['fab_value'].mean().reset_index()
    #     cpk_sigma.columns = ['step_seq', 'item_a', 'cpk_sigma']
    cpk_sigma = std_data.groupby(group_cols)['fab_value'].mean().reset_index()
    cpk_sigma.columns = group_cols + ['cpk_sigma']

    # 6) PPK sigma: standard deviation of fab_value where data_class_type='SITE' (after outlier filtering)
    ppk_sigma = site_filtered.groupby(group_cols)['fab_value'].std().reset_index()
    ppk_sigma.columns = group_cols + ['ppk_sigma']

    # 7) Average: mean of fab_value where data_class_type='SITE' (after outlier filtering)
    avg_data = site_filtered.groupby(group_cols).agg({
        'fab_value': 'mean',
        'spec_high': 'last',
        'spec_low': 'last'
    }).reset_index()
    avg_data.columns = group_cols + ['avg_value', 'spec_high', 'spec_low']

    # Merge all data
    result = avg_data.merge(cpk_sigma, on=group_cols, how='left')
    result = result.merge(ppk_sigma, on=group_cols, how='left')

    def _derive_numerator(row):
        # pd.isna 를 쓴다. `is None` 은 pandas 의 결측(NaN)에 걸리지 않고
        # `NaN <= 1e-8` 도 False 라, 편측 규격이 두 분기를 다 비껴가 else 로
        # 떨어졌다 → min(NaN - avg, ...) = NaN → cpk/ppk 가 조용히 결측이 됐다.
        if pd.isna(row['spec_high']) or (row['spec_high'] <= 1e-8):
            numerator = row['avg_value'] - row['spec_low']
        elif pd.isna(row['spec_low']):
            numerator = row['spec_high'] - row['avg_value']
        else:
            numerator = min(row['spec_high'] - row['avg_value'],
                            row['avg_value'] - row['spec_low'])
        return numerator

    # Calculate CPK: min((spec_high-avg),(avg-spec_low))/(3*sigma)
    def calculate_cpk(row):
        if pd.isna(row['cpk_sigma']) or row['cpk_sigma'] == 0:
            return None
        numerator = _derive_numerator(row)
        return numerator / (3 * row['cpk_sigma'])

    # Calculate PPK: min((spec_high-avg),(avg-spec_low))/(3*sigma)
    def calculate_ppk(row):
        if pd.isna(row['ppk_sigma']) or row['ppk_sigma'] == 0:
            return None
        numerator = _derive_numerator(row)
        return numerator / (3 * row['ppk_sigma'])

    result['cpk'] = result.apply(calculate_cpk, axis=1)
    result['ppk'] = result.apply(calculate_ppk, axis=1)


    # Calculate N_WAFERS: count of SUBITEM_ID='AVG' data after outlier filtering
    avg_data_count = df[df['subitem_id'] == 'AVG'].copy()
    # avg_data_count = filter_outliers_iqr(avg_data_count, group_cols=group_cols)
    n_wafers = avg_data_count.groupby(group_cols).size().reset_index(name='n_wafers')
    result = result.merge(n_wafers, on=group_cols, how='left')

    n_wafers_after_outlier = site_filtered.loc[:,group_cols+['lot_id','wafer_id','tkout_time']].drop_duplicates().groupby(
        group_cols).size().reset_index(name='n_wafers_after_outlier')
    result = result.merge(n_wafers_after_outlier, on=group_cols, how='left')

    group_cols_pp = [i for i in group_cols if i!='process_id']
    n_wafers_by_process_id = count_process_per_group(avg_data_count, group_cols_pp, label='n_wafers_by_process_id')
    result = result.merge(n_wafers_by_process_id, on=group_cols_pp, how='left')

    # Calculate N_POINTS: count of DATA_CLASS_TYPE='SITE' data after outlier filtering
    n_points = site_data.groupby(group_cols).size().reset_index(name='n_points')
    result = result.merge(n_points, on=group_cols, how='left')

    n_points_after_outlier = site_filtered.groupby(group_cols).size().reset_index(name='n_points_after_outlier')
    result = result.merge(n_points_after_outlier, on=group_cols, how='left')

    n_points_by_process_id = count_process_per_group(site_filtered, group_cols_pp, label='n_points_by_process_id_after_outlier')
    result = result.merge(n_points_by_process_id, on=group_cols_pp, how='left')

    # Add INCLUDE_EDGE column
    result['include_edge'] = 'Y' if include_edge else 'N'

    # Add date columns
    result['from_date'] = from_date
    result['to_date'] = to_date

    # Reorder columns
    result = result[group_cols + ['avg_value', 'spec_high', 'spec_low',
                                   'cpk_sigma', 'ppk_sigma', 'cpk', 'ppk',
                                   'n_wafers', 'n_wafers_after_outlier', 'n_wafers_by_process_id',
                                   'n_points', 'n_points_after_outlier', 'n_points_by_process_id_after_outlier',
                                   'include_edge',
                                   'from_date', 'to_date']]

    # Create metadata table for filtering raw_data
    # Get unique combinations of filter conditions from the data
    metadata_cols = []
    if 'line_id' in group_cols:
        metadata_cols.append('line_id')
    if 'step_seq' in group_cols:
        metadata_cols.append('step_seq')
    if 'item_a' in group_cols:
        metadata_cols.append('item_a')
    if 'process_id' in group_cols:
        metadata_cols.append('process_id')
    if 'process_group_name' in group_cols:
        metadata_cols.append('process_group_name')

    # Create metadata table with unique combinations
    if metadata_cols:
        metadata = df[metadata_cols].drop_duplicates()
        # Inner join raw_data with metadata to filter
        raw_data = df.merge(metadata, on=metadata_cols, how='inner')
    else:
        raw_data = df.copy()

    return result, raw_data


# ----------------------------------------------------------------------
# Tool Calling Support for LangGraph Agent
# ----------------------------------------------------------------------

class CpkPpkArgs(BaseModel):
    step_seq: Optional[List[str]] = Field(None, description="필터링할 스텝 시퀀스(=STEP_SEQ, STEP, 스텝)")
    item_id: Optional[List[str]] = Field(None, description="필터링할 아이템 ID")
    line_ids: Optional[List[str]] = Field(
        None,
        description="필터링할 라인 ID(LINE_ID) 리스트 "
    )
    process_group_names: Optional[List[str]] = Field(None, description="필터링할 공정")
    process_ids: Optional[List[str]] = Field(None, description="필터링할 공법 리스트.")
    from_date: Optional[str] = Field(None, description="CPK/PPK 계산 시작 날짜 ")
    to_date: Optional[str] = Field(None, description="CPK/PPK 계산 종료 날짜 ")
    include_edge: bool = Field(True, description="EDGE ITEM을 MAIN ITEM과 함께 CPK 계산에 사용할 지 결정, True이면 사용, 아니면 사용하지 않는다. ")
    group_cols: List[str] = Field(
        ['line_id','process_id','step_seq','item_a'],
         description="CPK/PPK계산 단위 그룹핑 컬럼 설정. "
        "['line_id','process_group_name','step_seq','item_a'], ['step_seq','item_a'], ['line_id','process_id','step_seq','item_a'] 3개 조합만 가능. "
        "라인 무관 CPK일 경우 ['step_seq','item_a']으로 생성, 공법 무관 CPK일 경우 ['line_id','process_group_name','step_seq','item_a']로 생성, "
        "공법의 CPK(DEFAULT)일 경우 ['line_id','process_id','step_seq','item_a'] 생성 "
    )
    lot_type: Optional[List[str]] = Field(['P','E'], description="LOT TYPE 필터링 ")



# LangGraph 용 @tool 어댑터(extract_cpk_ppk_tool)는 제거했다.
# extract_cpk_ppk_service(args) 로 인자 1개만 넘기는데 서비스는 source_data 가
# 필수라 부르는 즉시 TypeError 였다 — 이미 죽어 있던 경로다. MCP 어댑터
# (extract_cpk_ppk_mcp)가 정식 진입점이다.

# 실패 경로가 쓸 공통 뼈대. 반환 키를 빠뜨리면 어댑터의 result.get('tabs') 가
# None 이 되어 finish_tool_execution 의 enumerate(None) 에서 죽는다.
_EMPTY: dict = {"result_id": None, "tabs": [], "summary": None}


async def extract_cpk_ppk_service(args: CpkPpkArgs,
                                  source_data: dict[str, pd.DataFrame] | None = None) -> dict:
    """FAB 데이터를 추출하고, 추출된 데이터에서 CPK/PPK 지표를 계산하여 반환합니다.

    이 함수는 fab.f_fab_wf_met 테이블에서 데이터를 조회하여
    지정된 기간 동안의 CPK(단기공정능력지수)와 PPK(장기공정능력지수)를 계산합니다.

    group_cols : ['line_id','process_group_name','step_seq','item_a'], ['step_seq','item_a'], ['line_id','process_id','step_seq','item_a'] 3개 조합만 가능.
        라인 무관 CPK일 경우 ['step_seq','item_a']으로 생성, 공법 무관 CPK일 경우 ['line_id','process_group_name','step_seq','item_a']로 생성
        공법의 CPK(DEFAULT)일 경우 ['line_id','process_id','step_seq','item_a'] 생성

    Returns:
        dict: {
            'ok': True,
            'content': 계산 결과 메시지,
            'result_id': CPK/PPK 계산 결과를 저장한 파일의 id,
        }
    """

    step_seq = args.step_seq
    item_id = args.item_id
    line_id = args.line_ids
    process_id = args.process_ids
    process_group_name = args.process_group_names
    from_date = args.from_date
    to_date = args.to_date
    group_cols = args.group_cols
    lot_type = args.lot_type
    include_edge = args.include_edge

    # ⚠️ source_data 는 None 과 {} 를 **같은 조건으로** 다뤄야 한다. 원래는 세 군데의
    #    조건이 서로 달라서({} 는 위에서 걸리고 아래는 통과) source_data={} 일 때
    #    ref_step_item 이 정의되지 않은 채 쓰여 UnboundLocalError 가 났다.
    #    prepare_source_data 는 source_refs 가 없으면 {} 를 돌려준다.
    ref_step_item = None
    if source_data:
        # 원본을 그대로 고치면(아래 drop) 같은 턴에 이 결과를 다시 쓰는 툴이 깨진다.
        ref_step_item = next(iter(source_data.values())).copy()

    if ref_step_item is None and step_seq is None:
        # raise 하지 않는다 — Hermes 는 툴 예외를 MCP **서버 실패**로 세고,
        # 3회 연속이면 서킷브레이커가 열려 qai 서버의 모든 툴이 차단된다.
        # "조건을 더 받아오라"는 정상 안내를 raise 로 하면 LLM 이 안내대로
        # 재시도하다 그 3회를 채운다.
        return {
            "content": "STEP/ITEM 정보가 반드시 있어야 합니다.",
            "retry": "질문에서 STEP/ITEM 지정 여부, 또는 SPC GRADE ITEM TOOL 실행결과와 "
                     "데이터 존재 여부를 확인하세요. 계산은 아직 실행되지 않았습니다.",
            **_EMPTY,
        }

    if ref_step_item is not None:
        step_seq = ref_step_item['step_seq'].unique().tolist()
        item_id = ref_step_item['item_id'].unique().tolist()

    print(f"CPK/PPK 계산 시작: step_seq={step_seq}, item_id={item_id}, line_id={line_id}, process_group_name={process_group_name}, process_id={process_id}, from_date={from_date}, to_date={to_date}, group_cols={group_cols}, lot_type={lot_type}")
    print(f'STEP#: {len(step_seq or [])}({(step_seq or [])[:10]}), ITEM#: {len(item_id or [])}({(item_id or [])[:10]})')
    try:
        # Set default lot_type to ['P'] if not provided
        if lot_type is None:
            lot_type = ['P']

        if line_id is None and process_id:
            # 공법으로 라인 추정
            # ⚠️ 루프 변수 이름을 분리한다. 원래는 `for process_id in process_id:` 라
            #    루프가 끝나면 process_id 가 리스트가 아니라 **마지막 원소(문자열)** 가
            #    됐고, 아래 SQL 에서 IN 이 아니라 `= '마지막공법'` 이 되어 공법을
            #    여러 개 줘도 하나만 조회됐다(에러 없이 틀린 숫자).
            derived_line_ids = []
            for pid in process_id:
                inferred_line_id = infer_line_id_from_process_prefix(pid)
                if inferred_line_id:
                    derived_line_ids.append(inferred_line_id)

            if derived_line_ids:
                line_id = list(set(derived_line_ids))
                print(f"  - 공법으로 라인 추정: {process_id} → {line_id}", file=sys.stderr)

        # Query to fetch data from database
        query = """
        SELECT
            *
        FROM met
        WHERE 1=1

        """

        # Add lot_type filter
        if isinstance(lot_type, list):
            lot_type_str = generate_like_or_condition('lot_type', lot_type)
            query += f" {lot_type_str}"
        else:
            query += f" AND LOT_TYPE = '{lot_type}'"

        # Add optional filters
        if from_date:
            query += f" AND tkout_time >= '{from_date} 00:00:00'"
        if to_date:
            query += f" AND tkout_time <= '{to_date} 00:00:00'"
        if line_id:
            if isinstance(line_id, list):
                line_id_str = "', '".join([str(lid) for lid in line_id])
                query += f" AND line_id IN ('{line_id_str}')"
            else:
                query += f" AND line_id = '{line_id}'"
        if step_seq:
            if isinstance(step_seq, list):
                step_seq_str = "', '".join([str(ss) for ss in step_seq])
                query += f" AND step_seq IN ('{step_seq_str}')"
            else:
                query += f" AND step_seq = {step_seq}"
        if item_id:
            # ⚠️ EDGE 확장은 include_edge 일 때만 한다. 원래는 무조건 붙여서,
            #    include_edge=False 여도 EDGE 데이터가 그대로 계산에 들어갔다
            #    (결과 열에만 'N' 이 찍혀 표기와 실제가 달랐다).
            values = item_id if isinstance(item_id, list) else [item_id]
            item_id_all = []
            for iid in values:
                item_id_all.append(str(iid))
                if include_edge:
                    edge_iid = main_to_edge_item_id(str(iid))
                    if edge_iid != str(iid):
                        item_id_all.append(edge_iid)
            # Remove duplicates while preserving order
            item_id_all = list(dict.fromkeys(item_id_all))
            item_id_str = "', '".join(item_id_all)
            query += f" AND item_id IN ('{item_id_str}')"
        if process_id:
            if isinstance(process_id, list):
                process_id_str = "', '".join([str(pid) for pid in process_id])
                query += f" AND process_id IN ('{process_id_str}')"
            else:
                query += f" AND process_id = '{process_id}'"
        if process_group_name:
            if isinstance(process_group_name, list):
                process_group_name_str = "', '".join([str(pid) for pid in process_group_name])
                query += f" AND process_group_name IN ('{process_group_name_str}')"
            else:
                query += f" AND process_group_name = '{process_group_name}'"

        # Read data from database
        # 행 수 상한 — CPK 는 전체로 계산하는 통계라 **자르지 않는다.** 상한을 넘으면
        # 계산하지 않고 조건을 좁히라고 돌려준다(잘린 데이터의 CPK 는 그럴듯한 틀린 값이다).
        from qai_utils.row_cap import HISTORY_SQL_MAX_ROWS
        df = await bdq_getData(query, convert_type=True, max_rows=HISTORY_SQL_MAX_ROWS)
        if df is not None and (getattr(df, "attrs", None) or {}).get("row_capped"):
            # 실제로 걸린 상한 — row_cap_policy.yaml 에 이 툴이 있으면 그 값이 HISTORY 상한 대신 쓰인다.
            capped_at = int(df.attrs["row_capped"])
            del df
            return {'content': (f'측정 데이터가 {capped_at:,}행을 넘어 CPK 를 계산하지 않았습니다. '
                                '기간·공정·항목 조건을 좁혀 다시 요청해 주세요.'), **_EMPTY}

        # ⚠️ 컬럼 접근 **전에** 비었는지 본다. 원래는 to_numeric 이 먼저라, 0행이면
        #    df['spec_high'] 가 KeyError 를 내고 그게 아래 except 로 떨어져
        #    tabs 없는 결과가 됐다(실측 사고의 경로).
        #    반환도 json.dumps(문자열)가 아니라 dict 여야 한다 — 여기만 문자열이면
        #    어댑터의 result.get('tabs') 가 AttributeError 로 죽는다.
        if df is None or df.empty:
            return {'content': '지정된 조건에 해당하는 데이터가 없습니다.', **_EMPTY}

        for c in ['spec_high','spec_low','fab_value']:
            df[c] = pd.to_numeric(df[c])
        for c in ['tkout_time']:
            df[c] = pd.to_datetime(df[c].astype(str))

        given_exact_combinations = False
        # exact_combinations가 있으면 조인하여 필터링
        if ref_step_item is not None:
            ref_step_item['item_a'] = ref_step_item['item_id']
            ref_step_item = ref_step_item.drop('item_id', axis=1)
            if not ref_step_item.empty:
                df['item_a'] = df['item_id'].apply(preprocess_item_a)
                before = df.shape
                df = df.merge(ref_step_item, on=group_cols, how='inner')
                # 교차곱을 얼마나 버리는지 남긴다 — before/after 비율이 낭비 배수다.
                print(f'[cpkppk] join {before} → {df.shape}', file=sys.stderr)
                if df.empty:
                    return {
                        'content': 'Reference Step Item 정보와 일치하는 데이터가 없습니다.',
                        **_EMPTY,
                    }
                df = df.drop('item_a', axis=1)
                given_exact_combinations = True
        # Store raw data info
        raw_data_info = f"**원본 데이터 정보:**\n- 총 데이터 행 수: {len(df)}\n- 데이터 기간: {df['tkout_time'].min()} ~ {df['tkout_time'].max()}\n"
        print(raw_data_info, file=sys.stderr)
        # Calculate CPK/PPK with split parameter
        # Use default date range if not provided
        calc_from_date = from_date if from_date else df['tkout_time'].min().strftime('%Y-%m-%d')
        calc_to_date = to_date if to_date else df['tkout_time'].max().strftime('%Y-%m-%d')
        print(calc_from_date, calc_to_date, file=sys.stderr)
        result, raw_data = calculate_cpk_ppk(df, calc_from_date, calc_to_date, group_cols=group_cols, include_edge=include_edge)

        if result.empty:
            return {'content': '계산 가능한 그룹이 없습니다(규격/시그마 정보 부족).', **_EMPTY}

        # split_info = " (line_id, step_seq, item_a, process_id별)" if split else " (step_seq, item_a별 - line_id, process_id 통합)"
        split_info = ', '.join(group_cols)+'별'
        if 'line_id' not in group_cols:
            split_info += "(라인 통합)"
        if 'process_id' not in group_cols:
            split_info += "(공법 통합)"

        # Format raw_data for serialization
        for c in raw_data.columns:
            c_ = c.lower()
            if ('spec' in c_) or ('value' in c_) or (c_ in ['ucl','lcl','usl','lsl','target']):
                raw_data[c] = raw_data[c].apply(fmt_float)
            else:
                raw_data[c] = raw_data[c].astype(str)
        message = f"""**CPK/PPK 계산 완료** ({calc_from_date} ~ {calc_to_date}){split_info}
총 {len(result)}/{ref_step_item.shape[0] if given_exact_combinations else len(result)}개 그룹에 대해 계산되었습니다.

{raw_data_info}
"""
        all_data = {
            "result": result,
            "rawdata": raw_data
        }
        # if (exact_combinations_result_id is not None) and (not exact_combinations_df.empty):
        #     all_data.update({'spc_grade': exact_combinations_df})

        tabs = await _to_tabs(all_data)
        result_id = await save_result_async(tabs, node="tool")
        return {
            "content": message,
            "tabs": tabs,
            "result_id": result_id,
            "summary": _tabs_sample(tabs, 20)
        }

    except Exception as e:
        # traceback 은 반드시 남긴다 — str(e) 만 남기면 어느 줄에서 났는지가 사라진다.
        import traceback
        print(traceback.format_exc())
        return {
            "content": f'CPK/PPK 계산 중 오류가 발생했습니다: {str(e)}',
            **_EMPTY,
        }


async def extract_cpk_ppk_mcp(
    args: CpkPpkArgs,
    reference_id: Annotated[
        str,
        Field(
            description=(
                "현재 사용자 질문 단위의 QAI reference_id입니다. "
                "QAI_REFERENCE_CONTEXT에서 제공된 값을 그대로 사용하고, "
                "현재 질문의 모든 QAI Tool에 동일하게 전달합니다."
            )
        ),
    ] = "",   # ← 기본값이 있어야 아래 안내 메시지가 도달 가능하다. 필수 필드로 두면
              #   fastmcp 스키마 검증이 먼저 막아 LLM 이 이유를 못 본다.
    source_refs: Annotated[
        list[str] | None,
        Field(
            description=(
                "현재 Tool이 사용할 이전 QAI Tool 결과의 data_ref 목록입니다. "
                "현재 Tool이 이전 QAI Tool의 결과를 분석, 비교, 가공, 집계하거나 이어서 처리하는 경우 반드시 전달해야 합니다. "
                "값은 이전 QAI Tool 응답의 outputs[].data_ref를 그대로 사용합니다. "
                "필요한 이전 결과가 여러 개이면 여러 data_ref를 모두 전달합니다. "
                "이전 결과가 전혀 필요 없는 독립 실행일 때만 생략합니다. "
            )
        ),
    ] = None,
) -> str:
    """Hermes MCP adapter. 실제 계산 로직은 application service에 있다."""
    if not reference_id:
        return json.dumps({
            "error": "reference_id 가 필요합니다.",
            "retry": "QAI_REFERENCE_CONTEXT 의 reference_id 값을 그대로 넣어 "
                     "이 도구를 다시 호출하세요. 계산은 아직 실행되지 않았습니다.",
        }, ensure_ascii=False)

    source_data = await prepare_source_data(
        reference_id=reference_id,
        source_refs=source_refs,
    )

    result = await extract_cpk_ppk_service(args, source_data)
    result_id = result.get("result_id")
    tabs = result.get("tabs")

    # 실패/0행이면 크로스턴에 등록하지 않는다 — result_id=None 인 항목이 쌓이면
    # 뒤이은 툴이 source_refs 로 집어갈 수 있는 빈 data_ref 가 생긴다.
    if not result_id or not tabs:
        return json.dumps({
            "reference_id": reference_id,
            "result_id": result_id,
            "content": result.get("content") or "계산된 표가 없습니다.",
            **({"retry": result["retry"]} if result.get("retry") else {}),
        }, ensure_ascii=False)

    return await finish_tool_execution(
        reference_id=reference_id,
        source_refs=source_refs,
        args=args,
        tool_name=TOOL_NAME,
        result_id=result_id,
        tabs=tabs,
        # ⚠️ 키는 **탭 제목**이어야 한다(_build_outputs 가 meanings.get(title) 로 찾는다).
        #    탭 제목은 all_data 의 키인 "result"/"rawdata" 다. 원래는
        #    f"{TOOL_NAME} 결과" 라 어떤 탭과도 매칭되지 않았다.
        output_meanings={
            "result": f"{TOOL_DISPLAY_NAME} 계산 결과",
            "rawdata": "계산에 사용된 계측 원본 데이터",
        },
        content=result.get("content"),
        summary=result.get("summary"),
    )


def register(server):
    server.tool(
        name=TOOL_NAME,
        description=TOOL_DESCRIPTION,
        tags={"quality", "metro", "read-only"},
        annotations={
            "title": TOOL_DISPLAY_NAME,
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    )(_cancel.cancellable(extract_cpk_ppk_mcp))
