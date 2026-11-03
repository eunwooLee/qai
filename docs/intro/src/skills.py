"""소개 슬라이드의 '바로 쓸 수 있는 스킬' 장들 — 목록은 여기 한 곳에서 고친다(build_intro.py 가 읽는다).

SKILLS = [(영역, 스킬 이름, 성격, 한 줄 설명), …]   성격: "조회·분석" | "분석·자료작성"
PAGES  = 장마다 (왼쪽 영역들, 오른쪽 영역들)
"""
from html import escape

Q, R = "조회·분석", "분석·자료작성"
SKILLS = [
    ("Internal Audit", "internal-audit-cause-analysis", Q, "지적사항 → 원인 → 시정 → 예방조치 연계성 분석, 차기 감사 방향 제안"),
    ("Internal Audit", "excursion-audit-recurrence-prevention", R, "사고 원인·대책(CAPA)으로 근본원인 도출, 재발방지 감사 아젠다 제안"),
    ("Product · WIP", "product-info-analysis-workflow", Q, "제품/공법 기준 재공 · 진행이력 · FAB IN-OUT · 수율 통합 조회"),
    ("Product · WIP", "metro-rate-by-wip-top-n", Q, "재공 상위 N개 공법의 SPC A GRADE 계측률 조회"),
    ("Product · WIP", "wip-top-interlock-analysis", Q, "재공 상위 N개 공법의 SPC/FDC 인터락 수 비교 보고서"),
    ("Product · WIP", "wip-by-line-report", R, "라인별 재공 Top N 공정 · 비중 · 고객사 HTML 보고서"),
    ("Product · WIP", "qai-product-analysis-nike-report", R, "제품/공법 분석 HTML 보고서 템플릿(재공 · 진행이력 · 수율)"),
    ("METRO", "spc-a-grade-cpk-ppk-calculation", Q, "SPC A GRADE 항목 CPK/PPK 계산 · 등급별 요약"),
    ("METRO", "qai-cpk-calculation-workflow", Q, "SPC GRADE 항목 추출 → CPK/PPK 계산"),
    ("METRO", "metro-rate-html-report", R, "계측률 분석 결과 HTML 보고서"),
    ("METRO", "yms-fab-trend-chart", R, "YMS FAB TREND 기반 SPC 차트 HTML 보고서"),
    ("METRO", "eds-yield-chart-analysis", R, "EDS 수율 상위 STEP별 주간 추이 차트"),
    ("INTLK", "interlock-rate-workflow", Q, "SPC/FDC 인터락율 계산"),
    ("INTLK", "spc-interlock-setup-analysis", Q, "SPC A GRADE 인터락 셋업 기준정보 조회 · WARNING 분석"),
    ("Excursion (사고)", "excursion-product-search-tips", Q, "제품/노드 기준 사고 조회 (공법 → 사고번호 → 상세)"),
    ("Excursion (사고)", "excursion-spec-interpretation", Q, "사고 데이터 컬럼 · 등급 · 요인 분류 해석 가이드"),
    ("Excursion (사고)", "excursion-cause-analysis", Q, "5-why 원인 키워드 추출, CAPA 대책 유효성 평가"),
    ("Excursion (사고)", "excursion-tbt-keyword-search", R, "키워드 기반 유사사고 검색 → HTML 보고서"),
    ("Excursion (사고)", "similar-fab-incident-analysis", R, "유사 사고 현상 · 원인 · 대책 3축 비교, 예방책 제안"),
    ("Excursion (사고)", "structured-excursion-deep-analysis", R, "COPQ 상위 사고의 유사사고 심화분석 · 인사이트 보고서"),
    ("STEP 기준정보", "new-ppid-comparison", Q, "두 제품/공법을 비교해 신규 PPID 도출"),
    ("STEP 기준정보", "new-ppid-eqp-moving", Q, "신규 PPID 호환설비 진행이력, 양산/신규/잔여 분류"),
    ("EQP", "eqp-moving-by-compatible-eqp", Q, "호환설비별 진행이력(MOVING) 통합 분석"),
    ("FDC", "fdc-sensor-spec-validation", Q, "FDC 센서 인터락 SPEC 세팅 정합성 검증"),
    ("NPW", "npw-namas-query", Q, "NPW 준수율 · 인터락 · 산포 · 주간 추이 조회"),
    ("TMAX", "qai-tmax-tttm-answer-format", Q, "TMAX TTTM 준수율 · 일치율 결과 정리"),
    ("문서 · 역량 정리", "qai-html-reporting", R, "분석 결과 HTML 보고서 작성 규칙"),
    ("문서 · 역량 정리", "qai-agent-capability-docs", R, "WAVE 역량 맵 HTML 생성 · 갱신"),
]

