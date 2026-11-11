"""입력창 `/` 명령 — qai_utils/slash_skills.py · qai_store.check_reserved_name.

    · `/스킬명 질문` → 본문이 붙고, 질문은 [사용자 요청] 으로 남는다(개인 우선, 가장 긴 이름)
    · 띄어쓰기가 든 한글 이름도 맞는다 — 짧은 이름보다 긴 이름이 이긴다
    · `/개인스킬생성` → personal_skill_propose 지시(`/스킬만들기` 는 명령이 아니다)
    · `/첨부메일발송` → qai-html-report 본문을 붙여 qai_prepare_mail 까지 가라는 지시
    · 없는 이름 → 안내 + 원문 / `/` 로 안 시작하면 그대로 / 풀어 쓴 메시지는 `/` 로 시작하지 않는다
    · 개인 스킬 이름이 공용 스킬·명령과 같거나 '/' 로 시작하면 거절

실행:  python3 tests/test_slash_skills.py
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PERSONAL = {
    "CD 산포": {"name": "CD 산포", "description": "짧은 이름", "body": "짧은 본문"},
    "CD 산포 이상 점검": {"name": "CD 산포 이상 점검", "description": "CD 산포 점검", "body": "## 절차\n1. 조회"},
    "qai-html-report": {"name": "qai-html-report", "description": "개인판", "body": "개인 본문"},
}
PUBLIC = {
    "qai-html-report": {"name": "qai-html-report", "description": "공용판", "body": "공용 본문"},
    "qai-capabilities": {"name": "qai-capabilities", "description": "기능 안내", "body": "기능 본문"},
}
PUBLIC["qai-html-report"]["body"] = "메일 HTML 규칙 본문"


def _install_fakes():
    store = types.ModuleType("qai_store")
    store.list_personal_skills = lambda uid: [{"name": k} for k in PERSONAL]
    store.get_personal_skill = lambda uid, key: PERSONAL.get(key)
    sys.modules["qai_store"] = store
    sb = types.ModuleType("qai_utils.skillbook")
    sb.list_public_skills = lambda: [{"name": k, "description": v["description"], "category": ""} for k, v in PUBLIC.items()]
    sb.get_public_skill = lambda name: PUBLIC.get(name)
    sys.modules["qai_utils.skillbook"] = sb
    import qai_utils
    qai_utils.skillbook = sb
    sys.modules.pop("qai_utils.slash_skills", None)
    from qai_utils import slash_skills
    return slash_skills


def test_스킬_본문을_붙이고_질문은_따로():
    S = _install_fakes()
    out, info = S.expand("/CD 산포 이상 점검 이번 주 SNOWMAN", "u1")
    assert info == {"kind": "personal", "name": "CD 산포 이상 점검"}, info
    assert out.startswith(S.MARK_SKILL) and "## 절차" in out and "[사용자 요청]\n이번 주 SNOWMAN" in out, out
    out, info = S.expand("/CD 산포 그냥 질문", "u1")
    assert info["name"] == "CD 산포" and "짧은 본문" in out, "짧은 이름이 안 맞았다"


def test_개인이_공용보다_먼저_공용도_찾는다():
    S = _install_fakes()
    out, info = S.expand("/qai-html-report", "u1")
    assert info["kind"] == "personal" and "개인 본문" in out
    out, info = S.expand("/qai-capabilities 뭘 할 수 있어?", "u1")
    assert info == {"kind": "public", "name": "qai-capabilities"} and "기능 본문" in out, info
    assert "따로 적은 요청 없음" in S.expand("/qai-capabilities", "u1")[0]


def test_명령과_없는_이름():
    S = _install_fakes()
    for cmd in ("/개인스킬생성", "/개인스킬생성 주간 CPK 정리로"):
        out, info = S.expand(cmd, "u1")
        assert info["kind"] == "command" and "personal_skill_propose" in out, (cmd, out)
    assert "주간 CPK 정리로" in S.expand("/개인스킬생성 주간 CPK 정리로", "u1")[0]
    assert S.expand("/스킬만들기", "u1")[1]["kind"] == "not_found", "없앤 명령이 아직 산다"
    out, info = S.expand("/첨부메일발송 제목은 8월 부적합", "u1")
    assert info == {"kind": "command", "name": "첨부메일발송"}, info
    assert "qai_prepare_mail" in out and "메일 HTML 규칙 본문" in out and "제목은 8월 부적합" in out, out
    out, info = S.expand("/없는스킬 질문", "u1")
    assert info == {"kind": "not_found", "name": "없는스킬"} and "/없는스킬 질문" in out, out
    assert S.expand("평범한 질문 /경로", "u1") == ("평범한 질문 /경로", None)
    for text in ("/CD 산포", "/개인스킬생성", "/없는것"):
        assert not S.expand(text, "u1")[0].startswith("/"), "Hermes 로 / 로 시작하는 메시지가 간다"


def test_이름이_공용이나_명령과_겹치면_거절():
    _install_fakes()
    sys.modules.pop("qai_store", None)
    sys.modules.setdefault("db_connect", types.SimpleNamespace(get_engine_eve=lambda: None))
    try:
        import qai_store
    except Exception as e:                                        # pragma: no cover — 의존성 없음
        print(f"  skip  qai_store import 불가: {e!r}")
        return
    for bad in ("qai-capabilities", "QAI-HTML-REPORT", "개인스킬생성", "개인스킬수정", "첨부메일발송", "/주간"):
        try:
            qai_store.check_reserved_name(bad)
        except qai_store.SkillValidationError:
            pass
        else:
            raise AssertionError(f"'{bad}' 를 받아들였다")
    qai_store.check_reserved_name("주간 CPK 정리")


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


def test_개인스킬수정_은_그_스킬_본문과_id_를_붙인다():
    S = _install_fakes()
    PERSONAL["CD 산포 이상 점검"]["id"] = "sk_cd01"
    out, info = S.expand("/개인스킬수정 CD 산포 이상 점검 설비별 비교 단계 추가", "u1")
    assert info == {"kind": "command", "name": "개인스킬수정"}, info
    assert "personal_skill_propose" in out and "`sk_cd01`" in out, out
    assert "## 절차\n1. 조회" in out and "[사용자 요청]\n설비별 비교 단계 추가" in out, out
    # 고칠 내용이 없으면 툴을 부르지 말고 묻는다
    out, _ = S.expand("/개인스킬수정 CD 산포 이상 점검", "u1")
    assert "툴을 부르지 말고" in out and "## 절차" in out
    # 이름이 안 맞으면 목록을 주고 되묻는다
    out, info = S.expand("/개인스킬수정 없는스킬 뭔가", "u1")
    assert info["name"] == "개인스킬수정" and "- CD 산포 이상 점검" in out and "툴을 부르지 말고" in out
    assert not S.expand("/개인스킬수정", "u1")[0].startswith("/")
