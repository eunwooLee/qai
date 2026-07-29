---
name: cpk-review
description: 공정능력(CPK/PPK) 검토 요청 시의 절차.
---

## When to Use
사용자가 특정 항목/공정의 공정능력(CPK/PPK), 규격 대비 산포, 능력 부족 여부를 물을 때.

## Procedure
1. `spc_grade_item()` — 대상 항목의 SPC 기준(규격/등급)을 먼저 확인한다.
2. `cpk_ppk_calculation()` — 대상 LOT/항목의 CPK/PPK를 계산한다.
3. (추세 필요 시) `query_quality_data()` — 기간별 측정치 추이를 조회해 산포 변화를 본다.
4. (기준 근거) `search_quality_documents()` — 관리 기준/판정 절차 문서를 참조한다.

## Pitfalls
- CPK/PPK 값은 반드시 Tool 계산 결과를 쓴다(임의 산출 금지).
- 규격(USL/LSL) 없이 능력지수를 논하지 않는다 — 기준부터 확인.

## Verification
- 기준(규격/등급) → 계산값 → 판정 순으로 논리가 이어졌는가.
