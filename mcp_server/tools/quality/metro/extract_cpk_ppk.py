"""
CPK/PPK Calculation Module for FAB Data
Calculates CPK and PPK metrics from fab_f_fab_tracking data
"""

import json
from qai_utils.common import _to_tabs, fmt_float, save_result, _tabs_sample
from qai_utils.sql_conditions import generate_like_or_condition
from qai_utils.json_encoder import SafeEncoder as _SafeEncoder
from qai_utils.line_converter import infer_line_id_from_process_prefix
import pandas as pd
import numpy as np
from typing import Optional, Tuple, List, Any, Annotated
import re
import asyncio
from db_connect import read_table
from langchain_core.tools import tool
from pydantic import BaseModel, Field
from bigdataquery_func import bdq_getData
import sys

from mcp_server.tools.artifact.service_result_adapter import save_service_tabs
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
        if (row['spec_high'] is None) or (row['spec_high'] <= 1e-8):
            numerator = row['avg_value'] - row['spec_low']
        elif (row['spec_low'] is None):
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



@tool(TOOL_NAME, args_schema=CpkPpkArgs, description=TOOL_DESCRIPTION)
async def extract_cpk_ppk_tool(args: CpkPpkArgs) -> str:
    """
    LangGraph에서 사용하는 CPK, PPK Tool Adapter.
    필요한 입력 조건을 받아 계산을 수행한다.

    입력 조건이 부족한 경우 임의로 추정하지 말고 사용자에게 확인한다.
    """

    return await extract_cpk_ppk_service(args)


