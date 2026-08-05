"""MCP 툴 공용 헬퍼 — 진행상황·아티팩트를 프론트로 되쏘는 채널.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
SQL 툴은 답변 텍스트 말고도 프론트가 렌더할 재료를 만들어낸다:
  · 세부 진행(키워드추출→SQL생성→검증→조회→분석) — 진행 UI 의 fine 레이어
  · 아티팩트(result_id / final_sql / tabs) — SqlCard·TablesCard 렌더 재료
이건 LLM 에게 줄 값이 아니라 **UI 로 가야 하는 값**이라 툴 반환값으로는 못 보낸다
(반환값은 에이전트가 읽는 것). 그래서 app_server 의 수신 엔드포인트로 직접 보낸다.

지금은 HTTP POST(QAI_PROGRESS_URL)로 보낸다 — 기존 플러그인이 쓰던 그 경로 그대로다.
MCP 서버가 app_server **안에** 마운트돼 있으므로 원리상 인메모리 큐에 직접 넣을 수도
있는데, 그건 SQL 툴 이관이 안정화된 뒤에 바꾼다(한 번에 두 가지를 바꾸면 문제 원인을
가리기 어렵다). 인메모리로 바꿀 때 이 파일만 고치면 되도록 호출부와 분리해 뒀다.

실패는 전부 조용히 무시한다 — 진행표시/카드는 부가 기능이고, 여기서 예외가 나서
본 SQL 작업이 죽으면 안 된다.
"""

from __future__ import annotations

import os


def _progress_url() -> str:
    return os.getenv("QAI_PROGRESS_URL", "").strip()


def _headers() -> dict:
    headers = {}
    token = os.getenv("QAI_PROGRESS_TOKEN", "")
    if token:
        headers["X-Progress-Token"] = token
    return headers


async def post_artifact(thread_id: str, artifact: dict) -> None:
    """답변 카드 재료(result_id/sql/tabs 등)를 app_server 로 보낸다."""
    url = _progress_url()
    if not url or not thread_id or not artifact:
        return
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3) as client:
            await client.post(url, json={"thread_id": thread_id, "artifact": artifact},
                              headers=_headers())
    except Exception:
        pass


async def relay_progress(thread_id: str, queue, stop_event) -> None:
    """sql_agent_graph 의 진행 큐를 draining 해 app_server 로 중계한다.

    큐에 None(센티넬)이 오거나 stop_event 가 서면 종료한다.
    """
    url = _progress_url()
    if not url:
        return
    import asyncio
    try:
        import httpx
    except ImportError:
        return
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=0.4)
                except asyncio.TimeoutError:
                    if stop_event.is_set():
                        break
                    continue
                if item is None:          # _close_progress_queue 센티넬
                    break
                node = item.get("node") if isinstance(item, dict) else None
                if not node:
                    continue
                try:
                    await client.post(url, json={"thread_id": thread_id, "node": node},
                                      headers=_headers())
                except Exception:
                    pass
    except Exception:
        pass


def extract_card_artifact(result) -> dict:
    """툴 반환값에서 프론트 렌더용 재료(result_id/tabs)를 뽑는다."""
    import json
    data = result
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return {}
    if not isinstance(data, dict):
        return {}
    art = {}
    if data.get("result_id"):
        art["result_id"] = data["result_id"]
    if data.get("tabs"):
        art["tabs"] = data["tabs"]
    return art
