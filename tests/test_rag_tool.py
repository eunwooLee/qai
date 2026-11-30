"""search_quality_documents 가 **틀린 근거를 조용히 내놓지 않는지**.

이 툴의 위험은 "느리다"가 아니라 "그럴듯하게 틀린다"이다
───────────────────────────────────────────────────────────────────────────────
AGENTS.md 는 표준·절차 문서를 **오직 이 툴로만** 조회하게 하고, 실패하면 다른
수단으로 우회하지 말고 실패를 그대로 알리라고 못박는다. 그래서 이 툴이 조용히
엉뚱한 DB 를 뒤지거나 실패를 삼키면, 사용자는 검증할 방법이 없는 오답을 받는다.

여기서 지키는 것:
  · 문서 DB 가 여러 개일 때 **잘못된 db_key 로 폴백하지 않는다**(옛 핸들러의 동작).
    표준문서를 물었는데 다른 DB 를 뒤져 답하면 틀렸다는 신호가 어디에도 안 남는다.
  · 실패를 **예외로 던지지 않는다** — 던지면 Hermes 가 MCP 서버 실패로 세어
    3회에 서킷브레이커가 열린다(tools/__init__.py 상단).
  · 실패·0건 응답에 "우회하지 말라 / 지어내지 말라" 지시가 실려 있다.
  · 블로킹 HTTP 를 스레드로 넘긴다 — 안 그러면 다른 대화의 SSE 까지 멈춘다.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp_server.tools.rag import search_documents as sd


def _call(**kw) -> dict:
    """툴을 부르고 JSON 을 판다. **예외가 나오면 그 자체가 실패다.**"""
    out = asyncio.run(sd.search_quality_documents(**kw))
    assert isinstance(out, str), f"반환은 str 이어야 한다(fastmcp 스키마): {type(out)}"
    return json.loads(out)


def _patch_cfg(cfg):
    sd._rag_config = lambda: dict(cfg)


def _patch_rag(fn):
    """ragaas_api.search_ragaas_docs 를 갈아끼운다.

    툴이 함수 **안에서** import 하므로 모듈 속성만 바꿔도 잡힌다.
    """
    from mcp_server.tools.rag import ragaas_api as m
    m.search_ragaas_docs = fn


_ONE = {"standard": {"index": "idx_std", "name": "Foundry 표준문서"}}
_TWO = {
    "standard": {"index": "idx_std", "name": "Foundry 표준문서"},
    "ocap": {"index": "idx_ocap", "name": "OCAP 문서"},
}


def _hits(*texts):
    return {"hits": {"hits": [{"_source": {"merge_title_content": t}} for t in texts]}}


# ── 잘못된 db_key ────────────────────────────────────────────────────────────

def test_DB가_여러개면_틀린_키로_폴백하지_않는다():
    """옛 핸들러는 조용히 첫 DB 로 폴백했다 — DB 가 늘면 그게 오답의 통로가 된다."""
    _patch_cfg(_TWO)
    called = []
    _patch_rag(lambda *a, **k: called.append(a) or _hits("문서"))

    res = _call(query="OCAP 기준", db_key="없는키")
    assert "error" in res, "틀린 db_key 를 그대로 통과시켰다"
    assert not called, "틀린 키인데 RAG 를 호출했다 — 엉뚱한 DB 를 뒤진다"
    assert "standard" in res["error"] and "ocap" in res["error"], \
        f"쓸 수 있는 키를 알려주지 않는다: {res['error']}"


def test_DB가_하나면_키가_틀려도_그걸_쓴다():
    """고를 여지가 없으면 되묻는 것이 왕복만 늘린다."""
    _patch_cfg(_ONE)
    _patch_rag(lambda *a, **k: _hits("표준 문서 내용"))

    res = _call(query="세정 기준", db_key="오타")
    assert res.get("db_key") == "standard", res
    assert res["documents"] == ["표준 문서 내용"]


def test_대소문자가_달라도_같은_키로_본다():
    _patch_cfg(_TWO)
    _patch_rag(lambda *a, **k: _hits("x"))
    assert _call(query="q", db_key="OCAP")["db_key"] == "ocap"


def test_설정이_없으면_막는다():
    _patch_cfg({})
    res = _call(query="q", db_key="standard")
    assert "error" in res and "설정" in res["error"]


# ── 실패를 값으로 ────────────────────────────────────────────────────────────

def test_RAG가_터져도_예외를_안_던진다():
    """raise 하면 Hermes 가 서버 장애로 세어 3회에 서킷브레이커가 열린다."""
    _patch_cfg(_ONE)

    def boom(*a, **k):
        raise ConnectionError("RAG 서버 연결 실패")
    _patch_rag(boom)

    res = _call(query="q", db_key="standard")       # 예외가 나오면 여기서 실패
    assert "error" in res and "ConnectionError" in res["error"]


def test_실패_안내가_우회를_막는다():
    """AGENTS.md 규칙: 실패하면 파일 접근 등으로 우회하지 말고 그대로 알린다."""
    _patch_cfg(_ONE)
    _patch_rag(lambda *a, **k: (_ for _ in ()).throw(TimeoutError("느림")))

    retry = _call(query="q", db_key="standard").get("retry", "")
    assert "우회" in retry or "대체하지" in retry, f"우회 금지 안내가 없다: {retry}"
    assert "반복" in retry or "재시도" in retry, f"재시도 말리는 문구가 없다: {retry}"


def test_결과가_없으면_지어내지_말라고_한다():
    _patch_cfg(_ONE)
    _patch_rag(lambda *a, **k: {"hits": {"hits": []}})

    res = _call(query="없는 문서", db_key="standard")
    assert res["documents"] == []
    assert "지어내지" in res.get("note", ""), res


def test_빈_질의를_막는다():
    _patch_cfg(_ONE)
    res = _call(query="   ", db_key="standard")
    assert "error" in res


# ── 정상 경로 ────────────────────────────────────────────────────────────────

def test_문서를_돌려준다():
    _patch_cfg(_ONE)
    seen = {}

    def fake(index, dep_ticket, api_key, query, n):
        seen.update(index=index, query=query, n=n)
        return _hits("첫째", "둘째")
    _patch_rag(fake)

    res = _call(query="세정 기준", db_key="standard", n=2)
    assert res["documents"] == ["첫째", "둘째"]
    assert res["document_db"] == "Foundry 표준문서"
    # 위치 인자로 부른다 — 운영 RAG 함수의 파라미터 이름이 환경마다 다르다.
    assert seen["index"] == "idx_std" and seen["query"] == "세정 기준"
    # ⚠️ 1차 검색에는 n 보다 **많이** 요청한다(리랭킹용 후보). 예전 계약은 n 을
    #    그대로 넘기는 것이었는데, 그러면 재정렬이 순서만 바꾸고 놓친 문서를
    #    못 되찾는다. rerank.overfetch_size 참고.
    from mcp_server.tools.rag.rerank import overfetch_size
    assert seen["n"] == overfetch_size(2), \
        f"1차 검색 요청 수가 과다 인출값과 다르다: {seen['n']}"


def test_빈_문서는_걸러낸다():
    """merge_title_content 가 빈 문자열인 hit 가 섞여 온다 — 그대로 실으면
    LLM 이 '내용 없는 문서가 있다' 고 읽는다."""
    _patch_cfg(_ONE)
    _patch_rag(lambda *a, **k: _hits("있음", "", "또있음"))
    assert _call(query="q", db_key="standard")["documents"] == ["있음", "또있음"]


def test_n을_상한_안으로_가둔다():
    _patch_cfg(_ONE)
    seen = {}
    _patch_rag(lambda i, d, a, q, n: seen.update(n=n) or _hits("x"))

    _call(query="q", db_key="standard", n=9999)
    assert seen["n"] <= 50, f"상한이 없다: {seen['n']}"
    _call(query="q", db_key="standard", n=0)
    assert seen["n"] >= 1, f"0건 요청이 그대로 나간다: {seen['n']}"


# ── 이벤트 루프를 막지 않는가 ────────────────────────────────────────────────

def test_블로킹_호출을_스레드로_넘긴다():
    """동기 HTTP 를 async 안에서 그냥 부르면 **다른 대화의 SSE 까지 멈춘다.**

    실제로 다른 스레드에서 도는지 확인한다 — asyncio.to_thread 를 빼고 직접
    부르도록 되돌리면 이 테스트가 잡는다.
    """
    _patch_cfg(_ONE)
    main = None

    async def probe():
        nonlocal main
        import threading
        main = threading.get_ident()
        ran_on = {}
        _patch_rag(lambda *a, **k: ran_on.update(tid=threading.get_ident()) or _hits("x"))
        await sd.search_quality_documents(query="q", db_key="standard")
        return ran_on["tid"]

    worker = asyncio.run(probe())
    assert worker != main, "RAG 호출이 이벤트 루프 스레드에서 돌았다 — 루프가 막힌다"


# ── 설명이 설정을 따라가는가 ─────────────────────────────────────────────────

def test_DB를_추가하면_설명도_따라온다():
    """문서 DB 추가는 RAG_CONFIG 한 곳만 고치는 일이어야 한다. 설명을 손으로 적으면
    한쪽만 고쳐져 LLM 이 없는 DB 를 부르거나 있는 DB 를 모른다."""
    _patch_cfg(_TWO)
    desc = sd._description()
    for key, entry in _TWO.items():
        assert key in desc, f"{key} 가 설명에 없다"
        assert entry["name"] in desc, f"{entry['name']} 이 설명에 없다"


def test_여러_줄_설명은_한_줄로_실린다():
    _patch_cfg({"m": {"index": "i", "name": "매뉴얼", "desc": """시스템 A
                    시스템 B"""}})
    assert "m=매뉴얼(시스템 A 시스템 B)" in sd._description()


def test_근거_페이지는_모델엔_쪽수만_화면엔_파일명():
    """리랭크로 순서가 바뀌어도 쪽수가 자기 문서를 따라가고, 파일명은 모델 응답에 없다."""
    _patch_cfg(_ONE)
    _patch_rag(lambda *a, **k: {"hits": {"hits": [
        {"_source": {"merge_title_content": "A 문서", "url": "I52: Defect 등록 규칙_04.png, I52: Defect 등록 규칙_02.png"}},
        {"_source": {"merge_title_content": "B 문서", "URL": ["QSS 운영 기준_07.png"]}},   # 대문자도
        {"_source": {"merge_title_content": "C 문서"}},
    ]}})
    from mcp_server.tools.rag import rerank as rr
    import mcp_server._shared as shared
    posted = []

    async def flipped(q, docs, keep):
        return list(reversed(docs))[:keep], {"applied": True}

    async def fake_post(thread_id, aid, art):
        posted.append((thread_id, aid, art))
    saved, saved_post = rr.rerank, shared.post_artifact
    rr.rerank, shared.post_artifact = flipped, fake_post
    try:
        out = _call(query="x", n=3, reference_id="thr-1+REF_1")
    finally:
        rr.rerank, shared.post_artifact = saved, saved_post
    assert out["documents"] == ["C 문서", "B 문서", "A 문서"], out
    assert out["pages"] == [None, [7], [2, 4]], out
    assert "png" not in json.dumps(out, ensure_ascii=False), "파일명이 모델 응답에 들어갔다"
    assert "근거 페이지 번호" in out["pages_note"]
    (tid, aid, art), = posted
    assert tid == "thr-1" and aid.startswith("evidence-")
    docs = art["evidence"]["docs"]
    assert [d["title"] for d in docs] == ["QSS 운영 기준", "I52: Defect 등록 규칙"], docs
    assert [f["page"] for f in docs[1]["files"]] == [2, 4], "쪽 번호 순으로 정렬"


def test_reference_id_가_없으면_카드는_건너뛰고_검색은_된다():
    _patch_cfg(_ONE)
    _patch_rag(lambda *a, **k: {"hits": {"hits": [{"_source": {"merge_title_content": "A", "url": "문서_01.png"}}]}})
    out = _call(query="x")
    assert out["documents"] == ["A"] and out["pages"] == [[1]]


def test_url_이_하나도_없으면_쪽수도_안_싣는다():
    _patch_cfg(_ONE)
    _patch_rag(lambda *a, **k: _hits("본문"))
    out = _call(query="x")
    assert "pages" not in out and "pages_note" not in out
    # 답변 형식 안내(줄바꿈·글머리표)는 쪽수와 상관없이 늘 실린다 — 문서 답변이 한 문단으로 몰리지 않게
    assert "줄을 바꾼다" in out["answer_note"] and "글머리표" in out["answer_note"]


def test_화면용_주소는_inline_이미지로_만든다():
    """브라우저 주소창에서 다운로드되던 실측 — attachment 가 아니라 inline + 이미지 형식으로 서명한다."""
    import os
    from qai_utils import s3_export
    seen = {}

    class _C:
        def generate_presigned_url(self, op, Params, ExpiresIn):
            seen.update(op=op, ttl=ExpiresIn, **Params)
            return "https://s3/x"
    saved = s3_export._get_client
    os.environ.update(QAI_S3_ENDPOINT="http://s3", QAI_S3_BUCKET="b",
                      QAI_S3_ACCESS_KEY="k", QAI_S3_SECRET_KEY="s")
    s3_export._get_client = lambda: _C()
    try:
        if not s3_export.enabled():
            print("        (s3 설정 키 이름이 다름 — 건너뜀)")
            return
        url = s3_export.presign_get("quality-standard/A/A_01.png", content_type="image/png")
    finally:
        s3_export._get_client = saved
        for k in ("QAI_S3_ENDPOINT", "QAI_S3_BUCKET", "QAI_S3_ACCESS_KEY", "QAI_S3_SECRET_KEY"):
            os.environ.pop(k, None)
    assert url == "https://s3/x" and seen["op"] == "get_object"
    assert seen["ResponseContentDisposition"] == "inline" and seen["ResponseContentType"] == "image/png"
    assert seen["Key"] == "quality-standard/A/A_01.png" and seen["ttl"] >= 60


def test_이미지_키_규칙():
    from qai_utils import rag_images as ri
    assert ri.parse("I52: Defect 등록 규칙_02.png") == ("I52: Defect 등록 규칙", 2)
    assert ri.parse("표지.png") == ("표지", None)
    assert ri.image_key("I52: Defect 등록 규칙_02.png") == \
        "quality-standard/I52: Defect 등록 규칙/I52: Defect 등록 규칙_02.png"
    import os
    os.environ["QAI_RAG_IMAGE_CHAR_MAP"] = ":=_"
    try:
        assert ri.image_key("I52: A_01.png") == "quality-standard/I52_ A/I52_ A_01.png"
    finally:
        del os.environ["QAI_RAG_IMAGE_CHAR_MAP"]
    for bad in ("../x_01.png", "a/b_01.png", "x_01.exe", "", "a\nb.png"):
        assert not ri.is_safe(bad), bad
    assert ri.split_files("a_01.png, a_02.png,a_01.png") == ["a_01.png", "a_02.png"]


def test_같은_본문이_둘이어도_url_이_한쪽으로_몰리지_않는다():
    assert sd._urls_for(["X", "X"], [("X", "u1"), ("X", "u2")]) == ["u1", "u2"]


def test_register_가_실제로_돈다():
    """register() 는 서버 기동 때만 불려 다른 테스트가 못 잡는다 — 상수 하나 빠져도
    RAG MCP 서버가 통째로 안 뜬다(실측: TOOL_DISPLAY_NAME 이 빠져 NameError)."""
    got = {}

    class _Srv:
        def tool(self, fn, **kw):
            got.update(kw, fn=fn)

    sd.register(_Srv())
    assert got["name"] == sd.TOOL_NAME and got["annotations"]["title"] == sd.TOOL_DISPLAY_NAME
    assert got["description"] and got["fn"] is sd.search_quality_documents


# ── 패키지가 자립하는가 ──────────────────────────────────────────────────────

def test_RAG_클라이언트가_패키지_안에_있다():
    """RAGaaS 클라이언트는 이 패키지 안에서 온다 — 공용 유틸을 되짚지 않는다.

    원래 qai_utils/rag_api_utils.py 였다. RAG 가 전용 MCP 서버로 갈라지면서 같이
    옮겼는데, 나중에 누가 편하다고 qai_utils 로 되돌리면 "이 모듈을 누가 쓰는지"
    가 다시 흐려진다. 위치를 못박는다.
    """
    from mcp_server.tools.rag import ragaas_api
    assert ragaas_api.__name__ == "mcp_server.tools.rag.ragaas_api"
    for name in ("search_ragaas_docs", "Config"):
        assert hasattr(ragaas_api, name), f"{name} 이 없다"

    # 툴이 패키지 밖에서 클라이언트를 끌어오지 않는지 소스로 확인한다.
    src = Path(sd.__file__).read_text(encoding="utf-8")
    assert "from .ragaas_api import" in src, "툴이 패키지 안의 클라이언트를 쓰지 않는다"
    assert "qai_utils.rag_api_utils" not in src, "옛 경로가 남아 있다"


def test_옛_경로가_저장소에_남아_있지_않다():
    """이관 후 옛 모듈이 되살아나면 두 벌이 생기고, 한쪽만 고쳐지는 사고가 난다."""
    root = Path(__file__).resolve().parent.parent
    for gone in ("rag_api_utils.py", "rag_config.py"):
        assert not (root / "qai_utils" / gone).exists(), \
            f"qai_utils/{gone} 이 다시 생겼다 — RAG 가 두 벌이 된다"

    stale = []
    for path in root.rglob("*.py"):
        if "__pycache__" in str(path) or path.name == "test_rag_tool.py":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for i, line in enumerate(text.splitlines(), 1):
            # 주석·docstring 의 연혁 설명은 봐준다 — import 문만 본다.
            if not line.lstrip().startswith(("import", "from")):
                continue
            if "qai_utils.rag_api_utils" in line or "qai_utils.rag_config" in line:
                stale.append(f"{path.relative_to(root)}:{i}")
    assert not stale, f"옛 경로를 import 하는 곳이 남았다: {stale}"


def test_RAG_설정도_패키지_안에_있다():
    """문서 DB 목록은 클라이언트·툴과 같은 폴더에 둔다 — RAG 는 여기서 자립한다."""
    from mcp_server.tools.rag import rag_config
    assert rag_config.__name__ == "mcp_server.tools.rag.rag_config"
    assert isinstance(rag_config.RAG_CONFIG, dict)

    src = Path(sd.__file__).read_text(encoding="utf-8")
    assert "from .rag_config import RAG_CONFIG" in src, \
        "툴이 패키지 안의 설정을 쓰지 않는다"


# ── 검색어 정리 ─────────────────────────────────────────────────────────────

def test_검색어는_문서번호_기호를_남긴다():
    assert sd._clean_query("INS04271 / SB_RHCOP_13-C (CPK 1.33%)") == "INS04271 SB_RHCOP_13-C CPK 1.33%"
    _patch_cfg(_ONE)
    _patch_rag(lambda *a, **k: _hits("x"))
    assert "error" in _call(query='"?!"')


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:                                    # noqa: BLE001
            failed += 1
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

