"""소개 슬라이드의 '연결된 품질 툴' 장들 — 목록은 여기 한 곳에서 고친다(build_intro.py 가 읽는다).

TOOLS = [(큰 분류, 영역, 툴명, 기능, [연동 스킬…]), …]
PAGES = 표 한 장에 넣을 (영역 목록, 제목)
"""
from html import escape

TOOLS = [
    ("데이터 조회", "Product", "quality_product_fab_inout", "FAB 투입(fab-in)/산출(fab-out) 물량 조회, P/E type별 집계", ["product-info-analysis-workflow"]),
    ("데이터 조회", "Product", "quality_product_product_info", "조회 조건에 따른 제품정보 조회 (라인/공법/제품명/노드/고객/Part ID)",
     ["eqp-moving-by-compatible-eqp", "excursion-product-search-tips", "new-ppid-comparison", "product-info-analysis-workflow",
      "qai-cpk-calculation-workflow", "spc-a-grade-cpk-ppk-calculation", "spc-interlock-setup-analysis", "wip-top-interlock-analysis",
      "metro-rate-html-report", "wip-by-line-report"]),
    ("데이터 조회", "Product", "quality_product_wip_summary", "라인 내 LOT/WAFER 재공(현재공) 조회, 라인/공법/STEP별 집계",
     ["metro-rate-by-wip-top-n", "product-info-analysis-workflow", "wip-top-interlock-analysis", "wip-by-line-report"]),
    ("데이터 조회", "LOT", "quality_lot_affect_lot", "사고 LOT 정보 조회, 사고명/최초보고일/Affect 구간", ["excursion-product-search-tips"]),
    ("데이터 조회", "LOT", "quality_lot_get_lot_info", "ROOT LOT ID로 LOT 정보 테이블 조회, LOT 이력·속성", []),
    ("데이터 조회", "EQP", "quality_eqp_eqp_down", "설비 DOWN 이력, DOWN START/END 시점·사유 확인", []),
    ("데이터 조회", "EQP", "quality_eqp_eqp_info", "설비 마스터 기준정보 (area/모델명/타입/챔버)", ["eqp-moving-by-compatible-eqp"]),
    ("데이터 조회", "EQP", "quality_eqp_eqp_moving", "설비(챔버)/STEP별 MOVING(진행이력 WAFER 매수) 조회",
     ["eqp-moving-by-compatible-eqp", "new-ppid-eqp-moving", "product-info-analysis-workflow"]),
    ("데이터 조회", "EQP", "quality_eqp_eqp_step_arrg", "제품 step별 호환설비 리스트, STEP의 PPID 조회", ["eqp-moving-by-compatible-eqp", "new-ppid-eqp-moving"]),
    ("데이터 조회", "METRO·SPC", "quality_metro_distinct_count", "step/item별 distinct 계측 Wafer 조회 및 계측수 count", ["metro-rate-html-report"]),
    ("데이터 조회", "METRO·SPC", "quality_metro_get_spc_grade_item", "공정/공법별 SPC Grade Item 조회, 동적 필터링",
     ["metro-rate-by-wip-top-n", "qai-cpk-calculation-workflow", "spc-a-grade-cpk-ppk-calculation", "spc-interlock-setup-analysis", "metro-rate-html-report"]),
    ("데이터 조회", "METRO·SPC", "quality_metro_spc_integrated_setting", "SPC 통합 기준정보 (Control limit, Chart class, 인터락 셋업)", ["spc-interlock-setup-analysis"]),
    ("데이터 조회", "METRO·SPC", "quality_metro_yms_fab_trend", "YMS FAB TREND 데이터, 계측값/SPEC/SPC LIMIT/진행설비 조인",
     ["metro-rate-by-wip-top-n", "metro-rate-html-report"]),
    ("데이터 조회", "STEP", "quality_step_prc_metro_step_map", "계측/검사 STEP_SEQ → 생산 STEP_SEQ 매핑 기준정보", []),
    ("데이터 조회", "EDS", "quality_eds_bin", "EDS 수율(Yield)/BIN 조회, wafer 단위 + chip 단위", ["product-info-analysis-workflow", "eds-yield-chart-analysis"]),
    ("데이터 조회", "ABNORMAL", "quality_abnormal_fmea_info", "FMEA 정보 조회, 동적 필터링 (PFMEA 이력/세부 내용)", []),
    ("데이터 조회", "ABNORMAL", "quality_abnormal_interlock", "인터락 rawdata (ALPS/ALPSOCAP/SPC/FDC/NPW/DCOP), 타입별 필터",
     ["interlock-rate-workflow", "wip-top-interlock-analysis"]),
    ("데이터 조회", "ESPEC", "espec_process_flow_pro_id", "E-SPEC API 공정흐름도(PCS) 조회, 공정별/공법별", []),
    ("데이터 조회", "사고(Excursion)", "quality_excursion_structured_excursion_list", "정형화된 사고 목록, 부서/시간/등급/Affect/COPQ 필터",
     ["excursion-product-search-tips", "excursion-tbt-keyword-search", "structured-excursion-deep-analysis"]),
    ("데이터 조회", "FDC", "quality_fdc_sensor_integrated_spec", "FDC 센서 통합 SPEC 정보 조회 (인터락 기준정보)", ["fdc-sensor-spec-validation"]),
    ("데이터 조회", "SQL", "query_quality_data", "자연어 → SQL 자동 생성, 불량률/수율/추이 분석·집계", ["qai-agent-capability-docs"]),
    ("데이터 조회", "변경(Change)", "quality_change_racb_info", "RACB 변경점 정보 조회 (라인/부서/상태/level/title)", []),
    ("데이터 조회", "Internal Audit", "quality_internal_audit_action", "내부감사(Internal Audit) 리스트·부적합/예방조치 현황 조회 (query_mode: list/nonconformance/all)",
     ["internal-audit-cause-analysis"]),
    ("데이터 조회", "NPW", "quality_npw_namas", "NPW(비제품 웨이퍼) 검증 데이터 조회 — S3 NAMAS/ 11개 데이터셋(계측/SPC/산포/R-term/주간 준수율)", ["npw-namas-query"]),
    ("데이터 조회", "TMAX", "quality_tmax (fdc/alarm/mcc/ec/apc)",
     "TMAX TTTM 준수율·불일치(FAIL)·추이 조회 — FDC/ALARM/MCC/EC/APC 5개 카테고리 툴 묶음 (data_level: SUMMARY_AREA/LINE/MODEL/PROCID)",
     ["qai-tmax-tttm-answer-format"]),
    ("분석", "METRO", "quality_metro_extract_cpk_ppk", "FAB 데이터 추출 → CPK/PPK 지표 계산, Step/Item별", []),
    ("분석", "METRO", "quality_metro_metro_rate", "계측률(=측정매수/MOVING) 계산, MAIN STEP별 LOT/WF 기준", ["metro-rate-by-wip-top-n"]),
    ("분석", "ABNORMAL", "quality_abnormal_interlock_rate", "인터락율 계산 = 인터락건수 / MOVING 또는 계측수 (SPC/FDC)", ["interlock-rate-workflow"]),
    ("분석", "사고(Excursion)", "quality_excursion_tbt", "Excursion TBT 검색, Knox Beta API → LLM 요약 → 구조화",
     ["excursion-tbt-keyword-search", "structured-excursion-deep-analysis"]),
    ("분석", "데이터검증", "quality_validation_column_check", "source_refs DataFrame 검증 규칙 적용, PASS/FAIL/SKIP 판정", ["fdc-sensor-spec-validation"]),
    ("문서 검색", "RAG", "search_quality_documents", "표준/절차/OCAP 문서 검색 (RAG), db_key 선택 가능", ["internal-audit-cause-analysis"]),
    ("자료 작성", "메일", "qai_prepare_mail", "HTML 본문+조회 결과 첨부로 메일 발송 준비 (실제 발송은 화면 [보내기])",
     ["fdc-sensor-spec-validation", "qai-agent-capability-docs"]),
]