PAGES = [
    (["Internal Audit", "Product · WIP"], ["METRO", "INTLK"]),
    (["Excursion (사고)", "STEP 기준정보"], ["EQP", "FDC", "NPW", "TMAX", "문서 · 역량 정리"]),
]


def _col(areas):
    out = []
    for area in areas:
        rows = [s for s in SKILLS if s[0] == area]
        out.append(f'<div class="sg-h">{escape(area)} <em>{len(rows)}</em></div>')
        for _, name, kind, desc in rows:
            k = "q" if kind == Q else "r"
            out.append(f'<div class="sg-r"><div class="sg-n"><code>/{escape(name)}</code>'
                       f'<span class="sg-k {k}">{escape(kind)}</span></div><div class="sg-d">{escape(desc)}</div></div>')
    return f'<div class="sg-col">{"".join(out)}</div>'


def slides(start_no):
    total = len(SKILLS)
    nq = sum(1 for s in SKILLS if s[2] == Q)
    out = []
    for i, (left, right) in enumerate(PAGES, 1):
        out.append(f'''    <!-- {start_no + i - 1} 스킬 목록 {i} -->
    <section class="slide pg skills-pg" data-title="스킬 {i}/{len(PAGES)}" aria-label="{start_no + i - 1}. 바로 쓸 수 있는 스킬 {i}">
      <div class="pg-top"><div><div class="num">06 · SKILLBOOK · {i} / {len(PAGES)}</div><h2>바로 쓸 수 있는 스킬 {total}개</h2>
        <p class="sub">입력창에 <code>/스킬이름</code> 으로 부르면 그 절차대로 진행합니다. 조회·분석 {nq}개 · 분석·자료작성 {total - nq}개</p></div>
        <div class="pg-mark"><i><svg viewBox="0 0 24 24"><use href="#wave-mark"/></svg></i>WAVE</div></div>
      <div class="pg-body sg-two">{_col(left)}{_col(right)}</div>
    </section>
''')
    return "\n".join(out)


CSS = '''
/* ═════════ 스킬 목록 장 ═════════ */
.skills-pg .pg-body { margin-top: 1.4cqw; }
.sg-two { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 2.6cqw; align-content: start; align-items: start; }
.sg-col { display: grid; gap: 0.35cqw; }
.sg-h { margin-top: 0.7cqw; font-size: 1cqw; font-weight: 800; color: var(--navy-700); border-bottom: 1.5px solid var(--line); padding-bottom: 0.3cqw; }
.sg-col .sg-h:first-child { margin-top: 0; }
.sg-h em { font-style: normal; font: 800 0.75cqw/1 var(--font-en); background: var(--navy-700); color: #fff; border-radius: 99px; padding: 0.15cqw 0.45cqw; margin-left: 0.3cqw; vertical-align: 0.1cqw; }
.sg-r { padding: 0.35cqw 0 0.4cqw; border-bottom: 1px solid #eef2f7; }
.sg-n { display: flex; align-items: center; gap: 0.6cqw; }
.sg-n code { font-family: var(--font-mono); font-size: 0.9cqw; font-weight: 500; color: var(--ink); background: none; padding: 0; }
.sg-k { margin-left: auto; flex: none; font-size: 0.72cqw; font-weight: 700; border-radius: 99px; padding: 0.1cqw 0.55cqw; }
.sg-k.q { background: var(--blue-soft); color: var(--navy-700); }
.sg-k.r { background: var(--amber-soft); color: var(--amber-ink); }
.sg-d { margin-top: 0.15cqw; font-size: 0.92cqw; line-height: 1.45; color: var(--ink-soft); }
'''
