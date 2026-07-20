# FastAPI ↔ Hermes gateway 연계 (PoC)

목표: **React → FastAPI(app_server) → Hermes API Server → Quality Plugin → qai 함수 → 답변**

구성:
```
React ──HTTP──▶ FastAPI(app_server:8001)
                   └─ hermes_bridge.gateway_proxy (이 라우터)
                        └──HTTP──▶ Hermes gateway(:8642) /v1/runs
                                      └─ quality_plugin ─▶ qai 함수
```
기존 `app_server.py`/`langgraph_agent.py` 는 **수정하지 않는다**(비파괴). 새 라우터를 얹기만 한다.

## 1) Hermes 를 API 서버 모드로 띄우기

`.hermes/.env` (또는 컨테이너 ENV)에 API 서버 설정 추가:
```
API_SERVER_ENABLED=true
API_SERVER_KEY=<16자 이상 강한 키>     # 예: openssl rand -hex 32. 약하면 기동 거부됨(RCE 방지)
API_SERVER_PORT=8642
API_SERVER_HOST=127.0.0.1
```
실행:
```
# HERMES_HOME=<repo>/.hermes 로, qai 루트에서
hermes gateway run
```
→ 로그에 `API server listening on http://127.0.0.1:8642`.
실측 확인된 API:
- `POST /v1/runs` `{"input":"..."}` + `Authorization: Bearer <API_SERVER_KEY>` → `{"run_id","status":"started"}`
- `GET /v1/runs/{id}` → `{status: running|completed|failed, output, session_id, usage, ...}`
- `GET /v1/runs/{id}/events` → SSE(assistant.delta/tool.started/tool.completed/run.completed)

## 2) FastAPI 에 라우터 마운트 (app_server.py 에 한 줄)
```python
from hermes_bridge.gateway_proxy import router as hermes_router
app.include_router(hermes_router)
```

## 3) 프록시가 gateway 를 찾도록 환경변수
```
HERMES_API_URL=http://127.0.0.1:8642     # 기본값이라 같으면 생략 가능
HERMES_API_KEY=<위 API_SERVER_KEY 와 동일>
```

## 4) 엔드포인트
| 메서드 | 경로 | 용도 |
|--------|------|------|
| POST | `/hermes/ask` | 질문 → 완료까지 폴링 → 최종 답변 JSON (진행 UI 불필요할 때) |
| POST | `/hermes/ask/stream` | 질문 → Hermes SSE 패스스루 (진행 UI: tool.started/completed 등) |
| GET  | `/hermes/health` | gateway 연결 점검 |

요청 예:
```json
POST /hermes/ask
{ "question": "3 더하기 5 계산해줘", "session_id": "optional-대화ID" }
```

## 진행 UI 2계층 (구현됨 — stream_agent 경로)
`AGENT_BACKEND=hermes` 로 `stream_agent`(hermes_bridge/hermes_agent.py)를 쓰면 두 계층이
**한 스트림으로 병합**되어 프론트로 나간다(별도 스트림 병합 불필요):
- **coarse**: Hermes Run SSE 의 툴 경계(tool.started) → "데이터 조회 중" 등.
- **fine**: SQL 통짜 툴 내부 세부단계(키워드추출→SQL생성→검증→조회→정리).

fine 이 흐르는 경로(프로세스 벽 우회):
```
게이트웨이 프로세스                         FastAPI 프로세스
 quality_plugin.query_quality_data
   └ run_sql_agent_graph(thread_id)
       └ get_progress_queue(thread_id)  ──drain──▶ POST /internal/hermes/progress
                                                     └ fine_progress.py: node→(icon,label)
                                                        → thread_id 큐 → stream_agent 가
                                                          coarse 와 병합해 프론트로
```
상관키 = **thread_id = Hermes run 의 session_id**. stream_agent 가 `/v1/runs` 에
`session_id=thread_id` 를 실어 보내면, 게이트웨이가 그 session_id 를 툴 핸들러 kwargs 로
전달하고, 플러그인이 그 값으로 progress 를 되쏜다.

### fine 진행에 필요한 환경변수
게이트웨이(플러그인)가 FastAPI 를 찾도록, **게이트웨이를 띄우는 셸/.hermes/.env** 에:
```
QAI_PROGRESS_URL=http://127.0.0.1:8001/internal/hermes/progress
QAI_PROGRESS_TOKEN=<선택: 설정 시 FastAPI 도 같은 값>   # 폐쇄망이면 생략 가능
```
미설정 시 fine 은 그냥 생략되고 coarse 만 나온다(오류 아님).

> ⚠️ 이 사이드채널은 **SQL 이 통짜인 동안만** 필요하다. sql_agent_graph 를 하위 툴로
> 분해하면 각 단계가 Hermes tool.started 로 나와 이 경로는 불필요해진다(그때 제거).
> (구버전 참고 구현 `hermes_bridge/progress_sse.py` 는 별도 SSE 라우터 방식 — 미사용.)

## 의존성
프록시는 `httpx`(async HTTP)를 쓴다. qai 환경엔 보통 이미 있음(openai/langchain 의존). 없으면:
```
pip install httpx
```

## 상태
- Run API 계약은 실제 gateway(0.18.2)로 실측 확인.
- FastAPI ↔ Hermes gateway 연동, 한국어 응답까지 end-to-end 확인 완료.

## 트러블슈팅: 한글 응답이 깨져 보임 (Windows PowerShell)
`Invoke-RestMethod`/`Invoke-WebRequest` (Windows PowerShell 5.1)는 응답 `Content-Type`에
`charset`이 없으면 UTF-8 대신 ISO-8859-1로 잘못 디코딩해 한글이 mojibake로 보인다
(실제 바이트는 정상 UTF-8). `/hermes/ask`, `/hermes/health`는 `charset=utf-8`을 명시하는
`UTF8JSONResponse`를 쓰도록 고쳐 해결했다. 그래도 깨져 보이면 PowerShell 버전을
`pwsh`(7+)로 바꾸거나, 5.1에서는 아래처럼 응답 바이트를 직접 UTF-8로 디코딩:
```powershell
$raw = Invoke-WebRequest -Method Post -Uri "http://127.0.0.1:8001/hermes/ask" `
  -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
[System.Text.Encoding]::UTF8.GetString($raw.RawContentStream.ToArray()) | ConvertFrom-Json
```
