# Hermes 0.19.0 → 0.21.0 업그레이드 검증

> 검증 기준: `NousResearch/hermes-agent` 태그 **v2026.7.20 (0.19.0, 현재 우리 핀)** ↔
> **v2026.8.31 (0.21.0)** 의 실제 소스 대조 + 현재 `qai` 브랜치(`claude/hermes-agent-d9ec1c`).
> 릴리스 노트 문구가 아니라 코드가 근거다. 인용한 줄번호는 모두 **0.21.0 태그 기준**이다.

변경 규모 (locales/web/website/ui-tui/tests-js/docs/lock 제외):
**7,774 파일 / +1,298,938 / −459,751**. `tools/mcp_tool.py` 5,913 → 8,672 줄.
태그 이후 main 에 **5,587 커밋**이 더 쌓였고 **새 태그는 아직 없다**(main 도 0.21.0).

---

## 0. 결론 요약

### ✅ 실제 적용 가능 (패치 없이 이득)

| 항목 | 근거 |
|---|---|
| **세션 경로 model_routes 네이티브 지원** → 우리 `model_route_patch.py` **폐기 가능** | `gateway/platforms/api_server.py:4722 _handle_session_chat_stream` → `4772 route = stored_route or self._resolve_route(body.get("model"))` → `4847 _run_agent(route=route)` |
| **reconnect teardown 시 in-flight RPC 즉시 실패** (SQL 툴 timeout 1000s 를 다 기다리지 않음) | `tools/mcp_tool.py:2968 MCPServerTask._fail_inflight_calls`, `:6013 _track_inflight_rpc`, `:6030` 의 `RuntimeError("... aborted by a reconnect teardown; retry the request on the rebuilt session")` |
| **rapid-drop 회계 개선 → 헛된 park(=툴 전체 사라짐) 감소** | `:2886 _mark_session_proven`, `:4063 _teardown_race and not _session_proven`, `:4078 elif self._session_proven` |
| **keepalive 가 in-flight RPC 중에는 probe 하지 않음** | `:3023 _wait_for_lifecycle_event` → `:3096 if self._rpc_lock.locked() or any(not t.done() for t in self._inflight_tasks): continue` |
| **`transform_api_error_classification` 플러그인 훅 신설** — HTML 400 을 우리가 직접 분류 가능 | `hermes_cli/plugins.py` `VALID_HOOKS` (0.21 신규), `agent/error_classifier.classify_api_error()` 최상단에서 발화 |
| **aux LLM structured-output 거부 시 필드 제거 후 1회 재시도** | `agent/auxiliary_client.py:4618 _is_structured_output_rejection`, `:4659 _without_structured_output_format`, 호출부 `:10204 _call_llm_impl` / `:10949 _async_call_llm_impl` |
| **툴 배치 병렬 계획에 bridge unwrap 추가** (tool_search 활성 시 병렬성 상실 버그 수정) | `agent/tool_dispatch_helpers.py:121 _peel_bridge_call`, `:263` |
| **watchdog stack dump** — 설정 불필요, 기본 ON | `gateway/run.py:13421~13462`, `:3728 _dump_wedged_turn_stacks` |
| 플러그인 훅 계약 **추가만**, 시그니처 파괴 없음 | `hermes_cli/plugins.py` `VALID_HOOKS` 0.19↔0.21 비교 |
| MCP `config.yaml` 스키마 **breaking change 없음** | `url/command/args/env/timeout/connect_timeout/keepalive_interval/sampling/elicitation/supports_parallel_tool_calls` 전부 동일 경로로 읽힘 |
| SSE 이벤트 이름 전부 유지 (`assistant.delta/completed`, `run.completed`, `tool.started/progress`, `reasoning`) | `gateway/platforms/api_server.py` |

### ⚠️ 추가 패치가 있어야 적용 가능

| 항목 | 근거 |
|---|---|
| **`patches/apply_mcp_parallel.py` 가 0.21 에서 실패한다** (4개 앵커 중 `_CALL_OLD` 1개 불일치 → exit 2 → 이미지 빌드 중단) | 아래 A-5 |
| `model_overrides` 로 GaussO4.1 context window 등록 — 하지만 `custom_providers[].context_length` 로 **0.19 에서도 이미 가능**했다 | `agent/models_dev.py:858~1030`, `agent/model_metadata.py:3012(0b)` / `:3030(0c)` |
| RAG 전문 Subagent — delegate_task 로 가능하나 **모델/프롬프트/MCP allowlist 를 task 단위로 못 준다** | 아래 E |
| 새 core 의존성 3종(`nemo-relay`, `snowballstemmer`, `firecrawl-anydoc`)을 사내 미러에 넣거나 `--no-deps` 설치로 우회 필요 | `pyproject.toml` |

### 🟡 Q:AI 에는 효과가 작음

| 항목 | 이유 |
|---|---|
| **"Provider-injected parameter 400s retried"** | `prompt_cache_retention` **한 파라미터 전용**. Codex OAuth 백엔드 한정. 우리 API GW 의 HTML 400 과 무관 |
| **MCP 통합 관리 화면 / profile별 MCP lifecycle RPC** | `tui_gateway/methods_tools.py` 의 `mcp.servers.*` = 데스크톱 앱 전용 JSON-RPC. 우리는 `hermes gateway run` + `api_server` 만 띄운다. 게다가 **"이 MCP만 재시작" verb 자체가 없다**(list/add/set_api_key/test/remove/oauth 뿐) |
| **Gateway control socket** | `gateway/control_socket.py` v1 verb 는 `identify`/`status` **관측 전용**. MCP 제어 없음 |
| **background MCP health check "신설"** | 아래 A-1 — 사실상 0.19 부터 있던 keepalive 이고, 새로 들어온 lazy-verify 계층은 **이 태그에서 dead code** |
| **Bot Mode / hermes peer / cron memory / monitor mode** | 데스크톱·메신저 플랫폼 기능. api_server 경로에 배선 없음 |
| structured-output fallback | 우리 `column_selector` 는 Hermes aux 가 아니라 **langchain_openai** 경로다 (`sql_agent_graph.py:1356`) |

### 🔴 현재 구조와 충돌 위험

| 항목 | 근거 |
|---|---|
| **MCP 툴 결과 임계값 100K → 50K 로 강화 (신설)** + spillover 파일 경로 안내. 우리는 `read_file` 툴이 없고 execute_code 샌드박스가 레포를 막으므로, 넘치면 **LLM 이 앞 1,500자 preview 만 보고 참조값을 잃는다** | `tools/budget_config.py:34 DEFAULT_MCP_RESULT_SIZE_CHARS = 50_000`, `:38 MCP_TOOL_PREFIX="mcp_"`, `:82 resolve_threshold` |
| **`_fail_inflight_calls` + 우리 병렬 패치 조합** — reconnect 1회가 동시 실행 중인 **여러 사용자의 툴 호출을 한꺼번에** 취소한다 (0.19 는 서버당 1건만 in-flight) | `tools/mcp_tool.py:2968` |
| **`mcp_tool.py` 단일 파일 패치 전략이 다음 릴리스에서 무너진다** — 태그 이후 main 에서 `mcp_tool_loop.py` / `mcp_tool_discovery.py` / transport·lifecycle·schema·handlers 로 분할됨 | `git log v2026.8.31..HEAD -- tools/mcp_tool.py` |
| **config 마이그레이션 33 → 39 가 `.hermes/config.yaml` 을 디스크에 다시 쓴다** (읽기전용 FS 주의) | `hermes_cli/config_migrations.py:628~868` |
| **SessionDB 스키마 22 → 26, forward-only** — 0.19 롤백 시 상위 스키마 DB 를 그대로 읽는다 | `hermes_state.py:155` (0.19) ↔ `hermes_state_common.py:355` (0.21) |
| `mcp` extra 가 **1.26.0 → 2.0.0** 로 점프(+`httpx2`) | `pyproject.toml`. 단, **호환 shim 있음** → 우리 `mcp==1.29.0` 유지 가능 (F-4) |

---

## A. MCP / Gateway

### A-1. background health check 는 감지만 하나, 재연결까지 하나

**둘 다 한다. 다만 이건 0.19 에도 있던 동작이고, 0.21 이 새로 넣은 계층은 이 태그에서 죽어 있다.**

살아 있는 경로 — `tools/mcp_tool.py:3023 MCPServerTask._wait_for_lifecycle_event`:

