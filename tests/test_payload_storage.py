"""답변 payload 를 DB 에 저장할 때 — 본문 HTML 을 빼고, 한글을 이스케이프하지 않는다.

이 테스트가 지키는 것
───────────────────────────────────────────────────────────────────────────────
레포트·메일 본문(각 최대 2MB)이 payload 에 통째로 실려 INSERT 하나가 MySQL
max_allowed_packet 을 넘었다. 서버는 오류 대신 연결을 끊고("MySQL server has gone
away / Broken pipe"), 재시도해도 같은 크기라 또 끊겨 **답변이 저장되지 않았다.**

  · 저장용 payload 에는 body_id 가 있는 본문이 빠진다(파일에 이미 있다)
  · body_id 가 없는 본문은 그대로 둔다 — 빼면 되찾을 길이 없다
  · 원본 payload 는 고치지 않는다
  · 한글은 \\uXXXX 가 아니라 그대로 — 크기가 절반 가까이 준다
  · 깨진 유니코드(짝 없는 서로게이트)면 예전 방식으로 — 저장 자체가 실패하지 않게
  · 화면은 본문이 없으면 body_id 로 불러온다(App.jsx)
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# qai_store 는 sqlalchemy·DB 연결을 import 한다. 여기서 쓰는 함수는 DB 를 안 건드리므로
# 없으면 껍데기만 넣는다(이 환경에는 sqlalchemy 가 없다).
for _name, _attrs in (("sqlalchemy", {"text": lambda s: s}),
                      ("db_connect", {"get_engine_eve": lambda: None})):
    if _name not in sys.modules:
        try:
            __import__(_name)
        except Exception:                                         # noqa: BLE001
            _m = types.ModuleType(_name)
            for _k, _v in _attrs.items():
                setattr(_m, _k, _v)
            sys.modules[_name] = _m

import qai_store  # noqa: E402
from qai_utils import mail_store  # noqa: E402

BIG = "<div>품질 레포트 본문</div>" * 20000


def _payload():
    return {
        "status": {"label": "Q:AI", "detail": "데이터 응답", "model": "m"},
        "insights": ["결론입니다"],
        "artifacts": [
            {"id": "a1", "result_id": "r1", "summary": "표"},
            {"id": "a2", "html": [
                {"title": "레포트", "html": BIG, "bytes": len(BIG.encode()), "body_id": "mailbody_x"},
                {"title": "저장 실패한 본문", "html": "<p>남아야 함</p>", "bytes": 10},
            ]},
            {"id": "mail::p1", "mail": {"pending_id": "p1", "body_id": "mailbody_x",
                                        "subject": "제목", "body_html": BIG}},
        ],
    }


def test_bodies_with_id_are_dropped():
    slim = qai_store.slim_payload_for_storage(_payload())
    docs = slim["artifacts"][1]["html"]
    assert "html" not in docs[0], "body_id 가 있는 본문이 그대로 저장된다"
    assert docs[0]["body_id"] == "mailbody_x" and docs[0]["title"] == "레포트"
    assert docs[0]["bytes"] == len(BIG.encode()), "크기 표시는 남아야 한다"
    mail = slim["artifacts"][2]["mail"]
    assert "body_html" not in mail and mail["body_id"] == "mailbody_x"
    assert mail["subject"] == "제목"


def test_body_without_id_is_kept():
    slim = qai_store.slim_payload_for_storage(_payload())
    assert slim["artifacts"][1]["html"][1]["html"] == "<p>남아야 함</p>"


def test_original_payload_is_untouched():
    p = _payload()
    qai_store.slim_payload_for_storage(p)
    assert p["artifacts"][1]["html"][0]["html"] == BIG
    assert p["artifacts"][2]["mail"]["body_html"] == BIG


def test_payload_without_artifacts_passes_through():
    for p in (None, {}, {"status": {}}, {"artifacts": "이상한 값"}):
        assert qai_store.slim_payload_for_storage(p) == p


def test_stored_size_is_small():
    full = json.dumps(_payload(), ensure_ascii=True)
    stored = qai_store._dump_payload(qai_store.slim_payload_for_storage(_payload()))
    assert len(stored.encode()) < 10_000, f"저장 크기가 크다: {len(stored.encode())}B"
    assert len(full.encode()) > 1_000_000


def test_korean_is_not_escaped_and_round_trips():
    s = qai_store._dump_payload({"insights": ["불량률 결론"]})
    assert "불량률" in s and "\\u" not in s
    assert json.loads(s) == {"insights": ["불량률 결론"]}


def test_lone_surrogate_falls_back_to_ascii():
    s = qai_store._dump_payload({"x": "깨진\ud800조각"})
    s.encode("utf-8")                       # 예외 없이 DB 로 보낼 수 있어야 한다
    assert json.loads(s) == {"x": "깨진\ud800조각"}


def test_body_thread_reads_meta():
    saved = mail_store.save_body("<p>x</p>", title="t", thread_id="thread-1")
    try:
        assert mail_store.body_thread(saved["body_id"]) == "thread-1"
        bare = mail_store.save_body("<p>y</p>")
        try:
            assert mail_store.body_thread(bare["body_id"]) == ""
        finally:
            (mail_store.BODY_DIR / f"{bare['body_id']}.html").unlink(missing_ok=True)
    finally:
        for suf in (".html", ".meta.json"):
            (mail_store.BODY_DIR / f"{saved['body_id']}{suf}").unlink(missing_ok=True)


def test_screen_loads_body_by_id():
    """화면이 본문을 payload 에서만 읽으면 새로고침 뒤 빈 카드가 된다."""
    src = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "/api/body/" in src, "본문을 body_id 로 불러오는 경로가 없다"
    assert "withSandboxShim(mail.body_html)" not in src, "메일 카드가 저장 payload 의 본문에만 기댄다"
    assert "withSandboxShim(doc?.html)" not in src.split("function HtmlPreviewModal")[0], \
        "레포트 카드가 저장 payload 의 본문에만 기댄다"
    server = (ROOT / "app_server.py").read_text(encoding="utf-8")
    assert '@app.get("/api/body/{body_id}")' in server


def test_tabs_with_result_id_are_dropped():
    """LOT·CPK 등은 카드에 result_id 와 표 전체를 함께 싣는다 — 실측 7MB 로 저장이 끊겼다."""
    big_rows = [{"lot": f"L{i}", "memo": "<p>셀 안의 HTML</p>" * 50} for i in range(3000)]
    p = {"artifacts": [{"id": "a", "result_id": "r1", "tabs": [{"title": "t", "rows": big_rows}]}]}
    slim = qai_store.slim_payload_for_storage(p)
    assert "tabs" not in slim["artifacts"][0], "result_id 가 있는데 표를 그대로 저장한다"
    assert slim["artifacts"][0]["result_id"] == "r1"
    assert "tabs" in p["artifacts"][0], "원본 payload 를 고쳤다"


def test_tabs_without_result_id_are_capped_not_dropped():
    rows = [{"x": i} for i in range(1000)]
    p = {"artifacts": [{"id": "a", "tabs": [{"title": "t", "rows": rows}]}]}
    tab = qai_store.slim_payload_for_storage(p)["artifacts"][0]["tabs"][0]
    assert len(tab["rows"]) == qai_store.STORE_TAB_ROWS and tab["total_rows"] == 1000
    assert tab["truncated"] is True


def test_oversized_payload_still_saves_under_limit():
    """무엇이 커지든 상한 아래로 줄여 저장한다 — 버려도 답변은 남는 쪽이 낫다."""
    huge = "가" * 3_000_000
    p = {"status": {"label": "Q:AI"}, "insights": ["결론"],
         "reasoning": [huge],
         "artifacts": [{"id": "a", "tabs": [{"title": "t", "rows": [{"v": huge}]}]},
                       {"id": "b", "html": [{"title": "r", "html": huge}]}]}
    out = qai_store._fit_payload(qai_store.slim_payload_for_storage(p))
    assert len(out.encode()) <= qai_store.PAYLOAD_MAX_BYTES, f"상한을 넘었다: {len(out.encode())}"
    back = json.loads(out)
    assert back["insights"] == ["결론"] and back["status"]["label"] == "Q:AI", "답변·상태를 잃었다"
    assert [a["id"] for a in back["artifacts"]] == ["a", "b"], "카드 손잡이를 잃었다"


def test_small_payload_is_untouched_by_size_guard():
    p = {"status": {"label": "Q:AI"}, "insights": ["결론"], "reasoning": ["짧은 추론"]}
    assert json.loads(qai_store._fit_payload(p)) == p


def test_huge_answer_drops_insights_copy():
    """답변 자체가 상한을 넘으면 insights 사본을 뺀다 — 답변은 content 컬럼에 있다."""
    p = {"status": {"label": "Q:AI"}, "insights": ["가" * 1_000_000]}
    back = json.loads(qai_store._fit_payload(p))
    assert "insights" not in back and back["status"]["label"] == "Q:AI"
    assert back["insights_in_content"] is True, "화면이 content 에서 답변을 꺼낼 표시가 없다"
    src = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "payload.insights_in_content" in src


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
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
