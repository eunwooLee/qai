"""검색 결과를 질문에 맞게 **다시 줄 세운다**(LLM 리랭커).

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
RAGaaS 는 1차 검색(RRF — BM25+KNN 하이브리드, retrieve-rrf)만 한다. 1차 검색은 "단어가 겹치는가 / 의미가 가까운가"
를 볼 뿐, **이 질문의 답이 여기 있는가**를 보지 못한다. 그래서 상위 5개 중 정작
답이 든 문서가 3등이고 1·2등은 "관련은 있지만 답은 아닌" 문서인 경우가 흔하다.

그 상태로 LLM 에 넘기면 두 가지가 생긴다:
  · 앞에 온 엉뚱한 문서를 근거로 답한다(사람은 그게 틀린 줄 모른다)
  · 관련 없는 문서가 컨텍스트를 채워 정작 필요한 내용이 묻힌다

리랭킹은 1차 검색 위에 얹는 2차 정렬이고, 하이브리드 검색을 깐 뒤 **단일 기법으로는
가장 큰 개선**으로 보고된다. 방식은 크게 둘이다:

    크로스인코더   전용 모델·API 가 필요하다(BGE·MiniLM, 사내 리랭커) — 빠르고 싸다
    LLM 리랭커     프롬프트만으로 된다 — 느리고 비싸지만 새 인프라가 필요 없다

**둘 다 지원한다.** 전용 리랭커 API 가 있으면 그쪽이 낫다(문서 20개 줄 세우자고
LLM 을 부르는 건 지연도 비용도 몇 배다). 없으면 LLM 으로 돈다.

갈아끼우는 법 — .env 에 URL 하나
───────────────────────────────────────────────────────────────────────────────
    QAI_RAG_RERANK_URL=https://.../rerank      ← 이것만 넣으면 API 백엔드로 바뀐다

코드를 고칠 필요가 없게 만들어 뒀다. 요청 형태는 흔한 규격(query/documents/top_n)을
보내고, 응답은 Cohere·TEI·점수배열 등 흔한 모양을 자동으로 읽는다. 그래도 안 맞으면
`_parse_api_order` **하나만** 고치면 된다 — 과다 인출·문서 유실 방지·fail-open 은
백엔드 바깥(공용)에 있어서 백엔드가 뭐든 그대로 지켜진다.

    QAI_RAG_RERANK_MODEL     모델 이름(요구하는 API 만)
    QAI_RAG_RERANK_DOC_KEY   문서 필드 이름. 기본 documents (TEI 계열은 texts)
    QAI_RAG_RERANK_TOKEN     Authorization: Bearer 값(선택)
    QAI_RAG_RERANK_TICKET    x-dep-ticket 값(선택). 없으면 CREDENTIAL_KEY
    QAI_RAG_RERANK_TIMEOUT   초. 기본 10
    QAI_RAG_RERANK_BACKEND   api|llm 강제(진단용). 보통은 안 쓴다 — URL 유무로 갈린다

왜 많이 가져와서 적게 주나
───────────────────────────────────────────────────────────────────────────────
    지금:  5개 요청 → 5개 그대로
    이제:  20개 요청 → 재정렬 → 상위 5개

재정렬은 **후보가 많을수록** 값어치가 있다. 5개만 받아서 5개를 다시 줄 세우는 것은
순서만 바꿀 뿐 놓친 문서를 되찾지 못한다. 현업 권고치가 20~50개를 5~10개로 줄이는
것이라 그 하한을 기본값으로 둔다.

⚠️ 실패하면 **원래 순서로 그냥 넘긴다**(fail-open)
───────────────────────────────────────────────────────────────────────────────
리랭킹은 개선이지 전제가 아니다. LLM 이 안 뜨거나 출력이 깨졌다고 문서 검색 자체가
실패하면, 있던 기능이 사라진다. 그건 못 고른 것보다 나쁘다. 그래서 어떤 실패든
1차 검색 결과 상위 n개를 그대로 돌려주고, 사유는 로그로 남긴다.

⚠️ 자르지 않고 **순서만** 바꾼다
───────────────────────────────────────────────────────────────────────────────
관련 없는 문서를 쳐내는 것(pruning)이 더 낫다는 보고가 있지만, 지금은 정확도를 잴
수단이 없다 — 잘못 쳐내면 정답 문서가 사라지고 그 사실을 아무도 모른다. 순서만
바꾸는 것은 최악의 경우에도 지금과 같다. 골든셋이 생긴 뒤에 pruning 을 논한다.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

# 리랭킹에 넣을 문서 조각 길이. 전문을 다 넣으면 프롬프트가 폭발한다 —
# 문서 20개 × 수천 자면 컨텍스트를 넘긴다. 앞부분만으로 판정하고,
# **고른 뒤에는 전문을 돌려준다**(자르는 건 판정용이지 결과용이 아니다).
SNIPPET_CHARS = 1200

# 1차 검색에 요청할 후보 수 = keep × 배수. 현업 권고 하한(20)을 넘도록 잡는다.
OVERFETCH_FACTOR = 4
OVERFETCH_MIN = 20
OVERFETCH_MAX = 50


def enabled() -> bool:
    """기본은 켜짐. QAI_RAG_RERANK=off 로 끈다.

    비상 스위치를 두는 이유는 mcp_auth 와 같다 — 운영 서버는 배포만 가능해 셸이
    없다. 리랭킹이 말썽이면 env 하나로 되돌릴 길을 남긴다.
    """
    return os.getenv("QAI_RAG_RERANK", "").strip().lower() not in ("0", "off", "false", "no")


def overfetch_size(keep: int) -> int:
    """리랭킹을 켰을 때 1차 검색에 요청할 후보 수."""
    if not enabled():
        return keep
    return max(OVERFETCH_MIN, min(keep * OVERFETCH_FACTOR, OVERFETCH_MAX))


def _snippet(text: str) -> str:
    # 줄바꿈이 많으면 프롬프트만 길어진다. 판정에는 영향이 없으므로 눌러 준다.
    return re.sub(r"\s+", " ", str(text or "")).strip()[:SNIPPET_CHARS]


def _build_prompt(query: str, docs: list[str], keep: int) -> str:
    listing = "\n\n".join(f"[{i}] {_snippet(d)}" for i, d in enumerate(docs))
    return (
        "너는 사내 품질 표준·절차 문서를 다루는 검색 재정렬기다.\n"
        "아래 질문에 **답이 들어 있을 가능성이 높은 순서**로 문서 번호를 재정렬하라.\n\n"
        "판단 기준:\n"
        "- 단어가 겹치는 것과 답이 들어 있는 것은 다르다. 답이 있는 쪽을 앞에 둔다.\n"
        "- 질문이 특정 기준·수치·절차를 묻는다면 그 값이 실제로 적힌 문서를 앞에 둔다.\n"
        "- 주제만 같고 답이 없는 문서는 뒤로 보낸다.\n\n"
        f"질문: {query}\n\n"
        f"문서:\n{listing}\n\n"
        f"출력: 번호만 담은 JSON 배열 하나. 가장 관련 높은 것부터 최대 {keep}개.\n"
        "설명·코드펜스 없이 배열만 출력하라. 예: [3, 0, 7]"
    )


def _parse_order(text: str, count: int) -> list[int]:
    """LLM 출력에서 번호 목록을 꺼낸다. 못 읽으면 빈 리스트.

    ⚠️ 관대하게 읽는다. 모델이 ```json 펜스를 붙이거나 앞에 한 줄 설명을 다는 일이
       흔한데, 그때마다 리랭킹을 통째로 포기하면 이득이 사라진다. 다만 **지어내지는
       않는다** — 범위 밖 번호와 중복은 버린다.
    """
    if not text:
        return []
    m = re.search(r"\[[^\]]*\]", str(text), re.S)
    raw: Any = None
    if m:
        try:
            raw = json.loads(m.group(0))
        except ValueError:
            raw = None
    if raw is None:                       # 배열이 아니면 숫자만 훑는다
        raw = re.findall(r"\d+", str(text))

    order, seen = [], set()
    for v in raw if isinstance(raw, list) else []:
        try:
            i = int(v)
        except (TypeError, ValueError):
            continue
        if 0 <= i < count and i not in seen:
            seen.add(i)
            order.append(i)
    return order


def llm_model_name() -> str:
    """리랭킹에 쓸 모델 이름(qai_utils.llm_conn.MODEL_ENV 의 키).

    기본은 대화 기본 모델이다. CodeLLM 이 아닌 이유는 **코드 모델**이기 때문이다 —
    여기서 하는 일은 한국어 품질 표준문서 조각을 읽고 질문에 답이 들어 있는 순서로
    줄 세우는 것이라, 일반 모델 쪽이 맞다.

    바꾸려면 .env 에 QAI_RAG_RERANK_LLM=CodeLLMFast 한 줄이면 된다.
    (전용 리랭커 API 의 모델 이름을 넣는 QAI_RAG_RERANK_MODEL 과 다른 값이다 —
     이건 '어느 LLM 으로 줄 세울까', 저건 '리랭커 API 에 보낼 모델 이름'.)
    """
    from qai_utils.llm_conn import DEFAULT_MODEL_NAME
    return (os.getenv("QAI_RAG_RERANK_LLM") or "").strip() or DEFAULT_MODEL_NAME


def _llm():
    """사내 게이트웨이 LLM. 만들 수 없으면 None(호출부가 fail-open 한다).

    접속 설정은 qai_utils.llm_conn 에서 가져온다 — 리랭킹 하나 때문에 헤더를 여기에
    또 박아 두면 모델을 바꿀 때 한쪽만 고쳐진다. 실제로 그래서 한 번 어긋났다.
    """
    from qai_utils.llm_conn import build_llm_kwargs

    kwargs = build_llm_kwargs(llm_model_name())
    if not kwargs.get("base_url") or not kwargs.get("model"):
        return None                       # .env 가 비었다(build_llm_kwargs 가 이미 알렸다)

    kwargs["timeout"] = 30                # 검색 하나에 오래 매달리지 않는다
    kwargs["max_retries"] = 0             # 실패하면 원래 순서로 간다 — 재시도로 늦추지 않는다

    from langchain_openai import ChatOpenAI
    return ChatOpenAI(**kwargs)


# ── 백엔드 ② 전용 리랭커 API ────────────────────────────────────────────────
#
# 갈아끼우는 법 — **코드를 안 고쳐도 되는 게 목표다.** .env 에 URL 만 넣으면 켜진다.
#
#     QAI_RAG_RERANK_URL     리랭커 엔드포인트. **이것만 있으면 API 백엔드로 바뀐다.**
#     QAI_RAG_RERANK_MODEL   모델 이름(요구하는 API 만. 없으면 안 보낸다)
#     QAI_RAG_RERANK_DOC_KEY 문서 목록의 필드 이름. 기본 "documents"
#                            (Cohere·Jina 계열=documents, TEI/HF 계열=texts)
#     QAI_RAG_RERANK_TOKEN   Authorization: Bearer 값(선택)
#                            안 주면 RAG 와 같은 CREDENTIAL_KEY 를 x-dep-ticket 으로 보낸다
#
# 응답은 흔한 세 모양을 **자동으로** 읽는다(_parse_api_order). 그래도 안 맞으면
# 그 함수 하나만 고치면 된다 — 나머지(과다 인출·유실 방지·fail-open)는 공용이라
# 백엔드가 뭐든 그대로 지켜진다.
RERANK_TIMEOUT = int(os.getenv("QAI_RAG_RERANK_TIMEOUT", "10").strip() or "10")


def api_url() -> str:
    return os.getenv("QAI_RAG_RERANK_URL", "").strip()


def backend() -> str:
    """"api" | "llm". URL 이 있으면 전용 API 를 쓴다 — 그쪽이 빠르고 싸다.

    LLM 리랭커는 전용 리랭커가 없을 때의 대안이지 기본이 아니다. 문서 20개를
    줄 세우자고 LLM 을 부르는 건 지연도 비용도 몇 배다.
    """
    forced = os.getenv("QAI_RAG_RERANK_BACKEND", "").strip().lower()
    if forced in ("api", "llm"):
        return forced
    return "api" if api_url() else "llm"


def _parse_api_order(payload: Any, count: int) -> list[int]:
    """리랭커 응답 → 문서 번호 목록(관련도 높은 순).

    ⚠️ 사내 API 의 모양을 모르므로 흔한 것들을 다 받아 준다. 하나로 못박으면
       이름이 조금만 달라도 조용히 리랭킹이 꺼진다(1차 순서 그대로 나가는데
       아무도 모른다).

           {"results": [{"index": 3, "relevance_score": 0.9}, ...]}   Cohere·Jina
           [{"index": 3, "score": 0.9}, ...]                           TEI/HF
           {"data": [{"corpus_id": 3, "score": 0.9}, ...]}             일부 사내 게이트웨이

       점수만 순서대로 오는 경우({"scores": [0.1, 0.9, ...]})도 받는다.
    """
    items: Any = payload
    if isinstance(payload, dict):
        for k in ("results", "data", "rankings", "output"):
            if isinstance(payload.get(k), list):
                items = payload[k]
                break
        else:
            scores = payload.get("scores")
            if isinstance(scores, list) and len(scores) == count:
                # 번호 없이 점수만 온 경우 — 순서대로 매칭해 내림차순 정렬한다.
                return [i for i, _ in sorted(enumerate(scores),
                                             key=lambda p: p[1], reverse=True)]
            items = []

    if not isinstance(items, list):
        return []

    ranked: list[tuple[int, float]] = []
    for pos, it in enumerate(items):
        if isinstance(it, (int, float)) and not isinstance(it, bool):
            # 번호만 순서대로 온 경우: [3, 0, 7]
            idx, score = int(it), -float(pos)
        elif isinstance(it, dict):
            idx = it.get("index", it.get("corpus_id", it.get("document_index", it.get("id"))))
            if idx is None:
                continue
            raw = it.get("relevance_score", it.get("score", -float(pos)))
            try:
                idx, score = int(idx), float(raw)
            except (TypeError, ValueError):
                continue
        else:
            continue
        if 0 <= idx < count:
            ranked.append((idx, score))

    # 응답이 이미 정렬돼 있어도 점수로 다시 세운다 — 정렬 보장이 없는 API 가 있다.
    ranked.sort(key=lambda p: p[1], reverse=True)
    out, seen = [], set()
    for idx, _ in ranked:
        if idx not in seen:
            seen.add(idx)
            out.append(idx)
    return out


def _call_api(query: str, snippets: list[str], keep: int) -> Any:
    """리랭커 API 한 번 호출(동기). 호출부가 to_thread 로 넘긴다.

    ⚠️ 받는 것은 **이미 잘린 조각**이다. 자르기를 여기 두면 전송 계층을 갈아끼울 때
       (사내 API 규격에 맞추느라 이 함수를 고칠 때) 그 보장이 같이 사라진다 —
       문서 20개 전문이 그대로 나가고, 요청이 폭발하고서야 알게 된다.
    """
    import requests

    body: dict[str, Any] = {
        "query": query,
        os.getenv("QAI_RAG_RERANK_DOC_KEY", "documents").strip() or "documents": snippets,
        "top_n": keep,
    }
    model = os.getenv("QAI_RAG_RERANK_MODEL", "").strip()
    if model:
        body["model"] = model

    headers = {"Content-Type": "application/json"}
    # 리랭커 전용 키가 있으면 그것을 우선 쓰고, 없으면 RAG 와 같은 CREDENTIAL_KEY.
    ticket = os.getenv("QAI_RAG_RERANK_TICKET", "").strip() or os.getenv("CREDENTIAL_KEY", "").strip()
    if ticket:
        headers["x-dep-ticket"] = ticket
    token = os.getenv("QAI_RAG_RERANK_TOKEN", "").strip()
    if token:
        headers["Authorization"] = token if token.startswith("Bearer ") else f"Bearer {token}"
    # RAG 와 같은 사내 인증을 기본으로 함께 보낸다(무해하고, 대개 이게 필요하다).
    if os.getenv("SEND_SYSTEM_NAME"):
        headers["Send-System-Name"] = os.environ["SEND_SYSTEM_NAME"]
    if os.getenv("USER_ID"):
        headers["User-Id"] = os.environ["USER_ID"]

    r = requests.post(api_url(), json=body, headers=headers, timeout=RERANK_TIMEOUT,
                      proxies={"http": None, "https": None})
    r.raise_for_status()
    return r.json()


async def _order_by_api(query: str, docs: list[str], keep: int) -> tuple[list[int], str]:
    # ⚠️ requests 는 동기다 — 스레드로 넘기지 않으면 이벤트 루프가 막혀
    #    다른 대화의 SSE 스트림까지 멈춘다(search_documents 와 같은 규칙).
    # 판정은 조각으로 한다 — 전문 20개를 보내면 요청이 폭발한다.
    # (고른 뒤에 돌려주는 것은 전문이다. 자르는 건 판정용이지 결과용이 아니다.)
    snippets = [_snippet(d) for d in docs]
    payload = await __import__("asyncio").to_thread(_call_api, query, snippets, keep)
    order = _parse_api_order(payload, len(docs))
    return order, ("" if order else "리랭커 응답을 번호로 읽지 못함")


async def _order_by_llm(query: str, docs: list[str], keep: int) -> tuple[list[int], str]:
    llm = _llm()
    if llm is None:
        return [], "LLM 설정 없음(API_BASE_URL/LLM_MODEL)"
    out = await llm.ainvoke(_build_prompt(query, docs, keep))
    order = _parse_order(getattr(out, "content", "") or "", len(docs))
    return order, ("" if order else "LLM 출력을 번호로 읽지 못함")


# ── 공용 계약 ────────────────────────────────────────────────────────────────

async def rerank(query: str, docs: list[str], keep: int) -> tuple[list[str], dict]:
    """(재정렬된 문서 상위 keep개, 진단정보).

    **어떤 경우에도 예외를 던지지 않는다.** 실패하면 docs[:keep] 을 그대로 준다.

    백엔드가 무엇이든(전용 API·LLM) 아래 보장은 똑같이 지켜진다 — 그래서 갈아끼울
    때 순서를 얻는 함수 하나만 보면 되고, 안전장치를 다시 짤 필요가 없다.
    """
    info: dict[str, Any] = {"applied": False, "candidates": len(docs),
                            "backend": backend()}

    if not enabled():
        info["reason"] = "QAI_RAG_RERANK=off"
        return docs[:keep], info
    if len(docs) <= 1 or len(docs) <= keep:
        # 후보가 결과 수보다 많지 않으면 순서만 바뀌고 얻는 게 없다.
        info["reason"] = "후보가 충분하지 않음"
        return docs[:keep], info

    try:
        fn = _order_by_api if info["backend"] == "api" else _order_by_llm
        order, problem = await fn(query, docs, keep)
        if not order:
            info["reason"] = problem or "순서를 얻지 못함"
            return docs[:keep], info

        # 백엔드가 일부만 돌려줄 수 있다. 빠진 것은 원래 순서로 뒤에 붙여 **문서를
        # 잃지 않게** 한다 — 자르는 것은 아래 [:keep] 한 곳에서만 일어나야 한다.
        rest = [i for i in range(len(docs)) if i not in set(order)]
        ranked = [docs[i] for i in order + rest]

        info.update(applied=True, order=order[:keep],
                    moved=bool(order[:keep] != list(range(min(keep, len(docs))))))
        return ranked[:keep], info
    except Exception as e:                                        # noqa: BLE001
        # 리랭킹 실패로 검색이 죽으면 안 된다. 사유는 남기되 결과는 살린다.
        info["reason"] = f"{type(e).__name__}: {e}"[:200]
        print(f"[rag] 리랭킹 실패({info['backend']}) — 1차 검색 순서로 진행합니다: "
              f"{type(e).__name__}: {e}", flush=True)
        return docs[:keep], info