```
keepalive_interval = max(_MIN_KEEPALIVE_INTERVAL,
                         config.get("keepalive_interval", _DEFAULT_KEEPALIVE_INTERVAL))   # 기본 180s
...
await self._keepalive_probe()          # MCP ping (미지원이면 list_tools 폴백)
except Exception:
    self.mark_suspect(...)
    self._reconnect_event.set()        # ← 재연결까지 수행
```

0.21 이 여기 더한 것은 두 가지뿐이다.
1. `:3096` — `_rpc_lock` 이 잡혀 있거나 `_inflight_tasks` 가 비어 있지 않으면 **probe 를 건너뛴다**(#48069).
2. `:3120 _mark_session_proven()` — keepalive 1주기를 버틴 세션은 rapid-drop 예산을 리셋.

**죽어 있는 경로**: `:2913 mark_suspect` → `:2928 ensure_healthy` → `:6044 _ensure_healthy_or_recycle`.
`_ensure_healthy_or_recycle` 의 **호출부가 레포 전체에 0개**다 (`grep -rn "_ensure_healthy_or_recycle" v2026.8.31` → 정의 1줄뿐).
`_suspect_reason` 을 읽는 곳도 `ensure_healthy` 와 이 dead 함수뿐이라, 현재 `mark_suspect` 는
**WARNING 로그만 찍는다**. 릴리스 노트의 "background health check" 를 새 기능으로 기대하면 안 된다.

### A-2. parked MCP 재연결 주기 / 즉시 refresh

**변경 없음.**
- `_PARKED_RETRY_INTERVAL = 300` — 0.19 `:337`, 0.21 `:589`. 동일.
- `_MAX_RECONNECT_RETRIES = 5` — 0.19 `:330`, 0.21 `:582`. 동일.
- 즉시 재연결 API `reconnect_mcp_server(server_name)` / `_signal_reconnect(server)` — 양쪽 다 존재
  (0.19 `:3244/:3220`, 0.21 `:4770/:4743`).

달라진 건 **언제 park 에 도달하느냐**다. 0.19 는 재연결 사이클마다 무조건 `_reconnect_retries += 1`
(`:3027`) 이라 transport 가 5번 흔들리면 park → `_deregister_tools()` → **툴이 목록에서 사라진다**.
0.21 은 `:4063`~`:4085` 에서 (a) teardown race 는 예산을 안 깎고 (b) 세션이 proven 이면 0 으로 리셋한다.

> 우리가 겪는 "app_server 는 멀쩡한데 Hermes MCP 세션만 간헐 단절" 은 이 park 경로일 가능성이 높다.
> 업그레이드 전에 게이트웨이 로그에서 `rapid-drop budget exhausted` / `parking` / `failed after 5
> reconnection attempts` 문자열을 먼저 확인할 것. 나오면 0.21 의 직접적인 수혜 항목이다.

**추천(업그레이드와 무관하게 지금 할 수 있는 것)**: `reconnect_mcp_server("qai")` 를 app_server 의
`/api/diag/*` 뒤에 붙여 두면, 셸 없는 운영에서 HTTP 한 방으로 강제 재연결이 된다.

### A-3. profile별 MCP lifecycle RPC 로 특정 MCP 만 재시작할 수 있나

**아니다. 두 겹으로 막힌다.**

1. 그 RPC 들은 `tui_gateway/` 에 있다 — 데스크톱 앱이 붙는 WebSocket JSON-RPC 서버.
   `hermes gateway run` + `platforms/api_server` 만 띄우는 우리 배포에는 없다.
2. verb 목록 자체에 "재시작/재연결" 이 없다. `tui_gateway/methods_tools.py`:
   `mcp.catalog`(1961) / `mcp.servers.list`(2033) / `.add`(2063) / `.set_api_key`(2136) /
   `.test`(2216) / `.remove`(2295) / `.oauth.start|poll|callback`(2321/2396/2429).
   전부 **config CRUD + 연결 테스트 + OAuth** 다.

`profile` 파라미터는 `tui_gateway/mcp_rpc_helpers.py:15 resolve_profile` 에서
`set_hermes_home_override()` 로 **HERMES_HOME 을 잠깐 바꿔 config 를 읽는** 용도이지,
살아 있는 서버 태스크를 프로필별로 제어하는 것이 아니다.

`gateway/control_socket.py` 도 아니다 — 모듈 docstring이 스스로 "v1 verbs (observation only —
no behavior change for the gateway)" 라고 못박고 `identify` / `status` 만 답한다.

### A-4. config.yaml MCP 설정 형식 breaking change

**없다.** 우리가 쓰는 키 전부 0.21 에서 같은 경로로 읽힌다:

| 키 | 0.21 읽는 곳 |
|---|---|
| `url` / `command` / `args` / `env` | `tools/mcp_tool.py` `_is_http()`, 전송 계층 |
| `timeout` | `:567`, `:2232` |
| `connect_timeout` | `:3357`, `:3624`, `:5936` |
| `keepalive_interval` | `:3060` |
| `sampling.enabled` / `elicitation.enabled` | 동일 (기본 True — 우리처럼 명시적으로 false 유지할 것) |
| `supports_parallel_tool_calls` | `:7698 register_mcp_servers` → `_parallel_safe_servers` → `:7939 is_mcp_tool_parallel_safe` |

신규 키 `trust:` 가 생겼지만 기본값이 `_TRUST_FULL` 이라 무영향
(`:4662 _trust_gate_check` → `trust != _TRUST_UNTRUSTED` 면 즉시 통과).

`max_parallel_tool_calls` 는 **우리 패치가 만든 키**다 (upstream 검색결과 0건). 계속 우리 소유다.

### A-5. 현재 MCP 병렬 호출 패치와의 충돌 — **깨진다**

`patches/apply_mcp_parallel.py` 의 4개 앵커를 0.21 원본에 대조한 결과:

| 앵커 | 0.19 | 0.21 |
|---|---|---|
| `_SLOT_OLD` (`__slots__`) | 1 | **1** ✅ |
| `_INIT_OLD` (`__init__`) | 1 | **1** ✅ |
| `_RUN_OLD` (elicitation 게이트) | 1 | **1** ✅ |
| `_CALL_OLD` (`async with server._rpc_lock:`) | 1 | **0** ❌ |

0.21 에서 해당 줄이 이렇게 바뀌었다 (`tools/mcp_tool.py:6147`, `_make_tool_handler._handler._call`):

```python
async with server._rpc_lock, _track_inflight_rpc(
    server, server_name, f"tools/call {tool_name}"
):
```

