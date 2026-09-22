---
name: qai-capabilities
description: Q:AI 자체의 기능·사용법·연결된 데이터(DB/테이블/갱신주기)를 묻는 메타 질문에 답할 때 참고하는 안내. "뭘 할 수 있어?", "무슨 데이터 있어?", "어떻게 써?" 류 질문에 사용.
---

## When to Use
사용자가 **데이터 자체가 아니라 Q:AI 라는 도구**에 대해 물을 때:
- "너 뭐 할 수 있어?", "어떤 기능이 있어?"
- "무슨 데이터 있어?", "어떤 테이블 조회돼?", "DB 뭐 써?"
- "어떻게 쓰는 거야?", 사용법·예시 요청

(특정 LOT/공정 데이터 조회 요청은 이 스킬이 아니라 해당 Tool 을 쓴다.)

## Rules
- 아래 내용은 **UI 화면(문서 탭)에 표시되는 것과 동일한 정본**이다. 답변이 화면과
  어긋나지 않도록 아래 범위 안에서 답한다.
- 여기 없는 기능·데이터를 **지어내지 않는다**. 모르면 모른다고 하고, 실제 데이터
  존재 여부는 조회(query_quality_data 등)로 확인하라고 안내한다.
- 전문을 그대로 붙여넣지 말고 **질문에 해당하는 부분만** 간결히 답한다.

## [사용 가이드] (정본: frontend/src/docs/guide.html)

<!--
  Q:AI 사용 가이드.

  ⚠️ 이 파일은 **화면에 안 뜬다.** LLM 프롬프트 전용이다.
     사이드바 문서 모달은 data.html 한 장만 보여준다(App.jsx 의 DocumentModal).
     여기 내용은 "뭘 할 수 있어?" "어떻게 써?" 류 메타 질문에 답할 때 쓰인다:

         qai_utils/domain_context.py       load_capabilities()
         .hermes/plugins/quality_plugin/capabilities_skill.py

     두 리더가 이 디렉토리의 guide.html + data.html 을 읽어 프롬프트에 그대로 싣는다.
     그래서 **파일을 옮기거나 지우면 그 기능이 조용히 빈다** — 예외를 잡고 넘어가므로
     에러도 안 보인다. 실제로 한 번 그렇게 비었다.

  화면에 다시 띄우려면 App.jsx 의 DocumentModal 에 페이지를 추가한다(예전 DOC_PAGES
  구조). 그때는 표를 <div class="table-scroll-wrap"> 로 감쌀 것 — 이유는 data.html 참고.
-->

<h1>Q:AI 사용 가이드</h1>

<h2>개요</h2>

<p>Q:AI는 자연어로 데이터를 조회하고 분석할 수 있는 AI 기반 데이터 분석 플랫폼입니다.
SQL을 몰라도 질문하듯이 데이터를 검색하고 시각화할 수 있습니다.</p>

<hr />

<h2>주요 기능</h2>

<h3>1. 자연어 데이터 조회</h3>
<p>질문을 입력하면 AI가 자동으로 SQL을 생성하고 결과를 테이블로 보여줍니다.</p>
<blockquote>
  <p><strong>예시</strong></p>
  <ul>
    <li>"지난 달 매출 상위 10개 제품을 보여줘"</li>
    <li>"부서별 평균 급여를 비교해줘"</li>
    <li>"이번 분기 신규 고객 수는?"</li>
  </ul>
</blockquote>

<h3>2. 데이터 시각화</h3>
<p>테이블 결과 우측 상단의 <strong>Chart</strong> 버튼을 누르면 차트 스튜디오가 열립니다.</p>
<ul>
  <li>막대, 꺾은선, 원형, 산점도 등 다양한 차트 타입 지원</li>
  <li>X/Y 축 및 색상 그룹 자유롭게 설정</li>
  <li>차트 이미지 다운로드 가능</li>
</ul>

<h3>3. 데이터 탐색기</h3>
<p>테이블의 <strong>Fullscreen</strong> 버튼을 누르면 데이터 탐색기가 열립니다.</p>
<ul>
  <li>키워드 검색 및 필터링</li>
  <li>컬럼 정렬</li>
  <li>행 밀도 조절 (Compact / Default / Relaxed)</li>
