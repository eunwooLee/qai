"""/output — 샌드박스가 계산한 표를 밖으로 꺼내는 길.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
격리된 execute_code 가 결과를 내보낼 통로가 stdout 하나뿐이었다. stdout 은 64KB 에서
잘리고 /work 는 tmpfs 라 실행이 끝나면 사라진다. 그래서 1,000행짜리 계산을 해놓고도
앞 몇 줄만 답변에 옮겨 적는 일이 났다. 쓰기 가능한 bind 를 하나 내서 그 결과를
QAI 조회 결과와 **같은 표 카드**로 띄운다.

여기서 확인하는 것
    · /output 안의 링크·특수파일을 열지 않는가   ← 새 공격면이다. 제일 중요하다
    · 상한(개수·크기·행)에 걸리면 자르고 **표시**하는가
    · csv/json 이 tab 형식으로 제대로 바뀌는가(0행 포함)
    · 경로를 세 번 봐야 하는데 중간에 사라지지 않는가(get vs pop)
    · bwrap 인자가 --ro-bind 가 아니라 --bind 인가
    · 어떤 입력에도 예외를 밖으로 내지 않는가    ← 수거는 덤이지 실행의 전제가 아니다

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_exec_output.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils import exec_handoff  # noqa: E402
from qai_utils import exec_output  # noqa: E402
from qai_utils import sandbox_exec as sx  # noqa: E402

PLUGIN = REPO_ROOT / ".hermes" / "plugins" / "qai-data-reference" / "__init__.py"


def _plugin():
    """플러그인을 모듈로 읽는다 — 패키지가 아니라 경로로 심겨 있다."""
    spec = importlib.util.spec_from_file_location("_qai_ref_plugin_out", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)          # type: ignore[union-attr]
    return module

HAVE_SYMLINK = os.name == "posix"
HAVE_FIFO = hasattr(os, "mkfifo")


class _Tmp:
    """임시 out 폴더. with 로 쓰고 무조건 지운다."""

    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="qai_out_test_"))
        self.out = self.root / "out"
        self.out.mkdir()
        return self.out

    def __exit__(self, *exc) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


class _Caps:
    """상한을 잠시 낮춘다 — 32MB 짜리 파일을 만들지 않고 상한 동작을 본다."""

    def __init__(self, **caps):
        self.caps = caps
        self.saved: dict[str, object] = {}

    def __enter__(self):
        for name, value in self.caps.items():
            self.saved[name] = getattr(exec_output, name)
            setattr(exec_output, name, value)
        return self

    def __exit__(self, *exc):
        for name, value in self.saved.items():
            setattr(exec_output, name, value)


# ── 안전장치 — /output 은 샌드박스가 내용을 정하는 유일한 곳이다 ─────────────
def test_symlink_to_host_file_is_not_collected():
    """`ln -s <호스트파일> /output/x.csv` 를 그대로 열면 내용이 화면·LLM 으로 샌다."""
    if not HAVE_SYMLINK:
        print("       (심볼릭 링크 없음 — 건너뜀)")
        return
    with _Tmp() as out:
        secret = out.parent / "secret.csv"
        secret.write_text("KNOX_ID,KNOX_PASSWORD\nadmin,hunter2\n", encoding="utf-8")
        (out / "innocent.csv").symlink_to(secret)

        report = exec_output.collect(out)

        assert report["tabs"] == [], report
        assert report["files"] == [], report
        assert any("링크" in s for s in report["skipped"]), report
        # 내용이 새지 않았다는 것까지 확인한다 — "수거 안 함" 만으로는 부족하다.
        assert "hunter2" not in json.dumps(report, ensure_ascii=False)


def test_symlinked_directory_is_not_walked():
    """경로 **중간**이 링크인 경우 — 파일 자체는 링크가 아니라 islink 로 안 걸린다."""
    if not HAVE_SYMLINK:
        print("       (심볼릭 링크 없음 — 건너뜀)")
        return
    with _Tmp() as out:
        outside = out.parent / "outside"
        outside.mkdir()
        (outside / "leak.csv").write_text("a\n1\n", encoding="utf-8")
        (out / "sub").symlink_to(outside, target_is_directory=True)

        report = exec_output.collect(out)

        assert report["tabs"] == [], report
        assert any("링크" in s for s in report["skipped"]), report


def test_fifo_is_not_opened():
    """FIFO 를 열면 read 가 영영 안 끝나 훅이 멈춘다 — 정규 파일만 연다."""
    if not HAVE_FIFO:
        print("       (mkfifo 없음 — 건너뜀)")
        return
    with _Tmp() as out:
        os.mkfifo(str(out / "trap.csv"))

        report = exec_output.collect(out)

        assert report["tabs"] == [], report
        assert any("정규 파일" in s for s in report["skipped"]), report


def test_other_extensions_are_ignored():
    with _Tmp() as out:
        (out / "notes.txt").write_text("hello", encoding="utf-8")
        (out / "그림.png").write_bytes(b"\x89PNG\r\n")
        (out / "good.csv").write_text("a,b\n1,2\n", encoding="utf-8")

        report = exec_output.collect(out)

        assert report["files"] == ["good.csv"], report
        assert len(report["skipped"]) == 2, report


def test_file_count_cap():
    with _Tmp() as out, _Caps(MAX_FILES=2):
        for i in range(5):
            (out / f"t{i}.csv").write_text("a\n1\n", encoding="utf-8")

        report = exec_output.collect(out)

        assert len(report["tabs"]) == 2, report
        assert any("개수 상한" in s for s in report["skipped"]), report


def test_oversized_file_is_skipped():
    with _Tmp() as out, _Caps(MAX_FILE_BYTES=10):
        (out / "big.csv").write_text("a,b\n" + "1,2\n" * 100, encoding="utf-8")

        report = exec_output.collect(out)

        assert report["tabs"] == [], report
        assert any("보다 큽니다" in s for s in report["skipped"]), report


def test_total_size_cap():
    with _Tmp() as out, _Caps(MAX_TOTAL_BYTES=25):
        for i in range(4):
            (out / f"t{i}.csv").write_text("aaaa\n1111\n", encoding="utf-8")   # 10바이트

        report = exec_output.collect(out)

        assert len(report["tabs"]) < 4, report
        assert any("총 크기 상한" in s for s in report["skipped"]), report


def test_row_cap_marks_the_title():
    """조용히 자르면 LLM 이 전수 결과인 줄 알고 틀린 답을 낸다(15행 문제의 재발)."""
    with _Tmp() as out, _Caps(MAX_ROWS_PER_TABLE=3):
        (out / "many.csv").write_text("a\n" + "".join(f"{i}\n" for i in range(10)),
                                      encoding="utf-8")

        report = exec_output.collect(out)

        assert report["truncated"] is True, report
        assert len(report["tabs"][0]["rows"]) == 3, report
        assert "상위" in report["tabs"][0]["title"], report


# ── HTML — 메일 본문 미리보기 ───────────────────────────────────────────────
def test_html_is_kept_verbatim():
    """손대면 안 된다 — 이건 사내 메일 API 본문으로 **그대로** 나갈 조각이다.
    우리가 다듬으면 화면 미리보기와 실제 메일이 달라져 미리보기의 의미가 없어진다."""
    body = '<div style="font-family:sans-serif"><b>주간 요약</b><br>초과 3건</div>'
    with _Tmp() as out:
        (out / "주간_품질요약.html").write_text(body, encoding="utf-8")

        report = exec_output.collect(out)

        assert report["tabs"] == [], "HTML 을 표로 파싱하려 들었다"
        assert len(report["html"]) == 1, report
        assert report["html"][0]["html"] == body, report["html"][0]
        assert report["html"][0]["title"] == "주간_품질요약", report["html"][0]


def test_html_reports_byte_size():
    """사내 메일 본문에 크기 제한이 있어, 알려주지 않으면 LLM 이 줄일 수가 없다."""
    with _Tmp() as out:
        (out / "본문.html").write_text("가" * 100, encoding="utf-8")   # UTF-8 로 300바이트

        doc = exec_output.collect(out)["html"][0]

        assert doc["bytes"] == 300, doc["bytes"]      # 글자수가 아니라 **바이트**다


def test_htm_extension_also_works():
    with _Tmp() as out:
        (out / "본문.htm").write_text("<p>x</p>", encoding="utf-8")
        assert len(exec_output.collect(out)["html"]) == 1


def test_html_and_tables_come_back_together():
    """메일 한 통 = 본문(HTML) + 첨부(표). 한 번의 실행에서 둘 다 나온다."""
    with _Tmp() as out:
        (out / "본문.html").write_text("<b>요약</b>", encoding="utf-8")
        (out / "상세.csv").write_text("LOT\nA1\n", encoding="utf-8")

        report = exec_output.collect(out)

        assert len(report["html"]) == 1 and len(report["tabs"]) == 1, report
        assert sorted(report["files"]) == ["본문.html", "상세.csv"], report["files"]


def test_html_document_count_cap():
    with _Tmp() as out, _Caps(MAX_HTML_DOCS=1):
        for i in range(3):
            (out / f"본문{i}.html").write_text("<b>x</b>", encoding="utf-8")

        report = exec_output.collect(out)

        assert len(report["html"]) == 1, report
        assert any("미리보기합니다" in s for s in report["skipped"]), report


def test_oversized_html_is_skipped_with_its_size():
    """상한을 넘겨도 **자르지는 않는다** — 잘린 미리보기는 실제 메일과 달라 쓸모가 없다."""
    with _Tmp() as out, _Caps(MAX_HTML_BYTES=50):
        (out / "본문.html").write_text("<b>" + "x" * 200 + "</b>", encoding="utf-8")

        report = exec_output.collect(out)

        assert report["html"] == [], report
        assert any("보다 큽니다" in s for s in report["skipped"]), report


def test_broken_encoding_does_not_raise():
    """샌드박스가 만든 파일이라 인코딩을 믿을 수 없다."""
    with _Tmp() as out:
        (out / "본문.html").write_bytes(b"<b>\xff\xfe\x00</b>")

        report = exec_output.collect(out)

        assert len(report["html"]) == 1, report
        assert "<b>" in report["html"][0]["html"], report["html"][0]


def test_html_symlink_is_not_collected():
    """표 쪽과 같은 가드가 HTML 경로에도 걸려야 한다 — 여기만 뚫리면 의미가 없다."""
    if not HAVE_SYMLINK:
        print("       (심볼릭 링크 없음 — 건너뜀)")
        return
    with _Tmp() as out:
        secret = out.parent / "secret.html"
        secret.write_text("KNOX_PASSWORD=hunter2", encoding="utf-8")
        (out / "본문.html").symlink_to(secret)

        report = exec_output.collect(out)

        assert report["html"] == [], report
        assert "hunter2" not in json.dumps(report, ensure_ascii=False)


# ── 변환 ────────────────────────────────────────────────────────────────────
def test_csv_becomes_a_tab_titled_by_filename():
    with _Tmp() as out:
        (out / "UCL초과_LOT.csv").write_text("LOT_ID,VALUE\nA1,10.5\nA2,20.25\n",
                                             encoding="utf-8")

        tabs = exec_output.collect(out)["tabs"]

        assert len(tabs) == 1, tabs
        assert tabs[0]["title"] == "UCL초과_LOT", tabs[0]["title"]
        assert [c["field"] for c in tabs[0]["columns"]] == ["LOT_ID", "VALUE"]
        assert tabs[0]["rows"][0]["LOT_ID"] == "A1", tabs[0]["rows"][0]


def test_empty_result_still_produces_a_table():
    """0행은 그 자체가 답이다("초과 없음") — 표가 사라지면 계산이 안 된 것으로 읽힌다."""
    with _Tmp() as out:
        (out / "초과없음.csv").write_text("LOT_ID,VALUE\n", encoding="utf-8")

        tabs = exec_output.collect(out)["tabs"]

        assert len(tabs) == 1, tabs
        assert tabs[0]["rows"] == [], tabs[0]
        assert [c["field"] for c in tabs[0]["columns"]] == ["LOT_ID", "VALUE"]


def test_json_records_become_a_tab():
    with _Tmp() as out:
        (out / "요약.json").write_text(
            json.dumps([{"STEP": "S1", "N": 3}, {"STEP": "S2", "N": 4}]),
            encoding="utf-8")

        tabs = exec_output.collect(out)["tabs"]

        assert tabs[0]["title"] == "요약", tabs[0]["title"]
        assert tabs[0]["rows"] == [{"STEP": "S1", "N": 3}, {"STEP": "S2", "N": 4}], tabs[0]


def test_pandas_orient_table_json_is_understood():
    """스테이징 파일과 같은 모양이라(read_json(orient='table')) 그대로 되돌려 쓰기 쉽다."""
    import pandas as pd
    with _Tmp() as out:
        frame = pd.DataFrame({"STEP": ["S1", "S2"], "N": [3, 4]})
        (out / "t.json").write_text(frame.to_json(orient="table"), encoding="utf-8")

        tabs = exec_output.collect(out)["tabs"]

        fields = [c["field"] for c in tabs[0]["columns"]]
        assert "STEP" in fields and "N" in fields, fields
        assert len(tabs[0]["rows"]) == 2, tabs[0]


def test_our_tabs_format_passes_through():
    with _Tmp() as out:
        (out / "x.json").write_text(json.dumps({"tabs": [
            {"title": "직접 만든 표", "columns": [{"field": "A", "label": "A"}],
             "rows": [{"A": 1}]},
        ]}, ensure_ascii=False), encoding="utf-8")

        tabs = exec_output.collect(out)["tabs"]

        assert tabs[0]["title"] == "직접 만든 표", tabs[0]["title"]
        assert tabs[0]["rows"] == [{"A": 1}], tabs[0]


def test_nan_never_reaches_the_card():
    """NaN 은 JSON 표준이 아니다 — 프론트의 JSON.parse 가 통째로 죽는다."""
    with _Tmp() as out:
        (out / "t.csv").write_text("A,B\n1,\n2,3\n", encoding="utf-8")

        tabs = exec_output.collect(out)["tabs"]
        body = json.dumps(tabs, default=str)

        assert "NaN" not in body, body
        assert tabs[0]["rows"][0]["B"] is None, tabs[0]["rows"][0]


def test_tabs_are_plain_json_serializable():
    """저장 경로는 SafeEncoder 가 받아 주지만, 카드로 직접 실어 보내는 폴백 경로는
    표준 json 이다(httpx 의 json=). numpy 스칼라 하나면 거기서 통째로 죽는다."""
    with _Tmp() as out:
        (out / "t.csv").write_text("I,F,S,B\n1,2.5,x,True\n3,,y,False\n", encoding="utf-8")

        tabs = exec_output.collect(out)["tabs"]
        json.dumps(tabs, ensure_ascii=False, allow_nan=False)   # default= 없이 통과해야 한다

        row = tabs[0]["rows"][0]
        assert isinstance(row["I"], int) and not isinstance(row["I"], bool), type(row["I"])
        assert isinstance(row["F"], float), type(row["F"])


def test_nan_literal_in_handwritten_json_is_scrubbed():
    """파이썬 json 은 표준이 아닌 NaN 리터럴을 관대하게 읽어 준다. 그대로 통과시키면
    tabs 경로(DataFrame 을 안 거치는 길)로 NaN 이 새어 나가 프론트가 죽는다."""
    with _Tmp() as out:
        (out / "손으로만든.json").write_text(
            '{"tabs": [{"title": "T", "columns": [{"field": "A"}], '
            '"rows": [{"A": NaN}, {"A": Infinity}]}]}', encoding="utf-8")

        tabs = exec_output.collect(out)["tabs"]

        json.dumps(tabs, allow_nan=False)          # 여기서 죽으면 프론트에서도 죽는다
        assert tabs[0]["rows"] == [{"A": None}, {"A": None}], tabs[0]


def test_json_orient_table_keeps_identifier_types():
    """LOT_ID '007' 이 숫자 7 이 되면 화면에 **틀린 식별자**가 뜬다 — fmt_float 이
    문자열을 저장해 비교가 사전순이 됐던 것과 같은 종류의 사고다. orient='table' 은
    스키마를 같이 실어서 이걸 막는다. 안내가 이쪽을 권하는 근거."""
    import pandas as pd
    with _Tmp() as out:
        frame = pd.DataFrame({"LOT_ID": ["007", "012"], "STEP": ["01", "02"]})
        frame.to_json(out / "식별자.json", orient="table")

        row = exec_output.collect(out)["tabs"][0]["rows"][0]

        assert row["LOT_ID"] == "007", row
        assert row["STEP"] == "01", row


def test_dates_reach_the_card_as_iso_strings():
    """Timestamp 는 표준 json 이 못 싣는다. 저장 경로는 SafeEncoder 가 받아 주지만
    카드 폴백 경로는 표준 json 이라 하나만 있어도 통째로 죽는다."""
    import pandas as pd
    with _Tmp() as out:
        frame = pd.DataFrame({"MEAS_DATE": pd.to_datetime(["2026-01-02", None])})
        frame.to_json(out / "날짜.json", orient="table")

        tabs = exec_output.collect(out)["tabs"]
        json.dumps(tabs, allow_nan=False)          # default= 없이 통과해야 한다

        assert tabs[0]["rows"][0]["MEAS_DATE"] == "2026-01-02T00:00:00", tabs[0]["rows"]
        assert tabs[0]["rows"][1]["MEAS_DATE"] is None, tabs[0]["rows"]


def test_broken_file_is_reported_not_raised():
    with _Tmp() as out:
        (out / "broken.json").write_text("{not json", encoding="utf-8")
        (out / "ok.csv").write_text("a\n1\n", encoding="utf-8")

        report = exec_output.collect(out)

        assert report["files"] == ["ok.csv"], report      # 하나 깨져도 나머지는 산다
        assert any("broken.json" in s for s in report["skipped"]), report


def test_missing_directory_is_not_an_error():
    with _Tmp() as out:
        report = exec_output.collect(out / "없는폴더")
        assert report == {"tabs": [], "html": [], "files": [], "skipped": [],
                          "truncated": False}, report


def test_nothing_exported_says_nothing():
    """아무것도 안 내보낸 게 정상인 실행도 많다 — 그때 잔소리를 만들면 안 된다."""
    with _Tmp() as out:
        report = exec_output.collect(out)
        assert report["tabs"] == [] and report["skipped"] == [], report


# ── handoff — 경로를 세 번 봐야 한다 ────────────────────────────────────────
def test_output_dir_survives_the_executor_read():
    """훅이 만들고 → 실행기가 bind 하고 → 수거가 읽는다. pop 이면 2에서 사라진다."""
    exec_handoff.clear()
    try:
        exec_handoff.set_output_dir("T1", "/x/out", session_id="S", reference_id="S+REF")

        assert exec_handoff.get_output_dir("T1") == "/x/out"     # 실행기
        assert exec_handoff.get_output_dir("T1") == "/x/out"     # 또 봐도 남아 있다

        context = exec_handoff.pop_output_context("T1")          # 수거
        assert context == {"path": "/x/out", "session_id": "S",
                           "reference_id": "S+REF"}, context
        assert exec_handoff.get_output_dir("T1") is None
    finally:
        exec_handoff.clear()


def test_staging_and_output_slots_are_independent():
    exec_handoff.clear()
    try:
        exec_handoff.set_staging_dir("T1", "/x/in")
        exec_handoff.set_output_dir("T1", "/x/out")

        assert exec_handoff.pop_staging_dir("T1") == "/x/in"
        # 입력을 꺼냈다고 출력까지 사라지면 안 된다 — 같은 _prune 을 공유한다.
        assert exec_handoff.get_output_dir("T1") == "/x/out"
    finally:
        exec_handoff.clear()


def test_output_entries_expire():
    exec_handoff.clear()
    real_time = exec_handoff.time.time
    try:
        exec_handoff.set_output_dir("T1", "/x/out")
        exec_handoff.time.time = lambda: real_time() + exec_handoff.TTL_SECONDS + 1
        assert exec_handoff.get_output_dir("T1") is None
    finally:
        exec_handoff.time.time = real_time
        exec_handoff.clear()


def test_make_output_dir_is_reusable_within_a_task():
    """한 턴에 execute_code 가 병렬로 불리면 같은 task_id 로 두 번 만든다.
    두 번째가 폴더를 비우면 첫 번째가 쓰던 결과가 사라진다."""
    marker = None
    try:
        first = exec_output.make_output_dir("PARALLEL_TASK")
        marker = first / "already.csv"
        marker.write_text("a\n1\n", encoding="utf-8")
        second = exec_output.make_output_dir("PARALLEL_TASK")

        assert first == second, (first, second)
        assert marker.exists(), "두 번째 호출이 앞선 결과를 지웠다"
    finally:
        if marker is not None:
            exec_output.discard(marker.parent)


def test_discard_never_raises():
    exec_output.discard(None)
    exec_output.discard("")
    exec_output.discard("/존재하지/않는/경로")


def test_cleanup_removes_only_expired():
    fresh = exec_output.make_output_dir("FRESH_TASK")
    old = exec_output.make_output_dir("OLD_TASK")
    try:
        os.utime(old, (time.time() - exec_output.TTL_SECONDS - 60,) * 2)
        exec_output.cleanup_expired()
        assert fresh.is_dir(), "만료되지 않은 폴더를 지웠다"
        assert not old.exists(), "만료된 폴더가 남았다"
    finally:
        exec_output.discard(fresh)
        exec_output.discard(old)


# ── bwrap 인자 ───────────────────────────────────────────────────────────────
def _argv(**kwargs) -> list[str]:
    tmp = Path(tempfile.mkdtemp(prefix="qai_out_argv_"))
    try:
        argv, _ = sx.build_argv(child_python=sys.executable, script_path="/t/script.py",
                                runner_dir=str(tmp), staging_dir=None, timeout_s=30,
                                **kwargs)
        return argv
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_argv_binds_output_writable():
    with _Tmp() as out:
        argv = _argv(output_dir=str(out))

        # --ro-bind 면 쓰기가 막혀 결과를 아예 못 내보낸다. 여기가 그 한 글자다.
        index = argv.index("--bind")
        assert argv[index:index + 3] == ["--bind", str(out), "/output"], argv[index:index + 3]
        assert f"QAI_OUTPUT_DIR={sx.OUTPUT_DIR}" in argv, "환경변수가 빠지면 코드가 경로를 모른다"


def test_build_argv_without_output_dir_says_nothing():
    argv = _argv(output_dir=None)
    assert not any(a.startswith("QAI_OUTPUT_DIR=") for a in argv), argv
    assert "/output" not in argv, argv


def test_build_argv_ignores_nonexistent_output_dir():
    """폴더가 없는데 bind 하면 bwrap 이 통째로 실패해 실행 자체가 죽는다."""
    with _Tmp() as out:
        argv = _argv(output_dir=str(out / "없음"))
        assert "/output" not in argv, argv
        assert not any(a.startswith("QAI_OUTPUT_DIR=") for a in argv), argv


def test_wrap_without_sandbox_still_sets_the_env():
    """격리를 끈 배포에서는 호스트 경로가 정답이다. 안내(will_wrap)와 실제 환경변수가
    갈리면 코드가 없는 폴더에 결과를 쓰고 조용히 사라진다."""
    saved = os.environ.get(sx.POLICY_ENV)
    exec_handoff.clear()
    with _Tmp() as out:
        try:
            os.environ[sx.POLICY_ENV] = "off"
            exec_handoff.set_output_dir("T1", str(out))

            argv, cwd, env = sx.wrap(["py", "s.py"], "/c", {"A": "1"},
                                     tmpdir=str(out.parent), task_id="T1")

            assert argv == ["py", "s.py"] and cwd == "/c", (argv, cwd)
            assert env["QAI_OUTPUT_DIR"] == str(out), env
            assert env["A"] == "1", env             # 원래 환경을 뭉개면 안 된다
        finally:
            if saved is None:
                os.environ.pop(sx.POLICY_ENV, None)
            else:
                os.environ[sx.POLICY_ENV] = saved
            exec_handoff.clear()


def test_wrap_does_not_consume_the_output_slot():
    """wrap() 이 pop 하면 수거 훅이 빈손이 된다 — 실제로 이 함정을 밟기 쉽다."""
    saved = os.environ.get(sx.POLICY_ENV)
    exec_handoff.clear()
    with _Tmp() as out:
        try:
            os.environ[sx.POLICY_ENV] = "off"
            exec_handoff.set_output_dir("T1", str(out), session_id="S")
            sx.wrap(["py", "s.py"], "/c", {}, tmpdir=str(out.parent), task_id="T1")

            context = exec_handoff.pop_output_context("T1")
            assert context is not None and context["path"] == str(out), context
        finally:
            if saved is None:
                os.environ.pop(sx.POLICY_ENV, None)
            else:
                os.environ[sx.POLICY_ENV] = saved
            exec_handoff.clear()


# ── 실제로 격리해서 돌려 본다 ────────────────────────────────────────────────
HAVE_BWRAP = os.name == "posix" and shutil.which("bwrap") is not None


def _run_isolated(code: str, task_id: str):
    """bwrap 으로 감싸 실제 실행한다. 반환 (완료된 프로세스, 출력폴더)."""
    import subprocess

    runner = Path(tempfile.mkdtemp(prefix="qai_out_e2e_"))
    (runner / "script.py").write_text(code, encoding="utf-8")
    out = exec_output.make_output_dir(task_id)
    exec_handoff.clear()
    exec_handoff.set_output_dir(task_id, str(out))
    saved = os.environ.get(sx.POLICY_ENV)
    try:
        os.environ[sx.POLICY_ENV] = "auto"
        argv, cwd, env = sx.wrap([sys.executable, str(runner / "script.py")], str(runner), {},
                                 tmpdir=str(runner), task_id=task_id, timeout_s=60)
        done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True,
                              text=True, timeout=120)
        return done, out
    finally:
        if saved is None:
            os.environ.pop(sx.POLICY_ENV, None)
        else:
            os.environ[sx.POLICY_ENV] = saved
        exec_handoff.clear()
        shutil.rmtree(runner, ignore_errors=True)


def test_isolated_run_writes_a_table_we_can_read():
    """존재 이유 그 자체 — 격리 안에서 만든 표가 호스트로 나오는가."""
    if not HAVE_BWRAP:
        print("       (bwrap 없음 — 실행 검증 건너뜀)")
        return
    code = (
        "import csv, os\n"
        "out = os.environ['QAI_OUTPUT_DIR']\n"
        "with open(os.path.join(out, 'UCL초과.csv'), 'w', encoding='utf-8', newline='') as f:\n"
        "    w = csv.writer(f)\n"
        "    w.writerow(['LOT_ID', 'VALUE'])\n"
        "    w.writerow(['A1', '10.5'])\n"
        "print('done')\n"
    )
    done, out = _run_isolated(code, "E2E_WRITE")
    try:
        assert done.returncode == 0, done.stderr[-800:]
        assert "done" in done.stdout, done.stdout

        report = exec_output.collect(out)
        assert [t["title"] for t in report["tabs"]] == ["UCL초과"], report
        assert report["tabs"][0]["rows"] == [{"LOT_ID": "A1", "VALUE": 10.5}], report["tabs"][0]
    finally:
        exec_output.discard(out)


def test_isolated_run_cannot_smuggle_a_host_file_out():
    """샌드박스 안에서 만든 링크가 호스트 파일을 가리키는 실제 시나리오."""
    if not HAVE_BWRAP:
        print("       (bwrap 없음 — 실행 검증 건너뜀)")
        return
    code = (
        "import os\n"
        "out = os.environ['QAI_OUTPUT_DIR']\n"
        "os.symlink('/etc/passwd', os.path.join(out, 'result.csv'))\n"
        "print('linked')\n"
    )
    done, out = _run_isolated(code, "E2E_LINK")
    try:
        assert done.returncode == 0, done.stderr[-800:]
        # 링크는 실제로 만들어졌다 — 막는 건 bwrap 이 아니라 수거 쪽 가드다.
        assert (out / "result.csv").is_symlink(), "링크가 안 만들어져 가드를 시험하지 못했다"

        report = exec_output.collect(out)
        assert report["tabs"] == [], report
        assert "root:" not in json.dumps(report, ensure_ascii=False), report
    finally:
        exec_output.discard(out)


# ── 플러그인 배선 — 수거 훅이 실제로 붙어 있는가 ────────────────────────────
def _collect(out: Path, task_id: str, result: str = "실행 결과"):
    """플러그인의 수거 훅을 카드 전송 없이 돌린다. 반환 (모듈, 반환값, 보낸 카드).

    ⚠️ 이 경로는 save_result 를 타서 qai_result 에 **진짜 파일을 남긴다.** 거긴
       청소하는 코드가 없어서(운영 결과가 쌓이는 곳이다) 테스트가 안 치우면 그대로
       쌓인다 — 실제로 28개를 흘려 놓고서야 알아챘다. 만든 것은 돌려주기 전에 지운다.
    """
    from qai_utils.common import RESULT_DIR

    plugin = _plugin()
    sent: list[tuple] = []
    plugin._post_artifact_background = lambda t, a, art: sent.append((t, a, art)) or True
    exec_handoff.clear()
    exec_handoff.set_output_dir(task_id, str(out), session_id="sess-1",
                                reference_id="sess-1+REF_x")
    try:
        return plugin, plugin.on_transform_tool_result("execute_code", result,
                                                       {}, task_id), sent
    finally:
        exec_handoff.clear()
        for _thread, _ref, artifact in sent:
            rid = (artifact or {}).get("result_id")
            if rid:
                (RESULT_DIR / f"{rid}.json").unlink(missing_ok=True)


def test_collection_is_logged_to_the_terminal():
    """운영 서버는 셸이 없어 _debug_log 파일을 못 읽는다. 카드가 안 보일 때
    'LLM 이 안 내보냈다 / 수거가 안 됐다 / 전송이 실패했다' 를 가릴 유일한 단서다."""
    import io
    from contextlib import redirect_stdout

    out = exec_output.make_output_dir("PLUG_LOG")
    try:
        (out / "결과표.csv").write_text("A\n1\n", encoding="utf-8")
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            _collect(out, "PLUG_LOG")
        printed = buffer.getvalue()

        assert "[qai-data-reference]" in printed, printed
        assert "결과표" in printed and "카드전송" in printed, printed
    finally:
        exec_output.discard(out)


def test_unreadable_export_is_logged_too():
    """내보냈는데 못 읽은 경우 — 사용자에겐 '표가 안 뜬다' 로만 보인다."""
    import io
    from contextlib import redirect_stdout

    out = exec_output.make_output_dir("PLUG_LOG_BAD")
    try:
        (out / "결과.txt").write_text("표가 아닌 것", encoding="utf-8")
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            _collect(out, "PLUG_LOG_BAD")

        assert "수거 0건" in buffer.getvalue(), buffer.getvalue()
    finally:
        exec_output.discard(out)


def test_silence_when_nothing_was_exported():
    """대부분의 execute_code 는 아무것도 안 내보낸다 — 매번 로그를 찍으면 신호가 묻힌다."""
    import io
    from contextlib import redirect_stdout

    out = exec_output.make_output_dir("PLUG_LOG_QUIET")
    try:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            _collect(out, "PLUG_LOG_QUIET")
        assert buffer.getvalue() == "", buffer.getvalue()
    finally:
        exec_output.discard(out)


def test_plugin_collects_and_tells_the_llm():
    out = exec_output.make_output_dir("PLUG_OK")
    try:
        (out / "UCL초과.csv").write_text("LOT_ID\nA1\nA2\n", encoding="utf-8")

        _, transformed, sent = _collect(out, "PLUG_OK")

        assert transformed is not None, "수거 훅이 결과를 안 바꿨다 — 배선이 끊겼다"
        assert "[QAI_EXECUTE_CODE_OUTPUT_RESULT]" in transformed, transformed
        assert "UCL초과" in transformed and "2행" in transformed, transformed
        assert "실행 결과" in transformed, "원래 결과를 잃어버리면 안 된다"
        assert len(sent) == 1 and sent[0][0] == "sess-1", sent
        assert sent[0][2].get("result_id"), sent[0][2]
    finally:
        exec_output.discard(out)


def test_plugin_removes_the_folder_after_collecting():
    """안 지우면 다음 실행이 남은 파일을 자기 결과로 착각하고, 계속 쌓인다."""
    out = exec_output.make_output_dir("PLUG_CLEAN")
    (out / "t.csv").write_text("a\n1\n", encoding="utf-8")

    _collect(out, "PLUG_CLEAN")

    assert not out.exists(), "수거 후에도 출력 폴더가 남아 있다"


def test_plugin_stays_silent_when_nothing_was_exported():
    """대부분의 execute_code 는 아무것도 안 내보낸다 — 거기에 잔소리를 붙이면 안 된다."""
    out = exec_output.make_output_dir("PLUG_EMPTY")
    try:
        _, transformed, sent = _collect(out, "PLUG_EMPTY")
        assert transformed is None, transformed
        assert sent == [], sent
    finally:
        exec_output.discard(out)


def test_plugin_reports_unreadable_exports():
    """내보내긴 했는데 못 읽은 경우 — 조용히 넘기면 LLM 이 '표를 띄웠다' 고 답하고
    사용자는 빈 화면을 본다."""
    out = exec_output.make_output_dir("PLUG_BAD")
    try:
        (out / "결과.txt").write_text("표가 아닌 것", encoding="utf-8")

        _, transformed, sent = _collect(out, "PLUG_BAD")

        assert transformed is not None and "수거하지 못했습니다" in transformed, transformed
        assert sent == [], sent
    finally:
        exec_output.discard(out)


def test_plugin_ignores_calls_it_did_not_prepare():
    """우리가 /output 을 안 붙인 execute_code 호출은 건드리지 않는다."""
    plugin = _plugin()
    exec_handoff.clear()
    assert plugin.on_transform_tool_result("execute_code", "결과", {}, "모르는_task") is None


def test_plugin_survives_a_broken_collector():
    """수거가 터져도 execute_code 의 결과 자체는 나가야 한다."""
    plugin = _plugin()
    out = exec_output.make_output_dir("PLUG_BOOM")
    try:
        exec_handoff.set_output_dir("PLUG_BOOM", str(out), session_id="s")
        broken = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("펑"))
        saved, exec_output.collect_tabs = exec_output.collect, broken
        try:
            assert plugin.on_transform_tool_result("execute_code", "결과", {},
                                                   "PLUG_BOOM") is None
        finally:
            exec_output.collect = saved
        assert not out.exists(), "실패해도 폴더는 치워야 한다"
    finally:
        exec_handoff.clear()
        exec_output.discard(out)


def test_kill_switch_turns_the_whole_thing_off():
    """갓 붙인 기능이라 '이것 때문인가' 를 재배포 없이 갈라야 한다.

    ⚠️ 반쯤 끄면 더 나쁘다 — 안내만 꺼지고 폴더 생성이 남으면 폴더만 쌓이고,
       폴더 생성만 꺼지고 안내가 남으면 LLM 이 없는 곳에 결과를 쓰고 "표를 띄웠다"
       고 답한다. 두 곳이 **같은 스위치**를 봐야 한다.
    """
    plugin = _plugin()
    saved = os.environ.get("QAI_EXEC_OUTPUT")
    exec_handoff.clear()
    try:
        os.environ["QAI_EXEC_OUTPUT"] = "off"
        assert plugin._output_enabled() is False

        assert plugin._execute_code_output_context() == "", "안내가 여전히 나간다"

        record = plugin._prepare_output_dir("KILL_TASK", "sess-1", "sess-1+REF")
        assert record["output_dir"] is False, record
        assert record.get("output_disabled") is True, "끈 것을 고장으로 기록했다"
        assert "output_error" not in record, record
        assert exec_handoff.get_output_dir("KILL_TASK") is None, "실행기에 경로가 넘어갔다"
    finally:
        if saved is None:
            os.environ.pop("QAI_EXEC_OUTPUT", None)
        else:
            os.environ["QAI_EXEC_OUTPUT"] = saved
        exec_handoff.clear()


def test_kill_switch_is_off_by_default():
    plugin = _plugin()
    saved = os.environ.get("QAI_EXEC_OUTPUT")
    try:
        os.environ.pop("QAI_EXEC_OUTPUT", None)
        assert plugin._output_enabled() is True
        assert "[QAI_EXECUTE_CODE_OUTPUT]" in plugin._execute_code_output_context()
    finally:
        if saved is not None:
            os.environ["QAI_EXEC_OUTPUT"] = saved


def test_in_flight_work_is_still_collected_after_switching_off():
    """턴 도중에 끄면, 이미 만들어진 폴더는 수거하고 치워야 한다 — 안 그러면
    파일이 남고 사용자는 계산 결과를 영영 못 본다."""
    plugin = _plugin()
    out = exec_output.make_output_dir("KILL_INFLIGHT")
    saved = os.environ.get("QAI_EXEC_OUTPUT")
    try:
        (out / "결과.csv").write_text("A\n1\n", encoding="utf-8")
        exec_handoff.set_output_dir("KILL_INFLIGHT", str(out), session_id="s")
        os.environ["QAI_EXEC_OUTPUT"] = "off"          # 실행 중에 껐다

        plugin._post_artifact_background = lambda *a: True
        transformed = plugin.on_transform_tool_result("execute_code", "완료", {},
                                                      "KILL_INFLIGHT")

        assert transformed is not None, "이미 만든 결과를 버렸다"
        assert not out.exists(), "폴더가 남았다"
    finally:
        if saved is None:
            os.environ.pop("QAI_EXEC_OUTPUT", None)
        else:
            os.environ["QAI_EXEC_OUTPUT"] = saved
        exec_handoff.clear()
        exec_output.discard(out)
        from qai_utils.common import RESULT_DIR
        for stray in RESULT_DIR.glob("execute_code_*.json"):
            stray.unlink(missing_ok=True)


def test_plugin_sends_html_in_the_artifact():
    """HTML 은 result_id 를 안 탄다 — 표가 아니라 메일 본문 조각이라 전체보기·엑셀이
    의미 없고, 아티팩트에 직접 실으면 저장된 메시지에 남아 보관기간과도 무관해진다."""
    out = exec_output.make_output_dir("PLUG_HTML")
    try:
        (out / "주간요약.html").write_text("<b>초과 3건</b>", encoding="utf-8")

        _, transformed, sent = _collect(out, "PLUG_HTML")

        artifact = sent[0][2]
        assert artifact["html"][0]["html"] == "<b>초과 3건</b>", artifact
        assert "result_id" not in artifact, "HTML 만 있는데 빈 결과를 저장했다"
        assert "바이트" in transformed, transformed
    finally:
        exec_output.discard(out)


def test_plugin_warns_the_llm_over_the_mail_limit():
    """넘긴 채로 넘어가면 메일 API 가 거절한다 — LLM 이 줄여 다시 만들 수 있어야 한다.

    ⚠️ 제한값을 여기 숫자로 박지 않는다. 실제로 1KB → 1MB 로 바뀐 적이 있고,
       테스트가 옛 숫자를 들고 있으면 바뀐 걸 알려주는 대신 그냥 깨진다."""
    limit = exec_output.MAIL_BODY_LIMIT
    out = exec_output.make_output_dir("PLUG_HTML_BIG")
    try:
        (out / "본문.html").write_text("x" * (limit + 10), encoding="utf-8")

        _, transformed, _sent = _collect(out, "PLUG_HTML_BIG")

        assert "초과" in transformed and f"{limit:,}" in transformed, transformed[-300:]
    finally:
        exec_output.discard(out)


def test_plugin_html_guidance_covers_the_mail_constraints():
    plugin = _plugin()
    guide = plugin._execute_code_output_context()
    assert ".html" in guide, guide
    assert "1,048,576바이트" in guide, "본문 크기 제한을 안 알려주면 LLM 이 지킬 수가 없다"
    assert "인라인 style" in guide, "메일 클라이언트는 <style> 블록을 지운다"


def test_frontend_renders_html_in_a_locked_iframe():
    """srcDoc 을 우리 페이지에 직접 심으면(dangerouslySetInnerHTML) LLM 이 만든
    HTML 의 스크립트가 우리 origin 에서 돈다. 그리고 allow-scripts 와
    allow-same-origin 을 **함께** 주면 프레임이 자기 sandbox 를 지울 수 있다."""
    import re

    source = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    # ⚠️ 주석을 먼저 걷어낸다. 이 파일의 주석이 sandbox="" 와 allow-scripts 를
    #    **설명하느라 그대로 적고 있어서**, 안 걷어내면 코드가 어떻든 검사가 통과한다
    #    (변이 시험에서 실제로 그래서 안 잡혔다).
    body = "\n".join(line for line in source.splitlines()
                     if not line.strip().startswith(("*", "//", "/*")))

    # 사용부(<HtmlPreviewCard ...)와 정의부(function HtmlPreviewCard)는 다르다 —
    # 이름만 찾으면 배선을 지워도 정의가 남아 통과한다.
    assert "<HtmlPreviewCard" in body, "카드가 렌더 트리에 배선되지 않았다"

    # ⚠️ **모든** iframe 을 본다. 예전엔 re.search 로 첫 개만 봤는데, 전체화면
    #    미리보기가 붙으면서 두 개가 됐다 — 그때 뒤엣것이 검사 밖에 있었다.
    #    "크게 보여주자" 며 격리를 푸는 것이 정확히 이 기능의 위험한 실수다.
    frames = re.findall(r"<iframe\b[^>]*/>", body, re.S)
    assert frames, "미리보기가 iframe 이 아니다 — 우리 페이지에 직접 심으면 안 된다"
    guide_frames = 0
    for attrs in frames:
        # 이 둘을 함께 주면 프레임이 자기 sandbox 속성을 지울 수 있어 격리가 무너진다.
        # allow-same-origin 은 **어떤 iframe 에도** 두지 않는다.
        assert "allow-same-origin" not in attrs, f"allow-same-origin 이 있다: {attrs}"
        assert "srcDoc" in attrs, f"srcDoc 이 아니다: {attrs}"
        if "srcDoc={dataHtml}" in attrs or 'srcDoc={doc?.html || ""}' in attrs:
            # 사용 가이드·HTML 카드(+전체화면) — 탭 전환 등 스크립트**만** 허용한다.
            # HTML 은 .html 첨부로도 나가 브라우저에서 스크립트가 돈다 — 그 모습이다.
            assert 'sandbox="allow-scripts"' in attrs, f"sandbox 가 allow-scripts 만이 아니다: {attrs}"
            guide_frames += 1
            continue
        # 메일 카드 본문 미리보기 — 메일 프로그램은 스크립트를 안 돌리므로 막은 채로 둔다.
        assert 'sandbox=""' in attrs, f"iframe 에 sandbox=\"\" 가 없다: {attrs}"
        assert "allow-scripts" not in attrs, f"allow-scripts 가 있다: {attrs}"
    assert guide_frames == 3, f"스크립트 허용 iframe 수가 다르다(가이드·카드·전체화면 = 3): {guide_frames}"
    mail = re.search(r"<iframe\b[^>]*srcDoc=\{mail\.body_html[^>]*/>", body, re.S)
    assert mail and 'sandbox=""' in mail.group(0), "메일 카드 미리보기가 스크립트를 막지 않는다"


def test_html_preview_can_be_opened_fullscreen():
    """카드 안 260px 로는 메일 본문을 다 못 본다 — 표 카드와 같은 전체화면을 준다."""
    source = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    body = "\n".join(line for line in source.splitlines()
                     if not line.strip().startswith(("*", "//", "/*")))

    assert "function HtmlPreviewModal" in body, "전체화면 모달이 없다"
    assert "<HtmlPreviewModal" in body, "모달이 카드에 배선되지 않았다"

    # ⚠️ 검사를 **그 함수 안으로** 좁힌다. 파일 전체에서 "Escape" 를 찾으면 다른
    #    모달들의 핸들러에 걸려 이 모달이 어떻든 통과한다(변이 시험에서 실제로 그랬다).
    start = body.index("function HtmlPreviewModal")
    modal = body[start:body.index("function HtmlPreviewCard", start)]

    # 표 모달과 같은 껍데기를 써야 화면이 따로 놀지 않는다.
    assert "modal-backdrop" in modal, "표 모달과 다른 껍데기를 쓴다"
    # 배경을 정확히 눌러야만 닫히면 전체화면에 갇힌 것처럼 느껴진다.
    assert '"Escape"' in modal, "Esc 로 닫히지 않는다"
    assert "onClose()" in modal, "닫는 길이 없다"

    # 아티팩트 판정에 html 이 없으면 HTML 만 있는 결과는 카드가 통째로 안 뜬다.
    assert "a.html?.length" in body, "hasArtifactContent 가 html 을 안 본다"


def test_plugin_tells_the_llm_how_to_export():
    """안내가 빠지면 LLM 은 /output 이 있는 줄도 모른다 — 기능이 통째로 안 쓰인다."""
    plugin = _plugin()
    guide = plugin._execute_code_output_context()
    assert "QAI_OUTPUT_DIR" in guide, guide
    assert ".csv" in guide, guide
    # CSV 는 식별자 타입을 잃는다 — 권하는 쪽은 orient='table' 이어야 한다.
    assert "orient='table'" in guide, guide
    # 경로를 문자열로 박으면 격리 여부에 따라 틀린다 — 환경변수만 보게 해야 한다.
    assert "/output" not in guide, "안내에 경로를 박지 마세요(환경변수가 정답이다)"


def test_output_guidance_survives_a_store_less_deployment():
    """결과를 **내보내는** 길은 스테이징 저장소와 무관하다. 예전엔 안내를 안에서
    이어 붙여서, 저장소를 못 불러온 배포에서 함께 사라졌다."""
    plugin = _plugin()
    plugin._store_stage_dir_for = None
    assert plugin._execute_code_context("ref") == ""      # 입력 안내는 사라지는 게 맞다

    context = plugin.on_pre_llm_call("sess-1", "질문")["context"]
    assert "[QAI_EXECUTE_CODE_OUTPUT]" in context, context


def main() -> int:
    print(f"  심볼릭 링크: {'확인함' if HAVE_SYMLINK else '건너뜀(비 posix)'}")
    print(f"  bwrap: {'있음' if HAVE_BWRAP else '없음 — 실행 검증은 건너뜁니다'}")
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
