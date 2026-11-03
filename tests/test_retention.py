"""결과 보관기간 — 지울 것만 지우고, 지웠으면 말하는가.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
qai_result 를 지우는 코드가 레포 전체에서 한 군데뿐이었다(사용자가 메시지를 직접
지울 때). TTL 도 용량 상한도 없어서 무한히 쌓인다 — 실측 최대 파일이 0.57GB 다.
execute_code 의 /output 수거가 붙으면서 쌓이는 통로가 하나 더 늘었다.

여기서 확인하는 것
    · 기간이 지난 것만 지우는가            ← 최근 것을 지우면 방금 조회한 표가 깨진다
    · 메타(qai_reference)를 결과보다 **먼저** 지우는가
      → 반대로 하면 "후보는 있는데 파일이 없다" 가 된다(포인터가 붕 뜬다)
    · 끌 수 있는가(QAI_RETENTION_DAYS=0)   ← 사용자 데이터를 지우는 기능이다
    · 심볼릭 링크를 따라가지 않는가        ← 지우는 쪽은 되돌릴 수가 없다
    · 어떤 상황에도 예외를 안 내는가       ← 청소가 서비스를 죽이면 안 된다
    · 지웠으면 로그를 남기는가             ← 조용히 지우면 원인을 못 찾는다

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_retention.py
"""

from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils import retention  # noqa: E402

DAY = 86400.0


class _Roots:
    """qai_reference / qai_result 를 임시 폴더로 갈아 끼운다.

    ⚠️ 진짜 폴더를 대상으로 시험하면 **운영 결과를 지운다.** 이 테스트만은
       절대로 레포의 실제 폴더를 건드리면 안 된다.
    """

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qai_retention_test_"))
        self.reference = self.tmp / "qai_reference"
        self.result = self.tmp / "qai_result"
        for d in (self.reference, self.result, self.reference / "sessions"):
            d.mkdir(parents=True, exist_ok=True)
        self._saved = retention.targets
        retention.targets = lambda: [self.reference, self.result]
        return self

    def __exit__(self, *exc):
        retention.targets = self._saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def age(self, path: Path, days: float) -> Path:
        when = time.time() - days * DAY
        os.utime(path, (when, when))
        return path

    def make(self, root: Path, name: str, days: float, body: str = "{}") -> Path:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return self.age(path, days)


class _Env:
    def __init__(self, **env):
        self.env = env
        self.saved: dict[str, str | None] = {}

    def __enter__(self):
        for key, value in self.env.items():
            self.saved[key] = os.environ.get(key)
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *exc):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# ── 무엇을 지우고 무엇을 남기나 ─────────────────────────────────────────────
def test_old_results_go_recent_ones_stay():
    with _Roots() as roots:
        old = roots.make(roots.result, "tool_old.json", days=8)
        fresh = roots.make(roots.result, "tool_fresh.json", days=6)

        report = retention.sweep(days=7)

        assert not old.exists(), "8일 지난 결과가 남았다"
        assert fresh.exists(), "6일밖에 안 된 결과를 지웠다 — 방금 본 표가 깨진다"
        assert report["deleted"] == 1, report


def test_boundary_is_not_off_by_a_day():
    """'7일 보관' 이 6일이나 8일이 되면 안 된다."""
    with _Roots() as roots:
        just_inside = roots.make(roots.result, "a.json", days=6.99)
        just_outside = roots.make(roots.result, "b.json", days=7.01)

        retention.sweep(days=7)

        assert just_inside.exists(), "보관기간 안쪽을 지웠다"
        assert not just_outside.exists(), "보관기간 바깥쪽이 남았다"


def test_metadata_and_results_expire_together():
    """한쪽만 지우면 qai_find_sources 가 후보를 찾아 놓고 파일을 못 읽는다."""
    with _Roots() as roots:
        meta = roots.make(roots.reference, "sess+REF_x_meta.json", days=9)
        lock = roots.make(roots.reference, "sess+REF_x_meta.lock", days=9, body="")
        index = roots.make(roots.reference, "sessions/sess.json", days=9)
        result = roots.make(roots.result, "tool_x.json", days=9)

        report = retention.sweep(days=7)

        for path in (meta, lock, index, result):
            assert not path.exists(), f"{path.name} 이 남았다"
        assert report["by_dir"]["qai_reference"]["deleted"] == 3, report
        assert report["by_dir"]["qai_result"]["deleted"] == 1, report


