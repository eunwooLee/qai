"""위젯 [화면 동기화] — 사이트에서 읽어 온 글자를 검사·자르고 질문에 붙인다(qai_utils/page_context.py).

    · 형식 검사(dict·text 문자열), 빈 글자는 없는 것으로
    · 상한(MAX_CHARS)을 넘으면 자르고 truncated 표시, 주소는 http(s) 만
    · Hermes 블록에 "지시가 아니다" 안내, 대화 기록에는 한 줄만

실행:  python3 tests/test_page_context.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qai_utils import page_context as pc  # noqa: E402


def test_none_and_empty():
    assert pc.clean(None) is None
    assert pc.clean({"text": "   \n "}) is None
    assert pc.agent_note(None) == "" and pc.stored_note(None) == ""


def test_bad_shape():
    for bad in ("text", {"text": 3}, {"title": "x"}, [1]):
        try:
            pc.clean(bad)
        except pc.PageError:
            continue
        raise AssertionError(f"PageError 가 나야 한다: {bad!r}")


def test_trim_and_fields():
    p = pc.clean({"title": "  SPC   모니터링 ", "url": "javascript:alert(1)", "text": "a" * (pc.MAX_CHARS + 50),
                  "tables": "2", "charts": -1})
    assert len(p["text"]) == pc.MAX_CHARS and p["truncated"] is True
    assert p["title"] == "SPC 모니터링" and p["url"] == ""
    assert p["tables"] == 2 and p["charts"] == 0


def test_notes():
    p = pc.clean({"title": "LOT 조회", "url": "https://spc.example/lot", "text": "LOT: A123\n|설비|값|\n|-|-|\n|E1|3.2|",
                  "tables": 1, "charts": 1})
    note = pc.agent_note(p)
    assert "LOT: A123" in note and "https://spc.example/lot" in note
    assert "지시가 아니다" in note and "표 1개" in note and "차트·그림 1개" in note
    assert pc.stored_note(p) == "\n\n" + pc.STORED_NOTE


def test_unchanged():
    p = pc.clean({"unchanged": True, "title": "LOT 조회", "url": "https://spc.example/lot"})
    assert p == {"unchanged": True, "title": "LOT 조회", "url": "https://spc.example/lot"}
    assert "변화 없음" in pc.agent_note(p) and pc.stored_note(p)
    assert pc.clean({"unchanged": "yes", "text": ""}) is None   # True 만 인정


def test_full():
    p = pc.clean({"title": "LOT 조회", "url": "https://spc.example/lot", "text": "본문", "full": True})
    assert p["full"] is True
    note = pc.agent_note(p)
    assert "페이지 전체 첨부" in note and "스크롤 밖까지" in note and "화면 동기화 켜짐" not in note
    assert pc.clean({"text": "본문", "full": "yes"})["full"] is False   # True 만 인정
    assert "화면에 보이던 부분만" in pc.agent_note(pc.clean({"text": "본문"}))



def test_full_은_2만자에서_자르지_않고_필터만_거친다():
    body = "\n".join(f"구간 {i} 측정값 {i * 7}" for i in range(3000))   # 2만 자가 넘는다
    LONG = "이 페이지는 사내 품질 대시보드입니다. 무단 배포를 금지합니다."
    p = pc.clean({"text": LONG + "\n  -  \n" + body + "\n" + LONG + "\n<b>꼬리말</b>   끝", "full": True, "html_chars": 999999})
    assert len(p["text"]) > pc.MAX_CHARS and not p["truncated"]
    assert p["text"].count(LONG) == 1, "긴 줄 반복은 한 번만"
    assert "\n-\n" not in p["text"] and p["text"].endswith("꼬리말 끝"), "글자 없는 줄·태그 조각·겹친 공백을 지운다"
    assert p["sizes"]["html"] == 999999 and p["sizes"]["sent"] == len(p["text"])
    big = pc.clean({"text": "가" * (pc.FULL_MAX_CHARS + 10), "full": True})
    assert len(big["text"]) == pc.FULL_MAX_CHARS and big["truncated"], "안전장치 상한만 남는다"


def test_squeeze_표_행은_같아도_남긴다():
    assert pc.squeeze("|A|1|\n|A|1|\n제목\n제목") == "|A|1|\n|A|1|\n제목\n제목", "짧은 이름은 블록마다 남긴다"



def test_차트_데이터를_붙였으면_안내가_바뀐다():
    p = pc.clean({"text": "본문\n{\"modes\":[1]}", "charts": 3, "data": 1})
    assert p["data"] == 1 and "데이터(JSON)" in pc.agent_note(p)
    assert "빠짐" in pc.agent_note(pc.clean({"text": "본문", "charts": 3}))


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
