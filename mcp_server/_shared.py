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

import re
import uuid

# 아티팩트 핸들(ref) = 소문자 hex 8자리.
_REF_RE = re.compile(r"^[0-9a-f]{8}$")


def make_ref(result_id: str | None = None) -> str:
    """아티팩트 핸들(8자리 hex)을 만든다.

    왜 8자리인가
    ───────────────────────────────────────────────────────────────────────────
    이 값은 에이전트(LLM)가 후속 툴(analyze_result 등)의 인자로 **그대로 옮겨 적는**
    핸들이다. result_id 원본은 `sql_20260807_071530_<uuid4>` 형태로 60자쯤 되는데,
    한 턴에 결과가 3~4개 뜨면 LLM 이 자릿수를 섞어 엉뚱한 결과를 분석하는 일이 생긴다.
    8자리면 전사 오류가 사실상 사라지고, 한 대화 안에서 충돌은 무시할 수준이다.

    result_id 가 있으면 **거기서 유도한다**(uuid4 의 첫 8자리). 별도 상태를 두지 않아
    재시작·병렬 호출에 안전하고, ref → 파일 역추적이 파일명 매칭만으로 된다
    (resolve_ref 참고). result_id 가 없으면(툴 실패/표 없는 결과) 새로 뽑는다.
    """
    if result_id:
        # `{node}_{timestamp}_{uuid4}` → 마지막 '_' 뒤가 uuid, 그 첫 마디가 hex 8자리.
        head = str(result_id).rsplit("_", 1)[-1].split("-", 1)[0].lower()
        if _REF_RE.fullmatch(head):
            return head
    return uuid.uuid4().hex[:8]


def to_ref(value: str | None) -> str | None:
    """받은 값을 슬롯 키(8자리 hex)로 정규화한다. 못 하면 None.

    make_ref 와 달리 **새로 만들지 않는다** — "이미 있는 것을 가리키는" 용도라
    유도 실패 시 난수를 돌려주면 엉뚱한 슬롯을 건드리게 된다.
    ref 와 전체 result_id 를 모두 받는다.
    """
    if not value:
        return None
    v = str(value).strip().lower()
    if _REF_RE.fullmatch(v):
        return v
    head = v.rsplit("_", 1)[-1].split("-", 1)[0]
    return head if _REF_RE.fullmatch(head) else None