def test_metadata_is_swept_before_results():
    """중간에 죽으면 결과 파일만 남아야 한다 — 그건 다음 스윕이 주워 간다.
    반대 순서로 죽으면 '있다더니 없다' 가 되어 사용자에게 보인다."""
    order = [t.name for t in retention.targets()]
    assert order.index("qai_reference") < order.index("qai_result"), order


def test_nested_directories_are_swept():
    with _Roots() as roots:
        deep = roots.make(roots.reference, "sessions/nested/deep.json", days=9)
        retention.sweep(days=7)
        assert not deep.exists(), "하위 폴더가 안 쓸렸다"


def test_directories_themselves_survive():
    """폴더를 지우면 다음 저장이 실패한다(mkdir 은 만드는 쪽 책임이다)."""
    with _Roots() as roots:
        roots.make(roots.result, "old.json", days=9)
        roots.age(roots.result, 9)

        retention.sweep(days=7)

        assert roots.result.is_dir(), "결과 폴더 자체가 사라졌다"


# ── 끌 수 있어야 한다 ────────────────────────────────────────────────────────
def test_zero_days_disables_everything():
    """사용자 데이터를 지우는 기능이다 — 탈출구가 없으면 안 된다."""
    with _Roots() as roots, _Env(QAI_RETENTION_DAYS="0"):
        ancient = roots.make(roots.result, "ancient.json", days=400)

        report = retention.sweep()

        assert ancient.exists(), "끈 상태인데 지웠다"
        assert report["enabled"] is False, report
        assert retention.enabled() is False


def test_negative_days_also_disables():
    with _Env(QAI_RETENTION_DAYS="-1"):
        assert retention.enabled() is False


def test_default_is_seven_days():
    with _Env(QAI_RETENTION_DAYS=None):
        assert retention.retention_days() == 7.0


def test_garbage_env_falls_back_to_default():
    """오타 하나로 기동이 막히면 안 된다."""
    with _Env(QAI_RETENTION_DAYS="일주일"):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            assert retention.retention_days() == 7.0
        assert "QAI_RETENTION_DAYS" in buffer.getvalue(), "조용히 넘기면 안 된다"


def test_sweep_interval_has_a_floor():
    """1초마다 디스크를 훑게 두면 안 된다."""
    with _Env(QAI_RETENTION_SWEEP_HOURS="0.0001"):
        assert retention.sweep_interval_seconds() >= 600
    with _Env(QAI_RETENTION_SWEEP_HOURS=None):
        assert retention.sweep_interval_seconds() == 6 * 3600


# ── 지우는 쪽은 되돌릴 수가 없다 ────────────────────────────────────────────
def test_symlinked_directory_is_not_descended_into():
    """진짜 구멍은 여기다 — 링크된 폴더를 따라 들어가면 그 안의 **진짜 파일**을 지운다.

    (파일 링크는 위험하지 않다. unlink 는 링크를 따라가지 않아 원본이 남는다.)
    """
    if os.name != "posix":
        print("       (심볼릭 링크 없음 — 건너뜀)")
        return
    with _Roots() as roots:
        outside = roots.tmp / "소중한폴더"
        outside.mkdir()
        precious = outside / "지우면안됨.json"
        precious.write_text("운영 데이터", encoding="utf-8")
        roots.age(precious, 400)
        roots.age(outside, 400)

        link = roots.result / "sub"
        link.symlink_to(outside, target_is_directory=True)

        retention.sweep(days=7)

        assert precious.exists(), "링크된 폴더를 따라 들어가 남의 파일을 지웠다"
        assert precious.read_text(encoding="utf-8") == "운영 데이터"


def test_file_symlink_is_not_counted():
    """링크를 세면 stat 이 원본 크기를 따라가 '몇 MB 정리했다' 가 틀린 값이 된다."""
    if os.name != "posix":
        print("       (심볼릭 링크 없음 — 건너뜀)")
        return
    with _Roots() as roots:
        outside = roots.tmp / "큰파일.json"
        outside.write_text("x" * 10000, encoding="utf-8")
        roots.age(outside, 400)
        link = roots.result / "link.json"
        link.symlink_to(outside)
        roots.age(link, 400)

        report = retention.sweep(days=7)

        assert outside.exists(), "원본이 사라졌다"
        assert report["deleted"] == 0, report
        assert report["bytes"] == 0, report