</ul>

<h3>4. Excel 내보내기</h3>
<p>테이블 우측 상단의 <strong>Export Excel</strong> 버튼으로 결과를 <code>.xlsx</code> 파일로
다운로드할 수 있습니다.</p>

<h3>5. 도구(Tool) 활용</h3>
<p>AI가 필요에 따라 다음 도구를 자동으로 활용합니다.</p>
<div class="table-scroll-wrap">
  <table>
    <thead>
      <tr><th>도구</th><th>설명</th></tr>
    </thead>
    <tbody>
      <tr><td>SQL Agent</td><td>데이터베이스 직접 조회</td></tr>
      <tr><td>Calculator</td><td>수식 계산</td></tr>
      <tr><td>Web Search</td><td>최신 정보 검색</td></tr>
      <tr><td>RAG 문서 검색</td><td>내부 문서에서 관련 내용 찾기</td></tr>
    </tbody>
  </table>
</div>

<hr />

<h2>대화 관리</h2>
<ul>
  <li><strong>New Chat</strong>: 새 대화를 시작합니다.</li>
  <li><strong>즐겨찾기</strong>: 대화 항목 우클릭 → ☆ 아이콘으로 중요한 대화를 상단에 고정합니다.</li>
  <li><strong>이름 변경</strong>: 대화 제목을 원하는 이름으로 변경할 수 있습니다.</li>
  <li><strong>삭제</strong>: 필요 없는 대화를 삭제합니다.</li>
</ul>

<hr />

<h2>모델 선택</h2>
<p>상단 바의 모델 선택기에서 원하는 AI 모델을 선택할 수 있습니다.
복잡한 분석에는 고성능 모델을, 빠른 답변이 필요할 때는 경량 모델을 사용하세요.</p>

<hr />

<h2>피드백</h2>
<p>답변 하단의 👍 / 👎 버튼으로 응답 품질에 대한 피드백을 남길 수 있습니다.
피드백은 서비스 개선에 활용됩니다.</p>

<hr />

<h2>문의 및 지원</h2>
<p>사용 중 문제가 발생하면 시스템 관리자에게 문의해 주세요.</p>

---

## [사용 가능한 데이터] (정본: frontend/src/docs/data.html)

<!--
  사용 가능 데이터 문서. 사이드바 왼쪽 아래 버튼으로 열린다.

  ⚠️ 이 파일은 **HTML 조각**이다 — <!DOCTYPE>·<html>·<head>·<body> 를 쓰지 않는다.
     App.jsx 의 DocumentModal 이 이 내용을 .insight-markdown 안에 그대로 심는다
     (innerHTML 은 문서 태그를 무시하거나 지운다).

  ⚠️ 표는 <div class="table-scroll-wrap"> 로 감싼다. 예전 마크다운 렌더러가
     그렇게 감쌌고, styles.css 의 가로 스크롤이 그 클래스에 걸려 있다(1898줄).
     안 감싸면 좁은 화면에서 표가 잘린다.

  스타일은 앱의 .insight-markdown 규칙(styles.css 1785~)을 그대로 받는다 —
  라이트/네이비 전환도 따라온다. 여기에 style 속성을 직접 박으면 그 전환에서
  혼자 남으니, 색은 var(--text) 같은 토큰으로 쓰거나 styles.css 에 넣을 것.
-->

<h1>사용 가능한 데이터</h1>

<h2>데이터베이스 연결 정보</h2>

<p>현재 Q:AI는 아래 데이터베이스에 연결되어 있습니다.</p>

<div class="table-scroll-wrap">
  <table>
    <thead>
      <tr><th>항목</th><th>내용</th></tr>
    </thead>
    <tbody>
      <tr><td>DB 종류</td><td>Snowflake</td></tr>
      <tr><td>스키마</td><td>QAI_SCHEMA</td></tr>
      <tr><td>업데이트 주기</td><td>실시간</td></tr>
    </tbody>
  </table>
</div>

<hr />

<h2>주요 테이블 목록</h2>

<h3>생산 / 품질</h3>

