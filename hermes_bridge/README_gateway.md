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

## 진행 UI 2계층 (참고)
- **coarse**: 이 프록시의 `/hermes/ask/stream` = Hermes Run SSE (질문분석·툴 시작/종료)
- **fine**: `hermes_bridge/progress_sse.py` = sql_agent_graph 내부 세부단계(키워드추출→SQL생성→…)
  프론트에서 두 스트림을 병합하면 기존 NODE_LABELS 수준의 진행표시가 된다.

## 의존성
프록시는 `httpx`(async HTTP)를 쓴다. qai 환경엔 보통 이미 있음(openai/langchain 의존). 없으면:
```
pip install httpx
```

## 상태
- Run API 계약은 실제 gateway(0.18.2)로 실측 확인.
- 이 컨테이너엔 사내 모델이 없어 end-to-end(실답변)까진 미검증 → qai 환경에서 gateway 띄우고
  `/hermes/health` → `/hermes/ask` 순으로 확인 필요.
