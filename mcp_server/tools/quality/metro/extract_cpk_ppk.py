"""CPK/PPK 계산 — fab.f_fab_wf_met 에서 데이터를 뽑아 공정능력지수를 낸다.

구조 (lot/espec 과 같은 규약)
───────────────────────────────────────────────────────────────────────────────
    calculate_cpk_ppk 등   순수 계산 — DataFrame in / DataFrame out
    extract_cpk_ppk_service  조회 + 계산. **항상 같은 키**의 dict 를 돌려준다
    extract_cpk_ppk_mcp      MCP 어댑터 — reference/카드 등록
    register                 등록

반환 계약 (모든 경로에서 **키 구성이 같다**)
───────────────────────────────────────────────────────────────────────────────
    {"content": str, "result_id": str|None, "tabs": list, "summary": list|None}

⚠️ 이게 이 파일에서 제일 중요한 규칙이다. 원래 코드는 경로마다 키가 달랐다:
   · 데이터 없음 경로가 **json.dumps(...)** 로 문자열을 돌려줬다 → 어댑터의
     result.get('tabs') 가 AttributeError 로 죽는다
   · 그 경로들에 "tabs" 키가 아예 없었다 → tabs=None → finish_tool_execution 의
     enumerate(None) 에서 TypeError
   실측 사고가 정확히 이것이었다(quality_metro_get_spc_grade_item). 아래 _EMPTY 를
   모든 실패 경로에 **로 펴서 키를 빠뜨릴 수 없게 했다.

⚠️ 인자 검증 실패는 raise 하지 않고 **값으로** 돌려준다.
   Hermes 는 툴 예외를 MCP 서버 실패로 세고, 3회 연속이면 서킷브레이커가 열려
   qai 서버의 모든 툴이 차단된다. "조건을 더 받아오라"는 정상 안내를 raise 로
   하면 LLM 이 안내대로 재시도하다 3회를 채운다(analyze_result 와 같은 규약).
"""

from __future__ import annotations

import json
import re
import sys
from typing import Annotated, Any, List, Optional

import pandas as pd
from pydantic import BaseModel, Field

from bigdataquery_func import bdq_getData
from qai_utils.common import _to_tabs, _tabs_sample, fmt_float, save_result
from qai_utils.line_converter import infer_line_id_from_process_prefix
from qai_utils.sql_conditions import generate_like_or_condition

from ..._common import args_summary, finish_tool_execution, prepare_source_data
from .... import _cancel

# ── 툴 메타 ──────────────────────────────────────────────────────────────────

TOOL_NAME = "quality_metro_extract_cpk_ppk"
TOOL_DISPLAY_NAME = "CPK,PPK"
TOOL_DESCRIPTION = (
    "FAB 데이터를 추출하고, 추출된 데이터에서 CPK/PPK 지표를 계산하여 반환합니다."
    "조회 조건에 기준정보를 제공하면 내부 TOOL에서 데이터 추출 - 계산 작업까지 진행합니다."
    "이 함수는 fab.f_fab_wf_met 테이블에서 데이터를 조회하여, "
    "지정된 기간 동안의 CPK(단기공정능력지수)와 PPK(장기공정능력지수)를 계산합니다."
)

# 실패 경로가 쓸 공통 뼈대. 새 실패 경로를 추가해도 키를 빠뜨릴 수 없다.
_EMPTY: dict[str, Any] = {"result_id": None, "tabs": [], "summary": None}


# ── 순수 계산 (원본 로직 유지) ───────────────────────────────────────────────

def preprocess_item_a(item_id: str) -> str:
    """EDGE 표기를 벗겨 MAIN item 으로 정규화한다.

    a) CD 로 시작하고 뒤 숫자가 150 이상이면 150 을 뺀다
    b) _TEG 를 포함하고 _EG 로 끝나면 _EG 를 뗀다
    c) _L[0-9] 를 포함하고 _EG 로 끝나면 _EG 를 뗀다
    d) 그 외는 그대로
    """
    if pd.isna(item_id):
        return item_id

    item_id = str(item_id)

    if item_id.startswith('CD'):
        match = re.match(r'CD(\d+)', item_id)
        if match:
            num = int(match.group(1))
            if num >= 150:
                item_id = re.sub(r'CD\d+', f'CD{num - 150}', item_id)

    if '_TEG' in item_id and item_id.endswith('_EG'):
        item_id = item_id[:-3]
    elif re.search(r'_L\d+', item_id) and item_id.endswith('_EG'):
        item_id = item_id[:-3]

    return item_id


