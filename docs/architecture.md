# Q:AI Conversation Architecture (목표 설계)

> 목적: 좋은 사내 모델이 오기 전까지, **"일하는 절차(operating procedure)"만큼은 프런티어 어시스턴트(Claude/GPT급)처럼** 동작하도록 구조를 맞춘다.
> 핵심 원칙: **자연스러움·정확함의 상당 부분은 모델 지능이 아니라 "절차"에서 나온다. 절차는 모델과 무관하게 그래프/프롬프트로 복제할 수 있다.**

이 문서는 압축(요약)으로 대화가 날아가도 설계가 남도록 레포에 박아둔 기준선이다.

---

## 1. 배경 — LangGraph의 역할

LangGraph는 "자연스러운 대화"를 자동으로 만들어주는 프레임워크가 아니라, **복잡한 실행 흐름을 안전하게 제어하는 워크플로우 엔진**이다.
따라서 역할을 다음과 같이 나눈다.

```
LangGraph        = 실행 오케스트레이션(라우팅·재시도·분기)
Conversation/Composer 노드 = 자연스러운 대화 (프롬프트+워크플로우)
pydantic (structured output) = 출력 구조화/검증
Specialist Agents = SQL / RAG / Tool 등 실무 담당
```

LangGraph를 버리지 않고 **역할을 낮춘다.** 새 프레임워크(OpenAI Agents SDK, AutoGen 등) 도입은 불필요 — Conversation Layer는 LangGraph 노드 + 프롬프트로 충분히 구현된다.

---

## 2. 에이전트 행동 규범 (Operating Procedure) — ①~⑧

프런티어 어시스턴트가 답할 때 실제로 밟는 절차. **각 항목은 노드/정책으로 구현 가능**하며, 이것이 이 프로젝트의 "행동 규범"이다.

| # | 행동 | 구현 위치 |
|---|---|---|
| ① | **먼저 의도부터 파악** ("이건 데이터 조회구나") | Triage / Chat Agent |
| ② | **모르면 추측 안 하고 되묻기** ("기간은 최근 3개월로 볼까요?") | 정보부족 감지 → clarify 분기 |
| ③ | **가정을 말로 밝힘** ("스노우는 SNOW로 봤어요") | 프롬프트 정책 + 값 그라운딩 |
| ④ | **추측을 실제로 검증** (DB에 진짜 있는지 조회) | probe 쿼리 (값 그라운딩) |
| ⑤ | **답하기 전 자가 점검** ("숫자 이상 없나") | Validator / Critic |
| ⑥ | **결과를 사람 말로 정리** | Answer Composer |
| ⑦ | **이전 대화 이어받기** | 멀티턴 컨텍스트 (recall_router 등) |
| ⑧ | **불확실하면 솔직히 caveat** | Composer 프롬프트 정책 |

> 복제 가능한 것 = 위 **절차(①~⑧)**. 복제 불가한 것 = 각 노드 안의 **판단 품질(추론·뉘앙스)** → 이는 모델 몫이며, 나중에 모델만 교체하면 구조 재사용으로 자동 향상된다.

---

## 3. 목표 아키텍처

```
User
 ↓
Conversation / Triage Agent   ← 의도 파악(①), 잡담 즉답, 정보부족 시 되묻기(②③), 멀티턴 맥락(⑦)
 ↓
Supervisor (라우팅)
 ├─ SQL Agent          ← 값 그라운딩(④) 포함
 ├─ RAG Agent
 ├─ Tool Agent
 └─ (필요 시) Chart / Analysis Agent
 ↓
Validator / Critic            ← 자가 점검(⑤)  (SQL은 내부 result_evaluator 보유)
 ↓
Answer Composer               ← 사람 말로 정리(⑥) + caveat(⑧) + 대화 맥락 반영
 ↓
Response
```

---

## 4. 현재 코드 → 목표 매핑 (langgraph_agent.py 기준)

| 목표 구성요소 | 현재 보유 | 상태 |
|---|---|---|
| Conversation / Triage Agent | `recall_router` + `route` | ⚠️ 기계적 분류기 (대화 담당 아님) |
| Supervisor / 라우팅 | `route` (`main_router`) | ✅ 있음 (단일 선택 고정) |
| Specialist Agents | `tool_app` / `sql_app` / `rag_app` / `normal_app` | ✅ 있음 |
| Validator / Critic | SQL agent 내부 `result_evaluator` | △ SQL 안에만 있음 (공통 아님) |
| **Answer Composer** | `aggregator` (현재 비활성) | ❌ 사실상 없음 → **가장 큰 공백** |

**비어있는 두 칸 = 자연스러움을 못 만드는 원인:** ① 앞단 Conversation Agent, ⑥ Answer Composer.

---

## 5. 값 그라운딩 (스노우 → SNOW) — cross-cutting

사용자가 한글 발음("스노우")으로 말해도 실제 DB 값("SNOW")으로 이어줘야 한다. 이는 SQL만의 문제가 아니라 **전 구간 공통**이다.

- **레버 1 (프롬프트)**: "한글 발음 표기는 실제 DB 값이 아닐 수 있다. 영문 코드 후보를 떠올려라. 확정 전 단정하지 마라." 를 공통 시스템 프롬프트/용어집에 주입.
- **레버 2 (검증, 핵심)**: SQL 경로에서 SQL 생성 전 후보 값을 `LIKE`로 **실제 조회(probe)** → 존재하는 값만 generator에 전달.
- **일반 대화 경로**: 물어볼 DB가 없으므로 **공통 도메인 용어집**(사내 코드 매핑)을 시스템 프롬프트에 주입하는 것이 사실상 유일한 방법.

구현 위치: SQL agent의 `keyword_collector` / `generator` 앞, 그리고 모든 에이전트가 공유하는 `DOMAIN_GLOSSARY`.

---

## 6. 구현 로드맵 (독립적·단계적)

각 단계는 서로 독립이라 하나씩 안전하게 추가 가능하다.

- **0단계 — 설계 문서화** ✅ (이 문서)
- **1단계 — Answer Composer** (⑥⑧): Specialist raw 결과 + 최근 대화 맥락 → 자연어 최종 답변 + caveat. *체감 차이 가장 큼.*
- **2단계 — Clarify 정책** (②③): 정보 부족 시 되묻기, 가정 명시.
- **3단계 — 값 그라운딩** (④ + 용어집): 스노우→SNOW.
- **4단계 — Triage / Chat 승격** (①⑦): `route`를 대화형으로.
- **5단계(선택) — 공통 Validator** (⑤): SQL 밖에서도 숫자/근거 점검.

---

## 7. 원칙

- **모델 교체 대비**: 더 좋은 사내 모델이 오면 **구조는 그대로 두고 모델만 교체** → 대화력 자동 향상. 그래서 구조를 먼저 잘 짜두는 것이 이득.
- **단계적·비파괴적**: 기존 노드를 갈아엎지 않고 뒤/앞에 한 겹씩 얹는다.
- **모델 무관 절차 우선**: 프롬프트·워크플로우로 만들 수 있는 것부터.