또 `_call` 본문이 stdio fast-fail(#81995) 로 크게 불어나서, 지금처럼 **본문 통째 교체**는 유지비가 감당이 안 된다.
설계 의도대로 패처는 조용히 무효화되지 않고 `exit 2` 로 **이미지 빌드를 멈춘다** — 그건 정상 동작이다.

**권장 포워드포트**: 본문을 복제하지 말고 **게이트 컨텍스트 매니저만 바꾼다.**

```python
_CALL_OLD = '''            async with server._rpc_lock, _track_inflight_rpc(
                server, server_name, f"tools/call {tool_name}"
            ):'''
_CALL_NEW = '''            # [QAI 패치] 병렬 허용 서버는 전용 세마포어를 게이트로 쓴다.
            # run() 의 게이트가 sampling/elicitation 을 배제했으므로
            # _pending_call_context 가 겹쳐 써져도 읽는 쪽이 없다.
            _qai_gate = (
                server._tool_call_semaphore
                if server._tool_call_semaphore is not None
                else server._rpc_lock
            )
            async with _qai_gate, _track_inflight_rpc(
                server, server_name, f"tools/call {tool_name}"
            ):'''
```

이 형태의 장점:
- `_track_inflight_rpc` 를 **반드시 유지**한다 → `:3096` 의 keepalive 스킵 조건
  (`_rpc_lock.locked() or any(not t.done() for t in self._inflight_tasks)`) 이 계속 성립한다.
  세마포어 경로는 `_rpc_lock` 을 안 잡으므로, `_inflight_tasks` 가 유일한 방어선이다. **빠뜨리면
  병렬 호출 도중에 keepalive probe 가 끼어든다.**
- 교체 문자열이 3줄뿐이라 다음 업그레이드 재검증 비용이 낮다.
- 나머지 3개 앵커는 그대로 쓴다.

**남는 위험 (신설)**: `_fail_inflight_calls`(`:2968`) 는 teardown 시 **in-flight 전부**를 cancel 한다.
0.19 는 서버당 1건이라 피해가 1건이었지만, 병렬 패치 + 0.21 이면 `max_parallel_tool_calls`(qai=10,
qaisql=5) 만큼의 **서로 다른 사용자 요청이 한 번에** `"aborted by a reconnect teardown"` 로 죽는다.
회귀 테스트 항목으로 넣었다(§7).

### A-6. watchdog stack dump 활성화 방법과 로그 위치

**설정이 필요 없다. 게이트웨이 시작 시 무조건 켜진다.** `gateway/run.py:13421`:

- `faulthandler.enable()` — stderr. stderr 가 None(Windows VBS/pythonw)이면
  `$HERMES_HOME/logs/gateway_faulthandler.log` 로 폴백(`:13434`).
- POSIX 한정: `SIGUSR2` 등록(`:13446`) → **`kill -USR2 <pid>` 하면 전 스레드 스택이
  `$HERMES_HOME/logs/gateway_faulthandler.log` 에 append** 된다. Windows 는 이 경로 없음.
- `:3728 _dump_wedged_turn_stacks(task_id)` — inactivity reaper 가 턴을 회수하기 **직전에**
  `run_conversation` / `run_sync` / `finalize_turn` / `end_turn` / `run_in_session` 프레임을 가진
  스레드 스택을 WARNING 으로 남긴다. 우리 로그 파이프라인에 그대로 들어온다.

우리 배포는 `HERMES_HOME=/project/.hermes` 이므로 `/project/.hermes/logs/gateway_faulthandler.log`.
읽기전용 FS 면 파일 폴백이 실패하니, 그 디렉터리는 쓰기 가능한 볼륨이어야 한다.

---

## B. HTTP 400 및 보조 LLM

### B-1. "Provider-injected parameter 400s retried" 의 실제 적용 범위

`agent/error_classifier.py`:

```python
_SERVER_INJECTED_PARAM_SENDERS: Dict[str, tuple] = {          # :520
    "prompt_cache_retention": ("meta", "muse", "msl", "model-api", "bedrock", "mantle"),
}

def _is_server_injected_param_rejection(error_msg, provider) -> bool:   # :525
```

발화 조건 전부:
1. 에러 메시지에 문자열 `prompt_cache_retention` 이 들어 있고,
2. 동시에 `not supported` / `unsupported` / `unknown` / `unrecognized` 중 하나가 있고,
3. 현재 provider slug 가 위 6개 sender 중 어느 것도 아님.

적용 지점은 두 곳뿐: `:1680`(400 분류, `_classify_400`) 과 `:1465`(500/502 분류).
**한 파라미터 전용 핫픽스**다. Codex OAuth 백엔드가 자기 요청에 이 필드를 주입해 놓고 스스로 거부하는
사례(~20% / n=20)를 되살리려는 것.

⚠️ 우리 provider slug 에 `model-api` 가 들어 있다는 점만 유의 — GaussO4.1 base_url 이
`.../model-32/1/...` 라 slug 가 어떻게 잡히든 이 분기와는 무관하지만, provider 이름을
`model-api` 로 바꾸는 일은 하지 말 것.

### B-2. column_selector 같은 auxiliary LLM 에도 적용되나

**우리 `column_selector` 에는 전혀 적용되지 않는다.** 그건 Hermes auxiliary 가 아니다:

```python
# sql_agent_graph.py:1356
column_selector_llm = llm.with_structured_output(PydanticColumnSelectorOutput)
column_selector_output_pydantic = await column_selector_llm.ainvoke([...])   # :1361
```

`langchain_openai` → `openai` SDK 직결이다. Hermes 의 `agent/error_classifier.py` 도
`agent/auxiliary_client.py` 도 이 경로를 지나지 않는다.
Hermes 의 auxiliary 는 `config.yaml` 의 `auxiliary.title_generation` 하나뿐이다.

### B-3. API Gateway 의 HTML 400 도 재시도 대상인가

**아니다.** `_is_server_injected_param_rejection` 은 본문에 `prompt_cache_retention` 문자열을 요구한다.
HTML 에러 페이지는 매치되지 않는다. `_is_structured_output_rejection`(`auxiliary_client.py:4618`) 도
`response_format` / `output_config` / `guided_grammar` / `xgrammar` 키워드를 요구하므로 마찬가지다.

HTML 400 은 `_REQUEST_VALIDATION_PATTERNS` 에도 안 걸리고 → `_classify_400` 의 마지막 폴백으로 떨어진다.

**대신 0.21 은 이걸 우리가 직접 고칠 수 있는 훅을 새로 열었다** — `transform_api_error_classification`
(`hermes_cli/plugins.py` VALID_HOOKS, `agent/error_classifier.classify_api_error()` 최상단 발화).
콜백은 `provider, model, status_code, error_type, error_code, error_message, error_body, ...` 를 받고
`{"reason": "server_error", "retryable": True, "should_compress": False}` 를 돌려주면 된다.
`provider` 로 self-scope 하는 게 계약이다. **우리 API GW 의 HTML 400 대응은 upstream 기능이 아니라
이 훅에 우리 규칙을 짜 넣는 것이 정답이다.**

### B-4. 인증 헤더 누락 / 잘못된 base_url 400 까지 재시도하나

**아니다 — 그리고 그건 의도된 설계다.** docstring 이 명시한다:

> "Deliberately conservative: it fires only for known one-route-only parameters AND only when the
> current provider is not one of the routes that actually sends them, so a genuine client-side bad
> parameter (`max_tokens` on a GPT-5 model) still fails fast as a `format_error`."

인증 실패는 401/403 경로이고, 잘못된 base_url 은 404/연결오류다. 400 이라도 위 3조건을 못 넘는다.

### B-5. structured-output fallback 이 사내 모델에도 동작하나

**Hermes 자신의 aux 호출에는 동작한다. 우리 column_selector 에는 안 한다.**

`agent/auxiliary_client.py:4618 _is_structured_output_rejection` 은 status 400/422 에서
아래를 잡는다:
- `guided_grammar` / `xgrammar` / `compile_grammar_error` (vLLM 게이트웨이)
- `extra inputs are not permitted` + (`response_format` | `output_config`)
- `response_format` + `unavailable`
- `_is_unsupported_parameter_error(exc, "response_format" | "output_config")`

잡히면 `:4659 _without_structured_output_format` 로 `response_format` 을 top-level·extra_body 양쪽에서
빼고 **1회만** 재시도한다. 호출부는 `_call_llm_impl`(`:10204`) / `_async_call_llm_impl`(`:10949`) —
즉 **모든 Hermes auxiliary 호출**이 대상이다(title_generation 포함).

우리 사내 모델이 `response_format` 을 위 문구 중 하나로 거부하면 동작하고, HTML 이나 다른 문구로
거부하면 동작하지 않는다. **선행 확인 필요**: GaussO4.1 이 `response_format` 거부 시 뭐라고 답하는지
실제 바디를 한 번 찍어 볼 것.

### B-6. 재시도 성공 시 이전 error 상태가 남나

**남지 않는다.** `_without_structured_output_format` 은 kwargs 사본을 새로 만들고, 재시도 성공 시
그 결과가 그대로 반환된다. 실패했던 `first_err` 는 재시도가 성공하면 raise 되지 않는다
(재시도까지 실패했을 때만 원 예외 체인으로 올라간다).
`_classify_400` 계열은 순수 분류 함수라 상태를 안 들고 있다.

---

## C. 대용량 결과 및 source_refs

### C-1. oversized Tool result cache 가 MCP 툴 응답에도 적용되나

**적용된다. 그리고 0.21 에서 MCP 만 임계값이 절반으로 낮아졌다 — 이게 우리 최대 회귀 위험이다.**

`tools/budget_config.py` (0.21 신규 블록):

```python
DEFAULT_RESULT_SIZE_CHARS: int = 100_000
DEFAULT_MCP_RESULT_SIZE_CHARS: int = 50_000     # :34  ← 신설
MCP_TOOL_PREFIX: str = "mcp_"                   # :38  ← 신설

def resolve_threshold(self, tool_name):         # :82
    if tool_name in PINNED_THRESHOLDS: ...
    if tool_name in self.tool_overrides: ...
    if tool_name.startswith(MCP_TOOL_PREFIX):
        return min(self.mcp_result_size, self.default_result_size)   # ← 50K
    ...
```

0.19 에는 `DEFAULT_MCP_RESULT_SIZE_CHARS` 자체가 없었다 (`grep` 0건) → MCP 툴도 registry 기본 100K.
**즉 임계값이 100K → 50K 로 절반이 됐다.**

넘치면 `agent/tool_executor.py:1818 maybe_persist_tool_result` 가 결과를
`$HERMES_HOME/cache/spillover/{tool_use_id}.txt` 에 저장하고, LLM 에게는
**앞 `preview_size`(기본 1,500자) + 파일 경로 + "read_file 로 읽어라 / execute_code 로 처리해라"**
안내만 남긴다(`tools/tool_result_storage.py:281 _build_persisted_message`).

우리 배포에서 이게 왜 위험한가:
1. `platform_toolsets.api_server` 에 파일 툴이 없다 → **`read_file` 이 존재하지 않는다.**
2. `execute_code` 는 `apply_sandbox_exec.py` 로 레포 루트를 차단한다. `HERMES_HOME=/project/.hermes`
   는 그 안이다 → **spillover 파일에 접근 불가.**
3. 훅 순서상 **우리 참조 블록이 먼저 붙는다**: `transform_tool_result` 는
   `model_tools.py:1607` 에서, `maybe_persist_tool_result` 는 그 뒤 `tool_executor.py:1818` 에서 돈다.
   `qai-data-reference` 는 참조 메타를 **결과 뒤에 append** 하므로, 앞 1,500자 preview 에는
   **잘려서 안 들어간다** → `reference_id`/`data_ref` 연결이 끊긴다.

**현재 실측 리스크는 낮다** — 우리 툴들이 이미 표본을 자르고 있다:
`qai_utils/common.py:90 _tabs_sample(tabs, n=15)`, `get_lot_info.py:345`, `extract_cpk_ppk.py:627(20)`,
`espec_process_flow_pro_id.py:406(20)`, `analyze_result.py:189 max_rows ≤ 100`.
그래도 컬럼이 넓은 espec/CPK 결과 + 참조 블록이 50K 를 넘을 수 있으므로 **측정 후 명시적으로 고정**할 것.

**대응 (둘 중 하나, 권장은 ①)**

① `config.yaml` 에 상한을 명시한다 — 0.21 이 이 목적으로 키를 열어 뒀다
(`budget_config.py:41 _configured_mcp_result_size`, `tool_budget.mcp_result_size_chars`):

```yaml
tool_budget:
  mcp_result_size_chars: 200000     # 우리 툴이 이미 표본을 자른다 — spillover 를 사실상 끈다
```

② 우리 MCP 툴 응답에 하드 상한을 두고, 넘으면 우리 방식(result_id 반환)으로 잘라 보낸다.

### C-2. 이 기능이 우리 result_id/data_ref 구조를 대체하나 보완하나

**보완도 아니고, 성격이 다르다. 안전망(safety net)일 뿐이다.**

| | spillover | 우리 result_id/data_ref |
|---|---|---|
| 트리거 | 결과가 임계값을 넘을 때만 | 항상 |
| 저장 형식 | 원문 텍스트 1개 파일 | 구조화 JSON(tabs/columns/rows) |
| 다음 툴에 넘기기 | 불가 (경로 문자열뿐) | `data_ref`/`source_refs` 로 설계됨 |
| 읽는 주체 | `read_file` / `execute_code` (우리는 둘 다 막힘) | MCP 툴 자신 |
| 수명 | 24h(`SPILLOVER_MAX_AGE_HOURS`) | 우리 저장소 정책 |

**대체 불가.** spillover 는 "컨텍스트 폭발을 막는 최후 방어선" 이고, 우리 참조 체인은 "데이터 흐름" 이다.

### C-3. cache 위치 / 만료 / 세션 격리 / 최대 크기

- **위치**: `$HERMES_HOME/cache/spillover/{tool_use_id}.txt`
  (`tools/tool_result_storage.py:69 get_spillover_dir`, `SPILLOVER_SUBDIR = "cache/spillover"`).
  0.19 는 샌드박스 `/tmp/hermes-results/` 였다 → **호스트 측으로 이동**했고, `env` 없이도 동작한다
  (MCP-only 세션이 예전엔 inline truncate 로 떨어졌던 문제 수정).
- **만료**: 24시간(`SPILLOVER_MAX_AGE_HOURS = 24`). 게이트웨이 housekeeping 이 매시간
  `cleanup_spillover_cache()` 로 쓸고, CLI 전용 설치를 위해 첫 spill 때 프로세스당 1회
  `_prune_spillover_once()` 도 돈다.
- **세션 격리**: ❌ **없다.** 파일명이 `tool_use_id` 뿐이고 세션별 하위 디렉터리가 없다.
  UUID 라 추측은 어렵지만 **경로를 아는 누구나 `read_file` 로 읽을 수 있는 구조**다.
  우리는 파일 툴이 꺼져 있어 현재는 노출되지 않지만, **앞으로도 `read_file`/`search_files` 를
  api_server 툴셋에 넣지 말아야 하는 새로운 이유**가 하나 생겼다.
- **최대 크기**: 상한 없음(디스크가 한계). 임계값만 있다.
  turn 합계 상한은 `DEFAULT_TURN_BUDGET_CHARS = 200_000`, preview 는 1,500자.
  모델 컨텍스트가 작으면 `budget_for_context_window()` 가 `0.15 × ctx × 4자` 로 더 줄인다
  (하한 8,000자) — **GaussO4.1 의 context window 를 Hermes 가 모르면 이 값이 잘못 잡힌다** → D 절 참조.

### C-4. 5만 행 데이터를 다음 툴/execute_code 로 넘기는 용도로 쓸 수 있나

**쓸 수 없다.** 이유는 C-1 의 1·2번(우리에겐 `read_file` 이 없고 execute_code 가 그 경로를 못 본다) 과,
저장 형식이 구조화 데이터가 아니라 **툴이 반환한 텍스트 그대로**라는 점이다.

5만 행은 지금처럼 `qai_staging` / `exec_staging.py` 로 넘기는 게 맞다.

### C-5. source_refs 기반 연결을 계속 유지해야 하나

**그렇다. 유지가 정답이다.** 0.21 에 이를 대체할 것이 없고, spillover 는 오히려 참조 체인을
끊을 수 있는 쪽이다(C-1의 3번). §7 회귀 테스트에 "spillover 가 발동해도 reference 체인이 유지되는가"
항목을 넣었다.

---

## D. Custom Provider

### D-1. `model_overrides` 스키마와 예시

**0.21 신규**다 (0.19 의 `agent/models_dev.py`·`agent/model_metadata.py` 에 `model_overrides` 문자열 0건).
`cli-config.yaml.example` 에는 아직 문서화되지 않았고, 정본은 `agent/models_dev.py:858~880` 주석이다.

```yaml
model_overrides:
  <provider>:                      # Hermes provider id 또는 models.dev provider id
    <model_id>:                    # 정확 일치 → 대소문자 무시 일치
      context_window: 131072
      max_output_tokens: 8192
      supports_tools: true
      supports_vision: false
      supports_reasoning: false
      model_family: "gauss"
    _default: { context_window: 131072 }   # 카탈로그가 모르는 모델에만 적용(fill-gap)
  _default: { context_window: 131072 }     # 전역 fill-gap
```

**정본 키는 이 6개가 전부다** (`_override_to_catalog_shape` `:1027` 가 이 6개만 카탈로그 형태로 번역).

> ⚠️ **GPT 요약의 "가격 수정" 은 사실이 아니다.** `cost_input`/`cost_output`/`cost_cache_*` 는
> `ModelInfo`(`models_dev.py:100~103`) 에 있지만 override 로 덮을 수 있는 키가 아니다.
> `pricing_overrides` 류 설정도 레포에 없다.

의미론 주의:
- `<provider>.<model_id>` 명시 항목은 **항상 카탈로그를 이긴다**.
- `_default` 는 **카탈로그가 모르는 모델에만** 적용된다. `_default: {context_window: N}` 로
  provider 의 모든 모델을 clamp 할 수는 없다.

### D-2. GaussO4.1 context window 를 직접 등록할 수 있나

**할 수 있다. 다만 0.19 에서도 이미 가능했다** — 굳이 이것 때문에 올릴 이유는 없다.

`agent/model_metadata.py get_model_context_length()` 해석 순서:
```
0.  model.context_length / custom_providers 명시값
0b. model_overrides (0.21 신규)                    :3012
0c. custom_providers per-model context_length      :3030 → hermes_cli/config.get_custom_provider_context_length
1~9. 캐시 / 엔드포인트 probe / models.dev / 하드코딩 / 최종 폴백 256K
```

`get_custom_provider_context_length` 는 **0.19 에도 있다**(`hermes_cli/config.py:5414`).
즉 지금 config 로도 이렇게 쓸 수 있다:

```yaml
custom_providers:
  - name: GaussO4.1
    base_url: http://apigw.samsungds.net:8000/model-32/1/gausso4-1/v1
    key_env: OPENAI_API_KEY
    context_length: 131072          # ← 여기
    extra_headers: { ... }
```

**이건 지금 당장 확인·설정해야 한다.** 우리 config 에 `context_length` 가 없으므로 Hermes 는
`/v1/models` probe → 실패 시 **최종 폴백 256K** 로 잡을 가능성이 높다. 그 값이
`budget_for_context_window()` → 툴 결과 예산(C-3) 과 압축 트리거를 모두 좌우한다.
**실제 context window 보다 크게 잡혀 있으면 압축이 늦게 걸려 400 이 난다.**

### D-3. named custom provider / extra_headers 와 함께 쓸 수 있나

**쓸 수 있다.** `model_overrides` 는 metadata 만 건드리고 자격증명/헤더 경로와 분리돼 있다.
provider 키는 `_provider_override_section`(`:900`)이 Hermes id ↔ models.dev id 를 양방향으로 시도한다.
우리는 `provider: custom:GaussO4.1` 이므로 `custom` 과 `GaussO4.1` **둘 다 실측으로 확인**할 것
(어느 slug 로 전달되는지는 `resolve_runtime_provider` 결과에 달렸다). 확인 방법은 §7-D 참조.

`extra_headers` 는 0.19/0.21 모두 `custom_providers[].extra_headers` + `model.extra_headers` 로
그대로 동작한다. `${CREDENTIAL_KEY}` 치환도 변화 없음.

### D-4. auxiliary.title_generation / column_selector 모델에도 override 가 적용되나

- **`auxiliary.title_generation`**: 적용된다. aux 도 같은 `get_model_context_length` /
  `get_model_info` 경로를 쓴다.
- **`column_selector`**: 적용되지 않는다. Hermes 밖(`sql_agent_graph.py`)이다. (B-2 참조)

### D-5. custom provider 키 이름 / 모델 선택 방식 breaking change

**없다.** `custom_providers[].name / base_url / key_env / extra_headers`,
`model.default / model.provider("custom:<name>")`,
`platforms.api_server.extra.model_routes.<alias>.{model,provider}` 전부 0.21 에서 동일하게 동작한다.
오히려 세션 경로 라우팅이 네이티브가 되어 우리 패치 하나가 필요 없어졌다(§E-1, §F-2).

---

## E. 멀티 Agent / RAG

### E-1. 한 Gateway 에서 메인 Agent + RAG 전문 Agent 를 함께 운영할 수 있나

**두 가지 서로 다른 메커니즘이 있고, 우리에게 맞는 건 delegate_task 쪽이다.**

1. **profile routing** (`gateway/profile_routing.py`) — 0.19 에도 있다. 한 게이트웨이가
   `platform + guild_id + chat_id + thread_id` 로 **세션 전체**를 다른 프로필(=다른 HERMES_HOME,
   다른 config/모델/툴셋)로 보낸다. Discord/Slack 채널 분기용이고, **한 대화 안에서 메인이 RAG 에게
   위임하는 구조가 아니다.** api_server 경로엔 chat_id 개념이 없다.

2. **delegate_task** (`tools/delegate_tool.py`) — 부모 Agent 가 자식 `AIAgent` 를 같은 프로세스 안에
   만들어 돌린다(`:2071 AIAgent(...)`). **우리가 원하는 "메인 + RAG 전문가" 는 이쪽이다.**

### E-2. delegate_task 로 Agent별 profile / model / system prompt / MCP allowlist 를 지정할 수 있나

**부분적으로만. task 단위로는 못 준다.**

모델이 보는 스키마(`tools/delegate_tool.py:5088 DELEGATE_TASK_SCHEMA`)의 `tasks[]` 항목은
**`goal` / `context` / `output_schema` 3개뿐**이다. 주석이 명시한다:

> "NOTE: the handler also accepts a per-task `role` — legacy, ignored: delegation capability is
> depth-derived, not caller-declared."

| 원하는 것 | 가능? | 근거 |
|---|---|---|
| task 별 model | ❌ | `delegation.model` **전역 1개** (`cli-config.yaml.example:1593`) |
| task 별 provider/base_url | ❌ | `delegation.provider` / `delegation.base_url` **전역 1개** (`:4691 _resolve_delegation_credentials`) |
| task 별 system prompt | ❌ | `:1230 _build_child_system_prompt` 가 `goal`+`context` 로 생성. 커스텀 주입 슬롯 없음 |
| task 별 MCP allowlist | ❌ | "Subagents inherit the parent's toolsets" (`:120`). 모델은 toolsets 인자 자체가 없음 |
| 전역으로 자식만 다른 모델 | ✅ | `delegation.model` + `delegation.provider`/`base_url`/`api_key`/`api_mode` |
| 전역으로 자식만 다른 헤더 | ✅ | `delegation.request_overrides` (extra_body/extra_headers를 자식 요청에 병합) |
| 자식 툴셋 좁히기 | △ | `_expand_parent_toolsets`/`_strip_blocked_tools`/`_preserve_parent_mcp_toolsets`(`:1107~1145`) — **설정 기반**, 모델이 고를 수 없음. `delegation.inherit_mcp_toolsets: false` 로 엄격 교집합 가능 |

→ **"RAG 전용 프로필을 가진 전문 Agent"** 는 delegate_task 로 만들 수 없다.
만들 수 있는 건 **"부모와 같은 툴셋을 가진, 컨텍스트가 격리된 워커"** 다.
그것만으로도 RAG 재검색/문서비교 루프를 부모 컨텍스트에서 떼어내는 값은 있다.

**사내 GW 로 자식을 보내려면** (`delegation.provider: custom` 은 지원 목록에 없으므로 base_url 직결):

```yaml
delegation:
  base_url: http://apigw.samsungds.net:8000/model-32/1/gausso4-1/v1
  api_key: ""                 # 비우면 부모 키 상속 (:4691 docstring)
  api_mode: chat_completions  # URL 휴리스틱을 강제로 덮음
  model: GaussO4.1
  max_concurrent_children: 2
  request_overrides:
    extra_headers:
      x-dep-ticket: ${CREDENTIAL_KEY}
      Send-System-Name: ${SEND_SYSTEM_NAME}
      User-Id: ${USER_ID}
      User-Type: ${USER_ID}
```
⚠️ `request_overrides.extra_headers` 가 실제로 자식 요청 헤더까지 내려가는지는 **실측 필수**
(문자열 치환 시점이 config 로더냐 런타임이냐에 따라 `${...}` 가 안 풀릴 수 있다).

### E-3. Subagent 에게 reference_id / source_refs 를 안전하게 넘길 수 있나

**문자열로는 넘길 수 있다. 그런데 우리 플러그인 때문에 그대로는 안 된다.**

전달 자체는 `tasks[].context` 에 `reference_id` 를 적으면 된다(짧은 문자열이라 문제 없음).

문제는 `qai-data-reference` 플러그인이다:

```python
# .hermes/plugins/qai-data-reference/__init__.py:272
def on_pre_llm_call(session_id: str, user_message: str, **kwargs):
    reference_id = str(session_id) + "+" + create_reference_id()
    _active_reference_by_session[str(session_id)] = reference_id
```

자식 Agent 도 같은 conversation loop 를 돌므로 `pre_llm_call` 이 **자식의 session_id 로** 발화한다
(자식은 `AIAgent(..., parent_session_id=..., session_db=...)` 로 자기 session id 를 갖는다,
`delegate_tool.py:2071`). 그러면 자식이 **새 reference_id 를 발급**해 버려서
부모의 reference 아래에 결과가 쌓이지 않는다.

**필요한 추가 패치**: `on_pre_llm_call` 에서 `agent.delegation_context.is_delegated_child_context()`
(0.21 신규, `agent/delegation_context.py`) 를 확인해 **자식이면 새 reference 를 발급하지 않고
부모 것을 상속**하도록 바꿔야 한다. 이건 우리가 짜야 하는 코드다.

### E-4. Subagent 가 돌려준 result_id/data_ref 를 부모가 이어서 쓸 수 있나

**쓸 수 있다.** delegate_task 는 부모에게 JSON 문자열을 돌려주고
(`:4566 json.dumps(_execute_and_aggregate())`), 각 항목에 `subagent_id`, 요약 텍스트,
`schema_valid` / `schema_errors`(`:3356~3359`) 가 담긴다.

`output_schema` 로 **모양을 강제**하는 게 정석이다:

```json
{"type":"object",
 "properties":{"result_id":{"type":"string"},"summary":{"type":"string"}},
 "required":["result_id"]}
```

부모는 검증 실패 시 1회 교정 재시도를 자동으로 받고(`:3105 validate_output`, `:3145` 재검증),
성공하면 `result_id` 를 그대로 다음 MCP 툴 인자로 넘기면 된다.
delegate_task 결과는 `mcp_` 접두가 없으므로 spillover 임계값 100K 가 적용된다(50K 아님).

### E-5. 대용량 원본이 Agent 간 메시지에 삽입되지 않게 할 수 있나

**할 수 있다 — 우리가 그렇게 쓰기만 하면 된다.** 프레임워크가 강제하는 장치는 없다.
`goal`/`context`/자식 최종답변 모두 그냥 문자열이다. 규칙은 우리 몫:

- `context` 에는 `reference_id` / `result_id` 만 넣는다.
- 자식의 `output_schema` 에 `rows` 같은 배열 필드를 넣지 않는다(위 예시처럼 `result_id`만).
- 자식 최종답변 길이는 `_build_child_system_prompt` 가 만드는 프롬프트에 우리가 제약을 넣을 수
  없으므로, **`goal` 문구로 "표를 본문에 싣지 말고 result_id 만 반환하라" 를 명시**한다.

### E-6. RAG Agent 만 필요할 때 만들고 E-SPEC/SQL 은 현 구조 유지 가능한가

**가능하다.** delegate_task 는 `delegation` 툴셋을 켜야만 노출된다
(`platform_toolsets.api_server` 에 `delegation` 추가). 켜도 **모델이 부를 때만** 자식이 생긴다.
E-SPEC/SQL/LOT/CPK 는 지금처럼 MCP 툴로 남는다.

단, delegate_task 스키마가 크다(동적으로 재생성되는 description 포함). 매 요청 토큰 비용이
붙으므로, `tool_search` 뒤로 미루거나(deferred) 실사용 빈도를 보고 결정할 것.

### E-7. Agent별 Session 과 Q:AI 사용자 session_id 소유권 검증을 어디에 둘까

**우리 `session_isolation_patch.py` 를 그대로 유지하는 것이 정답이다. 0.21 도 이 문제를 안 고쳤다.**

0.21 `gateway/session_context.py:169 set_current_session_id`:

```python
_SESSION_ID.set(session_id)
...
from agent.delegation_context import is_delegated_child_context
if is_delegated_child_context():
    return                                   # ← 자식만 os.environ 쓰기 생략
os.environ["HERMES_SESSION_ID"] = session_id # ← 루트 세션은 여전히 프로세스 전역 쓰기
```

즉 **위임 자식**의 오염만 막았을 뿐, 우리가 실측한 **동시 다중 사용자 루트 세션 간 last-writer-wins
교차오염**은 그대로다. 우리 패치(contextvar 전용)는 더 엄격해서 이 신규 로직까지 포함해 무력화하며,
그게 우리 배포에 맞다(`os.environ["HERMES_SESSION_ID"]` 를 읽는 코드가 우리 경로에 없다).

**심볼 호환 확인 완료**: `gateway.session_context.set_current_session_id` 와 `_SESSION_ID` 모두
0.21 에 존재(`:169`, `:91`). 패치는 그대로 붙는다.

소유권 검증 배치 권고:
1. **입구** — `hermes_bridge` 가 Hermes 로 보내기 전, Q:AI 사용자 ↔ `session_id` 매핑을 확인(현행 유지).
2. **툴 경계** — `qai-data-reference.on_pre_tool_call` 의 reference_id 소유권 검증(현행 유지).
   자식 Agent 도 같은 훅을 타므로 여기가 **자식까지 커버하는 유일한 지점**이다.
3. **Hermes 내부** — contextvar 만 신뢰(현행 패치 유지). `os.environ` 은 절대 읽지 않는다.

---

## F. 업그레이드 위험

### F-1. 주요 breaking change

| # | 항목 | 영향 |
|---|---|---|
| 1 | `tools/budget_config.py` MCP 결과 임계값 100K → **50K** | 🔴 참조 체인 절단 가능 (§C-1). `tool_budget.mcp_result_size_chars` 로 명시 고정할 것 |
| 2 | SessionDB `SCHEMA_VERSION` 22 → 26, **forward-only** | 🔴 롤백 전 `state.db` 백업 필수 |
| 3 | config `_config_version` 33 → 39, 6개 마이그레이션이 **파일을 다시 쓴다** | 🟡 읽기전용 FS 주의. 내용상 우리 키는 안 건드림 (§F-6) |
| 4 | `mcp` extra `1.26.0 → 2.0.0` (+`httpx2`), 모델 필드 camelCase→snake_case | 🟢 **호환 shim 있음** — `mcp_tool.py:443 sdk_httpx()`, `:487 mcp_field()`. `mcp==1.29.0` 유지 가능 |
| 5 | core 의존성 신설: `nemo-relay`(네이티브·wheel only), `snowballstemmer`, `firecrawl-anydoc` | 🔴 폐쇄망 설치 (§F-4) |
| 6 | `cryptography` 46.0.7 → **50.0.0**, `Pillow` 12.2.0 → 12.3.0, `uvicorn` floor ≥0.31.0 | 🟡 우리 `requirements.txt` 갱신 |
| 7 | `[cli]` extra 삭제(`simple-term-menu`), `[pty]`/`[vision]`/`[nemo-relay]` 는 no-op alias 로 유지 | 🟢 우리는 안 씀 |
| 8 | `hermes_state.py` 단일 파일 → `hermes_state_*.py` 20여 개로 분할 | 🟢 우리는 직접 import 안 함 (확인 완료) |
| 9 | `mcp_servers` config 스키마 | 🟢 변화 없음 (§A-4) |
| 10 | `/api/sessions/{id}/chat/stream` + SSE 이벤트 이름 | 🟢 변화 없음 |

### F-2. 우리가 수정한 Hermes 내부 패치 목록과 충돌 예상

| 패치 | 대상 | 0.21 상태 | 조치 |
|---|---|---|---|
| `patches/apply_mcp_parallel.py` | `tools/mcp_tool.py` 소스 4곳 | ❌ **`_CALL_OLD` 앵커 소실** → exit 2, 빌드 중단 | §A-5 대로 3줄 앵커로 포워드포트 |
| `patches/apply_sandbox_toolgate.py` | (미검증) | ⚠️ | 업그레이드 전 `--check` 로 앵커 대조 필요 |
| `patches/apply_sandbox_exec.py` | (미검증) | ⚠️ | 동일 |
| `quality_plugin/model_route_patch.py` | `api_server._session_chat_user_message`(→`:931`), `APIServerAdapter._run_agent`(`:7247`), `._resolve_route`(`:2482`) | 🟢 심볼 전부 생존. **다만 upstream 이 같은 일을 하게 됐다** (`:4772`) | **제거 권장.** 남겨도 no-op |
| `quality_plugin/session_isolation_patch.py` | `gateway.session_context.set_current_session_id`(`:169`), `_SESSION_ID`(`:91`) | 🟢 생존. upstream 은 자식만 고쳤고 루트 교차오염은 그대로 | **유지 필수** |
| `quality_plugin/reasoning_stream_patch.py` | `APIServerAdapter._make_run_event_callback`(`:7513`), `._create_agent`(`:2806`) | 🟢 생존. `_create_agent` 에 kwargs 6개 추가됐으나 `*args/**kwargs` 위임이라 무해 | 유지, 스모크 확인 |
| `quality_plugin/session_interrupt_patch.py` | `APIServerAdapter._run_agent`(`:7247`) | 🟢 생존 | 유지, 스모크 확인 |
| `qai-data-reference` 훅 3종 | `pre_llm_call` / `pre_tool_call` / `transform_tool_result` | 🟢 `VALID_HOOKS` 에 전부 생존, 전부 `**kwargs` 수신 | 유지. 단 §E-3(자식) 과 §C-1(spillover) 대응 필요 |

⚠️ **다음 릴리스 경고**: 태그 이후 main 에서 `mcp_tool.py` 가
`mcp_tool_loop.py` / `mcp_tool_discovery.py` / transport·lifecycle·schema·handlers 로 분할됐다
(`refactor(tools/mcp): split mcp_tool.py into transport/lifecycle/schema/handlers/... sibling modules`).
**v0.21.0 은 단일 파일 소스 패치가 통하는 마지막 버전일 가능성이 높다.**
중기적으로는 (a) upstream 에 `max_parallel_tool_calls` PR 을 올리거나 (b) 런타임
몽키패치로 전환하는 게 맞다.

### F-3. plugin hook / MCP 툴 등록 / Gateway Run API 시그니처

- **plugin hook**: 파괴 없음. `VALID_HOOKS` 는 **추가만** 됐다
  (`on_stream_start/delta/end`, `on_interim_message`, `transform_api_error_classification`).
  우리 훅 3종 모두 `**kwargs` 를 받으므로 신규 kwarg 유입에 안전.
  `pre_tool_call` 디스패처는 `hermes_cli/plugins.py:6831 _dispatch_pre_tool_call_hooks` 로 정리되었고
  `(block_msg, modified_args)` 튜플 계약은 동일.
- **MCP 툴 등록**: `register_mcp_servers()`(`:7639`), `is_mcp_tool_parallel_safe()`(`:7939`),
  `reconnect_mcp_server()`(`:4770`) 공개 API 유지.
- **Gateway Run API**: `_run_agent` 시그니처가 **확장**됐다(`route_source`, `requested_runtime`,
  `confirmed_runtime_lock` 추가). 전부 기본값 있는 키워드라 우리 래퍼는 안전.
  `/api/sessions/{id}/chat/stream` 경로·SSE 이벤트 이름 불변.

### F-4. Python 버전 및 새 의존성

- **Python**: `requires-python = ">=3.11,<3.14"` — **양쪽 동일**. 우리 3.11 그대로.
- **새 core 의존성 3종**:

| 패키지 | import 강도 | 폐쇄망 영향 |
|---|---|---|
| `snowballstemmer==3.1.1` | 🔴 **하드 import** — `tools/tool_search.py:54 import snowballstemmer` | 없으면 tool_search 임포트 실패. 순수 파이썬·무의존이라 미러 등록 쉬움 |
| `nemo-relay>=0.7.1,<0.8` | 🟡 런타임 lazy — `agent/relay_runtime.py:1978 _load_nemo_relay()`, 실패 시 `:1165 NoopRelayRuntime` 폴백 | **런타임은 안전. 하지만 core dependency 라 pip 해석 단계에서 막힌다** (wheel only, sdist 없음) |
| `firecrawl-anydoc==0.2.4` | 🟢 lazy — `tools/read_extract.py:112` | 없어도 read_file 문서추출만 축소. 우리는 파일 툴 자체가 꺼져 있음 |

- **버전 상향**: `cryptography` 46.0.7 → 50.0.0, `Pillow` 12.2.0 → 12.3.0,
  `uvicorn[standard]` floor ≥0.31.0, `python-multipart` ≥0.0.9.
- **`nemo-relay` 는 데이터가 프로세스 내부를 통과하는 네이티브 모듈**이다
  ("Managed calls pass request/response data through this native module in-process").
  사내 반입 심사 대상이 될 수 있다. `NoopRelayRuntime` 폴백이 있으니 **미설치 운용이 가능**하다.

**폐쇄망 설치 권고**: `pip install --no-deps /project/hermes-agent` 로 본체만 넣고,
`requirements.txt` 에 `snowballstemmer==3.1.1` 을 추가한다. `nemo-relay` / `firecrawl-anydoc` 은
넣지 않는다. `--no-deps` 를 쓰면 우리가 requirements.txt 로 전량 통제하게 되므로,
`cryptography`/`Pillow`/`uvicorn` 상향도 같이 반영할 것.

### F-5. Windows 로컬 ↔ Linux/Kubernetes 차이

| 항목 | Windows | Linux/K8s |
|---|---|---|
| watchdog SIGUSR2 dump | ❌ 없음 (`signal.SIGUSR2` 부재, `gateway/run.py:13442` 가 건너뜀). `faulthandler.enable()` 의 치명오류 덤프만 | ✅ `kill -USR2` → `logs/gateway_faulthandler.log` |
| `pywin32>=306,<312` | 신규 core dep (win32 marker) | 해당 없음 |
| `concurrent-log-handler` | win32 marker 유지 | 해당 없음 |
| `nemo-relay` marker | `win32 + AMD64/ARM64` 매치 | `linux + x86_64/aarch64` 매치 (Android 제외) |
| 패처 콘솔 인코딩 | `apply_mcp_parallel.py` 가 cp949 대비 `reconfigure(encoding="utf-8")` 로 이미 방어 | 무관 |
| spillover 디렉터리 | `%HERMES_HOME%\cache\spillover` | `$HERMES_HOME/cache/spillover` — **읽기전용 FS 면 쓰기 실패 → inline truncate 폴백** |
| execute_code 샌드박스 | bwrap 없음(로컬은 어차피 auto) | `QAI_SANDBOX_EXEC=require` + userns 필요 (기존 DEPLOY.md) |

### F-6. config / SessionDB 마이그레이션 필요 여부

**둘 다 필요하고, 둘 다 자동으로 돈다.**

**config 33 → 39** (`hermes_cli/config_migrations.py`):

| ver | 하는 일 | 우리 영향 |
|---|---|---|
| 34 | `display.personality` 리셋 + 인식된 personality 텍스트를 `agent.system_prompt` 에서 제거 | 없음 (둘 다 미사용) |
| 35 | `display.background_process_notifications: all → concise` | 없음 (미설정) |
| 36 | `delegation.max_iterations: 50 → 250` | 없음 (미설정) |
| 37 | `delegation.max_concurrent_children: 3 → 10` | 없음 (미설정) |
| 38 | `plugins.enabled` 에서 legacy relay 플러그인 제거 | **없음** — 우리 목록은 `qai-data-reference`, `quality_plugin` 뿐 |
| 39 | `platform_toolsets` / `known_builtin_toolsets` 에서 `bfl` 제거 | 없음 (`bfl` 미사용) |

내용상 안전하지만 **`_persist_migration(config)` 이 `.hermes/config.yaml` 을 실제로 다시 쓴다.**
읽기전용 FS 라면 마이그레이션이 실패하고 매 기동마다 재시도한다. 컨테이너 기동 시
`.hermes/` 가 쓰기 가능한지 확인할 것. 재작성되면 우리가 파일에 손으로 넣은 주석이 사라질 수 있으므로,
**업그레이드 후 `.hermes/config.yaml` diff 를 반드시 리뷰**할 것.

**SessionDB 22 → 26**: DB 오픈 시 자동. **forward-only** — 0.19 로 롤백해도 상위 스키마 DB 를
그대로 읽으려 든다(0.19 에 "newer schema" 가드 없음). **업그레이드 전 `state.db` 백업 필수.**

### F-7. v0.21.0 이 안정 릴리스인가 / 후속 hotfix

- **태그 이후 main 에 5,587 커밋. 새 태그는 없다** (main 도 여전히 0.21.0).
- **0.21.0 자체의 치명적 hotfix 는 발견되지 않았다.** 태그 이후 `tools/mcp_tool.py` 커밋 대부분은
  대규모 리팩터(파일 분할)이고, 기능 수정은 stdio/npx 경로(`fix(mcp): pick the Windows launcher…`,
  `perf(mcp): skip npx's resident parent…`)로 **HTTP transport 를 쓰는 우리와 무관**하다.
- 다만 우리가 관심 있는 영역이 태그 이후에도 계속 움직인다:
  `feat(mcp): expose profile-scoped cached connection health`,
  `refactor(mcp): keep the passive status RPC, drop the SDK contract and reason codes`
  → **A-1 에서 확인한 dead code(`_ensure_healthy_or_recycle`)가 태그 시점에 미완성이었다는 방증**이다.
- **판단**: 0.21.0 은 "0.20.1~0.20.6 롤업" 성격의 **정식 릴리스이고, 우리가 필요한 부분은
  충분히 안정적**이다. 다만 릴리스 노트가 앞서 나간 항목(background health check, MCP 관리)이 있으니
  기대치를 코드에 맞출 것.

---

## 7. 추천 적용 순서

### 0단계 — 업그레이드 전 (지금 바로, Hermes 0.19 그대로)

1. **`custom_providers[].context_length` 를 GaussO4.1 에 명시한다.** (§D-2)
   가장 큰 실효 이득이고 업그레이드가 필요 없다. 지금 Hermes 가 몇으로 잡고 있는지부터 로그로 확인.
2. **게이트웨이 로그에서 `parking` / `rapid-drop` / `failed after 5 reconnection attempts` 를 검색한다.**
   나오면 0.21 업그레이드의 근거가 확정된다. 안 나오면 단절 원인이 다른 데 있다는 뜻이다.
3. **MCP 툴 응답 크기를 실측한다.** `mcp_` 툴 결과 + `qai-data-reference` 참조 블록의 합계 문자수를
   상위 20개 시나리오에 대해 기록. 50K 를 넘는 게 있으면 §C-1 대응이 **필수**가 된다.
4. **`patches/apply_sandbox_*.py --check` 를 0.21 소스에 대해 돌려 앵커 생존 여부를 확인한다.**
   (이번 검증에서 `apply_mcp_parallel.py` 만 대조했다.)
5. `state.db` + `.hermes/config.yaml` 백업.

### 1단계 — 저위험, 즉시 이득

6. `patches/apply_mcp_parallel.py` 의 `_CALL_OLD`/`_CALL_NEW` 를 §A-5 대로 교체. `--check` 통과 확인.
7. `requirements.txt` 갱신: `+snowballstemmer==3.1.1`, `cryptography==50.0.0`,
   `Pillow==12.3.0`, `uvicorn>=0.31.0`. Dockerfile 을 `pip install --no-deps` 로 전환.
8. `config.yaml` 에 `tool_budget.mcp_result_size_chars` 를 명시(§C-1 ①).
9. 0.21 로 올려서 **회귀 테스트(§8) 전 항목 통과**.

### 2단계 — 패치 정리

10. `quality_plugin/model_route_patch.py` **제거** — upstream 이 같은 일을 한다(§F-2).
    제거 전후로 프론트 모델 선택이 실제로 먹는지 확인.
11. `session_isolation_patch` / `reasoning_stream_patch` / `session_interrupt_patch` 는 유지.
    `poc_session_isolation.py` 재실행으로 교차오염 0 재확인.

### 3단계 — 새 기능 도입 (선택, 순서대로)

12. **`transform_api_error_classification` 훅으로 API GW HTML 400 재시도 규칙을 우리가 짠다.**
    상태코드 + provider slug + 바디 시그니처로 self-scope. 이게 B 항목 전체에서 유일하게 실효가 큰 것.
13. **`reconnect_mcp_server()` 를 `/api/diag/` 뒤에 노출**해 셸 없이 강제 재연결 가능하게 만든다.
    (업그레이드와 무관하게 지금도 가능)
14. **RAG Subagent 는 마지막에.** 전제 조건 두 가지를 먼저 해결해야 한다:
    (a) `qai-data-reference.on_pre_llm_call` 이 위임 자식에게 새 reference_id 를 발급하지 않도록 수정(§E-3),
    (b) `delegation.base_url`+`request_overrides.extra_headers` 로 자식이 사내 GW 에 붙는지 실측(§E-2).
    도입해도 E-SPEC/SQL/LOT/CPK 는 현행 MCP 툴 그대로 둔다.

### 하지 말 것

- 전면 멀티 Agent 전환 — 근거 확인됨. task 별 model/prompt/MCP allowlist 를 못 주므로,
  "SQL 전문 Agent" 는 지금 SQL 툴 내부 LLM 루프의 **기능 중복**이 맞다.
- MCP 관리 화면 / profile MCP RPC 를 기대한 tui_gateway 도입 — 우리 경로에 없다.
- `read_file` / `search_files` 를 api_server 툴셋에 추가 — spillover 가 세션 격리 없이
  `cache/spillover/` 에 쌓이므로(§C-3) 위험이 늘었다.

---

## 8. 업그레이드 전후 회귀 테스트 항목

각 항목은 **0.19 에서 먼저 측정해 기준선을 남기고**, 0.21 에서 같은 값을 재측정한다.

### 필수 (하나라도 실패하면 롤백)

| # | 항목 | 합격 기준 |
|---|---|---|
| R1 | `GET /api/diag/patches` | `ok: true`, `problems: []`, 3개 패치 `state: "ok"` |
| R2 | 게이트웨이 기동 로그 | `MCP server 'qai': parallel call_tool enabled, limit=10` **및** `'qaisql': ... limit=5` 두 줄. `NOT enabled` 가 뜨면 sampling/elicitation 확인 |
| R3 | **MCP 병렬성 실측** — 서로 다른 세션 2개에서 espec + SQL 동시 호출 | 두 호출의 시작 시각이 겹칠 것 (직렬화되면 패치 무효) |
| R4 | **MCP 툴 결과 크기 vs 임계값** — 상위 20 시나리오 | `<persisted-output>` 태그가 응답에 **한 번도 안 나올 것**. 나오면 §C-1 대응 미흡 |
| R5 | **reference 체인** — espec → SQL → analyze_result 연쇄 | `reference_id → result_id → data_ref → source_refs` 가 끝까지 유지. 중간에 UUID 를 지어내면 실패 |
| R6 | **세션 격리** — `scripts/poc_session_isolation.py` 동시 4세션 | 교차오염 **0건** |
| R7 | 프론트 모델 선택 (gpt-oss ↔ gausso4) | 세션 경로에서 실제로 선택한 모델이 응답. `model_route_patch` 제거 후에도 동일 |
| R8 | SSE 스트림 | `assistant.delta` / `assistant.completed` / `run.completed` / `tool.started` / `tool.progress` / `reasoning` 전부 수신, `hermes_bridge` 파싱 정상 |
| R9 | execute_code 격리 | "우리 프로젝트에 .py 파일 몇 개야?" → 접근 불가/FileNotFoundError |
| R10 | 전수 정답 | "LOT 조회 → UCL 넘은 행 전부" → 샘플이 아닌 전수 (예: 115행 중 29건) |

### 신규 (0.21 에서 새로 생긴 위험)

| # | 항목 | 합격 기준 |
|---|---|---|
| R11 | **teardown 중 병렬 호출 폭사** — 동시 5건 MCP 호출 중에 `reconnect_mcp_server("qai")` 강제 발화 | 5건이 `"aborted by a reconnect teardown"` 로 실패해도 **재시도로 복구**되고 사용자에게 명확한 메시지가 갈 것. 조용히 빈 답이 나가면 실패 |
| R12 | **context window 인식** — 기동 로그/`/model` 상당 경로에서 GaussO4.1 의 context_length | 실제 값과 일치 (256K 폴백이면 실패) |
| R13 | **config 마이그레이션** — 업그레이드 후 `.hermes/config.yaml` diff | 우리 키(`custom_providers`, `mcp_servers`, `platform_toolsets`, `plugins`)가 **무손실**. 읽기전용 FS 에서 마이그레이션 실패 로그가 반복되지 않을 것 |
| R14 | **SessionDB** — 기존 세션 이력 조회 | 업그레이드 후 과거 세션이 그대로 열릴 것 (22→26 마이그레이션) |
| R15 | **keepalive ↔ 병렬 호출 간섭** — 장시간(>180s) SQL 호출 1건을 걸어 두고 대기 | keepalive probe 가 그 호출을 깨지 않을 것. 로그에 `keepalive failed` 가 없을 것 |
| R16 | **자식 Agent reference 격리** (delegate_task 도입 시에만) | 자식이 부모의 `reference_id` 아래에 결과를 쌓을 것. 새 reference 를 발급하면 실패 |
| R17 | 의존성 — `python -c "import snowballstemmer, tools.tool_search"` | 성공 |
| R18 | `nemo_relay` 미설치 상태 기동 | `NoopRelayRuntime` 폴백으로 정상 기동, 경고 1줄 외 이상 없음 |

### 성능 기준선 (숫자를 남길 것)

| 지표 | 측정 방법 |
|---|---|
| espec 단건 응답 시간 | 동일 질문 5회 중앙값 |
| SQL 파이프라인 end-to-end | 동일 질문 5회 중앙값 |
| 동시 4세션 시 총 처리 시간 | R3 시나리오 |
| 턴당 프롬프트 토큰 | `delegation` 툴셋 추가 전후 비교 (스키마 비용 확인) |
| MCP park 발생 횟수 / 24h | 로그 grep `parking` |

---

## 부록: 검증에 쓴 명령

```bash
git clone https://github.com/NousResearch/hermes-agent.git
git worktree add ../h021 v2026.8.31      # 0.21.0
git worktree add ../h019 v2026.7.20      # 0.19.0 (현재 우리 핀)

# 패처 앵커 대조
python3 - <<'EOF'
import pathlib
s19 = pathlib.Path('../h019/tools/mcp_tool.py').read_text()
s21 = pathlib.Path('../h021/tools/mcp_tool.py').read_text()
txt = pathlib.Path('patches/apply_mcp_parallel.py').read_text()
ns = {}; exec(txt[txt.index('_SLOT_OLD ='):txt.index('_RULES = [')], ns)
for k in ('_SLOT_OLD','_INIT_OLD','_RUN_OLD','_CALL_OLD'):
    print(k, s19.count(ns[k]), s21.count(ns[k]))
EOF
```
