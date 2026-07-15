# hermes_bridge — Hermes 연동 브리지 (PoC-1)

Hermes를 상위 Agent Runtime으로 도입할 때, **기존 진행 UI를 유지**하기 위한 추가 모듈.
기존 `app_server.py`/`langgraph_agent.py`/`sql_agent_graph.py`는 **수정하지 않는다.**

## 왜 필요한가 (진행 UI 2계층)

Hermes API Server의 `/v1/runs/{id}/events` SSE는 **툴 경계** 이벤트만 준다:
`tool.started` / `tool.completed` (coarse). 그런데 현재 Q:AI UI는 `query_quality_data` 툴
**내부**의 SQL 세부 단계까지 보여준다:

```
질문 분석 중 → 키워드 추출 중 → SQL 생성 중 → SQL 검증 중 → DB 조회 중 → 결과 분석 중
   └ Hermes가 앎(coarse) ┘   └────────── Hermes가 못 봄(fine) ──────────┘
```

세부 단계는 `sql_agent_graph`가 이미 `get_progress_queue(thread_id)`로 내보내므로,
이 브리지가 그 큐를 **Hermes를 우회해** 프론트로 직접 SSE 중계한다.

```
React (두 스트림 병합)
 ├─ Hermes Run SSE    → coarse: 질문분석 / query_quality_data 시작·종료 / 최종답변
 └─ hermes_bridge SSE → fine  : get_progress_queue → {event:stage, node, icon, label}
        (GET /hermes/progress/{thread_id})
```

## 상관관계 키: thread_id = Hermes run_id

- 프론트가 Hermes run 시작 시 `run_id`를 받는다.
- 그 `run_id`를 `thread_id`로 삼아 `GET /hermes/progress/{run_id}` SSE를 연다.
- `query_quality_data` 툴 핸들러는 같은 id를 `run_sql_agent_graph(thread_id=run_id)`로 넘긴다
  (`quality_plugin/tools.py::_resolve_thread_id`).
- → 셋이 같은 `get_progress_queue(run_id)`를 공유 → 세부 진행이 프론트에 뜬다.

## 연결 방법 (app_server.py 수정 없이)

`app_server.py`에서 라우터만 마운트:

```python
from hermes_bridge.progress_sse import router as hermes_progress_router
app.include_router(hermes_progress_router)
```

> `include_router`는 기존 로직을 바꾸지 않고 엔드포인트만 추가하므로 비파괴적이다.
> (원치 않으면 이 한 줄을 빼면 됨.)

## 검증 항목 (실제 환경)

- 프론트가 run 시작 **직전/직후** SSE를 열어 진행 유실이 없는지 (큐는 키별 단일 소비자 전제).
- Hermes 핸들러 ctx가 주는 run/task id 키 이름 확인 → `_resolve_thread_id` 매칭.
- 기존 프론트가 이 SSE의 `{event:stage,...}`를 현재와 동일하게 렌더하는지.

## 상태

이 컨테이너엔 qai 런타임 의존성(FastAPI/langgraph/DB)이 없어 **구동 검증은 실제 환경에서** 수행.
여기서는 구조/계약 정합성까지만 확인함.