# 표 한 장 = (큰 분류, 영역들, 제목)
PAGES = [
    ("데이터 조회", ["Product", "LOT", "EQP"], "데이터 조회 툴 ① — 제품 · LOT · 설비"),
    ("데이터 조회", ["METRO·SPC", "STEP", "EDS", "ABNORMAL", "ESPEC"], "데이터 조회 툴 ② — 계측·SPC · 수율 · 이상"),
    ("데이터 조회", ["사고(Excursion)", "FDC", "SQL", "변경(Change)", "Internal Audit", "NPW", "TMAX"], "데이터 조회 툴 ③ — 사고 · FDC · SQL · 감사 · TMAX"),
    (None, None, "분석 · 문서 검색 · 자료 작성 툴"),
]
KINDS = [("데이터 조회", "i-db"), ("분석", "i-calc"), ("문서 검색", "i-doc"), ("자료 작성", "i-mail")]


def _count(pred):
    return sum(1 for t in TOOLS if pred(t))


def _skills(names):
    if not names:
        return '<span class="none">—</span>'
    return "".join(f'<span class="sk">{escape(n)}</span>' for n in names)


def _mark():
    return ('<div class="pg-mark"><i><svg viewBox="0 0 24 24"><use href="#wave-mark"/></svg></i>WAVE</div>')


