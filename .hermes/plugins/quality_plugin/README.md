# WAVE Quality Plugin (Hermes 프로젝트 로컬 플러그인)

기존 WAVE 품질 업무 함수를 **수정 없이** Hermes Tool로 노출하기 위한 플러그인.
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
| `plugin.yaml` | 매니페스트 (provides_tools / provides_hooks — 표시용, 등록에는 안 쓰인다) |
| `__init__.py` | `register(ctx)` — 패치 적용, skill_manage 차단, 개인 스킬 툴·훅 등록 |
| `personal_skills.py` | 개인 스킬 툴 3개 + 첫 턴 목록(pre_llm_call) |
| `skill_manage_block.py` | 웹에서 skill_manage 차단(공용 스킬 폴더 보호) |
| `*_patch.py` | 게이트웨이 런타임 패치(세션 격리·정지·모델 전환·추론 스트리밍) |
| `clarify_bridge.py` | 웹에서 clarify(되묻기) 카드 연결 |
| `capabilities_skill.py` | 사용 가이드로 qai-capabilities 스킬 생성 |

품질 데이터 툴(옛 `tools.py`·`schemas.py`)은 MCP 서버(`mcp_server/tools/`)로 옮기고 지웠다.

## 활성화 방법 (실제 Hermes 0.18.2 로 검증 완료 ✅)

### 권장: HERMES_HOME 을 레포의 .hermes 로 지정 (clone-이식 가능)

운영서버에 clone 만으로 재현하려면 설정을 레포 안에 둔다. `HERMES_HOME` 을 `<repo>/.hermes` 로
지정하면 config 도 플러그인도 전부 레포 안에서 로드된다(플러그인이 `$HERMES_HOME/plugins/` 에 있으므로
`HERMES_ENABLE_PROJECT_PLUGINS` 도 불필요).

- 레포에 커밋됨: `.hermes/config.yaml`(`plugins.enabled: [quality_plugin]`), `.hermes/plugins/`.
- 실행(PowerShell 예):
  ```powershell
  $env:HERMES_HOME = "C:\...\QAI\.hermes"
  hermes tools list        # → "✓ enabled  quality  🔌 Quality"
  ```
- 실측 결과: `quality_plugin | enabled: True | error: None`, source=user, 툴 전부 registry 등록.
- ⚠️ `HERMES_HOME` 을 이 폴더로 잡으면 Hermes 가 auth.json/세션/로그도 여기에 쓴다 →
  `.hermes/.gitignore` 가 config.yaml/plugins 외 런타임 상태를 커밋에서 제외한다.

### 대안: 글로벌 홈(~/.hermes) 사용

`HERMES_HOME` 없이 쓰면 `~/.hermes/config.yaml` 에 `plugins.enabled` 를 넣고,
프로젝트 플러그인은 `HERMES_ENABLE_PROJECT_PLUGINS=1` + qai 루트에서 실행. (서버마다 수동 설정 필요)

## 검증된 사실 (실제 소스/구동 기준)

- `register_tool(name, toolset, schema, handler, check_fn=None, requires_env=None, is_async=False,
  description="", emoji="", override=False)` — 시그니처 확인, 본 스캐폴드와 일치.
- `provides.tools` 키로 tool 선언, `dispatch_tool(tool_name, args)` 실재.
- **네임스페이스 충돌 해결**: Hermes가 top-level `tools`/`utils` 를 심으므로, qai 의 `tools`→`qai_tools`,
  `utils`→`qai_utils` 로 개명해야 같은 프로세스에서 import 충돌이 없다(개명 후 로드 성공 확인).

## 등록 Tool (8개) 및 상태

| Tool | 대상 함수 | 상태 |
|------|-----------|------|
| `qai_calculator` | tools.calculator | ✅ 동작 |
| `query_quality_data` (async) | sql_agent_graph.run_sql_agent_graph | 구조✅ / 구동은 실환경 |
| `search_quality_documents` | utils.rag_api_utils.search_ragaas_docs | ✅ 동작(mock) |
| `get_lot_info` | tools.get_lot_info | 파일 존재(본문 DB헬퍼 스텁) |
| `cpk_ppk_calculation` | qai_tools.cpk_ppk_calculation | ⚠️ 함수 미존재 → 미연결 JSON |
| `spc_grade_item` | qai_tools.spc_grade_item | ⚠️ 함수 미존재 → 미연결 JSON |
| `audit_alarm` | qai_tools.audit_alarm_tool | ⚠️ 함수 미존재 → 미연결 JSON |

미존재 Tool은 스키마만 잡아두고 핸들러가 안전하게 "미연결" JSON을 반환한다(플러그인 로드 정상).
실제 함수가 있는 브랜치/환경에선 `_safe_invoke_langchain_tool` 이 그대로 연결한다.
미존재 Tool의 `parameters` 는 실제 함수 시그니처로 최종 검증 필요.

## 공용 스킬

- `skills/qai-capabilities` — 기동 때 사용 가이드로 생성된다(capabilities_skill.py).
- `qai-html-report` 는 `.hermes/skills/` 에 있다(HERMES_HOME/skills).
- 개인 스킬은 파일이 아니라 DB 다 — `personal_skills.py` 참고.

## 다음 단계

- 실제 Hermes 설치·구동 검증(PoC-0/1 실측): gateway 로딩, /v1/runs SSE, 진행 UI 2계층.
- 미존재 도메인 함수 연결(실제 브랜치/환경) 및 파라미터 스키마 확정.
