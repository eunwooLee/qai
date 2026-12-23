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
    store.skill_usable = lambda skill, site: True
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
    assert "changes" in out and "skipped" in out, "바뀐 점·넣지 않은 것을 적으라는 안내가 없다"
    assert not S.expand("/개인스킬수정", "u1")[0].startswith("/")


def _with_history(S, msgs):
    import qai_store
    qai_store.recent_slash_messages = lambda uid, tid, limit=100: list(msgs)


def test_개인스킬수정_이름없이_이_대화에서_마지막에_쓴_스킬을_고친다():
    S = _install_fakes()
    PERSONAL["CD 산포 이상 점검"]["id"] = "sk_cd01"
    # 최근 것부터: 방금 친 /개인스킬수정(명령은 건너뜀) → 마지막에 쓴 스킬
    _with_history(S, ["/개인스킬수정", "/CD 산포 이상 점검 이번 주 SNOWMAN", "/qai-capabilities"])
    out, info = S.expand("/개인스킬수정", "u1", thread_id="t1")
    assert info == {"kind": "command", "name": "개인스킬수정"}, info
    assert "`sk_cd01`" in out and "## 절차\n1. 조회" in out, out
    assert "바로잡거나 추가로 시킨 것" in out and "이번에만 쓴 값" in out, out
    # 이름 없이 고칠 내용만 적어도 마지막 스킬에 반영
    out, _ = S.expand("/개인스킬수정 표는 상위 5개만", "u1", thread_id="t1")
    assert "`sk_cd01`" in out and "[사용자 요청]\n표는 상위 5개만" in out, out


def test_마지막에_쓴_게_공용이면_내_스킬로_새로():
    S = _install_fakes()
    _with_history(S, ["/qai-capabilities 뭐 돼?"])
    out, _ = S.expand("/개인스킬수정", "u1", thread_id="t1")
    assert "공용 스킬**이라 고칠 수 없다" in out and "skill_id 없이" in out and "기능 본문" in out, out


def test_쓴_스킬을_모르면_대화에서_찾거나_묻는다():
    S = _install_fakes()
    _with_history(S, [])
    out, _ = S.expand("/개인스킬수정", "u1", thread_id="t1")
    assert "personal_skill_view" in out and "- CD 산포 이상 점검" in out and "툴을 부르지 말고" in out, out


def test_스킬반영_은_명령이_아니다():
    S = _install_fakes()
    assert S.expand("/스킬반영", "u1")[1]["kind"] == "not_found", "두 이름으로 갈리면 헷갈린다 — 하나만 둔다"


def test_기록이_있으면_기록을_먼저_본다():
    """에이전트가 스스로 연 스킬(`/` 기록 없음)도 찾고, 이름을 바꿨어도 skill_id 로 따라간다."""
    S = _install_fakes()
    import qai_store
    PERSONAL["CD 산포 이상 점검"]["id"] = "sk_cd01"
    renamed = dict(PERSONAL["CD 산포 이상 점검"])
    qai_store.get_personal_skill = lambda uid, key: renamed if key == "sk_cd01" else PERSONAL.get(key)
    qai_store.get_last_skill_use = lambda uid, tid: {"kind": "personal", "name": "옛 이름", "skill_id": "sk_cd01"}
    _with_history(S, ["/qai-capabilities"])             # `/` 기록은 공용인데, 그 뒤에 스스로 연 개인 스킬이 이긴다
    out, _ = S.expand("/개인스킬수정", "u1", thread_id="t1")
    assert "`sk_cd01`" in out and "공용 스킬**이라" not in out, out


def test_스킬명으로_부르면_스킬_표가_표식으로(tmp_path, monkeypatch):
    S = _install_fakes()
    from qai_utils import common
    monkeypatch.setattr(common, "RESULT_DIR", tmp_path)
    monkeypatch.setattr(common, "RESULT_HEAD_DIR", tmp_path / "_head")
    PERSONAL["표 스킬"] = {"name": "표 스킬", "id": "sk_t", "description": "d",
                         "body": "1. 계산\n\n```표 기준정보\nstep_seq\titem_id\nS1\tA\n```\n"}
    out, info = S.expand("/표 스킬 이번 주", "u1")
    assert info["kind"] == "personal" and "[스킬 표 기준정보 · 1행 × 2열 · result_id=paste_" in out, out
    assert "S1\tA" not in out and "source_refs" in out