def main_to_edge_item_id(item_id: str) -> str:
    """preprocess_item_a 의 역변환 — MAIN item 에서 EDGE item 이름을 만든다."""
    if pd.isna(item_id):
        return item_id

    item_id = str(item_id)

    if item_id.startswith('CD'):
        match = re.match(r'CD(\d+)', item_id)
        if match:
            item_id = re.sub(r'CD\d+', f'CD{int(match.group(1)) + 150}', item_id)

    if '_TEG' in item_id:
        item_id = item_id + '_EG'
    elif re.search(r'_L\d+', item_id):
        item_id = item_id + '_EG'

    return item_id


def filter_outliers_iqr(df: pd.DataFrame, value_col: str = 'fab_value',
                        group_cols: list | None = None) -> pd.DataFrame:
    """그룹별 3*IQR 밖을 잘라낸다."""
    if group_cols is None:
        group_cols = ['line_id', 'process_id', 'step_seq', 'item_a']

    if df.empty:
        return df

    def filter_group(group):
        q1 = group[value_col].quantile(0.25)
        q3 = group[value_col].quantile(0.75)
        iqr = q3 - q1
        return group[(group[value_col] >= q1 - 3 * iqr) &
                     (group[value_col] <= q3 + 3 * iqr)]

    # ⚠️ 여기에 include_groups=False 를 붙이면 안 된다(붙였다가 되돌린 자리다).
    #    이 apply 는 **행을 그대로 돌려주는** 필터라 그룹 컬럼이 결과에 남아야 한다.
    #    include_groups=False 를 주면 그 컬럼들이 빠져서 호출부의
    #        site_filtered.loc[:, group_cols + ['lot_id','wafer_id','tkout_time']]
    #    가 KeyError 로 죽는다(pandas 2.2.3 실측).
    #    count_process_per_group 은 그룹 컬럼을 읽지 않아 붙여도 되는 것이고,
    #    여기와는 상황이 다르다 — 규약을 맞추려 하지 말 것.
    #
    #    ⚠️ pandas 3.0 에서는 그룹 컬럼 제외가 기본이 되어 이 함수가 그대로는
    #       깨진다. 올릴 때는 filter_group 이 그룹 컬럼을 되붙이도록 고쳐야 한다.
    return df.groupby(group_cols, group_keys=False).apply(filter_group)


def count_process_per_group(
    df: pd.DataFrame,
    group_cols_pp: list[str] | None = None,
    label: str = 'n_wafers_by_process_id',
) -> pd.DataFrame:
    """group_cols_pp 별로 {process_id: 건수} 딕셔너리를 만든다."""
    group_cols = ["line_id", "process_id", "process_group_name", "step_seq", "item_a"]

    if group_cols_pp is None:
        group_cols_pp = [col for col in group_cols if col != "process_id"]
    group_cols_pp = [col for col in group_cols_pp if col in df.columns]

    counts = df.groupby(group_cols_pp + ["process_id"]).size().reset_index(name="_cnt")

    def _to_dict(group):
        return dict(zip(group["process_id"], group["_cnt"]))

    result = counts.groupby(group_cols_pp).apply(
        _to_dict, include_groups=False).reset_index(name=label)
    result[label] = result[label].astype(str)
    return result