def overview(no):
    total = len(TOOLS)
    tiles = "".join(
        f'<div class="st-tile"><div class="ic"><svg><use href="#{ic}"/></svg></div>'
        f'<b>{_count(lambda t, k=k: t[0] == k)}</b><span>{k} 툴</span></div>' for k, ic in KINDS)
    seen, chips = [], []
    for kind, area, *_ in TOOLS:
        key = (kind, area)
        if key in seen:
            continue
        seen.append(key)
        n = _count(lambda t, key=key: (t[0], t[1]) == key)
        chips.append(f'<span class="ar{" ar-an" if kind != "데이터 조회" else ""}">{escape(area)}<em>{n}</em></span>')
    return f'''    <!-- {no} 품질 툴 한눈에 -->
    <section class="slide pg" data-title="툴 한눈에" aria-label="{no}. 연결된 품질 툴">
      <div class="pg-top"><div><div class="num">03 · TOOLS</div><h2>연결된 품질 툴 {total}개</h2>
        <p class="sub">툴 이름을 외울 필요는 없습니다. 질문을 보면 WAVE 가 알맞은 툴을 골라 씁니다. 이름은 <code>quality_&lt;영역&gt;_&lt;기능&gt;</code> 규칙입니다.</p></div>
        {_mark()}</div>
      <div class="pg-body" style="grid-template-rows:auto auto; align-content:start;">
        <div class="st-row"><div class="st-total"><b>{total}</b><span>전체 툴</span></div>{tiles}</div>
        <div class="c soft"><div class="tag">영역별 · 파랑 = 데이터 조회, 주황 = 분석·문서·자료 작성</div>
          <div class="ar-wrap">{"".join(chips)}</div>
          <span>각 툴 옆의 <b style="display:inline;font-size:inherit">연동 스킬</b>은 그 툴을 쓰는 스킬 절차입니다. 스킬로 부르면 정해진 순서대로 여러 툴을 이어서 씁니다.</span>
        </div>
      </div>
    </section>
'''


def table_page(no, kind, areas, title, idx, pages):
    if kind is None:
        rows_src = [t for t in TOOLS if t[0] != "데이터 조회"]
        group_key = lambda t: f"{t[0]} · {t[1]}"
    else:
        rows_src = [t for t in TOOLS if t[0] == kind and t[1] in areas]
        group_key = lambda t: t[1]
    body, last = [], None
    for t in rows_src:
        g = group_key(t)
        if g != last:
            n = sum(1 for r in rows_src if group_key(r) == g)
            body.append(f'<tr class="grp"><td colspan="3">{escape(g)} <em>{n}</em></td></tr>')
            last = g
        body.append(f'<tr><td class="tn2">{escape(t[2])}</td><td>{escape(t[3])}</td><td>{_skills(t[4])}</td></tr>')
    sub = (f"{kind} 툴 {sum(1 for t in TOOLS if t[0] == kind)}개 중 {len(rows_src)}개" if kind
           else f"분석 {_count(lambda t: t[0] == '분석')} · 문서 검색 {_count(lambda t: t[0] == '문서 검색')} · 자료 작성 {_count(lambda t: t[0] == '자료 작성')}")
    return f'''    <!-- {no} 툴 표 {idx} -->
    <section class="slide pg tools-pg" data-title="툴 {idx}/{pages}" aria-label="{no}. {escape(title)}">
      <div class="pg-top"><div><div class="num">03 · TOOLS · {idx} / {pages}</div><h2>{escape(title)}</h2>
        <p class="sub">{sub}</p></div>
        {_mark()}</div>
      <div class="pg-body" style="align-content:start;">
        <table class="tt"><colgroup><col style="width:30%"><col style="width:36%"><col style="width:34%"></colgroup>
          <thead><tr><th>툴명</th><th>기능</th><th>연동 스킬</th></tr></thead>
          <tbody>{"".join(body)}</tbody></table>
      </div>
    </section>
'''


