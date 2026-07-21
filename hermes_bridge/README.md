# hermes_bridge — Hermes 연동: 구조 · 실행 · 롤백 (정본 문서)

이 폴더는 **React → FastAPI → Hermes gateway → Quality Plugin → 기존 qai 함수** 를 잇는
브리지다. 기존 `langgraph_agent.py`/`sql_agent_graph.py`/프론트는 수정하지 않고, `app_server.py`
에 한 줄 스왑만 추가해 엔진을 갈아끼운다(가역적).

## 1) 세 프로세스 + 파일이 하는 일

| 프로세스 | 실행 | 이 폴더에서 담당 파일 |
|---|---|---|
| ① Hermes gateway | `hermes gateway run` | (해당 없음 — `.hermes/` 설정만 읽음) |
| ② FastAPI | `uvicorn app_server:app` | `hermes_agent.py`(엔진 드롭인), `fine_progress.py`(세부진행 수신) |
| ③ React | `npm run dev` 또는 빌드 후 ②가 서빙 | (수정 없음) |

```
React ──/api/threads/{id}/messages/stream──▶ FastAPI(app_server, :8001)
                                                 └ stream_agent(...)
                                                     AGENT_BACKEND=hermes 면:
                                                     hermes_bridge.hermes_agent.stream_agent
                                                       ├─ POST /v1/runs, GET /v1/runs/{id}/events
                                                       │    (coarse: 툴 시작/종료, 추론, 최종답변)
                                                       └─ POST /internal/hermes/progress 수신
                                                            (fine: SQL 내부 세부단계, ← 게이트웨이가 보냄)
                                                            ▼
                                              Hermes gateway(:8642) ─ quality_plugin ─▶ qai 함수
```

### 파일별 역할 (현재 라이브 vs 참고용)

| 파일 | 상태 | 역할 |
|---|---|---|
| `hermes_agent.py` | **라이브** | `langgraph_agent.stream_agent` 와 동일 계약의 Hermes 드롭인. coarse+fine 병합, 추론 패널 emit. |
| `fine_progress.py` | **라이브** | SQL 세부진행 수신 엔드포인트(`/internal/hermes/progress`). `AGENT_BACKEND=hermes` 일 때만 마운트. |
| `gateway_proxy.py` | 디버그 전용 | 게이트웨이 단독 curl 점검용(`/hermes/ask` 등). **app_server 에 마운트 안 됨.** |
| `README_gateway.md` | 참고 | Run API 원본 계약 실측 기록 + PowerShell 인코딩 트러블슈팅. |

## 2) 환경변수 — 어느 파일에 뭘 쓰나

**`.hermes/.env`** (Hermes gateway 프로세스가 읽음, git 추적 제외)
```
API_SERVER_ENABLED=true
API_SERVER_KEY=<16자 이상 강한 키>       # openssl rand -hex 32
API_SERVER_PORT=8642
API_SERVER_HOST=127.0.0.1

# config.yaml 의 ${VAR} 가 여기서 채워짐(사내 게이트웨이 인증 헤더)
CREDENTIAL_KEY=...
SEND_SYSTEM_NAME=...
USER_ID=...

# fine 진행표시(SQL 세부단계)를 FastAPI 로 되쏠 주소
QAI_PROGRESS_URL=http://127.0.0.1:8001/internal/hermes/progress
# QAI_PROGRESS_TOKEN=...                 # 선택. 쓰면 qai/.env 에도 동일 값 필요
```

**`qai/.env`** (FastAPI 프로세스가 읽음, 루트 — 기존 CREDENTIAL_KEY 등이 있던 그 파일)
```
AGENT_BACKEND=hermes                     # 이 줄이 있어야 Hermes 경로로 스왑됨. 없으면 기존 LangGraph.
HERMES_API_URL=http://127.0.0.1:8642
HERMES_API_KEY=<위 .hermes/.env 의 API_SERVER_KEY 와 동일한 값>
# QAI_PROGRESS_TOKEN=...                 # 선택. 쓰면 .hermes/.env 와 동일 값 필요
```

> `app_server.py` 는 이 토글을 import 시점(45번 줄 근처)에 읽으므로, 그 앞에 `load_dotenv()`
> 를 명시로 넣어뒀다 — `.env` 에 써두면 매번 `$env:...` 안 해도 자동 로드된다.

## 3) 실행 순서 (Windows PowerShell, 창 3개)

**① Hermes gateway**
```powershell
cd C:\Users\eunwooo.lee\Desktop\QAI
activate hermes311
$env:HERMES_HOME = "$PWD\.hermes"
hermes gateway run
```
로그에 `API server listening on http://127.0.0.1:8642` 뜨면 성공.

**② FastAPI**
```powershell
cd C:\Users\eunwooo.lee\Desktop\QAI
activate hermes311
uvicorn app_server:app --port 8001
```
로그에 `[AGENT_BACKEND] hermes — stream_agent routed to Hermes gateway` 가 뜨면
`qai/.env` 의 `AGENT_BACKEND=hermes` 가 정상 적용된 것.

**③ React** — 둘 중 하나만.
- **개발(hot reload)**: 새 창에서
  ```powershell
  cd C:\Users\eunwooo.lee\Desktop\QAI\frontend
  npm run dev
  ```
  `http://127.0.0.1:5173` 접속(→ `/api` 를 8001 로 자동 프록시, `vite.config.js`).
- **빌드해서 FastAPI 가 직접 서빙** (운영과 동일한 형태로 확인하고 싶을 때):
  ```powershell
  cd C:\Users\eunwooo.lee\Desktop\QAI\frontend
  npm run build
  ```
  이후 `http://127.0.0.1:8001` 로 접속(②가 `frontend/dist` 를 서빙). App.jsx/styles.css 를
  바꿨으면 **다시 build 해야** 반영된다(dev 서버처럼 자동 반영 안 됨).

### 되돌리기(롤백)
`qai/.env` 에서 `AGENT_BACKEND` 줄을 지우거나 `langgraph` 로 바꾸고 uvicorn 재시작.
Hermes gateway 는 안 꺼도 무관(FastAPI 가 안 부름).

## 4) 확인 체크리스트

1. 게이트웨이 창에 리스닝 로그 ✅
2. uvicorn 창에 `[AGENT_BACKEND] hermes …` 로그 ✅
3. 화면(5173 또는 8001)에서 질문 → 진행표시("질문 분석 중 → …") → 답변 ✅
4. SQL 관련 질문("NXT12 수율 알려줘" 등)일 때 세부단계(키워드추출→SQL생성→…)까지 뜨는지
   — 안 뜨면 `.hermes/.env` 의 `QAI_PROGRESS_URL` 오타/누락 확인
5. 답변 아래 "추론 과정" 접이식 패널 — 펼쳐서 텍스트 나오는지

문제 생기면: 어느 창의 로그에 에러가 찍혔는지 + 몇 번 체크리스트에서 멈췄는지 알려주면 원인 좁혀서 확인.

## 5) 참고 문서
- `README_gateway.md` — Hermes Run API 원본 계약(실측) + Windows PowerShell 한글 인코딩 이슈.
