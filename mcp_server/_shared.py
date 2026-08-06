"""MCP 툴 공용 헬퍼 — 진행상황·아티팩트를 프론트로 되쏘는 채널.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
SQL 툴은 답변 텍스트 말고도 프론트가 렌더할 재료를 만들어낸다:
  · 세부 진행(키워드추출→SQL생성→검증→조회→분석) — 진행 UI 의 fine 레이어
  · 아티팩트(result_id / final_sql / tabs) — SqlCard·TablesCard 렌더 재료
이건 LLM 에게 줄 값이 아니라 **UI 로 가야 하는 값**이라 툴 반환값으로는 못 보낸다
(반환값은 에이전트가 읽는 것). 그래서 app_server 의 수신 엔드포인트로 직접 보낸다.

**인메모리로 직접 전달한다** — HTTP 를 쓰지 않는다.
기존 플러그인은 게이트웨이(다른 프로세스)에서 돌아 QAI_PROGRESS_URL 로 HTTP POST 를
해야 했지만, MCP 서버는 app_server **안에** 마운트돼 있어 수신부(fine_progress)의
프로세스-로컬 큐에 그냥 넣으면 된다. HTTP 왕복·토큰·URL 설정이 모두 사라지고
실패 지점도 줄어든다.
(주의: 플러그인 경로는 여전히 HTTP 를 쓴다 — 그건 프로세스가 다르므로 정상이다.)

실패는 전부 조용히 무시한다 — 진행표시/카드는 부가 기능이고, 여기서 예외가 나서
본 SQL 작업이 죽으면 안 된다.
"""

from __future__ import annotations


def _sink():
    """수신부(fine_progress) 모듈. app_server 와 같은 프로세스이므로 직접 import 한다."""
    from hermes_bridge import fine_progress
    return fine_progress


async def post_artifact(thread_id: str, artifact: dict) -> None:
    """답변 카드 재료(result_id/sql/tabs 등)를 스트림에 실어 보낸다.

    HTTP 수신 핸들러(fine_progress.fine_progress)와 **동일한 동작**을 인메모리로 한다:
    누적 보관(done payload 병합용) + fine 큐에 라이브 전달(해석보다 먼저 카드 렌더).
    """
    if not thread_id or not artifact:
        return
    try:
        fp = _sink()
        clean = {k: v for k, v in artifact.items() if v not in (None, "", [], {})}
        if not clean:
            return
        cur = fp._artifacts.setdefault(thread_id, {})
        cur.update(clean)
        fp.get_fine_queue(thread_id).put_nowait(
            {"event": "artifact", "artifact": dict(cur)}
        )
    except Exception:
        pass


async def relay_progress(thread_id: str, queue, stop_event) -> None:
    """sql_agent_graph 의 진행 큐를 draining 해 fine 큐로 옮긴다.

    큐에 None(센티넬)이 오거나 stop_event 가 서면 종료한다.
    노드명 → (아이콘, 라벨) 매핑은 수신부의 표를 그대로 쓴다(화면 표기 일관성).
    """
    import asyncio
    if not thread_id:
        return
    try:
        fp = _sink()
    except Exception:
        return
    try:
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
                icon, label = fp.SQL_NODE_LABELS.get(node, fp._DEFAULT_STAGE)
                fp.get_fine_queue(thread_id).put_nowait({
                    "event": "stage", "node": node,
                    "icon": icon, "label": label, "fine": True,
                })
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
