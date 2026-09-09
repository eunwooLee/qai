"""검색 결과를 질문에 맞게 **다시 줄 세운다**(LLM 리랭커).

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
RAGaaS 는 1차 검색(BM25/벡터)만 한다. 1차 검색은 "단어가 겹치는가 / 의미가 가까운가"
를 볼 뿐, **이 질문의 답이 여기 있는가**를 보지 못한다. 그래서 상위 5개 중 정작
답이 든 문서가 3등이고 1·2등은 "관련은 있지만 답은 아닌" 문서인 경우가 흔하다.

그 상태로 LLM 에 넘기면 두 가지가 생긴다:
  · 앞에 온 엉뚱한 문서를 근거로 답한다(사람은 그게 틀린 줄 모른다)
  · 관련 없는 문서가 컨텍스트를 채워 정작 필요한 내용이 묻힌다

리랭킹은 1차 검색 위에 얹는 2차 정렬이고, 하이브리드 검색을 깐 뒤 **단일 기법으로는
가장 큰 개선**으로 보고된다. 방식은 크게 둘이다:

    크로스인코더   전용 모델이 필요하다(BGE·MiniLM 등) — 빠르고 싸다
    LLM 리랭커     프롬프트만으로 된다 — 느리고 비싸지만 새 인프라가 필요 없다

우리는 사내에 크로스인코더가 없고 LLM 은 이미 있다. 그래서 LLM 리랭커로 간다.
나중에 크로스인코더가 생기면 이 파일만 갈아끼우면 된다(호출부 계약은 그대로).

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


def _llm():
    """사내 게이트웨이 LLM. 만들 수 없으면 None(호출부가 fail-open 한다).

    설정은 sql_agent_graph 가 쓰는 것과 같은 env 를 본다 — 리랭킹 하나 때문에
    새 설정 체계를 만들면 둘이 갈려서 한쪽만 고쳐지는 사고가 난다.
    """
    import uuid

    base_url = (os.getenv("API_BASE_URL_GPT_OSS") or os.getenv("API_BASE_URL") or "").strip()
    model = (os.getenv("LLM_MODEL_GPT_OSS") or os.getenv("LLM_MODEL") or "").strip()
    if not base_url or not model:
        return None

    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        base_url=base_url,
        model=model,
        temperature=0.0,                  # 재정렬은 창의성이 필요 없다
        timeout=30,                       # 검색 하나에 오래 매달리지 않는다
        max_retries=0,                    # 실패하면 원래 순서로 간다 — 재시도로 늦추지 않는다
        default_headers={
            "x-dep-ticket": os.getenv("CREDENTIAL_KEY") or "",
            "Send-System-Name": os.getenv("SEND_SYSTEM_NAME") or "",
            "User-Id": os.getenv("USER_ID") or "",
            "User-Type": os.getenv("USER_ID") or "",
            "Prompt-Msg-Id": str(uuid.uuid4()),
            "Completion-Msg-Id": str(uuid.uuid4()),
        },
    )


async def rerank(query: str, docs: list[str], keep: int) -> tuple[list[str], dict]:
    """(재정렬된 문서 상위 keep개, 진단정보).

    **어떤 경우에도 예외를 던지지 않는다.** 실패하면 docs[:keep] 을 그대로 준다.
    """
    info: dict[str, Any] = {"applied": False, "candidates": len(docs)}

    if not enabled():
        info["reason"] = "QAI_RAG_RERANK=off"
        return docs[:keep], info
    if len(docs) <= 1 or len(docs) <= keep:
        # 후보가 결과 수보다 많지 않으면 순서만 바뀌고 얻는 게 없다.
        info["reason"] = "후보가 충분하지 않음"
        return docs[:keep], info

    try:
        llm = _llm()
        if llm is None:
            info["reason"] = "LLM 설정 없음(API_BASE_URL/LLM_MODEL)"
            return docs[:keep], info

        out = await llm.ainvoke(_build_prompt(query, docs, keep))
        order = _parse_order(getattr(out, "content", "") or "", len(docs))
        if not order:
            info["reason"] = "LLM 출력을 번호로 읽지 못함"
            return docs[:keep], info

        # 모델이 일부만 돌려줄 수 있다. 빠진 것은 원래 순서로 뒤에 붙여 **문서를
        # 잃지 않게** 한다 — 자르는 것은 아래 [:keep] 한 곳에서만 일어나야 한다.
        rest = [i for i in range(len(docs)) if i not in set(order)]
        ranked = [docs[i] for i in order + rest]

        info.update(applied=True, order=order[:keep],
                    moved=bool(order[:keep] != list(range(min(keep, len(docs))))))
        return ranked[:keep], info
    except Exception as e:                                        # noqa: BLE001
        # 리랭킹 실패로 검색이 죽으면 안 된다. 사유는 남기되 결과는 살린다.
        info["reason"] = f"{type(e).__name__}: {e}"[:200]
        print(f"[rag] 리랭킹 실패 — 1차 검색 순서로 진행합니다: "
              f"{type(e).__name__}: {e}", flush=True)
        return docs[:keep], info