async def extract_cpk_ppk_service(args: CpkPpkArgs, source_data: dict[str, pd.DataFrame]) -> dict:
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

    if ((source_data is None) or (source_data == {})) and (step_seq is None):
        raise NotImplementedError("STEP/ITEM정보가 반드시 있어야 합니다. 질문에서 STEP/ITEM 지정 여부 또는 SPC GRADE ITEM TOOL 실행결과 및 데이터 존재 여부를 확인하세요")
    if (source_data is not None) and (source_data != {}):
        i = 0
        for data_ref, df in source_data.items():
            if i == 0:
                ref_step_item = df
                data_ref = data_ref
            i += 1


    if source_data is not None:
        step_seq = ref_step_item['step_seq'].unique().tolist()
        item_id = ref_step_item['item_id'].unique().tolist()

    print(f"CPK/PPK 계산 시작: step_seq={step_seq}, item_id={item_id}, line_id={line_id}, process_group_name={process_group_name}, process_id={process_id}, from_date={from_date}, to_date={to_date}, group_cols={group_cols}, lot_type={lot_type}")
    print(f'STEP#: {len(step_seq)}({step_seq[:10]}), ITEM#: {len(item_id)}({item_id[:10]})')
    try:
        # Set default lot_type to ['P'] if not provided
        if lot_type is None:
            lot_type = ['P']

        if line_id is None and process_id:
            # 공법으로 라인 추정
            derived_line_ids = []
            for process_id in process_id:
                inferred_line_id = infer_line_id_from_process_prefix(process_id)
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
            # Create item_id_all_str including both main and edge item_ids
            item_id_all = []
            if isinstance(item_id, list):
                for iid in item_id:
                    item_id_all.append(str(iid))
                    # Add edge item_id if different from main
                    edge_iid = main_to_edge_item_id(str(iid))
                    if edge_iid != str(iid):
                        item_id_all.append(edge_iid)
                # Remove duplicates while preserving order
                item_id_all = list(dict.fromkeys(item_id_all))
                item_id_str = "', '".join(item_id_all)
                query += f" AND item_id IN ('{item_id_str}')"
            else:
                item_id_all = [str(item_id)]
                edge_iid = main_to_edge_item_id(str(item_id))
                if edge_iid != str(item_id):
                    item_id_all.append(edge_iid)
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
        df = await bdq_getData(query, convert_type=True)
        for c in ['spec_high','spec_low','fab_value']:
            df[c] = pd.to_numeric(df[c])
        for c in ['tkout_time']:
            df[c] = pd.to_datetime(df[c].astype(str))
        print(df.dtypes)

        if df.empty:
            return json.dumps({
                'content': '지정된 조건에 해당하는 데이터가 없습니다.',
                'result_id': None,
                #'raw_data': None
            })
        print('test1')
        given_exact_combinations = False
        # exact_combinations가 있으면 조인하여 필터링
        if (source_data is not None) and (source_data != {}):
            print('test2')
            ref_step_item['item_a'] = ref_step_item['item_id']
            ref_step_item.drop('item_id',axis=1,inplace=True)
            print('test3')
            if not ref_step_item.empty:
                df['item_a'] = df['item_id'].apply(preprocess_item_a)
                print('before join',df.shape)
                df = df.merge(ref_step_item, on=group_cols, how='inner')
                print('after join',df.shape)
                if df.empty:
                    return {
                        'content': 'Reference Step Item 정보와 일치하는 데이터가 없습니다.',
                        'result_id': None,
                    }
                df.drop('item_a',axis=1,inplace=True)
                given_exact_combinations = True
            print('test4')
        # Store raw data info
        raw_data_info = f"**원본 데이터 정보:**\n- 총 데이터 행 수: {len(df)}\n- 데이터 기간: {df['tkout_time'].min()} ~ {df['tkout_time'].max()}\n"
        print(raw_data_info, file=sys.stderr)
        print('test5')
        # Calculate CPK/PPK with split parameter
        # Use default date range if not provided
        calc_from_date = from_date if from_date else df['tkout_time'].min().strftime('%Y-%m-%d')
        calc_to_date = to_date if to_date else df['tkout_time'].max().strftime('%Y-%m-%d')
        print(calc_from_date, calc_to_date, file=sys.stderr)
        result, raw_data = calculate_cpk_ppk(df, calc_from_date, calc_to_date, group_cols=group_cols, include_edge=include_edge)
        print('test6')
        # split_info = " (line_id, step_seq, item_a, process_id별)" if split else " (step_seq, item_a별 - line_id, process_id 통합)"
        split_info = ', '.join(group_cols)+'별'
        if 'line_id' not in group_cols:
            split_info += "(라인 통합)"
        if 'process_id' not in group_cols:
            split_info += "(공법 통합)"

        # Format result for display
        result_str = result.to_string(index=False)
        print('test7')
        # Format raw_data for serialization
        for c in raw_data.columns:
            c_ = c.lower()
            if ('spec' in c_) or ('value' in c_) or (c_ in ['ucl','lcl','usl','lsl','target']):
                raw_data[c] = raw_data[c].apply(fmt_float)
            else:
                raw_data[c] = raw_data[c].astype(str)
        print('test8')
        message = f"""**CPK/PPK 계산 완료** ({calc_from_date} ~ {calc_to_date}){split_info}
총 {len(result)}/{ref_step_item.shape[0] if given_exact_combinations else len(result)}개 그룹에 대해 계산되었습니다.

{raw_data_info}
"""
        print('test9')
        all_data = {
            "result": result,
            "rawdata": raw_data
        }
        # if (exact_combinations_result_id is not None) and (not exact_combinations_df.empty):
        #     all_data.update({'spc_grade': exact_combinations_df})
        # tabs = await _to_tabs(all_data)

        tabs = await _to_tabs(all_data)
        result_id = save_result(tabs, node="tool")
        print('test10')
        return {
            "content": message,
            "tabs": tabs,
            "result_id": result_id,
            "summary": _tabs_sample(tabs, 20)
        }

        # result_id = save_result(tabs, node="tool")

        return json.dumps({
                "content": message,
                #"summary": summary_tabs,
                "result_id": result_id,
                #'raw_data': raw_data,
            }, ensure_ascii=True, cls=_SafeEncoder)


    except Exception as e:
        print(str(e))
        import traceback
        print(traceback.format_exc())
        return {
            "content": f'CPK/PPK 계산 중 오류가 발생했습니다: {str(e)}',
            "tabs": [],
            "summary": None
        }
        return json.dumps({
                "content": f'CPK/PPK 계산 중 오류가 발생했습니다: {str(e)}',
                #"summary": None,
                "result_id": None,
                #'raw_data': None,
            }, ensure_ascii=True, cls=_SafeEncoder)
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
    ],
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
    print('cpkppk_mcp reference_id',reference_id)
    print('cpkppk_mcp source_refs',source_refs)

    source_data = await prepare_source_data(
        reference_id=reference_id,
        source_refs=source_refs,
    )
    print('cpkppk_mcp source_data loaded', str(source_data))

    result = await extract_cpk_ppk_service(args, source_data or None)
    tabs = result.get('tabs')

    artifact_result = await finish_tool_execution(
        reference_id=reference_id,
        source_refs=source_refs,
        args=args,
        tool_name=TOOL_NAME,
        result_id=result.get("result_id"),
        tabs=tabs,
        output_meanings={f"{TOOL_NAME} 결과": f"조회 조건: {args} 에 대한 {TOOL_DISPLAY_NAME} 데이터"},
        content=result.get("content"),
        summary=result.get("summary"),
    )

    return artifact_result

    # return json.dumps({
    #     "result_id" : result.get("result_id"),
    #     "content": result.get("content"),
    #     "summary": result.get("summary"),
    #     }, ensure_ascii=True, cls=_SafeEncoder
    # )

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