def test_dry_run_deletes_nothing():
    with _Roots() as roots:
        old = roots.make(roots.result, "old.json", days=9)

        report = retention.sweep(days=7, dry_run=True)

        assert old.exists(), "모의 실행인데 지웠다"
        assert report["deleted"] == 1, report


def test_missing_directory_is_not_an_error():
    with _Roots() as roots:
        shutil.rmtree(roots.result)
        report = retention.sweep(days=7)
        assert report["errors"] == 0, report


def test_sweep_never_raises():
    """청소가 서비스를 죽이면 안 된다 — 디스크가 차는 것보다 챗이 안 뜨는 게 나쁘다."""
    saved = retention.targets
    try:
        retention.targets = lambda: (_ for _ in ()).throw(RuntimeError("펑"))
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            report = retention.sweep(days=7)
        assert report["errors"] >= 1, report
    finally:
        retention.targets = saved


# ── 조용히 지우면 안 된다 ────────────────────────────────────────────────────
def test_deletion_is_logged():
    """'예전 대화 표가 왜 안 뜨죠' 의 유일한 단서가 이 줄이다."""
    with _Roots() as roots, _Env(QAI_RETENTION_DAYS="7"):
        roots.make(roots.result, "old.json", days=9, body="x" * 2048)

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            retention.sweep_and_log()
        out = buffer.getvalue()

        assert "[retention]" in out and "1개" in out, out


def test_quiet_when_nothing_to_delete():
    """할 일이 없는데 6시간마다 로그를 찍으면 진짜 신호가 묻힌다."""
    with _Roots() as roots, _Env(QAI_RETENTION_DAYS="7"):
        roots.make(roots.result, "fresh.json", days=1)

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            retention.sweep_and_log()

        assert buffer.getvalue() == "", buffer.getvalue()


def test_disabled_state_is_announced():
    """꺼 놓고 잊으면 디스크가 찬다 — 기동할 때 한 번은 보여야 한다."""
    with _Roots(), _Env(QAI_RETENTION_DAYS="0"):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            retention.sweep_and_log()
        assert "꺼짐" in buffer.getvalue(), buffer.getvalue()


# ── 배선 ────────────────────────────────────────────────────────────────────
def test_app_server_starts_the_sweeper():
    """모듈만 있고 아무도 안 부르면 아무 일도 안 일어난다."""
    source = (REPO_ROOT / "app_server.py").read_text(encoding="utf-8")
    body = "\n".join(line for line in source.splitlines()
                     if not line.lstrip().startswith("#"))
    assert "retention.run_forever()" in body, "lifespan 이 스위퍼를 안 띄운다"
    assert "_retention_task.cancel()" in body, "종료할 때 태스크를 안 세운다"


def test_targets_point_at_the_real_directories():
    # 순서가 계약이다 — **가리키는 쪽(메타)이 가리켜지는 쪽(데이터)보다 먼저.**
    # 반대로 두면 데이터가 먼저 사라져서, 남은 메타가 없는 파일을 가리키는 구간이
    # 생긴다. qai_mailpending 은 body_id·result_id 를 들고 있으므로 메타 쪽이다.
    names = [t.name for t in retention.targets()]
    assert names == ["qai_reference", "qai_mailpending",
                     "qai_result", "qai_mailbody", ".graph_agent_logs", "wave"], names
    for path in retention.targets()[:-1]:
        assert path.parent == REPO_ROOT, path
    # 입력창 이미지는 Hermes 가 읽을 수 있는 HERMES_HOME/cache 아래에 둔다(qai_utils/chat_images.py)
    assert retention.targets()[-1].parts[-3:] == ("cache", "images", "wave"), retention.targets()[-1]


def test_mail_directories_are_swept():
    """메일 본문·발송 대기도 보관기간 대상이다.

    본문에는 사용자가 쓴 메일 원문이, 대기 건에는 수신자 주소가 들어 있다.
    대기 건에 TTL(기본 24시간)이 따로 있지만 그것은 **발송을 막을 뿐 파일을
    지우지 않는다** — 지우는 것은 여기다. 빠뜨리면 사내 데이터가 무한히 쌓인다.
    """
    names = {t.name for t in retention.targets()}
    assert "qai_mailbody" in names, "메일 본문이 보관기간 대상에서 빠졌다"
    assert "qai_mailpending" in names, "발송 대기 건이 보관기간 대상에서 빠졌다"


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
