"""엑셀을 **별도 프로세스**에서 만든다 — `python -m qai_utils.excel_worker`.

왜 프로세스인가
───────────────────────────────────────────────────────────────────────────────
openpyxl 은 순수 파이썬이라 엑셀을 쓰는 내내 GIL 을 쥐고 돈다. 스레드로 넘겨도
app_server 의 다른 스레드와 이벤트 루프가 GIL 을 나눠 써야 해서, 수십만 행을 쓰는
수십 초 동안 **화면 전체가 버벅였다**(다운로드 창이 뜨기 전까지). 결과 파일을 읽는
json.loads 는 아예 GIL 을 놓지 않는다.

별도 프로세스는 GIL 을 따로 가진다. app_server 쪽 스레드는 자식이 끝나기를 기다릴
뿐이라(GIL 을 놓고 잔다) 다른 요청이 그대로 돈다. 자식이 끝나면 쓴 메모리도 OS 로
전부 돌아간다 — 큰 엑셀 한 번이 서버 메모리 바닥을 올려 두지 않는다.

입출력
───────────────────────────────────────────────────────────────────────────────
    stdin   {"out": "<쓸 경로>", "fmt": "xlsx"|"csvzip"|"auto",
             "results": [["<result_id>", "<json 경로 또는 null>"], ...]}
    stdout  {"kind": "xlsx"|"zip", "rows": N, "sheets": N, "read_s": x, "build_s": y, "bytes": z}
    종료코드 0 성공 / 3 받을 표 없음 / 그 외 실패(stderr 에 이유)

결과가 하나면 그 결과의 시트 그대로, 여럿이면 목록 시트 + 번호 붙은 시트
(qai_utils.excel.combine_result_tabs). 화면 다운로드·전체 다운로드·메일 첨부가 모두
이 한 경로를 쓴다.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

EXIT_EMPTY = 3


def main() -> int:
    req = json.loads(sys.stdin.read() or "{}")
    out = Path(req["out"])

    from qai_utils.excel import (combine_result_tabs, tabs_to_xlsx_bytes, write_download,
                                 write_tabs_csv_zip)
    fmt = req.get("fmt") or "xlsx"

    t0 = time.monotonic()
    results = []
    for rid, path in req.get("results") or []:
        tabs = None
        if path:
            try:
                tabs = json.loads(Path(path).read_text(encoding="utf-8")).get("tabs") or None
            except FileNotFoundError:
                tabs = None                       # 그사이 보관기간 청소가 지웠다
        results.append((rid, tabs))
    t1 = time.monotonic()

    tabs = combine_result_tabs(results)
    if not tabs:
        return EXIT_EMPTY
    tmp = out.with_name(out.name + ".tmp")
    if fmt == "csvzip":
        write_tabs_csv_zip(tabs, tmp)
        kind = "zip"
    elif fmt == "auto":
        kind = write_download(tabs, tmp)
    else:
        tmp.write_bytes(tabs_to_xlsx_bytes(tabs))
        kind = "xlsx"
    size = tmp.stat().st_size
    tmp.replace(out)
    t2 = time.monotonic()

    print(json.dumps({
        "kind": kind,
        "rows": sum(len(t.get("rows") or []) for t in tabs),
        "sheets": len(tabs),
        "read_s": round(t1 - t0, 2),
        "build_s": round(t2 - t1, 2),
        "bytes": size,
    }))
    return 0


if __name__ == "__main__":
    # 실패하면 **반드시** 이유를 남긴다. 예외가 그냥 빠져나가면 Windows 콘솔 인코딩에 따라
    # 트레이스백 출력 자체가 실패해 부모에는 "종료코드 1" 만 남았다(원인을 못 봄).
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as e:                                    # noqa: BLE001
        import traceback
        traceback.print_exc(file=sys.stderr)
        print(f"{type(e).__name__}: {e}"[:500], file=sys.stderr, flush=True)
        raise SystemExit(1)
