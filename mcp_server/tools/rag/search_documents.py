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

# RAGaaS 는 검색어의 특수문자·제어문자를 빼 달라고 한다(API 유의사항). 문서번호·코드에 쓰는
# 밑줄·하이픈·점·%는 남긴다(INS04271, SB_RHCOP_13_C, 1.33). \w 는 한글을 포함한다.
_QUERY_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_QUERY_SPECIAL_RE = re.compile(r"[^\w\s.\-%]")


def _clean_query(text: str) -> str:
    """검색 요청에 실을 검색어. 리랭크에는 원문 질문을 그대로 쓴다(뜻이 덜 깎인다)."""
    t = _QUERY_SPECIAL_RE.sub(" ", _QUERY_CTRL_RE.sub(" ", str(text or "")))
    return re.sub(r"\s+", " ", t).strip()


def _retrieve(entry: dict[str, Any], dep_ticket: str, api_key: str, query: str, n: int) -> tuple[dict, str]:
    """1차 검색 — (원본 응답, 실제로 쓴 방식). **동기**다(호출부가 to_thread 로 부른다).

    rrf 로 지정된 DB 면 하이브리드 함수를 먼저 쓰고, 운영 파일에 그 함수가 없거나 실패하면
    bm25 로 한 번 더 한다. bm25 까지 실패하면 예외를 올린다(호출부가 실패로 알린다).
    ⚠️ 위치 인자로 부른다 — 운영 RAG 함수의 파라미터 이름이 환경마다 달라서.
    """
    from . import ragaas_api as api

    mode = str(entry.get("search") or "bm25").strip().lower()
    if mode == "rrf":
        fn = getattr(api, "search_ragaas_docs_rrf", None)
        if fn is None:
            print("[rag] search=rrf 인데 search_ragaas_docs_rrf 가 없다 — bm25 로 검색", flush=True)
        else:
            try:
                return fn(entry["index"], dep_ticket, api_key, query, n), "rrf"
            except Exception as e:                                # noqa: BLE001
                print(f"[rag] rrf 검색 실패 → bm25 로 다시: {type(e).__name__}: {e}", flush=True)
                return api.search_ragaas_docs(entry["index"], dep_ticket, api_key, query, n), "bm25(rrf 실패)"
    return api.search_ragaas_docs(entry["index"], dep_ticket, api_key, query, n), "bm25"
TOOL_DISPLAY_NAME = "문서 검색"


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
    """LLM 에게 보여줄 'key = 이름' 목록. 설명을 손으로 적지 않는다 —
    RAG_CONFIG 에 DB 를 추가하면 설명도 저절로 따라오게 한다."""
    cfg = _rag_config()
    return ", ".join(f"{k}={v.get('name', k)}" for k, v in cfg.items()) or "(설정 없음)"


def _description() -> str:
    return (
        "품질 표준/절차 문서를 검색한다(RAG). OCAP·기준·프로세스 등 문서 근거가 "
        "필요할 때 사용한다. 질문에 맞는 문서 DB 를 db_key 로 고른다. "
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
    if not search_query:
        return _err("검색어에 찾을 단어가 없습니다(특수문자만 있음).",
                    retry="찾을 내용을 글자로 적어 다시 호출하세요.")

    try:
        from .ragaas_api import Config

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
        raw, search_mode = await asyncio.to_thread(
            _retrieve, entry, dep_ticket, api_key, search_query, fetch_n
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
    docs = [h.get("_source", {}).get("merge_title_content", "") for h in hits]
    docs = [d for d in docs if d]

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
    # 1차 검색(BM25/벡터)은 "단어가 겹치는가"를 볼 뿐 **답이 여기 있는가**를 못 본다.
    # 질문에 맞게 다시 줄 세우고 상위 n개만 남긴다. 실패하면 1차 순서 그대로 간다
    # (rerank.py 상단 fail-open 설명) — 리랭킹은 개선이지 전제가 아니다.
    from .rerank import rerank
    docs, rank_info = await rerank(query, docs, n)

    return json.dumps({
        "query": query,
        "db_key": key,
        "document_db": entry.get("name", key),
        "documents": docs,
        # 재정렬이 실제로 걸렸는지 답변 품질을 따질 때 알아야 한다. 조용히 꺼져 있으면
        # "왜 예전과 똑같지"를 추적할 수가 없다(패치가 조용히 빠지던 것과 같은 종류).
        "rerank": rank_info,
        # 1차 검색이 실제로 어떤 방식이었는지 — rrf 가 조용히 bm25 로 떨어졌는지 알 수 있게.
        "search": search_mode,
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
