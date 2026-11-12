"""대화 삭제 — 주인 확인이 먼저, 피드백도 함께.

  · delete_thread 는 주인이 아니면 **아무것도 지우지 않는다** (예전엔 메시지를 먼저 지우고
    대화만 user_id 로 걸러, 남의 대화 id 로 부르면 404 를 받으면서도 메시지가 지워졌다)
  · 피드백 → 메시지 → 대화 순서다 — message_feedback.message_id 외래키 때문에 피드백이
    남은 대화는 메시지 삭제가 실패했다
  · 삭제 API 는 로그인·주인 확인 뒤에야 실행 중인 답변을 멈춘다

실제 DB 동작(외래키 강제 SQLite: 남의 요청은 0행 변경, 주인 요청은 피드백까지 0건, 예전
순서는 FOREIGN KEY constraint failed)은 따로 확인했다 — 이 환경에는 SQLAlchemy 가 없어
여기서는 순서만 본다.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _body(src: str, head: str) -> str:
    return src.split(head, 1)[1].split("\ndef ", 1)[0].split("\n@app.", 1)[0]


def test_delete_thread_checks_owner_before_deleting():
    body = _body((ROOT / "qai_store.py").read_text(encoding="utf-8"), "def delete_thread(")
    i_owner = body.index("SELECT id FROM chat_threads WHERE id = :tid AND user_id = :uid")
    i_return = body.index("return False")
    i_fb = body.index("DELETE FROM message_feedback")
    i_msg = body.index("DELETE FROM chat_messages")
    i_thr = body.index("DELETE FROM chat_threads")
    assert i_owner < i_return < i_fb < i_msg < i_thr, "주인 확인 → 피드백 → 메시지 → 대화 순서가 아니다"


def test_delete_thread_also_drops_skill_use_record():
    """대화를 지우면 '이 대화에서 마지막으로 쓴 스킬' 기록(thread_skill_use)도 같이 지운다."""
    body = _body((ROOT / "qai_store.py").read_text(encoding="utf-8"), "def delete_thread(")
    i_return = body.index("return False")
    i_use = body.index("DELETE FROM thread_skill_use WHERE thread_id = :tid AND user_id = :uid")
    assert i_return < i_use < body.index("DELETE FROM chat_threads"), "주인 확인 뒤, 대화와 같은 트랜잭션에서"


def test_endpoint_authorizes_before_cancelling():
    body = _body((ROOT / "app_server.py").read_text(encoding="utf-8"), "async def remove_thread(")
    assert body.index("current_user(") < body.index("thread_owned(") < body.index("_active_sessions.pop(")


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
