# Hermes 0.21 → 0.22.7 변경 확인 (우리 0.19 기준 추가분)

> 근거: `NousResearch/hermes-agent` 태그 **v2026.8.31(0.21.0)** ↔ **v0.22.7(b200f5bc, 2026-11-03)** 소스 대조.
> 0.19 → 0.21 은 `docs/hermes-0.21-upgrade.md` 에 있다. 이 문서는 그 뒤에 추가된 것만 본다.
> 실제로 설치해서 돌려 본 결과가 아니다. 코드만 읽었다.

## 버전 정리

- 우리 핀: **v2026.7.20 = 0.19.0**
- v2026.8.31 = 0.21.0 → … → **v2026.9.24 = 0.21.5**: 날짜 태그(CalVer)는 여기까지
- 그 뒤로는 번호 태그(SemVer): v0.21.6, v0.21.7, v0.22.0 … **v0.22.7**(최신 안정판)
- 11/04 main(ed1afb08)은 v0.22.7 바로 다음 커밋이다. **사실상 0.22.7**
- `pyproject.toml` 의 version 은 언제나 `0.0.0` 이다. 버전은 태그로만 본다.
- 규모(0.21.0 → 0.22.7): 약 19,900 파일 변경. 0.19 → 0.21(약 8,600 파일)보다 크다.

## 결론

**지금 올릴 이유가 약하다.** 우리 화면이 쓰는 경로는 그대로 호환되지만, 우리가 원하던 큰 문제
(같은 MCP 서버 병렬 호출, 처음 연결 실패 시 툴이 사라지는 것)는 0.22.7 에서도 그대로다. 반면 우리 패치
3개는 다시 짜야 한다.

## 그대로 호환 (안 바뀜)

- 세션 API: `/api/sessions`, `/chat/stream`, `/v1/runs/{id}/stop`, `/v1/models` 모두 있음
- SSE 이벤트: `assistant.delta`, `assistant.completed`, `tool.started/progress/completed`,
  `run.completed` 그대로. `reasoning.delta` 가 새로 생김(안 써도 무방)
- 세션 경로 `model_routes` 네이티브 지원 유지(0.21 부터) → `model_route_patch.py` 폐기 가능은 여전함
- 우리가 쓰는 플러그인 훅 `pre_llm_call`, `pre_tool_call`, `transform_tool_result` 모두 남아 있음
- MCP 서버 기본 신뢰 수준은 `full` → 새로 생긴 "쓰기 툴 승인" 관문에 우리 툴은 안 걸림

## 해결 안 됨 (기대했던 것)

- **같은 MCP 서버로 가는 툴 호출은 여전히 한 줄로 선다.** `tools/mcp_tool_handlers.py:725`
  `async with server._rpc_lock, ...` — `supports_parallel_tool_calls` 를 켜도 전송 단계에서 직렬.
  → `patches/apply_mcp_parallel.py` 는 0.22.7 에서도 **필요**하다.
- **처음 연결이 실패하면 여전히 멈춰 둔다(park).** `tools/mcp_tool_server_run.py:480~497` —
  401/403 은 즉시 park, 그 외는 재시도 몇 번 후 "reconnect 가 요청될 때까지" park.
  이번 프록시 403 같은 경우는 업그레이드해도 똑같이 툴이 사라진다.
- **cron 은 여전히 웹(api_server)으로 결과를 못 보낸다**(main 기준 확인, `docs/scheduled-jobs-plan.md`).

## 다시 손봐야 하는 것 (올린다면)

- **`patches/apply_mcp_parallel.py` 재작성**: `mcp_tool.py` 가 27개 파일로 쪼개졌다
  (`mcp_tool_handlers.py`, `mcp_tool_server_run.py`, `mcp_tool_discovery.py` …). 지금 앵커는
  `mcp_tool.py` 한 파일 기준이라 전부 빗나간다. 고칠 곳은 `mcp_tool_handlers.py:725` 의 `_call()`.
- `patches/apply_sandbox_exec.py`, `apply_sandbox_toolgate.py` 도 앵커 재확인 필요(미확인).
- **MCP 결과 50K 자 상한**(0.21 신설) 그대로 → 큰 표가 잘리는 문제는 0.21 문서와 같다.
- **설정 마이그레이션 33 → 52**: `.hermes/config.yaml` 을 디스크에 다시 쓴다. 백업 후 올릴 것.
- **SessionDB 스키마 → 32, 되돌리기 불가**: 올린 뒤 0.19 로 내리면 DB 를 못 읽을 수 있다. `state.db` 백업 필수.
- 의존성: `mcp==2.3.0`(0.19 는 1.26), Python `>=3.11,<3.15`. 사내 미러에 있는지 먼저 확인.

