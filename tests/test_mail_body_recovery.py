"""메일 본문을 "가끔 못 찾던" 문제 — 있는 본문은 되찾고, 없으면 이유를 말하는가.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
메일을 요청하면 가끔 본문을 못 찾아 한 바퀴를 더 돌았다. 너무 드물어서 로그로
잡지 못했으므로, 코드로 보이는 실패 지점 셋을 모두 막고 각 지점에 로그를 남겼다:

  ① body_id 를 잘못 넘김(옮겨 적다 틀림·파일명을 넘김)
     → 예전엔 "다시 만들라" 뿐이라 있는 본문을 두고 다시 만들었다
  ② HTML 을 QAI_OUTPUT_DIR 밖에 저장 → 수거 0건인데 아무 말이 없었다
  ③ 출력 폴더가 없음 → 템플릿이 조용히 아무것도 안 썼다

여기서 확인하는 것
    · 이 대화의 본문으로만 잇는가               ← 남의 대화 본문을 잡으면 안 된다
    · 제목·파일명·경로로 넘겨도 잇는가
    · 최근 본문이 하나뿐일 때만 알아서 잇는가   ← 어제 것을 잡으면 엉뚱한 메일이 된다
    · 여럿이면 잇지 않고 후보를 최신순으로 주는가
    · 이었으면 모델에게 알리고 로그를 남기는가  ← 드문 문제라 그 한 줄이 유일한 단서다
    · ②·③ 에서 조용히 넘기지 않는가
    · 이상한 값에도 예외를 안 내는가

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_mail_body_recovery.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import types
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils import exec_handoff, exec_output  # noqa: E402
from qai_utils import mail_store as ms  # noqa: E402

THREAD = "thread-abc"
OTHER = "thread-zzz"
PLUGIN = REPO_ROOT / ".hermes" / "plugins" / "qai-data-reference" / "__init__.py"


class _Store:
    """본문·대기 폴더를 임시 폴더로 갈아 끼운다 — 운영 폴더를 건드리지 않는다."""

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qai_mailbody_test_"))
        self.saved = (ms.BODY_DIR, ms.PENDING_DIR)
        ms.BODY_DIR = self.tmp / "qai_mailbody"
        ms.PENDING_DIR = self.tmp / "qai_mailpending"
        ms.BODY_DIR.mkdir(parents=True)
        return self

    def __exit__(self, *exc):
        ms.BODY_DIR, ms.PENDING_DIR = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, minutes_ago: float, *, thread=THREAD, title="메일본문", tag="a") -> str:
        """시각을 정해 본문을 만든다(save_body 는 지금 시각만 쓰므로 직접 쓴다)."""
        when = datetime.now(ms.KST) - timedelta(minutes=minutes_ago)
        body_id = f"mailbody_{when:%Y%m%d_%H%M%S}_{(tag * 12)[:12]}"
        (ms.BODY_DIR / f"{body_id}.html").write_text(f"<p>{title}</p>", encoding="utf-8")
        (ms.BODY_DIR / f"{body_id}.meta.json").write_text(
            json.dumps({"title": title, "thread_id": thread}, ensure_ascii=False),
            encoding="utf-8")
        return body_id


# ── mail_store ───────────────────────────────────────────────────────────────

def test_save_body_records_thread():
    with _Store():
        saved = ms.save_body("<p>x</p>", title="요약", thread_id=THREAD)
        meta = json.loads((ms.BODY_DIR / f"{saved['body_id']}.meta.json").read_text(encoding="utf-8"))
        assert meta == {"title": "요약", "thread_id": THREAD}, meta


def test_exact_id_wins():
    with _Store() as s:
        a = s.put(1, tag="a")
        s.put(2, tag="b")
        assert ms.resolve_body_id(a, THREAD)[:2] == (a, "exact")


def test_filename_title_or_path_resolves():
    with _Store() as s:
        target = s.put(3, title="주간_품질요약", tag="a")
        s.put(1, title="다른본문", tag="b")
        for given in ("주간_품질요약", "주간_품질요약.html", "/output/주간_품질요약.html",
                      "C:\\out\\주간_품질요약.HTML"):
            got, how, _ = ms.resolve_body_id(given, THREAD)
            assert (got, how) == (target, "title"), f"{given!r} → {got} ({how})"


def test_single_fresh_body_resolves_mangled_id():
    with _Store() as s:
        real = s.put(2, tag="c")
        mangled = real[:-3] + "zzz"
        got, how, _ = ms.resolve_body_id(mangled, THREAD)
        assert (got, how) == (real, "only"), f"하나뿐인 최근 본문을 못 이었다: {got} ({how})"


def test_two_fresh_bodies_are_listed_not_guessed():
    with _Store() as s:
        older = s.put(5, title="초안", tag="a")
        newer = s.put(1, title="수정본", tag="b")
        got, how, cands = ms.resolve_body_id("mailbody_틀린값", THREAD)
        assert got is None and how == "ambiguous", f"여럿인데 하나를 찍었다: {got} ({how})"
        assert [c["body_id"] for c in cands] == [newer, older], "후보가 최신순이 아니다"
        assert cands[0]["title"] == "수정본" and cands[0]["age_min"] <= 2


def test_other_threads_bodies_are_never_used():
    with _Store() as s:
        s.put(1, thread=OTHER, tag="a")
        got, how, cands = ms.resolve_body_id("아무거나", THREAD)
        assert (got, how, cands) == (None, "none", []), "남의 대화 본문을 잡았다"


def test_stale_lone_body_is_listed_but_not_auto_picked():
    """어제(혹은 한참 전) 만든 본문 하나를 오늘 실패한 요청에 붙이면 엉뚱한 메일이 된다."""
    with _Store() as s:
        old = s.put(ms.ONLY_WINDOW_MIN + 10, tag="a")
        got, how, cands = ms.resolve_body_id("틀린값", THREAD)
        assert got is None, f"오래된 본문을 알아서 이었다: {got} ({how})"
        assert [c["body_id"] for c in cands] == [old], "후보로도 안 보여 줬다"


def test_bodies_older_than_window_are_ignored():
    with _Store() as s:
        s.put(ms.CANDIDATE_WINDOW_HOURS * 60 + 5, tag="a")
        assert ms.recent_bodies(THREAD) == []


def test_weird_input_never_raises():
    with _Store() as s:
        s.put(1, tag="a")
        for given in ("", "../../etc/passwd", "a" * 500, "본문", None):
            ms.resolve_body_id(given, THREAD)      # 예외가 나면 그 자체로 실패
        assert ms.resolve_body_id("x", "")[1] == "none"


# ── qai_prepare_mail ─────────────────────────────────────────────────────────

def _prepare(body_id: str):
    from mcp_server.tools.common import prepare_mail as pm

    stub = types.ModuleType("qai_store")
    stub.get_thread_owner = lambda tid: {"user_id": "u-1", "loginid": "eunwooo.lee"}
    sys.modules["qai_store"] = stub
    posted: list = []

    async def fake_post(thread_id, artifact_id, artifact):
        posted.append(artifact)

    pm.post_artifact = fake_post
    args = pm.PrepareMailArgs(subject="8월 부적합", body_id=body_id,
                              attachments=[], doc_secu_type="PERSONAL")
    buf = io.StringIO()
    with redirect_stdout(buf):
        out = asyncio.run(pm.prepare_mail_mcp(args, f"{THREAD}+REF_x"))
    return json.loads(out), posted, buf.getvalue()


def test_prepare_mail_reconnects_and_says_so():
    with _Store() as s:
        real = s.put(1, title="8월요약", tag="d")
        res, posted, log = _prepare("메일본문.html")
        assert res.get("status") == "pending", f"이을 수 있는데 실패했다: {res}"
        assert real in res.get("body_note", ""), f"이었다는 사실을 모델에게 안 알렸다: {res}"
        assert posted and posted[0]["mail"]["body_id"] == real, "카드가 실제 본문을 안 가리킨다"
        assert ms.load_pending(res["pending_id"])["body_id"] == real, "대기 건이 엉뚱한 id 를 들고 있다"
        assert "[qai-mail] body_id 보정" in log, f"로그가 없다: {log!r}"


def test_prepare_mail_lists_candidates_instead_of_regenerating():
    with _Store() as s:
        s.put(4, title="초안", tag="a")
        newer = s.put(1, title="수정본", tag="b")
        res, posted, log = _prepare("mailbody_엉뚱함")
        assert "error" in res and not posted
        assert res.get("candidates", [None])[0] == newer, f"후보를 최신순으로 안 줬다: {res}"
        assert "다시 만들 필요는 없습니다" in res.get("retry", ""), "다시 만들라고 하고 있다"
        assert "[qai-mail] body_id 를 못 찾음" in log


def test_exact_id_still_works_without_note():
    with _Store():
        saved = ms.save_body("<p>정상</p>", title="정상", thread_id=THREAD)
        res, _, log = _prepare(saved["body_id"])
        assert res.get("status") == "pending" and "body_note" not in res, res
        assert "[qai-mail]" not in log, "정상 경로에서 로그를 찍었다"


# ── 수거(플러그인) ───────────────────────────────────────────────────────────

def _plugin():
    spec = importlib.util.spec_from_file_location("_qai_ref_plugin_mail", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)          # type: ignore[union-attr]
    module._post_artifact_background = lambda t, a, art: True
    return module


def _transform(code: str, *, out: Path | None, task: str):
    plugin = _plugin()
    exec_handoff.clear()
    if out is not None:
        exec_handoff.set_output_dir(task, str(out), session_id=THREAD,
                                    reference_id=f"{THREAD}+REF_x")
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            res = plugin.on_transform_tool_result("execute_code", "실행 완료", {"code": code}, task)
    finally:
        exec_handoff.clear()
    return res, buf.getvalue()


def test_html_written_elsewhere_is_reported():
    out = exec_output.make_output_dir("MAIL_ELSEWHERE")
    try:
        res, log = _transform("open('/work/메일본문.html','w').write(doc)", out=out,
                              task="MAIL_ELSEWHERE")
        assert res and "수거된 파일이 없습니다" in res and "QAI_OUTPUT_DIR" in res, res
        assert "/output 수거 0건" in log, f"로그가 없다: {log!r}"
    finally:
        exec_output.discard(out)


def test_non_html_code_with_nothing_exported_stays_quiet():
    out = exec_output.make_output_dir("MAIL_QUIET")
    try:
        res, log = _transform("print(1 + 1)", out=out, task="MAIL_QUIET")
        assert res is None and log == "", f"할 말이 없는데 끼어들었다: {res!r} {log!r}"
    finally:
        exec_output.discard(out)


def test_missing_output_dir_is_reported_for_html_code():
    res, log = _transform("open(os.path.join(out,'메일본문.html'),'w')", out=None,
                          task="MAIL_NODIR")
    assert res and "출력 폴더(QAI_OUTPUT_DIR)가 준비되지 않아" in res, res
    assert "출력 폴더가 없다" in log


def test_collected_body_carries_thread_id():
    with _Store():
        out = exec_output.make_output_dir("MAIL_OK")
        try:
            (out / "메일본문.html").write_text("<p>본문</p>", encoding="utf-8")
            res, _ = _transform("...메일본문.html...", out=out, task="MAIL_OK")
            assert res and "body_id=mailbody_" in res, res
            body_id = res.split("body_id=")[1].split()[0]
            meta = json.loads((ms.BODY_DIR / f"{body_id}.meta.json").read_text(encoding="utf-8"))
            assert meta.get("thread_id") == THREAD, f"대화 id 가 안 적혔다: {meta}"
        finally:
            exec_output.discard(out)


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:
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
