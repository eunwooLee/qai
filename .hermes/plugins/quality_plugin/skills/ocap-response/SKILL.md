---
name: ocap-response
description: 이상/알람 발생 시 OCAP(대응 절차)을 찾아 안내하는 절차.
---

## When to Use
설비 알람·이상치·규격 이탈이 확인되어 "어떻게 대응해야 하나?"를 물을 때.

## Procedure
1. `audit_alarm()` — 관련 설비 알람/이상 이력을 조회해 상황을 파악한다.
2. `query_quality_data()` — 이상 시점 전후 품질 데이터를 조회해 영향 범위를 본다.
3. `search_quality_documents()` — 해당 이상 유형의 OCAP/표준 대응 절차 문서를 검색한다.
4. 문서 절차를 사용자 상황에 맞게 단계로 정리해 안내한다.

## Pitfalls
- 대응 절차는 문서 근거(search_quality_documents 결과)에 기반해 제시한다 — 임의 지시 금지.
- 권한/안전 관련 조치는 담당 부서·승인 절차를 함께 안내한다.

## Verification
- 상황 파악 → 근거 문서 → 구체적 대응 단계 순으로 제시했는가.