def calculate_cpk_ppk(
    df: pd.DataFrame,
    from_date: str,
    to_date: str,
    group_cols: list[str] | None = None,
    include_edge: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """CPK/PPK 를 계산해 (결과표, 원본데이터) 를 돌려준다.

    CPK sigma = subitem_id='STD' 의 fab_value 평균
    PPK sigma = data_class_type='SITE' 의 fab_value 표준편차(이상치 제거 후)
    """
    if group_cols is None:
        group_cols = ['line_id', 'process_id', 'step_seq', 'item_a']

    df['tkout_time'] = pd.to_datetime(df['tkout_time'])
    df = df[(df['tkout_time'] >= pd.to_datetime(from_date)) &
            (df['tkout_time'] <= pd.to_datetime(to_date))
            ].sort_values('tkout_time', ascending=True).copy()

    df['item_a'] = df['item_id'].apply(preprocess_item_a)

    site_data = df[df['data_class_type'] == 'SITE'].copy()
    site_filtered = filter_outliers_iqr(site_data, group_cols=group_cols)

    std_data = df[df['subitem_id'] == 'STD'].copy()
    cpk_sigma = std_data.groupby(group_cols)['fab_value'].mean().reset_index()
    cpk_sigma.columns = group_cols + ['cpk_sigma']

    ppk_sigma = site_filtered.groupby(group_cols)['fab_value'].std().reset_index()
    ppk_sigma.columns = group_cols + ['ppk_sigma']

    avg_data = site_filtered.groupby(group_cols).agg({
        'fab_value': 'mean',
        'spec_high': 'last',
        'spec_low': 'last',
    }).reset_index()
    avg_data.columns = group_cols + ['avg_value', 'spec_high', 'spec_low']

    result = avg_data.merge(cpk_sigma, on=group_cols, how='left')
    result = result.merge(ppk_sigma, on=group_cols, how='left')

    def _derive_numerator(row):
        # ⚠️ pd.isna 를 쓴다. 원래는 `row['spec_high'] is None` 이었는데 pandas 의
        #    결측은 None 이 아니라 NaN 이라 그 검사가 **한 번도 참이 되지 않았다**
        #    (NaN <= 1e-8 도 False). 그래서 편측 규격이 두 분기를 다 비껴가
        #    else 로 떨어졌고, min(NaN - avg, ...) → NaN → cpk/ppk 가 조용히
        #    결측이 됐다. 편측 규격 항목의 지수가 여기서 되살아난다.
        if pd.isna(row['spec_high']) or (row['spec_high'] <= 1e-8):
            return row['avg_value'] - row['spec_low']
        if pd.isna(row['spec_low']):
            return row['spec_high'] - row['avg_value']
        return min(row['spec_high'] - row['avg_value'],
                   row['avg_value'] - row['spec_low'])

    def calculate_cpk(row):
        if pd.isna(row['cpk_sigma']) or row['cpk_sigma'] == 0:
            return None
        return _derive_numerator(row) / (3 * row['cpk_sigma'])

    def calculate_ppk(row):
        if pd.isna(row['ppk_sigma']) or row['ppk_sigma'] == 0:
            return None
        return _derive_numerator(row) / (3 * row['ppk_sigma'])

    result['cpk'] = result.apply(calculate_cpk, axis=1)
    result['ppk'] = result.apply(calculate_ppk, axis=1)

    avg_data_count = df[df['subitem_id'] == 'AVG'].copy()
    n_wafers = avg_data_count.groupby(group_cols).size().reset_index(name='n_wafers')
    result = result.merge(n_wafers, on=group_cols, how='left')

    n_wafers_after_outlier = site_filtered.loc[
        :, group_cols + ['lot_id', 'wafer_id', 'tkout_time']
    ].drop_duplicates().groupby(group_cols).size().reset_index(
        name='n_wafers_after_outlier')
    result = result.merge(n_wafers_after_outlier, on=group_cols, how='left')

    group_cols_pp = [i for i in group_cols if i != 'process_id']
    n_wafers_by_process_id = count_process_per_group(
        avg_data_count, group_cols_pp, label='n_wafers_by_process_id')
    result = result.merge(n_wafers_by_process_id, on=group_cols_pp, how='left')

    n_points = site_data.groupby(group_cols).size().reset_index(name='n_points')
    result = result.merge(n_points, on=group_cols, how='left')

    n_points_after_outlier = site_filtered.groupby(group_cols).size().reset_index(
        name='n_points_after_outlier')
    result = result.merge(n_points_after_outlier, on=group_cols, how='left')

    n_points_by_process_id = count_process_per_group(
        site_filtered, group_cols_pp, label='n_points_by_process_id_after_outlier')
    result = result.merge(n_points_by_process_id, on=group_cols_pp, how='left')

    result['include_edge'] = 'Y' if include_edge else 'N'
    result['from_date'] = from_date
    result['to_date'] = to_date

    result = result[group_cols + [
        'avg_value', 'spec_high', 'spec_low',
        'cpk_sigma', 'ppk_sigma', 'cpk', 'ppk',
        'n_wafers', 'n_wafers_after_outlier', 'n_wafers_by_process_id',
        'n_points', 'n_points_after_outlier', 'n_points_by_process_id_after_outlier',
        'include_edge', 'from_date', 'to_date',
    ]]

    metadata_cols = [c for c in
                     ('line_id', 'step_seq', 'item_a', 'process_id', 'process_group_name')
                     if c in group_cols]
    if metadata_cols:
        raw_data = df.merge(df[metadata_cols].drop_duplicates(),
                            on=metadata_cols, how='inner')
    else:
        raw_data = df.copy()

    return result, raw_data


# ── 인자 ─────────────────────────────────────────────────────────────────────

class CpkPpkArgs(BaseModel):
    step_seq: Optional[List[str]] = Field(
        None, description="필터링할 스텝 시퀀스(=STEP_SEQ, STEP, 스텝)")
    item_id: Optional[List[str]] = Field(None, description="필터링할 아이템 ID")
    line_ids: Optional[List[str]] = Field(
        None, description="필터링할 라인 ID(LINE_ID) 리스트 ")
    process_group_names: Optional[List[str]] = Field(None, description="필터링할 공정")
    process_ids: Optional[List[str]] = Field(None, description="필터링할 공법 리스트.")
    from_date: Optional[str] = Field(None, description="CPK/PPK 계산 시작 날짜 ")
    to_date: Optional[str] = Field(None, description="CPK/PPK 계산 종료 날짜 ")
    include_edge: bool = Field(
        True,
        description="EDGE ITEM을 MAIN ITEM과 함께 CPK 계산에 사용할 지 결정, "
                    "True이면 사용, 아니면 사용하지 않는다. ")
    group_cols: List[str] = Field(
        ['line_id', 'process_id', 'step_seq', 'item_a'],
        description="CPK/PPK계산 단위 그룹핑 컬럼 설정. "
        "['line_id','process_group_name','step_seq','item_a'], ['step_seq','item_a'], "
        "['line_id','process_id','step_seq','item_a'] 3개 조합만 가능. "
        "라인 무관 CPK일 경우 ['step_seq','item_a']으로 생성, 공법 무관 CPK일 경우 "
        "['line_id','process_group_name','step_seq','item_a']로 생성, "
        "공법의 CPK(DEFAULT)일 경우 ['line_id','process_id','step_seq','item_a'] 생성 ")
    lot_type: Optional[List[str]] = Field(['P', 'E'], description="LOT TYPE 필터링 ")


# ── 서비스 ───────────────────────────────────────────────────────────────────

def _build_query(*, lot_type, from_date, to_date, line_ids, step_seq,
                 item_ids, process_ids, process_group_names) -> str:
    """조회 SQL 을 만든다. 리스트/단일값 둘 다 받는다."""
    query = "SELECT\n    *\nFROM met\nWHERE 1=1\n"

    if isinstance(lot_type, list):
        query += f" {generate_like_or_condition('lot_type', lot_type)}"
    else:
        query += f" AND LOT_TYPE = '{lot_type}'"

    if from_date:
        query += f" AND tkout_time >= '{from_date} 00:00:00'"
    if to_date:
        query += f" AND tkout_time <= '{to_date} 00:00:00'"

    def _in(column: str, values) -> str:
        if not values:
            return ""
        if not isinstance(values, list):
            values = [values]
        joined = "', '".join(str(v) for v in values)
        return f" AND {column} IN ('{joined}')"

    query += _in("line_id", line_ids)
    query += _in("step_seq", step_seq)

    if item_ids:
        # MAIN 과 짝이 되는 EDGE item 까지 함께 조회한다(계산 단계에서 정규화된다).
        values = item_ids if isinstance(item_ids, list) else [item_ids]
        item_id_all: list[str] = []
        for iid in values:
            item_id_all.append(str(iid))
            edge = main_to_edge_item_id(str(iid))
            if edge != str(iid):
                item_id_all.append(edge)
        query += _in("item_id", list(dict.fromkeys(item_id_all)))

    query += _in("process_id", process_ids)
    query += _in("process_group_name", process_group_names)
    return query


async def extract_cpk_ppk_service(
    args: CpkPpkArgs,
    source_data: dict[str, pd.DataFrame] | None = None,
) -> dict:
    """FAB 데이터를 조회해 CPK/PPK 를 계산한다.

    반환은 **항상** {"content", "result_id", "tabs", "summary"} 다(모듈 상단 참고).

    source_data 가 있으면 그 첫 결과의 step/item 조합으로 대상을 좁힌다
    (예: SPC GRADE ITEM 툴의 결과를 이어받는 경우).
    """
    step_seq = args.step_seq
    item_id = args.item_id
    line_ids = args.line_ids
    process_ids = args.process_ids
    process_group_names = args.process_group_names
    from_date = args.from_date
    to_date = args.to_date
    group_cols = args.group_cols
    lot_type = args.lot_type if args.lot_type is not None else ['P']
    include_edge = args.include_edge

    # ⚠️ `source_data` 는 None 과 {} 를 **같이** 다뤄야 한다. 원래 코드는 두 검사의
    #    조건이 달라서({} 는 첫 블록에서 걸리고 둘째 블록은 통과) source_data={} 일 때
    #    ref_step_item 이 정의되지 않은 채 쓰여 UnboundLocalError 가 났다.
    #    prepare_source_data 는 source_refs 가 없으면 {} 를 돌려주므로 흔한 경로였다.
    ref_step_item: pd.DataFrame | None = None
    if source_data:
        # 원본을 그대로 고치면 같은 턴에서 이 결과를 다시 쓰는 툴이 깨진다(컬럼이 사라진다).
        ref_step_item = next(iter(source_data.values())).copy()

    if ref_step_item is None and not step_seq:
        # raise 하지 않는다 — 모듈 상단 "인자 검증 실패는 값으로" 참고.
        return {
            "content": "STEP/ITEM 정보가 반드시 있어야 합니다.",
            "retry": "질문에서 STEP/ITEM 을 지정했는지, 또는 SPC GRADE ITEM 툴을 "
                     "먼저 실행해 그 결과의 data_ref 를 source_refs 로 넘겼는지 "
                     "확인하세요. 계산은 아직 실행되지 않았습니다.",
            **_EMPTY,
        }

    if ref_step_item is not None:
        if ref_step_item.empty:
            # 여기서 막지 않으면 step/item 필터가 통째로 비어 전체 테이블을 훑는다.
            return {"content": "이전 결과에 STEP/ITEM 행이 없어 계산할 대상이 없습니다.",
                    **_EMPTY}
        step_seq = ref_step_item['step_seq'].unique().tolist()
        item_id = ref_step_item['item_id'].unique().tolist()

    if line_ids is None and process_ids:
        # ⚠️ 루프 변수 이름을 분리한다. 원래는 `for process_id in process_id:` 라
        #    루프가 끝나면 process_ids 가 리스트가 아니라 **마지막 원소(문자열)** 가
        #    됐고, 아래 SQL 에서 IN 이 아니라 `= '마지막공법'` 이 되어 **공법을
        #    여러 개 줘도 하나만 조회**됐다(에러 없이 틀린 숫자).
        derived = [lid for lid in
                   (infer_line_id_from_process_prefix(pid) for pid in process_ids)
                   if lid]
        if derived:
            line_ids = sorted(set(derived))
            print(f"  - 공법으로 라인 추정: {process_ids} → {line_ids}", file=sys.stderr)

    print(f"CPK/PPK 계산 시작: step_seq={step_seq}, item_id={item_id}, "
          f"line_ids={line_ids}, process_group_names={process_group_names}, "
          f"process_ids={process_ids}, from_date={from_date}, to_date={to_date}, "
          f"group_cols={group_cols}, lot_type={lot_type}", flush=True)
    print(f"STEP#: {len(step_seq or [])}({(step_seq or [])[:10]}), "
          f"ITEM#: {len(item_id or [])}({(item_id or [])[:10]})", flush=True)

    try:
        query = _build_query(
            lot_type=lot_type, from_date=from_date, to_date=to_date,
            line_ids=line_ids, step_seq=step_seq, item_ids=item_id,
            process_ids=process_ids, process_group_names=process_group_names,
        )

        df = await bdq_getData(query, convert_type=True)

        # ⚠️ 컬럼 접근 **전에** 비었는지 본다. 0행이면 아래 df[c] 가 KeyError 를 내고,
        #    그게 except 로 떨어져 tabs 없는 결과가 되던 것이 실측 사고의 경로다.
        if df is None or df.empty:
            return {"content": "지정된 조건에 해당하는 데이터가 없습니다.", **_EMPTY}

        for c in ['spec_high', 'spec_low', 'fab_value']:
            df[c] = pd.to_numeric(df[c])
        df['tkout_time'] = pd.to_datetime(df['tkout_time'].astype(str))

        given_exact_combinations = False
        if ref_step_item is not None:
            ref_step_item['item_a'] = ref_step_item['item_id']
            ref_step_item = ref_step_item.drop('item_id', axis=1)

            missing = [c for c in group_cols if c not in ref_step_item.columns]
            if missing:
                return {
                    "content": f"이전 결과에 조인 키가 없습니다: {missing}. "
                               f"group_cols={group_cols} 와 맞는 결과를 넘기세요.",
                    **_EMPTY,
                }

            df['item_a'] = df['item_id'].apply(preprocess_item_a)
            df = df.merge(ref_step_item, on=group_cols, how='inner')
            if df.empty:
                return {"content": "Reference Step Item 정보와 일치하는 데이터가 없습니다.",
                        **_EMPTY}
            df = df.drop('item_a', axis=1)
            given_exact_combinations = True

        raw_data_info = (f"**원본 데이터 정보:**\n- 총 데이터 행 수: {len(df)}\n"
                         f"- 데이터 기간: {df['tkout_time'].min()} ~ {df['tkout_time'].max()}\n")
        print(raw_data_info, file=sys.stderr)

        calc_from_date = from_date or df['tkout_time'].min().strftime('%Y-%m-%d')
        calc_to_date = to_date or df['tkout_time'].max().strftime('%Y-%m-%d')

        result, raw_data = calculate_cpk_ppk(
            df, calc_from_date, calc_to_date,
            group_cols=group_cols, include_edge=include_edge)

        if result.empty:
            return {"content": "계산 가능한 그룹이 없습니다(규격/시그마 정보 부족).",
                    **_EMPTY}

        split_info = ', '.join(group_cols) + '별'
        if 'line_id' not in group_cols:
            split_info += "(라인 통합)"
        if 'process_id' not in group_cols:
            split_info += "(공법 통합)"

        for c in raw_data.columns:
            c_ = c.lower()
            if ('spec' in c_) or ('value' in c_) or (c_ in ['ucl', 'lcl', 'usl', 'lsl', 'target']):
                raw_data[c] = raw_data[c].apply(fmt_float)
            else:
                raw_data[c] = raw_data[c].astype(str)

        expected = ref_step_item.shape[0] if given_exact_combinations else len(result)
        message = (
            f"**CPK/PPK 계산 완료** ({calc_from_date} ~ {calc_to_date}){split_info}\n"
            f"총 {len(result)}/{expected}개 그룹에 대해 계산되었습니다.\n\n"
            f"{raw_data_info}\n")

        tabs = await _to_tabs({"result": result, "rawdata": raw_data})
        return {
            "content": message,
            "tabs": tabs,
            # node 는 도메인 이름으로 — 진단 도구가 이 접두로 결과를 분류한다.
            "result_id": save_result(tabs, node="metro"),
            "summary": _tabs_sample(tabs, 20),
        }

    except Exception as e:
        # 등록 경계의 가드가 잡아주긴 하지만, 여기서 잡아야 사용자에게 도메인
        # 문맥이 붙은 메시지가 간다. traceback 은 반드시 남긴다 — str(e) 만 남기면
        # 어느 줄에서 났는지가 사라진다.
        import traceback
        traceback.print_exc()
        return {"content": f"CPK/PPK 계산 중 오류가 발생했습니다: {e}", **_EMPTY}


# ── MCP 어댑터 ───────────────────────────────────────────────────────────────

async def extract_cpk_ppk_mcp(
    args: CpkPpkArgs,
    reference_id: Annotated[
        str,
        Field(description="현재 사용자 질문 단위의 QAI reference_id입니다. "
                          "QAI_REFERENCE_CONTEXT에서 제공된 값을 그대로 사용하고, "
                          "현재 질문의 모든 QAI Tool에 동일하게 전달합니다."),
    ] = "",   # ← 기본값이 있어야 아래 안내 메시지가 도달 가능하다. 필수 필드로 두면
              #   fastmcp 스키마 검증이 먼저 막아 LLM 이 이유를 못 본다.
    source_refs: Annotated[
        list[str] | None,
        Field(description="현재 Tool이 사용할 이전 QAI Tool 결과의 data_ref 목록입니다. "
                          "현재 Tool이 이전 QAI Tool의 결과를 분석, 비교, 가공, 집계하거나 "
                          "이어서 처리하는 경우 반드시 전달해야 합니다. "
                          "값은 이전 QAI Tool 응답의 outputs[].data_ref를 그대로 사용합니다. "
                          "필요한 이전 결과가 여러 개이면 여러 data_ref를 모두 전달합니다. "
                          "이전 결과가 전혀 필요 없는 독립 실행일 때만 생략합니다. "),
    ] = None,
) -> str:
    """CPK/PPK 를 계산해 저장하고 카드 재료를 되쏜다.

    모듈 레벨 함수라 다른 툴이 import 해 부를 수 있다(반환은 JSON 문자열).
    그때 _cancel.cancellable 로 다시 감싸지 말 것 — 바깥 툴이 이미 감싸져 있다.
    """
    if not reference_id:
        return json.dumps({
            "error": "reference_id 가 필요합니다.",
            "retry": "QAI_REFERENCE_CONTEXT 의 reference_id 값을 그대로 넣어 "
                     "이 도구를 다시 호출하세요. 계산은 아직 실행되지 않았습니다.",
        }, ensure_ascii=False)

    source_data = await prepare_source_data(
        reference_id=reference_id, source_refs=source_refs)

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

    # ⚠️ output_meanings 의 키는 **탭 제목**이다(_build_outputs 가 meanings.get(title)
    #    으로 찾는다). 원래는 f"{TOOL_NAME} 결과" 라는 키를 줘서 어떤 탭과도 매칭되지
    #    않았고 meaning 이 전부 title 로 떨어졌다(get_lot_info 에서 같은 사고).
    output_meanings = {
        "result": f"조회 조건 {args_summary(args)} 의 CPK/PPK 계산 결과",
        "rawdata": "계산에 사용된 계측 원본 데이터",
    }

    return await finish_tool_execution(
        reference_id=reference_id,
        source_refs=source_refs,
        args=args,
        tool_name=TOOL_NAME,
        result_id=result_id,
        tabs=tabs,
        output_meanings=output_meanings,
        content=result.get("content"),
        summary=result.get("summary"),
    )


def register(server) -> None:
    server.tool(
        _cancel.cancellable(extract_cpk_ppk_mcp),   # 정지 지원(등록 전에 감싼다)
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
    )
