# 사용 가능한 데이터

## 데이터베이스 연결 정보

현재 Q:AI는 아래 데이터베이스에 연결되어 있습니다.

| 항목 | 내용 |
|------|------|
| DB 종류 | Snowflake |
| 스키마 | QAI_SCHEMA |
| 업데이트 주기 | 실시간 |

---

## 주요 테이블 목록

### 생산 / 품질

| 테이블명 | 설명 | 주요 컬럼 |
|----------|------|-----------|
| `PROD_RESULT` | 생산 실적 | LOT_ID, PART_ID, QTY, PROD_DT |
| `QC_DEFECT` | 불량 내역 | LOT_ID, DEFECT_CODE, DEFECT_QTY, CHECK_DT |
| `QC_SPC` | SPC 측정 데이터 | LOT_ID, PARAM_ID, VALUE, MEASURE_DT |
| `INSPECTION` | 검사 결과 | LOT_ID, INSP_TYPE, RESULT, INSP_DT |

### 자재 / 재고

| 테이블명 | 설명 | 주요 컬럼 |
|----------|------|-----------|
| `MATERIAL` | 자재 마스터 | MATERIAL_ID, NAME, UNIT, SPEC |
| `INVENTORY` | 재고 현황 | MATERIAL_ID, WAREHOUSE, QTY, AS_OF_DT |
| `RECEIPT` | 입고 내역 | RECEIPT_ID, MATERIAL_ID, QTY, RECEIPT_DT |

### 설비

| 테이블명 | 설명 | 주요 컬럼 |
|----------|------|-----------|
| `EQUIPMENT` | 설비 마스터 | EQP_ID, NAME, LINE, DEPT |
| `EQP_DOWNTIME` | 설비 다운타임 | EQP_ID, DOWN_DT, UP_DT, REASON |
| `EQP_PM` | 예방보전 이력 | EQP_ID, PM_DT, WORKER, RESULT |

### 인사 / 조직

| 테이블명 | 설명 | 주요 컬럼 |
|----------|------|-----------|
| `EMPLOYEE` | 직원 마스터 | EMP_ID, NAME, DEPT, POSITION |
| `DEPT` | 부서 마스터 | DEPT_ID, DEPT_NAME, PARENT_DEPT |

---

## 조회 시 참고 사항

- 날짜 컬럼은 `YYYY-MM-DD` 형식으로 질문하세요.  
  예) *"2024년 1월 불량 현황"*, *"지난 3개월 생산 실적"*
- 테이블명을 몰라도 됩니다. 자연어로 질문하면 AI가 적절한 테이블을 선택합니다.
- 민감 정보(급여, 개인정보 등)는 권한에 따라 조회가 제한될 수 있습니다.

---

## 데이터 갱신 이력

| 날짜 | 변경 내용 |
|------|-----------|
| 2024-01 | QC_SPC 테이블 신규 추가 |
| 2024-03 | INVENTORY 컬럼 구조 변경 |
| 2024-06 | EQP_PM 테이블 신규 추가 |