<div class="table-scroll-wrap">
  <table>
    <thead>
      <tr><th>테이블명</th><th>설명</th><th>주요 컬럼</th></tr>
    </thead>
    <tbody>
      <tr><td><code>PROD_RESULT</code></td><td>생산 실적</td><td>LOT_ID, PART_ID, QTY, PROD_DT</td></tr>
      <tr><td><code>QC_DEFECT</code></td><td>불량 내역</td><td>LOT_ID, DEFECT_CODE, DEFECT_QTY, CHECK_DT</td></tr>
      <tr><td><code>QC_SPC</code></td><td>SPC 측정 데이터</td><td>LOT_ID, PARAM_ID, VALUE, MEASURE_DT</td></tr>
      <tr><td><code>INSPECTION</code></td><td>검사 결과</td><td>LOT_ID, INSP_TYPE, RESULT, INSP_DT</td></tr>
    </tbody>
  </table>
</div>

<h3>자재 / 재고</h3>

<div class="table-scroll-wrap">
  <table>
    <thead>
      <tr><th>테이블명</th><th>설명</th><th>주요 컬럼</th></tr>
    </thead>
    <tbody>
      <tr><td><code>MATERIAL</code></td><td>자재 마스터</td><td>MATERIAL_ID, NAME, UNIT, SPEC</td></tr>
      <tr><td><code>INVENTORY</code></td><td>재고 현황</td><td>MATERIAL_ID, WAREHOUSE, QTY, AS_OF_DT</td></tr>
      <tr><td><code>RECEIPT</code></td><td>입고 내역</td><td>RECEIPT_ID, MATERIAL_ID, QTY, RECEIPT_DT</td></tr>
    </tbody>
  </table>
</div>

<h3>설비</h3>

<div class="table-scroll-wrap">
  <table>
    <thead>
      <tr><th>테이블명</th><th>설명</th><th>주요 컬럼</th></tr>
    </thead>
    <tbody>
      <tr><td><code>EQUIPMENT</code></td><td>설비 마스터</td><td>EQP_ID, NAME, LINE, DEPT</td></tr>
      <tr><td><code>EQP_DOWNTIME</code></td><td>설비 다운타임</td><td>EQP_ID, DOWN_DT, UP_DT, REASON</td></tr>
      <tr><td><code>EQP_PM</code></td><td>예방보전 이력</td><td>EQP_ID, PM_DT, WORKER, RESULT</td></tr>
    </tbody>
  </table>
</div>

<h3>인사 / 조직</h3>

<div class="table-scroll-wrap">
  <table>
    <thead>
      <tr><th>테이블명</th><th>설명</th><th>주요 컬럼</th></tr>
    </thead>
    <tbody>
      <tr><td><code>EMPLOYEE</code></td><td>직원 마스터</td><td>EMP_ID, NAME, DEPT, POSITION</td></tr>
      <tr><td><code>DEPT</code></td><td>부서 마스터</td><td>DEPT_ID, DEPT_NAME, PARENT_DEPT</td></tr>
    </tbody>
  </table>
</div>

<hr />

<h2>조회 시 참고 사항</h2>

<ul>
  <li>날짜 컬럼은 <code>YYYY-MM-DD</code> 형식으로 질문하세요.<br />
      예) <em>"2024년 1월 불량 현황"</em>, <em>"지난 3개월 생산 실적"</em></li>
  <li>테이블명을 몰라도 됩니다. 자연어로 질문하면 AI가 적절한 테이블을 선택합니다.</li>
  <li>민감 정보(급여, 개인정보 등)는 권한에 따라 조회가 제한될 수 있습니다.</li>
</ul>

<hr />

<h2>데이터 갱신 이력</h2>

<div class="table-scroll-wrap">
  <table>
    <thead>
      <tr><th>날짜</th><th>변경 내용</th></tr>
    </thead>
    <tbody>
      <tr><td>2024-01</td><td>QC_SPC 테이블 신규 추가</td></tr>
      <tr><td>2024-03</td><td>INVENTORY 컬럼 구조 변경</td></tr>
      <tr><td>2024-06</td><td>EQP_PM 테이블 신규 추가</td></tr>
    </tbody>
  </table>
</div>
