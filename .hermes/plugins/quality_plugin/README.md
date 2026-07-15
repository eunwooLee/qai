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

## 다음 단계 (로드맵)

- PoC-1: `run_sql_agent_graph`(async) 를 `query_quality_data` Tool로 등록 +
  FastAPI 사이드 채널(`get_progress_queue`)로 SQL 세부 진행을 프론트에 중계 (진행 UI 2계층).
- 이후: search_quality_documents / cpk_ppk_calculation / spc_grade_item / lot_history /
  audit_alarm_tool / get_lot_info 추가 + Skill 플레이북(lot-analysis 등).
