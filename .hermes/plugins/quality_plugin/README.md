# Q:AI Quality Plugin (Hermes 프로젝트 로컬 플러그인)

기존 Q:AI 품질 업무 함수를 **수정 없이** Hermes Tool로 노출하기 위한 플러그인.
LangGraph는 워크플로우 라이브러리로 유지하고, Hermes는 상위 Agent Runtime(의도 이해·Tool 선택·
반복 호출·결과 종합)만 담당하는 것이 목표.

## 현재 상태: PoC-0 + PoC-1

- **PoC-0** `qai_calculator` (기존 `tools/calculator.py` 래핑) — DB/LLM 불필요 스모크테스트. 로컬 실행 검증 완료.
- **PoC-1** `query_quality_data` (async, 기존 `sql_agent_graph.run_sql_agent_graph` 래핑) —
  내부 SQL 생성·검증·실행·요약을 Tool 경계 안에 캡슐화. 진행 UI는 `../../hermes_bridge` 사이드 채널로 유지.
  구조 검증(등록/async/스키마 정합) 완료. 실제 구동은 qai 런타임 환경 필요.
- 비파괴: 기존 파일(`langgraph_agent.py`, `sql_agent_graph.py`, `app_server.py` 등)은 건드리지 않음.

## 파일

| 파일 | 역할 |
|------|------|
| `plugin.yaml` | 매니페스트 (name/version/description/provides.tools) |
| `__init__.py` | `register(ctx)` — 스키마↔핸들러를 `ctx.register_tool`로 연결 |
| `schemas.py`  | Tool JSON schema (LLM이 보는 description) |
| `tools.py`    | 핸들러 — 기존 qai 함수 import 후 호출, JSON 문자열 반환 |

## 활성화 방법 (설치된 Hermes 기준)

1. 프로젝트 로컬 플러그인 스캔 켜기: 환경변수 `HERMES_ENABLE_PROJECT_PLUGINS=true`
2. `~/.hermes/config.yaml` 의 `plugins.enabled` 에 `quality_plugin` 추가
3. (API Server) `hermes gateway` 기동 후 Tool Registry에 `quality` 툴셋 / `qai_calculator` 가 뜨는지 확인

## ⚠️ 설치된 Hermes에서 검증할 항목 (문서 원문 403/404로 미확정)

- `plugin.yaml` 의 tool 선언 키가 `provides.tools` 가 맞는지 (async 예제는 `provides.commands` 사용).
- `ctx.register_tool(...)` 정확한 키워드 인자 (async Tool 시 `is_async=True` 필요 여부).
- API Server(gateway) 런타임에서 프로젝트 플러그인이 CLI와 동일하게 로드되는지 (⑤).

## 등록 Tool (8개) 및 상태

| Tool | 대상 함수 | 상태 |
|------|-----------|------|
| `qai_calculator` | tools.calculator | ✅ 동작 |
| `query_quality_data` (async) | sql_agent_graph.run_sql_agent_graph | 구조✅ / 구동은 실환경 |
| `search_quality_documents` | utils.rag_api_utils.search_ragaas_docs | ✅ 동작(mock) |
| `get_lot_info` | tools.get_lot_info | 파일 존재(본문 DB헬퍼 스텁) |
| `cpk_ppk_calculation` | tools.cpk_ppk_calculation | ⚠️ 함수 미존재 → 미연결 JSON |
| `spc_grade_item` | tools.spc_grade_item | ⚠️ 함수 미존재 → 미연결 JSON |
| `lot_history` | tools.lot_history | ⚠️ 함수 미존재 → 미연결 JSON |
| `audit_alarm` | tools.audit_alarm_tool | ⚠️ 함수 미존재 → 미연결 JSON |

미존재 Tool은 스키마만 잡아두고 핸들러가 안전하게 "미연결" JSON을 반환한다(플러그인 로드 정상).
실제 함수가 있는 브랜치/환경에선 `_safe_invoke_langchain_tool` 이 그대로 연결한다.
미존재 Tool의 `parameters` 는 실제 함수 시그니처로 최종 검증 필요.

## Skill 플레이북 (`skills/`)

- `lot-analysis` — LOT 이상 분석 절차 (query_quality_data → lot_history → spc_grade_item → cpk).
- `cpk-review` — 공정능력 검토 절차.
- `ocap-response` — 알람/이상 대응 절차 (audit_alarm → query_quality_data → search_quality_documents).

## 다음 단계

- 실제 Hermes 설치·구동 검증(PoC-0/1 실측): gateway 로딩, /v1/runs SSE, 진행 UI 2계층.
- 미존재 도메인 함수 연결(실제 브랜치/환경) 및 파라미터 스키마 확정.