## 큰 기능 변화 (0.19 → 0.22.7)

### 서브에이전트(delegate_task) — 가장 크게 바뀜, 우리에겐 **함정이 하나 있다**
- 0.19 는 부르면 그 턴 안에서 끝날 때까지 기다렸다. 0.22.7 은 **맨 위 에이전트가 부르면 자동으로
  백그라운드**로 돌리고 번호표만 돌려준 뒤, 결과는 나중에 "새 메시지"로 넣는다.
- **api_server 에서는 결과가 타임라인에 기록만 되고, 다음 턴은 클라이언트가 일으켜야 한다**
  (`website/docs/user-guide/features/delegation.md`). 우리 웹은 `run.completed` 까지만 받으므로
  켜면 "조사 중입니다" 로 답이 끝나고 실제 결과는 화면에 안 온다.
  → 켜려면 반드시 `delegation.gateway_mode: inline` (`tools/delegate_tool_config.py:117`).
- 새로 생긴 것
  - `output_schema`: 서브에이전트 답을 JSON 스키마로 강제(맞지 않으면 재시도)
  - 위임 방식 플러그인(`delegation.backend`): 작업마다 모델·프로필을 고르게 할 수 있음
  - **플러그인용 서브에이전트 API**(`ctx.subagent_lifecycle.launch`): 우리 플러그인 툴 안에서
    `goal`·`model`·`allowed_toolsets`·`blocked_tools`·`timeout_seconds` 를 정해 자식 에이전트를 띄운다.
    0.21 문서에서 "RAG 전문 서브에이전트는 툴 범위·모델을 작업 단위로 못 준다" 고 했던 것이 **이걸로 가능**해진다.
- 빠진 것: 작업별 `toolsets`·`system_prompt` 인자는 `delegate_task` 스키마에서 없어졌다(자식은 부모 툴셋 기준).
- 지금 우리 `platform_toolsets.api_server` 에 delegation 이 없다 → 웹은 서브에이전트를 안 쓰는 상태.

### 문맥 압축 — 우리가 겪은 오류에 직접 해당
- `compression.max_attempts` 가 **0.21 부터 실제로 먹는다**(0.19 는 3 고정, config.yaml 주석에 적어 둔 그 문제).
  0.22.7: 기본 3, 1~10 (`agent/agent_init.py:1429`).
- 마이크로 압축(`compression.micro_compact`, 기본 꺼짐): 한 번에 몰아서 요약하지 않고 턴마다 조금씩.
  대신 매 턴 요약 호출이 늘고 프롬프트 캐시가 깨진다. 우리 사내 모델은 캐시 이득이 불분명해 시험해 볼 만은 함.

### 대화 안 반복 실행 `/loop`, `/heartbeat` (신규)
- 같은 대화 안에서 N분마다 프롬프트를 다시 돌린다(대화 문맥 유지).
- api_server 는 먼저 보내는(push) 기능이 없고, 우리 대화 기록은 우리 DB 에 있으므로 **우리 웹에는 못 쓴다**(추정, 미검증).
  예약 작업은 계획대로 app_server 에서.

### 기타
- api_server 가 외부 메모리 제공자를 요청 사이에 유지(`api_server_memory_sessions.py`) — 우리는 메모리 툴을 안 쓴다.
- 프로필 여러 개를 게이트웨이 하나로(`gateway.multiplex_profiles`, 기본 켜짐) — 팀별 프로필을 나눌 때 의미.
- 사내 PC 보안 가이드(`guides/secure-hermes-on-a-work-machine.md`), 비밀번호 금고, 송신 프록시(egress) — 우리 구조와 무관.

## 새로 쓸 만한 것 (작음)

- 플러그인 훅 추가: `on_session_delete`(대화 삭제 때 우리 쪽 정리), `post_compaction`(문맥 압축 뒤 참조값
  다시 넣기), `pre/post_auxiliary_call`, `on_human_input_request/resolved`(clarify 카드 추적).
  급하지 않다.
- 툴별 비용 상한·untrusted 서버 승인(`trust: untrusted`) — 외부 MCP 를 붙일 때나 의미 있음.

## 추천

- 지금은 **0.19 유지**. 올린다면 0.21.x 를 건너뛰고 0.22.7 로 한 번에 가되, 위 "다시 손봐야 하는 것" 을
  먼저 끝내고 별도 PC 에서 검증한다.
- park 문제는 업그레이드로 안 풀리므로 우리 쪽 대책(게이트웨이 재기동 또는 reconnect 요청)이 따로 필요하다.