def resolve_ref(ref: str) -> str | None:
    """에이전트가 준 핸들을 실제 result_id(=파일명)로 되돌린다. 못 찾으면 None.

    ref(8자리 hex) / 전체 result_id 둘 다 받는다 — 에이전트가 어느 쪽을 넣어도 되게.
    저장 디렉터리를 직접 뒤지므로 **턴이 끝나도, 서버를 재시작해도** 동작한다
    (인메모리 레지스트리는 턴이 끝나면 비워지므로 여기에 의존하지 않는다).
    """
    if not ref:
        return None
    from qai_utils.common import RESULT_DIR

    ref = str(ref).strip()
    # ① 전체 result_id 를 그대로 준 경우.
    if "_" in ref and ".." not in ref and "/" not in ref and "\\" not in ref:
        if (RESULT_DIR / f"{ref}.json").exists():
            return ref
    # ② 8자리 핸들로 정규화(전체 result_id 도 여기서 핸들만 떼어낸다).
    ref = to_ref(ref)
    if not ref:
        return None
    # `..._{ref}-....json` 로 되짚는다. ref 뒤의 '-' 가 타임스탬프 자리와 구분해 준다.
    hits = sorted(RESULT_DIR.glob(f"*_{ref}-*.json"),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    return hits[0].stem if hits else None


def has_table(result_id: str | None) -> bool:
    """저장된 결과에 실제로 표가 들어 있는가 — 카드를 띄울지 판정하는 기준.

    화면 렌더를 결정하는 **바로 그 값**을 본다: save_result 가 남긴 tabs.
    조회가 0행이면 _to_tabs_sync 가 빈 DataFrame 을 건너뛰어 tabs 가 [] 가 되고,
    TablesCard 는 아무것도 안 그린다. 그때 카드를 만들면 표 없는 껍데기만 남는다.

    그래프 상태(data_profile 등)로 판정하지 않는 이유: 최종 결과까지 제대로 실려
    온다는 보장이 없다(실측에서 정상 결과도 exists=False 로 와서 카드가 전부 사라졌다).
    파일은 우리가 방금 쓴 것이라 거짓말하지 않는다.

    대형 결과는 수백 MB 라 여기서 파싱하면 그게 더 큰 문제다 → **작은 파일만 읽는다**.
    빈 결과는 {"tabs": []} 수준이라 항상 이 안에 든다.
    """
    if not result_id:
        return False
    try:
        import json
        from qai_utils.common import RESULT_DIR
        path = RESULT_DIR / f"{result_id}.json"
        if not path.exists():
            return False
        if path.stat().st_size > 4096:
            return True          # 이 크기면 표가 확실히 있다 — 열어볼 필요 없다
        return bool(json.loads(path.read_text(encoding="utf-8")).get("tabs"))
    except Exception as e:
        # 판단 불가 → 카드를 띄운다(정상 결과를 잃는 쪽이 더 나쁘다). 다만 결과
        # 파일이 깨져 있어도 이 폴백이 덮어버리므로 로그는 남긴다.
        print(f"[MCP] 결과 파일 판독 실패(카드는 띄움) result_id={result_id!r}: {e!r}",
              flush=True)
        return True


def _sink():
    """수신부(fine_progress) 모듈. app_server 와 같은 프로세스이므로 직접 import 한다."""
    from hermes_bridge import fine_progress
    return fine_progress


async def post_artifact(thread_id: str, artifact_id: str, artifact: dict) -> None:
    """답변 카드 재료(result_id/sql/tabs 등)를 **슬롯 단위로** 스트림에 실어 보낸다.

    HTTP 수신 핸들러(fine_progress.fine_progress)와 **동일한 동작**을 인메모리로 한다:
    슬롯 보관(done payload 의 artifacts[] 병합용) + fine 큐에 라이브 전달
    (해석 스트리밍보다 먼저 카드가 뜬다).

    artifact_id 로 슬롯을 나누므로 한 턴에 툴이 여러 번 불려도 서로 안 덮어쓴다.
    """
    if not thread_id or not artifact_id or not artifact:
        return
    # 외부 MCP 클라이언트에는 화면이 없다 — 카드를 만들 이유가 없고, 만들면 샌다.
    #
    # _artifacts / _fine_queues 는 thread_id 로 쌓이고 stream_agent 가 턴 끝에
    # pop_artifacts·drop_fine_queue 로 치운다. 외부 경로에는 stream_agent 가 없어서
    # **아무도 안 치운다** — 조회할 때마다 큐 하나가 프로세스 수명 내내 남는다.
    try:
        from qai_utils import mcp_caller
        if mcp_caller.is_external():
            return
    except Exception:                                             # noqa: BLE001
        pass                              # 판정이 안 되면 예전대로 — 카드가 우선이다
    try:
        fp = _sink()
        if not fp.has_live_stream(thread_id):
            # 화면 스트림이 없다(턴이 이미 끝났거나 화면 없는 호출). 받아 두면 슬롯이 안
            # 치워진 채 남고, **다음 턴 답변에 지난 카드가 붙는다.**
            print(f"[MCP] 화면 스트림 없음 — 카드 생략 thread={thread_id!r} ref={artifact_id!r}",
                  flush=True)
            return
        merged = fp.upsert_artifact(thread_id, artifact_id, artifact)
        if len(merged) <= 1:      # id 만 있고 실제 내용이 없으면 보내지 않는다
            return
        fp.get_fine_queue(thread_id).put_nowait({"event": "artifact", "artifact": merged})
    except Exception as e:
        # 삼키는 건 맞다 — 카드가 못 떠도 답변은 나가야 한다. 다만 **조용하면 안 된다**:
        # "조회는 됐다는데 표가 안 보여요" 의 유일한 단서가 이 줄이다.
        print(f"[MCP] 카드 전송 실패(무시) thread={thread_id!r} ref={artifact_id!r}: {e!r}",
              flush=True)


async def post_row_cap_notice(thread_id: str, cap: int, tool_name: str = "") -> None:
    """조회가 행 수 상한에 걸려 잘렸다는 안내 띠를 답변 위에 띄운다(notice 카드).

    LLM 이 답변에 쓰든 말든 **화면에는 항상** 보이게 하려는 것이다. 문구는
    row_cap.warning_text 한 곳에서 만든다. 외부 호출이면 post_artifact 가 알아서 건너뛴다.
    """
    if not thread_id:
        return
    from qai_utils.row_cap import warning_text
    await post_artifact(thread_id, f"rowcap-{uuid.uuid4().hex[:8]}",
                        {"notice": {"kind": "row_cap", "tool": tool_name, "text": warning_text(cap)}})


async def post_stage(thread_id: str, node: str) -> None:
    """진행 단계 하나를 화면에 띄운다 — 단계를 아는 쪽이 직접 부르는 경우.

    **툴 자신이 단계를 알고 있으면 이걸 쓴다**(예: espec 의 로그인→탐색→조회).
    큐는 필요 없다 — 큐가 필요한 건 아래 relay_progress 의 경우처럼 진행상황을
    만드는 쪽이 thread_id 를 모를 때뿐이다.

    노드명 → (아이콘, 라벨) 매핑은 수신부의 표를 그대로 쓴다(화면 표기 일관성).
    post_artifact 와 마찬가지로 실제 await 는 없지만 async 로 둔다 — 호출부에서
    같은 채널로 나가는 두 함수가 같은 모양이면 읽기 쉽다.
    """
    if not thread_id or not node:
        return
    try:
        fp = _sink()
        # 화면 스트림이 없으면 버린다. 예전엔 get_fine_queue 가 큐를 새로 만들어 넣었고,
        # 외부 MCP 호출(ext-…)·턴이 끝난 뒤의 진행 단계가 아무도 안 꺼내는 큐에 영원히 쌓였다.
        if not fp.has_live_stream(thread_id):
            return
        icon, label = fp.SQL_NODE_LABELS.get(node, fp._DEFAULT_STAGE)
        fp.get_fine_queue(thread_id).put_nowait({
            "event": "stage", "node": node, "icon": icon, "label": label, "fine": True,
        })
    except Exception as e:
        print(f"[MCP] 진행표시 실패(무시) thread={thread_id!r} node={node!r}: {e!r}",
              flush=True)


async def relay_progress(thread_id: str, queue, stop_event) -> None:
    """sql_agent_graph 의 진행 큐를 draining 해 fine 큐로 옮긴다.

    **큐를 거치는 이유** — 진행상황을 내는 곳(그래프 노드)은 thread_id 도 수신부도
    모르고 progress_key 만 안다. 일부는 워커 스레드에서 돌기도 한다. 그 경계를 넘기는
    이음매가 큐다. 툴이 스스로 단계를 아는 경우엔 이 우회로가 필요 없다 → post_stage.

    큐에 None(센티넬)이 오거나 stop_event 가 서면 종료한다.
    """
    import asyncio
    if not thread_id:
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
            if node:
                await post_stage(thread_id, node)
    except Exception as e:
        print(f"[MCP] 진행 중계 중단(무시) thread={thread_id!r}: {e!r}", flush=True)
