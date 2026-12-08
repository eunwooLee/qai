"""search_quality_documents — 품질 표준/절차 문서 검색(RAG).

플러그인에서 옮겨 온 툴이다(quality_plugin/tools.py 의 handler). 계약(툴 이름과
인자 query/db_key/n)은 **그대로 뒀다** — AGENTS.md 와 플레이북들이 이 이름으로
안내하고 있어서, 여기서 바꾸면 그 문서들이 한꺼번에 거짓말이 된다.

블로킹 호출은 스레드로
───────────────────────────────────────────────────────────────────────────────
search_ragaas_docs 는 동기 HTTP 호출이다. async 함수 안에서 그냥 부르면 이벤트
루프가 막혀 **다른 대화의 SSE 스트림까지 멈춘다.** asyncio.to_thread 로 넘긴다
(get_lot_info 와 같은 규칙).

실패를 값으로 돌려준다
───────────────────────────────────────────────────────────────────────────────
raise 하면 Hermes 가 MCP 서버 실패로 세어 3회에 서킷브레이커가 열린다
(tools/__init__.py 상단). 그리고 이 툴은 실패했을 때 **에이전트가 우회하지 않게**
하는 것이 특히 중요하다 — AGENTS.md 가 "문서는 오직 이 툴로만 조회하고, 실패하면
다른 수단으로 우회하지 말고 실패를 그대로 알려라" 라고 못박고 있다. 그래서 에러
문구에 그 지시를 같이 싣는다.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Annotated, Any

from pydantic import Field

import re

TOOL_NAME = "search_quality_documents"
TOOL_DISPLAY_NAME = "문서 검색"

# RAGaaS 는 검색어의 특수문자·제어문자를 빼 달라고 한다(API 유의사항). 문서번호·코드에 쓰는
# 밑줄·하이픈·점·%는 남긴다(INS04271, SB_RHCOP_13_C, 1.33). \w 는 한글을 포함한다.
_QUERY_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_QUERY_SPECIAL_RE = re.compile(r"[^\w\s.\-%]")


def _clean_query(text: str) -> str:
    """검색 요청에 실을 검색어. 리랭크에는 원문 질문을 그대로 쓴다(뜻이 덜 깎인다)."""
    t = _QUERY_SPECIAL_RE.sub(" ", _QUERY_CTRL_RE.sub(" ", str(text or "")))
    return re.sub(r"\s+", " ", t).strip()


_PAGES_NOTE = (
    "pages[i] 는 documents[i] 의 근거 페이지 번호다. 답변에서 실제로 근거로 쓴 문서만, 맨 끝에 한 줄로 "
    "'근거: 문서명 2p·4p, 다른 문서명 7p' 처럼 적는다. 페이지 번호가 없는 문서는 문서명만 적는다. "
    "근거 페이지 이미지는 화면의 [근거자료] 버튼으로 따로 보이므로 이미지·파일 이야기는 하지 않는다."
)


# 문서 답변이 한 문단으로 몰려 읽기 어렵다는 의견 — 문서를 막 읽은 이 순간에 형식을 같이 건넨다.
# (AGENTS.md 에 두면 데이터 분석 답변까지 바뀌고, 문서를 읽을 때쯤엔 잊힌다.)
_ANSWER_NOTE = (
    "답변은 한 문단으로 몰아 쓰지 않는다. 첫 줄에 질문의 답을 한 문장으로 쓰고 줄을 바꾼다. "
    "기준·조건·예외는 '- ' 글머리표로 한 줄에 하나씩, 순서가 있는 절차는 '1. ' 번호로 한 줄에 하나씩 쓴다. "
    "설명이 길면 두세 문장마다 빈 줄을 넣어 문단을 나눈다. 수치·기한·판정 기준은 **굵게** 쓴다. "
    "문서 문장을 길게 옮겨 적지 않고 요점만 쓴다."
)

async def _post_evidence(reference_id: str, db_key: str, urls: list[Any]) -> None:
    """근거 페이지 카드를 화면으로 보낸다(모델은 거치지 않는다). **절대 안 터진다.**

    reference_id 가 없으면(외부 호출·모델이 안 넣음) 보낼 대화를 몰라 건너뛴다 — 검색 결과는 그대로.
    """
    try:
        thread_id = str(reference_id or "").split("+")[0].strip()
        if not thread_id:
            return
        from qai_utils import rag_images
        docs = rag_images.evidence_docs(urls)
        if not docs:
            return
        import uuid
        from ..._shared import post_artifact
        await post_artifact(thread_id, f"evidence-{uuid.uuid4().hex[:8]}",
                            {"evidence": {"db_key": db_key, "docs": docs}})
    except Exception as e:                                        # noqa: BLE001
        print(f"[rag] 근거 페이지 카드 전송 실패(무시): {type(e).__name__}: {e}", flush=True)


def _urls_for(ranked: list[str], pairs: list[tuple[str, Any]]) -> list[Any]:
    """리랭크로 순서가 바뀐 본문 목록에 맞춰 url 을 다시 줄 세운다.

    리랭커는 본문(문자열)만 돌려준다. 같은 본문이 둘 이상일 수 있어서 **앞에서부터 아직
    안 쓴 것**과 짝짓는다 — 같은 본문의 url 이 한쪽으로 몰리지 않게.
    """
    used: set[int] = set()
    out: list[Any] = []
    for text in ranked:
        for i, (t, url) in enumerate(pairs):
            if i not in used and t == text:
                used.add(i)
                out.append(url)
                break
        else:
            out.append(None)
    return out


def _rag_config() -> dict[str, Any]:
    """문서 DB 설정. 없으면 빈 dict.

    ⚠️ 모듈 로드 시점에 캐시하지 않는다 — 문서 DB 를 추가하는 방식이 "RAG_CONFIG 에
       항목만 추가" 이므로, 캐시하면 추가해도 재기동 전까지 안 보인다.
    """
    try:
        from .rag_config import RAG_CONFIG
        return dict(RAG_CONFIG or {})
    except Exception:                                            # noqa: BLE001
        return {}


def _db_guide() -> str:
    """LLM 에게 보여줄 'key = 이름(설명)' 목록. 설명을 손으로 적지 않는다 —
    RAG_CONFIG 에 DB 와 desc 를 추가하면 이 목록에 저절로 따라온다."""
    cfg = _rag_config()
    parts = []
    for k, v in cfg.items():
        name = v.get("name", k)
        # 설정의 여러 줄 설명("""…""")은 줄바꿈·들여쓰기가 그대로 실려 매번 토큰만 쓴다 — 한 칸으로.
        desc = " ".join(str(v.get("desc") or "").split())
        if desc:
            parts.append(f"{k}={name}({desc})")
        else:
            parts.append(f"{k}={name}")
    return ", ".join(parts) or "(설정 없음)"


def _description() -> str:
    # ⚠️ DB 이름·키를 여기에 손으로 적지 않는다(rag_config 상단 원칙) — 어느 DB 를 언제 쓰는지는
    #    각 DB 의 desc 가 말한다. 예전 문구는 "용어집·DSDN·ds qna·manual" 을 직접 적어서,
    #    키가 바뀌면 설명만 옛 이름으로 남았다(뉴스 DB 키는 처음부터 빠져 있었다).
    return (
        "사내 문서 DB 를 검색한다(RAG). 표준·절차, 시스템 매뉴얼, 용어 뜻, 사내 IT 질의응답, "
        "반도체 도서·뉴스처럼 **문서 근거**가 필요할 때 사용한다. "
        "질문에 모르는 사내 용어·약어·시스템 이름이 있으면 짐작하거나 되묻기 전에 먼저 이 도구로 찾는다. "
        "아래 목록에서 각 DB 의 설명을 보고 질문 주제에 가장 맞는 DB 하나를 db_key 로 고른다 "
        "(모르는 용어의 뜻은 용어 설명 DB, 특정 시스템 사용법은 매뉴얼·Q&A DB 처럼). "
        f"사용 가능한 DB: {_db_guide()}. "
        "이 도구가 실패하면 다른 수단(파일 접근 등)으로 우회하지 말고 실패를 "
        "사용자에게 그대로 알린다."
    )


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"error": message, **extra}, ensure_ascii=False)


def _pick_db_key(requested: str, cfg: dict[str, Any]) -> tuple[str, str]:
    """(선택된 키, 오류메시지). 오류메시지가 비어 있으면 성공.

    ⚠️ 옛 핸들러는 키가 틀리면 **조용히 첫 번째 DB 로 폴백**했다. DB 가 하나일 땐
       무해했지만, 여러 개가 되면 위험해진다 — 표준문서를 물었는데 다른 DB 를
       뒤져서 그럴듯한 **엉뚱한 근거**를 들고 오고, 그게 틀렸다는 신호가 어디에도
       안 남는다. 그래서 DB 가 둘 이상이면 폴백하지 않고 되묻는다.
       하나뿐이면 고를 여지가 없으므로 그대로 쓴다(쓸데없는 왕복을 만들지 않는다).
    """
    if not cfg:
        return "", "문서 DB 가 설정되어 있지 않습니다."

    requested = str(requested or "").strip().lower()
    for key in cfg:
        if key.lower() == requested:
            return key, ""

    if len(cfg) == 1:
        return next(iter(cfg)), ""

    return "", (
        f"db_key 가 올바르지 않습니다: {requested!r}. "
        f"사용 가능한 값: {', '.join(cfg)}"
    )


async def search_quality_documents(
    query: Annotated[str, Field(description="검색할 자연어 질의.")],
    db_key: Annotated[
        str,
        Field(description="검색할 문서 DB 키. 질문에 맞게 고른다."),
    ] = "",
    n: Annotated[int, Field(description="반환 문서 수(기본 5).")] = 5,
    reference_id: Annotated[
        str,
        Field(description="QAI_REFERENCE_CONTEXT 의 reference_id 를 그대로 넣는다. "
                          "근거 페이지(이미지)를 화면에 띄우는 데 쓴다 — 없어도 검색은 된다."),
    ] = "",
) -> str:
    """RAG 검색. 반환은 JSON 문자열이다(fastmcp 가 애노테이션으로 스키마를 만든다)."""
    query = str(query or "").strip()
    if not query:
        return _err("검색어(query)가 비어 있습니다.",
                    retry="찾을 내용을 query 에 넣어 다시 호출하세요.")

    cfg = _rag_config()
    key, problem = _pick_db_key(db_key, cfg)
    if problem:
        return _err(problem, retry="위 목록의 값으로 db_key 를 고쳐 다시 호출하세요.")

    entry = cfg[key]
    try:
        n = max(1, min(int(n or 5), 50))
    except (TypeError, ValueError):
        n = 5

    search_query = _clean_query(query)
    print(f"[rag] 검색 요청 db={key} n={n} query={search_query[:80]!r}", flush=True)
    if not search_query:
        return _err("검색어에 찾을 단어가 없습니다(특수문자만 있음).",
                    retry="찾을 내용을 글자로 적어 다시 호출하세요.")

    try:
        from .ragaas_api import Config, search_ragaas_docs

        # dep-ticket = 사내 CREDENTIAL_KEY (게이트웨이 .env 의 값 하나로 LLM 인증·RAG 공용).
        dep_ticket = os.getenv("CREDENTIAL_KEY") or getattr(Config, "X_DEP_TICKET", "")
        api_key = os.getenv("RAG_API_KEY") or getattr(Config, "RAG_API_KEY", "")

        # 리랭킹을 켜면 **더 많이** 가져온다. 재정렬은 후보가 많을수록 값어치가
        # 있다 — n개만 받아 n개를 다시 줄 세우면 순서만 바뀌고 놓친 문서를 못 되찾는다.
        # 끄면(QAI_RAG_RERANK=off) 예전처럼 n개만 요청한다.
        from .rerank import overfetch_size
        fetch_n = overfetch_size(n)

        # ⚠️ 위치 인자로 부른다 — 운영 RAG 함수의 파라미터 이름이 환경마다 달라서,
        #    키워드로 부르면 어떤 환경에서 TypeError 가 난다(기존 핸들러와 동일).
        # ⚠️ 동기 HTTP 다 — 스레드로 넘기지 않으면 이벤트 루프가 막힌다.
        raw = await asyncio.to_thread(
            search_ragaas_docs, entry["index"], dep_ticket, api_key, search_query, fetch_n
        )
    except Exception as e:                                        # noqa: BLE001
        return _err(
            f"문서 검색(RAG) 실패: {type(e).__name__}: {e}",
            db_key=key,
            hint="CREDENTIAL_KEY 인증 또는 RAG 서버 연결 문제일 수 있습니다.",
            retry="같은 질의로 반복 호출하지 마세요. 다른 도구(파일 접근 등)로 "
                  "대체하지도 마세요 — 문서 검색에 실패했다는 사실을 사용자에게 "
                  "그대로 알리세요.",
        )

    hits = ((raw or {}).get("hits", {}) or {}).get("hits", []) or []
    # 본문과 url 을 **같이** 꺼낸다. url 에는 문서를 파싱할 때 나온 이미지 이름이 들어 있다
    # (RAGaaS 인덱스 필드). 값 모양(문자열·목록)은 손대지 않고 그대로 넘긴다.
    # 필드 이름은 **대소문자를 가리지 않는다**(url·URL·Url). DB 마다 이름 자체가 다르면
    # rag_config 항목에 "url_field" 를 적는다(기본 "url").
    url_field = str(entry.get("url_field") or "url").lower()
    pairs = []
    for h in hits:
        src = h.get("_source", {}) or {}
        text = src.get("merge_title_content", "")
        if text:
            url = next((v for k, v in src.items() if str(k).lower() == url_field), None)
            pairs.append((text, url))
    docs = [t for t, _ in pairs]
    print(f"[rag] 1차 검색 결과 {len(hits)}건(본문 있는 것 {len(docs)}건)"
          + (f" · _source 키: {sorted((hits[0].get('_source') or {}).keys())[:20]}" if hits else ""),
          flush=True)

    if not docs:
        return json.dumps({
            "query": query,
            "db_key": key,
            "document_db": entry.get("name", key),
            "documents": [],
            "note": "검색 결과가 없습니다(해당 내용이 인덱스에 없거나 인증 문제). "
                    "없는 내용을 지어내지 말고, 찾지 못했다고 알리세요.",
        }, ensure_ascii=False)

    # ── 2차 정렬 ──────────────────────────────────────────────────────────
    # 1차 검색(RRF = BM25+KNN 하이브리드)은 "단어·의미가 가까운가"를 볼 뿐 **답이 여기 있는가**를 못 본다.
    # 질문에 맞게 다시 줄 세우고 상위 n개만 남긴다. 실패하면 1차 순서 그대로 간다
    # (rerank.py 상단 fail-open 설명) — 리랭킹은 개선이지 전제가 아니다.
    from .rerank import rerank
    docs, rank_info = await rerank(query, docs, n)
    urls = _urls_for(docs, pairs)
    # 확인용 한 줄 — url 이 실제로 오는지(필드 이름이 맞는지) 콘솔에서 바로 본다.
    have = [u for u in urls if u not in (None, "", [])]
    print(f"[rag] 최종 문서 {len(docs)}개 · url 있음 {len(have)}개"
          + (f" · 예: {[str(u)[:120] for u in have[:2]]}" if have else ""), flush=True)

    # 근거 페이지 — 모델에는 **쪽 번호만**, 파일명(이미지)은 화면 카드로만 보낸다.
    # 파일명을 모델에 주면 "URL 이라고 돼 있지만…" 식으로 필드를 해설하거나 링크처럼 쓴다.
    from qai_utils import rag_images
    pages = [rag_images.pages_of(u) or None for u in urls]
    await _post_evidence(reference_id, key, urls)

    return json.dumps({
        "query": query,
        "db_key": key,
        "document_db": entry.get("name", key),
        "documents": docs,
        **({"pages": pages, "pages_note": _PAGES_NOTE} if any(pages) else {}),
        "answer_note": _ANSWER_NOTE,
        # 재정렬이 실제로 걸렸는지 답변 품질을 따질 때 알아야 한다. 조용히 꺼져 있으면
        # "왜 예전과 똑같지"를 추적할 수가 없다(패치가 조용히 빠지던 것과 같은 종류).
        "rerank": rank_info,
    }, ensure_ascii=False)


def register(server) -> None:
    server.tool(
        search_quality_documents,
        name=TOOL_NAME,
        description=_description(),
        tags={"rag", "document", "read-only"},
        annotations={
            "title": TOOL_DISPLAY_NAME,
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            # 사외 RAG 서버로 나간다 — 우리 DB 안에서 끝나는 조회가 아니다.
            "openWorldHint": True,
        },
    )