def slides(start_no):
    out = [overview(start_no)]
    for i, (kind, areas, title) in enumerate(PAGES, 1):
        out.append(table_page(start_no + i, kind, areas, title, i, len(PAGES)))
    return "\n".join(out)


CSS = '''
/* ═════════ 품질 툴 장 ═════════ */
.st-row { display: grid; grid-template-columns: 1.15fr repeat(4, minmax(0, 1fr)); gap: 1.1cqw; }
.st-total, .st-tile { border-radius: 1.1cqw; padding: 1.5cqw 1.6cqw; min-height: 12cqw; display: flex; flex-direction: column; justify-content: flex-end; min-width: 0; }
.st-total { background: var(--navy-900); color: #fff; }
.st-total b { font: 900 4.6cqw/1 var(--font-en); }
.st-total span { margin-top: 0.4cqw; font-size: 1.1cqw; color: var(--on-navy); }
.st-tile { background: var(--paper); border: 1px solid var(--line); }
.st-tile .ic { width: 2.6cqw; height: 2.6cqw; border-radius: 0.75cqw; background: var(--blue-soft); color: var(--navy-700); display: grid; place-items: center; margin-bottom: auto; }
.st-tile .ic svg { width: 1.4cqw; height: 1.4cqw; }
.st-tile b { margin-top: 1cqw; font: 800 2.8cqw/1 var(--font-en); color: var(--ink); }
.st-tile span { margin-top: 0.3cqw; font-size: 1.02cqw; color: var(--ink-soft); }
.ar-wrap { display: flex; flex-wrap: wrap; gap: 0.7cqw; margin: 1.2cqw 0 1.4cqw; }
.ar { display: inline-flex; align-items: center; gap: 0.5cqw; font-size: 1.15cqw; font-weight: 700; color: var(--navy-700); background: var(--paper); border: 1px solid var(--blue-soft); border-radius: 99px; padding: 0.35cqw 0.5cqw 0.35cqw 0.9cqw; }
.ar em { font: 800 0.85cqw/1 var(--font-en); font-style: normal; background: var(--navy-700); color: #fff; border-radius: 99px; padding: 0.25cqw 0.5cqw; }
.ar.ar-an { color: var(--amber-ink); border-color: #fde3b0; }
.ar.ar-an em { background: var(--amber-ink); }
.tools-pg { padding-bottom: 2.6cqw; }
.tools-pg .pg-body { margin-top: 1cqw; }
.tt { width: 100%; border-collapse: collapse; table-layout: fixed; font-size: 0.95cqw; }
.tt th { text-align: left; font-size: 0.78cqw; font-weight: 700; color: var(--ink-mute); letter-spacing: 0.04em; padding: 0 0.8cqw 0.5cqw; border-bottom: 1.5px solid var(--line); }
.tt td { padding: 0.42cqw 0.8cqw; border-bottom: 1px solid #eef2f7; vertical-align: top; line-height: 1.45; color: var(--ink-soft); }
.tt tr.grp td { background: var(--paper-soft); color: var(--navy-700); font-weight: 800; font-size: 0.92cqw; padding: 0.4cqw 0.8cqw; border-bottom: none; }
.tt tr.grp em { font-style: normal; font: 800 0.75cqw/1 var(--font-en); background: var(--navy-700); color: #fff; border-radius: 99px; padding: 0.15cqw 0.45cqw; margin-left: 0.3cqw; vertical-align: 0.1cqw; }
.tt td.tn2 { font-family: var(--font-mono); font-size: 0.86cqw; font-weight: 500; color: var(--ink); word-break: break-all; }
.tt .sk { display: inline-block; font-family: var(--font-mono); font-size: 0.7cqw; line-height: 1.35; background: var(--blue-faint); color: var(--navy-700); border-radius: 0.3cqw; padding: 0.08cqw 0.4cqw; margin: 0.08cqw 0.25cqw 0.08cqw 0; word-break: break-all; }
.tt .none { color: var(--ink-mute); }
'''
