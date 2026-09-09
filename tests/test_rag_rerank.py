"""LLM 리랭커가 **검색을 망가뜨리지 않으면서** 순서를 고치는가.

이 기능의 위험은 "잘 못 고른다"가 아니다
───────────────────────────────────────────────────────────────────────────────
리랭킹은 개선이지 전제가 아니다. 그런데 중간에 LLM 호출이 하나 끼기 때문에,
잘못 만들면 **있던 기능이 사라진다**:

  · LLM 이 안 뜨는데 예외를 올리면  → 문서 검색 자체가 실패한다
  · LLM 출력이 깨졌는데 빈 목록을 쓰면 → 문서가 0개가 된다
  · 모델이 일부만 돌려줬는데 그것만 쓰면 → 나머지 문서가 조용히 사라진다

셋 다 "검색이 안 된다" 로 보이고, 원인은 리랭커에 있다. 그래서 여기서 지키는 것은
**어떤 실패에도 1차 검색 결과가 그대로 나온다**는 것이다(fail-open).

⚠️ 지금은 자르지 않고 순서만 바꾼다. 관련 없는 문서를 쳐내는 게 더 낫다는 보고가
   있지만, 정확도를 잴 수단이 없는 상태에서 잘못 쳐내면 정답 문서가 사라지고 그
   사실을 아무도 모른다. 그 계약도 여기서 지킨다.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp_server.tools.rag import rerank as rr

DOCS = [f"문서{i}" for i in range(10)]


def _run(query="질문", docs=None, keep=3):
    return asyncio.run(rr.rerank(query, DOCS if docs is None else docs, keep))


class _Reply:
    def __init__(self, text): self.content = text


def _fake_llm(reply, *, raises=None):
    """rr._llm 을 갈아끼운다. reply 는 모델이 뱉을 문자열."""
    class _LLM:
        async def ainvoke(self, _prompt):
            if raises:
                raise raises
            return _Reply(reply)
    rr._llm = lambda: _LLM()


def _no_llm():
    rr._llm = lambda: None


# ── 정상 동작 ────────────────────────────────────────────────────────────────

def test_모델이_고른_순서로_바뀐다():
    _fake_llm("[7, 2, 5]")
    docs, info = _run(keep=3)
    assert docs == ["문서7", "문서2", "문서5"], docs
    assert info["applied"] is True and info["moved"] is True


def test_코드펜스나_설명이_붙어도_읽는다():
    """모델이 ```json 을 붙이거나 한 줄 설명을 다는 일이 흔하다.
    그때마다 리랭킹을 포기하면 이득이 사라진다."""
    for reply in ('```json\n[3, 1]\n```',
                  '가장 관련 높은 순서입니다: [3, 1]',
                  '[3, 1] 입니다.'):
        _fake_llm(reply)
        docs, info = _run(keep=2)
        assert docs == ["문서3", "문서1"], f"{reply!r} → {docs}"
        assert info["applied"] is True


def test_모델이_일부만_돌려줘도_문서를_안_잃는다():
    """빠진 문서는 원래 순서로 뒤에 붙어야 한다 — 자르는 곳은 [:keep] 한 군데뿐이다."""
    _fake_llm("[9]")                       # 하나만 지목
    docs, _ = _run(keep=4)
    assert len(docs) == 4, docs
    assert docs[0] == "문서9"
    assert docs[1:] == ["문서0", "문서1", "문서2"], docs


def test_범위_밖_번호와_중복을_버린다():
    """모델이 없는 번호를 지어내도 그대로 쓰면 IndexError 가 난다."""
    _fake_llm("[99, 3, 3, -1, 1]")
    docs, info = _run(keep=2)
    assert docs[:2] == ["문서3", "문서1"], docs
    assert info["order"] == [3, 1]


# ── 실패해도 검색을 살린다 (fail-open) ───────────────────────────────────────

def test_LLM이_터져도_1차_순서로_나온다():
    _fake_llm("", raises=RuntimeError("LLM 게이트웨이 연결 실패"))
    docs, info = _run(keep=3)
    assert docs == ["문서0", "문서1", "문서2"], "실패했는데 문서를 잃었다"
    assert info["applied"] is False
    assert "RuntimeError" in info["reason"]


def test_LLM_설정이_없으면_그냥_지나간다():
    _no_llm()
    docs, info = _run(keep=3)
    assert docs == ["문서0", "문서1", "문서2"]
    assert info["applied"] is False and "설정" in info["reason"]


def test_출력을_못_읽어도_문서가_사라지지_않는다():
    """빈 목록을 그대로 쓰면 문서가 0개가 된다 — 검색이 죽은 것처럼 보인다."""
    for reply in ("잘 모르겠습니다", "", "[]"):
        _fake_llm(reply)
        docs, info = _run(keep=3)
        assert docs == ["문서0", "문서1", "문서2"], f"{reply!r} → {docs}"
        assert info["applied"] is False


def test_예외를_밖으로_내보내지_않는다():
    """여기서 예외가 나가면 툴 전체가 실패하고 Hermes 가 서버 장애로 센다."""
    for exc in (RuntimeError("x"), TimeoutError("느림"), ValueError("이상")):
        _fake_llm("", raises=exc)
        _run(keep=2)                       # 예외가 나오면 여기서 실패


# ── 언제 건너뛰는가 ──────────────────────────────────────────────────────────

def test_후보가_충분하지_않으면_건너뛴다():
    """5개 받아 5개를 다시 줄 세우는 것은 LLM 호출값을 못 한다."""
    called = []
    _fake_llm("[1, 0]")
    rr._llm = lambda: called.append(1) or None

    docs, info = _run(docs=["a", "b"], keep=3)
    assert docs == ["a", "b"]
    assert info["applied"] is False and "충분하지" in info["reason"]
    assert not called, "건너뛰어야 하는데 LLM 을 불렀다"


def test_끄는_스위치가_있다():
    """운영 서버는 셸이 없다 — 말썽이면 env 하나로 되돌릴 길이 있어야 한다."""
    os.environ["QAI_RAG_RERANK"] = "off"
    try:
        assert rr.enabled() is False
        _fake_llm("[9, 8]")
        docs, info = _run(keep=3)
        assert docs == ["문서0", "문서1", "문서2"], "껐는데 재정렬됐다"
        assert info["applied"] is False
        assert rr.overfetch_size(5) == 5, "껐는데도 과다 인출을 한다"
    finally:
        os.environ.pop("QAI_RAG_RERANK", None)


def test_기본은_켜짐():
    os.environ.pop("QAI_RAG_RERANK", None)
    assert rr.enabled() is True


# ── 과다 인출 ────────────────────────────────────────────────────────────────

def test_많이_가져와서_적게_준다():
    """재정렬은 후보가 많을수록 값어치가 있다 — 현업 권고 하한(20)을 넘겨야 한다."""
    assert rr.overfetch_size(5) >= 20, "후보가 너무 적다"
    assert rr.overfetch_size(5) >= 5
    # 무한정 늘리면 1차 검색과 프롬프트가 같이 무거워진다.
    assert rr.overfetch_size(100) <= rr.OVERFETCH_MAX


def test_판정용_조각은_잘라도_결과는_전문이다():
    """긴 문서 20개를 통째로 넣으면 프롬프트가 폭발한다. 판정은 앞부분으로 하되
    **고른 뒤에는 전문을 돌려줘야** 한다 — 자른 본문이 나가면 답이 얕아진다."""
    long_docs = [f"머리{i}" + "가" * 5000 for i in range(6)]
    _fake_llm("[4, 0]")
    docs, _ = _run(docs=long_docs, keep=2)
    assert docs[0] == long_docs[4] and len(docs[0]) > rr.SNIPPET_CHARS, \
        "결과가 잘린 조각으로 나갔다"


# ── 전용 리랭커 API 백엔드 ───────────────────────────────────────────────────
# 사내 API 의 모양을 우리가 볼 수 없다. 그래서 흔한 규격들을 다 받아 주는지
# 여기서 지킨다 — 하나로 못박으면 이름이 조금만 달라도 **조용히** 리랭킹이 꺼지고
# (1차 순서 그대로 나가는데 아무도 모른다) 그게 이 기능의 최악 실패다.

def _api_mode(url="https://internal/rerank"):
    os.environ["QAI_RAG_RERANK_URL"] = url


def _api_off():
    for k in ("QAI_RAG_RERANK_URL", "QAI_RAG_RERANK_BACKEND",
              "QAI_RAG_RERANK_DOC_KEY", "QAI_RAG_RERANK_MODEL"):
        os.environ.pop(k, None)


def _fake_api(payload, *, capture=None, raises=None):
    def _call(query, docs, keep):
        if capture is not None:
            capture.update(query=query, docs=docs, keep=keep)
        if raises:
            raise raises
        return payload
    rr._call_api = _call


def test_URL만_넣으면_API백엔드로_바뀐다():
    """갈아끼우기가 .env 한 줄이어야 한다 — 코드를 고치게 하면 안 옮긴다."""
    _api_off()
    assert rr.backend() == "llm"
    _api_mode()
    try:
        assert rr.backend() == "api"
    finally:
        _api_off()


def test_Cohere_형식_응답을_읽는다():
    _api_mode()
    try:
        _fake_api({"results": [{"index": 7, "relevance_score": 0.91},
                               {"index": 2, "relevance_score": 0.55}]})
        docs, info = _run(keep=2)
        assert docs == ["문서7", "문서2"], docs
        assert info["applied"] is True and info["backend"] == "api"
    finally:
        _api_off()


def test_TEI_형식_응답을_읽는다():
    _api_mode()
    try:
        _fake_api([{"index": 4, "score": 0.8}, {"index": 1, "score": 0.3}])
        docs, _ = _run(keep=2)
        assert docs == ["문서4", "문서1"], docs
    finally:
        _api_off()


def test_corpus_id_와_data_래핑도_읽는다():
    _api_mode()
    try:
        _fake_api({"data": [{"corpus_id": 5, "score": 0.9},
                            {"corpus_id": 0, "score": 0.2}]})
        docs, _ = _run(keep=2)
        assert docs == ["문서5", "문서0"], docs
    finally:
        _api_off()


def test_점수_배열만_와도_읽는다():
    """번호 없이 문서 순서대로 점수만 주는 API 도 있다."""
    _api_mode()
    try:
        _fake_api({"scores": [0.1, 0.9, 0.2, 0.05, 0.5, 0, 0, 0, 0, 0]})
        docs, _ = _run(keep=3)
        assert docs == ["문서1", "문서4", "문서2"], docs
    finally:
        _api_off()


def test_정렬_안_된_응답도_점수로_다시_세운다():
    """정렬을 보장하지 않는 API 가 있다. 순서를 그대로 믿으면 조용히 틀린다."""
    _api_mode()
    try:
        _fake_api({"results": [{"index": 0, "relevance_score": 0.1},
                               {"index": 6, "relevance_score": 0.95},
                               {"index": 3, "relevance_score": 0.4}]})
        docs, _ = _run(keep=3)
        assert docs == ["문서6", "문서3", "문서0"], docs
    finally:
        _api_off()


def test_API가_터져도_1차_순서로_나온다():
    _api_mode()
    try:
        _fake_api(None, raises=RuntimeError("리랭커 500"))
        docs, info = _run(keep=3)
        assert docs == ["문서0", "문서1", "문서2"], "실패했는데 문서를 잃었다"
        assert info["applied"] is False and "RuntimeError" in info["reason"]
    finally:
        _api_off()


def test_모르는_응답이면_1차_순서로_나온다():
    """규격이 안 맞아도 검색은 살아야 한다. 그리고 사유가 남아야 추적된다."""
    _api_mode()
    try:
        _fake_api({"아무거나": "모르는 모양"})
        docs, info = _run(keep=3)
        assert docs == ["문서0", "문서1", "문서2"]
        assert info["applied"] is False and "읽지 못함" in info["reason"]
    finally:
        _api_off()


def test_API에_판정용_조각만_보낸다():
    """긴 문서 전문을 20개 보내면 요청이 폭발한다. 판정은 조각으로 한다."""
    _api_mode()
    try:
        seen = {}
        _fake_api({"results": [{"index": 0, "score": 1}]}, capture=seen)
        long_docs = [f"머리{i}" + "가" * 5000 for i in range(6)]
        _run(docs=long_docs, keep=2)
        assert all(len(d) <= rr.SNIPPET_CHARS for d in seen["docs"]), \
            "전문을 그대로 보냈다"
        assert seen["keep"] == 2
    finally:
        _api_off()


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
