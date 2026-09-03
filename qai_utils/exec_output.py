"""샌드박스가 /output 에 쓴 파일을 호스트로 회수한다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
격리된 execute_code 가 계산한 결과를 밖으로 내보낼 길이 stdout 하나뿐이었다.
그런데 stdout 은 64KB 에서 잘리고(qai_utils/sandbox_check.MAX_OUTPUT_BYTES),
/work 와 /tmp 는 tmpfs 라 프로세스가 끝나면 통째로 사라진다. 즉 1만 행짜리 계산
결과를 **화면에 표로 띄울 방법이 없었다** — LLM 이 print 로 앞부분만 흘리고,
사용자는 엑셀로 받을 수도 없었다.

그래서 쓰기 가능한 bind 를 하나 낸다:

    /input    스테이징한 조회 결과      읽기전용   (exec_staging)
    /output   계산 결과를 내보내는 곳   읽기쓰기   (여기)

수거한 표는 qai_result 에 저장되고(result_id) 아티팩트 카드로 프론트에 뜬다 —
QAI 툴이 만든 표와 **같은 경로**다. 전체보기·엑셀 내려받기가 그대로 붙는다.

⚠️ /output 은 샌드박스가 **내용을 조종할 수 있는 유일한 곳**이다
───────────────────────────────────────────────────────────────────────────────
지금까지 샌드박스는 우리에게 stdout 문자열만 돌려줬다. 이제 파일을 돌려주므로,
그 파일을 우리가 여는 순간이 새로운 공격면이다. 특히:

  · 심볼릭 링크   `ln -s /etc/passwd /output/x.csv` 를 그대로 열면 호스트 파일을
                  읽어 LLM 과 화면에 그대로 실어 보낸다. 링크는 **건너뛴다**
                  (os.walk(followlinks=False) + islink + realpath 포함검사).
  · 특수 파일     FIFO 를 열면 read 가 영원히 안 끝나 훅이 멈춘다 → 정규 파일만.
  · 크기·개수     디스크와 메모리를 다 먹을 수 있다 → 상한을 건다.
  · 확장자        수거 대상은 표(.csv/.json)뿐이다. 그 외는 무시한다.

하드링크로 호스트 파일을 끌어오는 건 커널이 막는다 — link(2) 는 원본과 대상이
같은 마운트가 아니면 EXDEV 다. /output 은 그 자체가 독립 bind 마운트라 다른
마운트(/usr, python bind 들)에서 링크를 걸 수 없다.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import time
import uuid
from pathlib import Path
from typing import Any

# ── 상한 ──────────────────────────────────────────────────────────────────────
# 넘치면 **자르고 알린다**. 조용히 자르면 LLM 이 전수 결과인 줄 알고 틀린 답을 낸다
# (exec_staging 의 15행 문제와 같은 교훈).
MAX_FILES = 20
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_ROWS_PER_TABLE = 100_000

TABLE_SUFFIXES = (".csv", ".json")

# HTML 은 표가 아니다 — 사내 메일 API 의 **본문**으로 쓸 조각이라, 표로 파싱하지 않고
# 원문 그대로 꺼내 화면에 미리보기로 띄운다(프론트에서 격리된 iframe).
HTML_SUFFIXES = (".html", ".htm")
ALLOWED_SUFFIXES = TABLE_SUFFIXES + HTML_SUFFIXES

# 사내 메일 API 의 본문 제한. 이 값을 넘으면 **거절당한다** — 여기서 막지는 않고
# 크기를 알려서 LLM 과 사용자가 판단하게 한다(자르면 미리보기가 실제 메일과 달라져
# 미리보기의 의미가 없다).
MAIL_BODY_LIMIT = 1024 * 1024

MAX_HTML_DOCS = 3
# 전송 상한은 메일 제한보다 넉넉해야 한다 — 같은 값으로 두면 "제한을 넘었다" 를
# 알려주기도 전에 우리가 먼저 걸러내서, LLM 이 얼마나 넘었는지 모른 채 헤맨다.
MAX_HTML_BYTES = 2 * MAIL_BODY_LIMIT

# 회수하지 못한 폴더가 쌓이지 않게 한다(훅은 돌았는데 결과 훅이 안 오는 경우).
TTL_SECONDS = 6 * 3600


def output_root() -> Path:
    """qai_staging 과 같은 규칙(레포 루트 기준)."""
    root = Path(__file__).resolve().parents[1] / "qai_exec_output"
    root.mkdir(parents=True, exist_ok=True)
    try:
        # bwrap 은 uid 를 떨어뜨린 뒤에 돌기 때문에(setpriv → bwrap 순서) 샌드박스
        # uid 가 이 폴더를 **지나갈 수** 있어야 한다. 못 지나가면 bind 자체가 실패한다:
        #     bwrap: Can't find source path ...: Permission denied
        os.chmod(root, 0o755)
    except OSError:
        pass
    return root


def cleanup_expired(*, now: float | None = None) -> int:
    """TTL 지난 출력 폴더를 지운다. 지운 개수를 돌려준다. 실패는 무시한다."""
    now = time.time() if now is None else now
    removed = 0
    try:
        entries = list(output_root().iterdir())
    except Exception:
        return 0
    for path in entries:
        try:
            if not path.is_dir():
                continue
            if now - path.stat().st_mtime <= TTL_SECONDS:
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
        except Exception:
            continue
    return removed


def make_output_dir(task_id: str) -> Path:
    """이번 execute_code 가 쓸 빈 폴더를 만든다.

    task_id 로 이름을 잡는다 — 실행기(sandbox_exec.wrap)가 아는 키가 그것뿐이라
    handoff 도 같은 키를 쓴다. 한 턴에 execute_code 가 병렬로 여러 번 불리면 같은
    폴더를 나눠 쓰는데(exist_ok), 그때는 수거 시 파일이 합쳐진다 — 섞여도 각 파일이
    독립된 표라 위험하지 않다.

    ⚠️ 폴더 자체는 지우고 다시 만들지 **않는다**. 병렬 호출 중간에 지우면 앞선
       호출이 쓰던 결과가 사라진다.
    """
    cleanup_expired()
    safe = "".join(ch for ch in str(task_id or "") if ch.isalnum() or ch in "-_")[:80]
    if not safe:
        safe = "task_" + uuid.uuid4().hex[:12]
    path = output_root() / safe
    path.mkdir(parents=True, exist_ok=True)
    return path


def discard(path: str | os.PathLike | None) -> None:
    """수거가 끝난(또는 실패한) 폴더를 지운다. 절대 예외를 내지 않는다."""
    if not path:
        return
    try:
        shutil.rmtree(str(path), ignore_errors=True)
    except Exception:
        pass


# ── 수거 ──────────────────────────────────────────────────────────────────────
def _safe_files(out_dir: Path) -> tuple[list[Path], list[str]]:
    """/output 안에서 **열어도 되는** 정규 파일만 고른다. 반환 (파일들, 건너뛴 사유들).

    샌드박스가 만든 것이므로 이름·종류·링크를 전부 의심한다. 통과 조건:
      1. 심볼릭 링크가 아니다(디렉터리 링크도 따라가지 않는다)
      2. 정규 파일이다(FIFO/소켓/디바이스 아님)
      3. realpath 가 out_dir 안에 있다
      4. 확장자가 화이트리스트에 있다
      5. 크기가 상한 안이다

    1과 3은 겹친다 — 일부러 그렇게 뒀다. 변이 시험에서 확인한 것:

        1을 지우면  → 3이 /etc/passwd 유출을 막는다("출력 폴더 밖" 으로 걸림)
        3을 지우면  → 1과 디렉터리 pruning 이 다 막는다(현재 테스트 전부 통과)

    즉 지금은 3이 도달 불가능한 세 번째 겹이다. 그래도 남긴다 — 위 두 줄이 바로,
    한쪽을 건드리면 다른 쪽만 남는다는 증거다. 한 겹만 두면 그 한 줄을 지우는
    순간 구멍이 뚫린다.
    """
    skipped: list[str] = []
    picked: list[Path] = []
    try:
        root_real = os.path.realpath(str(out_dir))
    except OSError:
        return [], ["출력 폴더 경로를 확인할 수 없습니다."]

    found: list[Path] = []
    for parent, dirs, names in os.walk(str(out_dir), followlinks=False):
        # 링크된 하위 디렉터리는 아예 내려가지 않는다(followlinks=False 는 따라가지
        # 않을 뿐, 목록에는 남는다).
        for name in list(dirs):
            if os.path.islink(os.path.join(parent, name)):
                dirs.remove(name)
                skipped.append(f"{name}/ — 심볼릭 링크라 무시했습니다.")
        for name in names:
            found.append(Path(parent) / name)

    found.sort(key=lambda p: str(p))
    total = 0
    for path in found:
        rel = os.path.relpath(str(path), str(out_dir))
        if len(picked) >= MAX_FILES:
            skipped.append(f"{rel} — 파일 개수 상한({MAX_FILES}개)을 넘었습니다.")
            continue
        try:
            info = os.lstat(str(path))
        except OSError as e:
            skipped.append(f"{rel} — 파일 정보를 읽지 못했습니다({type(e).__name__}).")
            continue
        if stat.S_ISLNK(info.st_mode):
            skipped.append(f"{rel} — 심볼릭 링크라 무시했습니다.")
            continue
        if not stat.S_ISREG(info.st_mode):
            skipped.append(f"{rel} — 정규 파일이 아니라 무시했습니다.")
            continue
        try:
            real = os.path.realpath(str(path))
        except OSError:
            skipped.append(f"{rel} — 경로를 확인할 수 없어 무시했습니다.")
            continue
        if real != root_real and not real.startswith(root_real + os.sep):
            skipped.append(f"{rel} — 출력 폴더 밖을 가리켜 무시했습니다.")
            continue
        if path.suffix.lower() not in ALLOWED_SUFFIXES:
            skipped.append(f"{rel} — {'/'.join(ALLOWED_SUFFIXES)} 만 표로 수거합니다.")
            continue
        if info.st_size > MAX_FILE_BYTES:
            skipped.append(f"{rel} — 파일이 상한({MAX_FILE_BYTES // 1024 // 1024}MB)보다 큽니다.")
            continue
        if total + info.st_size > MAX_TOTAL_BYTES:
            skipped.append(f"{rel} — 총 크기 상한({MAX_TOTAL_BYTES // 1024 // 1024}MB)에 걸렸습니다.")
            continue
        total += info.st_size
        picked.append(path)
    return picked, skipped


def _df_to_tab(title: str, df) -> dict:
    """DataFrame → 프론트가 아는 tab 형식.

    qai_utils.common._to_tabs_sync 와 같은 규칙이되(inf/NaN → None, 측정값 컬럼은
    fmt_float) 두 가지가 다르다:

      · **빈 표도 버리지 않는다.** "UCL 초과 행이 0건" 은 그 자체가 답이라, 표가
        사라지면 사용자는 계산이 안 된 것으로 읽는다.
      · **object 로 캐스팅한 뒤** None 을 넣는다. float 컬럼에 그냥 where(...,None)
        을 걸면 dtype 이 float 이라 None 이 다시 NaN 이 된다(pandas 3 에서 실측).
        NaN 은 JSON 표준이 아니라서, 그대로 카드로 보내면 프론트의 JSON.parse 가
        통째로 죽는다 — 표가 안 뜨는 게 아니라 응답이 깨진다.
      · 날짜를 여기서 문자열로 바꾼다. save_result 는 SafeEncoder 가 isoformat 으로
        바꿔 주지만, 저장에 실패해 tabs 를 카드에 직접 실어 보내는 폴백 경로는
        표준 json 이라 Timestamp 하나에 통째로 죽는다. 두 경로가 같은 값을 내도록
        미리 맞춘다(프론트가 이미 ISO 문자열을 받고 있다).
    """
    import pandas as pd

    from qai_utils.common import fmt_float, is_spec_column

    clean = df.replace({float("inf"): None, float("-inf"): None})
    for column in clean.columns:
        if pd.api.types.is_datetime64_any_dtype(clean[column]):
            clean[column] = clean[column].map(
                lambda v: None if pd.isna(v) else v.isoformat())
    clean = clean.astype(object).where(pd.notna(clean), None)
    for column in clean.columns:
        if is_spec_column(column):
            clean[column] = clean[column].apply(fmt_float)
    return {
        "title": title,
        "columns": [{"field": str(c), "label": str(c)} for c in clean.columns],
        "rows": clean.to_dict(orient="records"),
    }


def _tabs_from_file(path: Path, title: str) -> tuple[list[dict], bool]:
    """파일 하나 → tab 목록. 반환 (tabs, 행이 잘렸는가). 못 읽으면 예외를 낸다."""
    import pandas as pd

    if path.suffix.lower() == ".csv":
        frame = pd.read_csv(path)
        return _clip([_df_to_tab(title, frame)])

    text = path.read_text(encoding="utf-8", errors="replace")
    # ⚠️ parse_constant 로 NaN/Infinity 를 None 으로 바꾼다. 파이썬 json 은 이것들을
    #    **관대하게 읽어 주지만**(표준이 아닌데도) 그대로 두면 아래 tabs 통과 경로가
    #    NaN 을 그대로 카드로 실어 보내고, 프론트의 JSON.parse 는 거기서 죽는다.
    #    df.to_json() 이 만든 파일이 아니라 손으로 만든 JSON 이면 실제로 들어온다.
    data = json.loads(text, parse_constant=lambda _name: None)

    # 1) 우리 형식 그대로 — LLM 이 tabs 를 직접 만들어 저장한 경우
    if isinstance(data, dict) and isinstance(data.get("tabs"), list):
        tabs = []
        for index, raw in enumerate(data["tabs"]):
            if not isinstance(raw, dict):
                continue
            rows = raw.get("rows")
            if not isinstance(rows, list):
                continue
            columns = raw.get("columns")
            if not (isinstance(columns, list) and columns):
                keys: list[str] = []
                for row in rows:
                    if isinstance(row, dict):
                        keys += [k for k in row if k not in keys]
                columns = list(keys)
            fields = [c.get("field") if isinstance(c, dict) else c for c in columns]
            tabs.append({
                "title": str(raw.get("title") or (title if index == 0 else f"{title} ({index + 1})")),
                "columns": [{"field": str(f), "label": str(f)} for f in fields],
                "rows": [r for r in rows if isinstance(r, dict)],
            })
        if tabs:
            return _clip(tabs)
        raise ValueError("tabs 가 비어 있거나 rows 를 찾지 못했습니다.")

    # 2) pandas to_json(orient="table") — 스테이징 파일과 같은 모양이라 흔하다
    if isinstance(data, dict) and isinstance(data.get("schema"), dict) \
            and isinstance(data.get("data"), list):
        from io import StringIO
        return _clip([_df_to_tab(title, pd.read_json(StringIO(text), orient="table"))])

    # 3) records / 컬럼 dict
    if isinstance(data, list):
        return _clip([_df_to_tab(title, pd.DataFrame(data))])
    if isinstance(data, dict):
        return _clip([_df_to_tab(title, pd.DataFrame(data))])

    raise ValueError("표로 읽을 수 없는 JSON 입니다(리스트나 객체여야 합니다).")


def _clip(tabs: list[dict]) -> tuple[list[dict], bool]:
    """행 상한을 적용한다. 자른 표는 제목에 그 사실을 적는다."""
    clipped = False
    for tab in tabs:
        rows = tab.get("rows") or []
        if len(rows) > MAX_ROWS_PER_TABLE:
            tab["rows"] = rows[:MAX_ROWS_PER_TABLE]
            tab["title"] = f"{tab.get('title')} (상위 {MAX_ROWS_PER_TABLE:,}행)"
            clipped = True
    return tabs, clipped


def _html_from_file(path: Path, title: str) -> dict[str, Any]:
    """HTML 파일 하나 → 미리보기 조각. **파싱하지 않고 원문 그대로** 싣는다.

    손대면 안 되는 이유: 이건 사내 메일 API 의 본문으로 그대로 나갈 조각이다.
    우리가 정리하거나 다듬으면 화면 미리보기와 실제 메일이 달라져서, 미리보기를
    보는 목적 자체가 없어진다.

    bytes 를 같이 실어 준다 — 메일 본문 크기 제한(MAIL_BODY_LIMIT)이 있어서
    "무엇이 담겼나" 만큼 "얼마나 큰가" 가 중요하다.
    """
    raw = path.read_bytes()
    return {
        "title": title,
        "html": raw.decode("utf-8", "replace"),
        "bytes": len(raw),
    }


def collect(out_dir: str | os.PathLike) -> dict[str, Any]:
    """/output 폴더를 훑어 표와 HTML 을 꺼낸다. **예외를 밖으로 내지 않는다.**

    반환 {"tabs": [...], "html": [...], "files": [...], "skipped": [...], "truncated": bool}

    여기서 터지면 execute_code 의 결과 자체가 사라진다 — 수거는 덤이지 실행의
    전제가 아니다(_prepare_execute_code_staging 과 같은 원칙).
    """
    report: dict[str, Any] = {"tabs": [], "html": [], "files": [], "skipped": [],
                              "truncated": False}
    try:
        base = Path(str(out_dir))
        if not base.is_dir():
            return report
        files, skipped = _safe_files(base)
        report["skipped"] = skipped
        for path in files:
            rel = os.path.relpath(str(path), str(base))
            title = path.stem or rel

            if path.suffix.lower() in HTML_SUFFIXES:
                if len(report["html"]) >= MAX_HTML_DOCS:
                    report["skipped"].append(
                        f"{rel} — HTML 은 {MAX_HTML_DOCS}개까지만 미리보기합니다.")
                    continue
                try:
                    doc = _html_from_file(path, title)
                except Exception as e:                            # noqa: BLE001
                    report["skipped"].append(
                        f"{rel} — HTML 을 읽지 못했습니다: {type(e).__name__}: {e}")
                    continue
                if doc["bytes"] > MAX_HTML_BYTES:
                    report["skipped"].append(
                        f"{rel} — HTML 이 상한({MAX_HTML_BYTES // 1024 // 1024}MB)보다 큽니다"
                        f"({doc['bytes'] / 1024 / 1024:.1f}MB).")
                    continue
                report["html"].append(doc)
                report["files"].append(rel)
                continue

            try:
                tabs, clipped = _tabs_from_file(path, title)
            except Exception as e:                                # noqa: BLE001
                report["skipped"].append(f"{rel} — 표로 읽지 못했습니다: {type(e).__name__}: {e}")
                continue
            report["tabs"].extend(tabs)
            report["files"].append(rel)
            report["truncated"] = report["truncated"] or clipped
    except Exception as e:                                        # noqa: BLE001
        report["skipped"].append(f"수거 중 오류: {type(e).__name__}: {e}")
    return report


def collect_tabs(out_dir: str | os.PathLike) -> dict[str, Any]:
    """collect() 의 옛 이름. HTML 이 붙기 전 호출부가 남아 있을 수 있어 남겨 둔다."""
    return collect(out_dir)
