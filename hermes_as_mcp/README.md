# hermes_as_mcp — Hermes 품질 Q&A의 MCP 노출

Hermes 게이트웨이의 canonical 세션 API를 래핑해 **외부 CLI 에이전트(OpenCode 등)** 가
품질 질문을 위임할 수 있게 하는 4번째 MCP 서버(`/mcp-hermes`). 웹 UI·기존 3개 MCP
서버·게이트웨이 동작은 하나도 바뀌지 않는다.

## 툴

| 툴 | 용도 |
|---|---|
| `hermes_ask` | 품질 질문 위임 → 답변·reasoning·분석요약·download_url. `session_id` 재전달로 멀티턴 |
| `hermes_context` | 세션 맥락 읽기 전용 회수(turns·refs·data_refs) — 맥락 유실 복구용 |

## ① 목적

- 에이전트 안에서 품질 질문이 끝나도록(웹 UI로 전환하지 않고).
- 분석은 Hermes 내부 `execute_code`가 완결 — 호출자는 결과만 소비한다.
- 표 조각내기/행 추출은 제공하지 않는다. 결과 파일은 S3 download URL로 받는다.

## ② 구동

기존 start 스크립트 그대로 — **추가 프로세스 0개**. app_server 기동 시
`mcp_server.build_hermes_server()`가 `/mcp-hermes` 라우트를 붙인다.

기동 로그에서 확인:

```
[MCP:wave-hermes] 툴 2개 등록: hermes_ask, hermes_context
[MCP] 라우트 등록됨: ['/mcp-hermes']
[MCP] 활성 — POST /mcp-hermes
```

## ③ 등록 (OpenCode)

`opencode.json`(프로젝트 루트)에 additive 블록:

```json
{
  "mcp": {
    "wave-hermes": {
      "type": "remote",
      "url": "http://<서버>:8001/mcp-hermes",
      "headers": { "Authorization": "Bearer wave_..." },
      "enabled": true
    }
  }
}
```

- **개인 MCP 토큰을 붙인다**(웹 'MCP 가이드' 에서 발급, `wave_` 로 시작). 토큰 주인이
  세션 주인이 되고, 그 사람의 **PRP 권한**으로 공정흐름도·공정 설명 컬럼이 판정된다.
- 토큰 없이 루프백(127.0.0.1)으로 붙으면 trusted-host 로 통과하지만 **신원이 없어**
  PRP 권한은 항상 '없음'(공정흐름도 차단, 공정 설명 `********`)이다.
- **클라이언트 타임아웃**: 무거운 SQL 집계는 게이트웨이 qaisql 한계(1000s)까지 소요될 수
  있다. 서버 기본 `timeout_s=600`보다 오래 걸릴 질의는 호출자가 `timeout_s`를 명시
  상향한다. OpenCode 1.19의 remote MCP 설정에는 클라이언트 측 타임아웃 필드가 없으므로
  서버 `timeout_s`가 실질 상한이다.

## ④ 사용 패턴

단일 질문:

```
hermes_ask(question="SNOW 제품 최근 3개월 불량률 추이")
```

멀티턴 — 첫 응답의 `session_id`를 재전달:

```
hermes_ask(question="그중 P3 라인만 골라줘", session_id="ext-...")
```

후속 질문에서 특정 표 인용 — `ref`/`result_id`로:

```
hermes_ask(question="3번 결과에서 상위 5개 행만 엑셀로 정리해줘", session_id="ext-...")
```

맥락 유실 복구:

```
hermes_context(session_id="ext-...")
→ turns(발화 요약)·refs(질문 단위 참조체인)·data_refs(결과 표 핸들)
```

download_url 수신 → 엑셀 저장: `tool_calls[].download_url`을 그대로 내려받는다.

## ⑤ 반환 스키마 (hermes_ask)

| 키 | 의미 |
|---|---|
| `status` | `ok` / `timeout`(부분 결과 포함) / `error` |
| `session_id` | 후속 질문 재전달용 (ext- prefix) |
| `answer` | 한국어 완결 답변. `※`로 시작하는 row_cap 경고가 포함될 수 있음(그대로 존중) |
| `reasoning[]` | 답변 도달 추론 과정. 답변 접두사 중복 제거됨 |
| `tool_calls[]` | `{name, args_summary, status, result_id, ref, download_url?}` — 실행된 분석 |
| `data_refs[]` | 결과 표 8자리 핸들 |
| `context.analysis_summary[]` | 분석 노드별 한 줄 요약(툴명+조건+상태 템플릿 조립) |
| `context.usage` | Hermes 에이전트 LLM 토큰. SQL 파이프라인 내부 LLM 미포함(note 필드 명시) |
| `warnings[]` | "답변은 나왔지만 완전하지 않은 사유"만 |
| `followup_guide` | 후속 질문 사용법 |

download_url은 `QAI_PUBLIC_BASE_URL` + `QAI_S3_*`(S3 익스포트)가 설정돼 있을 때만
조립된다. 미설정 시 result_id/ref만 반환되고 **조용히 지나간다(오류 아님)**.

## ⑥ 롤백

```powershell
$env:QAI_HERMES_MCP = "0"   # 또는 시스템 환경변수 설정
# app_server 재기동
```

→ `build_hermes_server()`가 None을 반환하고 기존 None-skip 패턴으로 나머지 서버는
그대로 뜬다. opencode.json의 `wave-hermes` 블록 삭제로 클라이언트 쪽도 즉시 되돌린다.

## ⑦ 주의

- **`.hermes/config.yaml`의 mcp_servers에 `/mcp-hermes`를 등록 금지** — 게이트웨이가
  스스로에게 위임하는 순환이 생긴다. 이 서버는 외부 CLI 에이전트 전용이다.
- **mount() 금지** — 반드시 `attach_routes` 라우트 merge. mount 하면 POST /mcp-hermes가
  307 리다이렉트되고 MCP 클라이언트가 따라가지 못한다.
- 로컬(127.0.0.1) 접속은 trusted-host 판정으로 internal 취급된다.
- **세션 주인**(`owner.py`, `qai_store.ext_sessions`): 처음 hermes_ask 를 부른 토큰이 세션
  주인이 된다. 다른 토큰은 그 session_id 를 이어 쓰거나(hermes_ask) 읽지(hermes_context)
  못한다. 토큰 없는 접속은 주인 있는 세션을 쓰지 못한다. session_id 는 `ext-` 로 시작하는
  값만 받는다(웹 대화 ID 로 남의 대화를 잇는 것을 막는다).
- 게이트웨이가 품질 툴을 부를 때는 호출자가 '게이트웨이' 라, 사번은 세션 ID 로 이 주인을
  찾아 정한다(`qai_utils.common._caller_sabun`).
- 테스트 스크립트: `qai/tests/smoke_hermes_as_mcp.py`(순수 로직 10건),
  `qai/tests/live_ask.py`·`live_context.py`(게이트웨이 라이브),
  `qai/tests/live_mcp_hermes.py`(HTTP MCP 엔드투엔드),
  `qai/tests/test_ext_session_owner.py`(세션 주인·PRP 판정).
