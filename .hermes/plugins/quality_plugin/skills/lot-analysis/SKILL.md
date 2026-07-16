---
name: lot-analysis
description: 특정 LOT의 이상/품질을 분석할 때 어떤 Tool을 어떤 순서로 쓸지 안내하는 절차.
---

## When to Use
사용자가 특정 LOT의 상태·이상·불량 원인을 묻거나, "이 lot 왜 이래?" 류의 분석을 요청할 때.

## Procedure
1. `query_quality_data()` — 해당 LOT의 품질 데이터(불량률/수율/측정치)를 자연어로 조회한다.
2. `get_lot_info()` — LOT 정보(공정/설비 진행 등)를 확인한다.
3. `spc_grade_item()` — 관련 SPC GRADE 항목 기준을 조회해 기준 대비 위치를 본다.
4. (필요 시) `cpk_ppk_calculation()` — 지표 이상이 의심되면 공정능력(CPK/PPK)을 확인한다.
5. (근거 필요 시) `search_quality_documents()` — 관련 표준/절차 문서를 찾아 판단 근거를 보강한다.

## Pitfalls
- LOT ID가 불명확하면 추측하지 말고 사용자에게 되묻는다.
- 데이터 표/SQL은 화면에 이미 렌더되므로 답변에서 재출력하지 않는다(요약·해석만).
- 결정적 계산(CPK 공식 등)은 Tool 내부에서 수행된다 — 값을 임의로 만들지 않는다.

## Verification
- 결론을 먼저 말하고 근거 수치를 짚었는가.
- 조회 결과에 없는 내용을 지어내지 않았는가.
