# Hermes gateway 단독 점검 (참고 문서)

> **정식 실행 방법은 `README.md` 를 보라.** 여기는 `gateway_proxy.py`(디버그 전용,
> app_server 에 미마운트)를 쓸 때 필요한 Run API 원본 계약과 Windows 인코딩 트러블슈팅만 담는다.

## Hermes 를 API 서버 모드로 띄우기

`.hermes/.env` 에 API 서버 설정:
```
API_SERVER_ENABLED=true
API_SERVER_KEY=<16자 이상 강한 키>     # 예: openssl rand -hex 32. 약하면 기동 거부됨(RCE 방지)
API_SERVER_PORT=8642
API_SERVER_HOST=127.0.0.1
```
실행(qai 루트, `HERMES_HOME=<repo>/.hermes` 로):
```
hermes gateway run
```
→ 로그에 `API server listening on http://127.0.0.1:8642`.

## 실측 확인된 Run API (hermes 0.18.2)
- `POST /v1/runs` `{"input":"..."}` (+옵션 `session_id`/`instructions`/`conversation_history`)
  + `Authorization: Bearer <API_SERVER_KEY>` → `{"run_id":"...","status":"started"}`
- `GET /v1/runs/{id}` → `{"object":"hermes.run","status":"running|completed|failed","output":...,"session_id":...,"usage":...}`
- `GET /v1/runs/{id}/events` → SSE: `tool.started`/`tool.completed`/`reasoning.available`/`run.completed`/`run.failed`
  (프레이밍은 `data: {json}\n\n`, 완료 시 스트림 종료)

## gateway_proxy.py 단독 테스트 (임시 마운트 필요)
```python
from hermes_bridge.gateway_proxy import router as hermes_debug_router
app.include_router(hermes_debug_router)
```
| 메서드 | 경로 | 용도 |
|--------|------|------|
| POST | `/hermes/ask` | 질문 → 완료까지 폴링 → 최종 답변 JSON |
| POST | `/hermes/ask/stream` | 질문 → Hermes SSE 패스스루 |
| GET  | `/hermes/health` | gateway 연결 점검 |

```json
POST /hermes/ask
{ "question": "3 더하기 5 계산해줘", "session_id": "optional-대화ID" }
```
필요 환경변수: `HERMES_API_URL`(기본 `http://127.0.0.1:8642`), `HERMES_API_KEY`(=`API_SERVER_KEY`).

## 트러블슈팅: 한글 응답이 깨져 보임 (Windows PowerShell)
`Invoke-RestMethod`/`Invoke-WebRequest`(Windows PowerShell 5.1)는 응답 `Content-Type`에
`charset`이 없으면 UTF-8 대신 ISO-8859-1로 잘못 디코딩해 한글이 mojibake로 보인다
(실제 바이트는 정상 UTF-8). `/hermes/ask`, `/hermes/health`는 `charset=utf-8`을 명시하는
`UTF8JSONResponse`를 쓰도록 고쳐 해결했다. 그래도 깨져 보이면 PowerShell 을 `pwsh`(7+)로
바꾸거나, 5.1에서는 아래처럼 응답 바이트를 직접 UTF-8로 디코딩:
```powershell
$raw = Invoke-WebRequest -Method Post -Uri "http://127.0.0.1:8001/hermes/ask" `
  -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
[System.Text.Encoding]::UTF8.GetString($raw.RawContentStream.ToArray()) | ConvertFrom-Json
```
