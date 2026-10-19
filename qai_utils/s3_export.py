"""결과 파일을 사내 오브젝트 스토리지로 내보낸다 — **요청이 올 때만**.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
`/api/result/{id}/excel` 은 결과 전체를 메모리에 올리고 openpyxl 객체 그래프를
통째로 만든 뒤 바이트까지 들고 있는다. 세 겹이 동시에 뜨는데, 대형 조회 1건이
≈0.57GB 다(.hermes/config.yaml 의 max_parallel_tool_calls 주석). 게다가 그
프로세스는 MCP 서버(/mcp, /mcp-sql, /mcp-rag)와 에이전트 턴을 같이 이고 있어서,
다운로드가 메모리를 먹으면 **툴 호출이 같이 죽는다.**

밖(외부 MCP 클라이언트)에 링크를 열어주면 동시 요청 수를 우리가 통제할 수 없다.
그래서 바이트가 app_server 를 지나지 않게 한다 — S3 로 올리고 presigned 로 보낸다.

왜 게으른가(lazy)
───────────────────────────────────────────────────────────────────────────────
대부분의 결과는 **아무도 받아가지 않는다.** 저장할 때마다 올리면 쓰지도 않을
파일로 버킷이 찬다. 그래서 링크를 실제로 누른 순간에 올린다:

    툴 호출        토큰 행 하나(DB). S3 는 건드리지 않는다.
    링크 클릭 ①    여기서 올린다 → presigned 발급
    링크 클릭 ②    이미 있으니 presigned 만 재발급

대가는 첫 클릭이 느리다는 것 하나다(그 순간 변환+업로드가 일어난다).

⚠️ 로컬이 여전히 원본이다
───────────────────────────────────────────────────────────────────────────────
`qai_result` 를 S3 로 **옮기는 게 아니다.** UI·툴·exec_staging·retention 이 전부
파일시스템을 전제로 돌고, 특히 `resolve_ref` 의 `glob("*_{ref}-*.json")` 은 S3 에
대응물이 없다(LIST 로 흉내내려면 버킷 전체를 뒤져야 한다). 여기서 만드는 건
**내보내기용 사본**이고, 내부 경로는 S3 의 존재를 모른다.

⚠️ S3 수명 > 토큰 수명
───────────────────────────────────────────────────────────────────────────────
버킷 라이프사이클이 다운로드 토큰 TTL(기본 1시간)보다 짧으면 "토큰은 살아 있는데
객체가 없는" 상태가 생긴다. 버킷은 24시간 이상으로 잡을 것.

환경변수
───────────────────────────────────────────────────────────────────────────────
    QAI_S3_ENDPOINT      사내 오브젝트 스토리지 주소(필수). 없으면 기능이 꺼진다.
    QAI_S3_BUCKET        버킷 이름(필수)
    QAI_S3_ACCESS_KEY / QAI_S3_SECRET_KEY
    QAI_S3_REGION        기본 us-east-1 (S3 호환 구현은 대개 무시한다)
    QAI_S3_PREFIX        기본 "qai-exports/"
    QAI_S3_URL_TTL       presigned 수명(초). 기본 30 — 리다이렉트 직후 소비되므로 짧게.
    QAI_S3_VERIFY_TLS    off/0/false 면 인증서 검증을 끈다(사내 사설 CA 대비)
"""

from __future__ import annotations

import csv
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from qai_utils.common import RESULT_DIR

__all__ = ["enabled", "missing_config", "export_url", "object_key"]

_FALSY = frozenset({"0", "off", "false", "no"})

_client_lock = threading.Lock()
_client: Any = None


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def missing_config() -> list[str]:
    """비어 있는 필수 환경변수 이름들. 진단용(`/api/diag/*` 에서 그대로 보여준다)."""
    return [n for n in ("QAI_S3_ENDPOINT", "QAI_S3_BUCKET",
                        "QAI_S3_ACCESS_KEY", "QAI_S3_SECRET_KEY") if not _env(n)]


def enabled() -> bool:
    return not missing_config()


def _get_client():
    """boto3 클라이언트 하나를 만들어 재사용한다(스레드 안전)."""
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            import boto3
            from botocore.config import Config

            _client = boto3.client(
                "s3",
                endpoint_url=_env("QAI_S3_ENDPOINT"),
                aws_access_key_id=_env("QAI_S3_ACCESS_KEY"),
                aws_secret_access_key=_env("QAI_S3_SECRET_KEY"),
                region_name=_env("QAI_S3_REGION", "us-east-1"),
                verify=_env("QAI_S3_VERIFY_TLS", "on").lower() not in _FALSY,
                # S3 호환 구현은 virtual-host 스타일을 못 받는 경우가 많다.
                config=Config(s3={"addressing_style": "path"},
                              retries={"max_attempts": 3, "mode": "standard"}),
            )
    return _client


def object_key(result_id: str, fmt: str) -> str:
    prefix = _env("QAI_S3_PREFIX", "qai-exports/")
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    return f"{prefix}{result_id}.{fmt}"


# ── 로컬 결과 → 파일 ──────────────────────────────────────────────────────────

def _read_tabs(result_id: str) -> list[dict]:
    import json
    path = RESULT_DIR / f"{result_id}.json"
    if not path.exists():
        raise FileNotFoundError(f"결과 파일이 없습니다: {result_id}")
    from qai_utils.common import ensure_loadable
    ensure_loadable(result_id)              # 통째로 읽기엔 크면 ResultTooLarge
    return json.loads(path.read_text(encoding="utf-8")).get("tabs", [])


def _write_csv(tabs: list[dict], dest: Path) -> None:
    """표 하나를 CSV 로 쓴다. **행 단위로 흘려 쓴다** — 메모리에 문자열을 쌓지 않는다.

    ⚠️ 표가 여럿이면 거절한다. CSV 는 표 하나를 담는 형식이라, 첫 표만 쓰면
       **조용히 잘리는** 것이 된다 — 이 저장소가 가장 경계하는 실패 방식이다
       (exec_staging docstring 의 "15행 문제"). 그때는 xlsx 로 받게 안내한다.
    """
    if not tabs:
        raise ValueError("내보낼 표가 없습니다.")
    if len(tabs) > 1:
        raise ValueError(
            f"표가 {len(tabs)}개라 CSV 로 담을 수 없습니다. xlsx 로 요청하세요 "
            f"(CSV 로 주면 첫 표만 나가 나머지가 조용히 사라집니다).")

    tab = tabs[0]
    columns = list(tab.get("columns") or [])
    rows = tab.get("rows") or []
    if not columns and rows and isinstance(rows[0], dict):
        columns = list(rows[0].keys())

    # utf-8-sig: 엑셀이 BOM 없는 UTF-8 CSV 의 한글을 깨뜨린다(사내 표준 환경 기준).
    with dest.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        for row in rows:
            if isinstance(row, dict):
                writer.writerow([row.get(c, "") for c in columns])
            else:
                writer.writerow(list(row))


def _write_xlsx(tabs: list[dict], dest: Path) -> None:
    """메일 첨부·화면 다운로드와 **같은 함수**를 쓴다.

    두 곳에 같은 변환을 적으면 한쪽만 고쳐져 서로 다른 엑셀이 나간다
    (app_server.download_excel 에 같은 경고가 있다).

    ⚠️ 이건 통째로 메모리에 만든다(openpyxl 객체 그래프). 다만 **게으른 업로드라
       결과당 한 번만** 일어나고, 그 뒤 다운로드는 S3 가 받는다. 큰 결과는 CSV 를
       권하는 이유가 이것이다.
    """
    from qai_utils.excel import tabs_to_xlsx_bytes
    dest.write_bytes(tabs_to_xlsx_bytes(tabs))


def _write_json(tabs: list[dict], dest: Path) -> None:
    """저장된 결과를 **원본 구조 그대로** 내보낸다 — Agent 가 받아 쓰는 형식.

    왜 따로 두나
    ───────────────────────────────────────────────────────────────────────────
    xlsx 는 사람이 엑셀로 여는 용도다. 외부 Agent(OpenCode·Roo 등)가 받아서
    분석하려면 바이너리라 openpyxl 이 있어야 하고, 내용을 눈으로 확인할 수도 없다.
    csv 는 표를 하나밖에 못 담는다.

    json 은 둘 다 없다 — 표준 라이브러리로 읽히고, 표 여러 개가 그대로 들어가고,
    타입이 보존된다(csv 는 LOT_ID '007' 이 숫자 7 이 된다).

    구조는 qai_result/*.json 과 **같다**: {"tabs": [{title, columns, rows}, ...]}
    받는 쪽은 json.load 한 번이면 되고, 표 하나를 DataFrame 으로 만들려면
    pd.DataFrame(doc["tabs"][0]["rows"]) 로 끝난다.
    """
    import json as _json
    dest.write_text(
        _json.dumps({"tabs": tabs}, ensure_ascii=False, default=str),
        encoding="utf-8",
    )


_WRITERS = {"csv": _write_csv, "xlsx": _write_xlsx, "json": _write_json}


# ── 업로드 + 링크 ─────────────────────────────────────────────────────────────

def _exists(client, bucket: str, key: str) -> bool:
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except Exception:                                             # noqa: BLE001
        # 404 든 권한 오류든 "없는 것으로 보고 올려본다" — 올리기가 실패하면
        # 거기서 제대로 된 오류가 난다. 여기서 종류를 가리려다 botocore 예외
        # 계층에 의존하면 구현체(MinIO/Ceph)마다 달라진다.
        return False


_CONTENT_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "json": "application/json; charset=utf-8",
}


def export_url(result_id: str, fmt: str = "xlsx", *, strict: bool = True,
               filename: str | None = None) -> str:
    """필요하면 올리고, presigned URL 을 돌려준다.

    호출 순서가 곧 게으른 업로드다:
        head_object 로 있는지 본다 → 없으면 지금 만들어 올린다 → presigned 발급

    기본이 xlsx 인 이유 — 제품의 나머지가 전부 xlsx 다
    ───────────────────────────────────────────────────────────────────────────
    화면 다운로드(`/api/result/{id}/excel`)도 메일 첨부도 `tabs_to_xlsx_bytes` 하나를
    쓴다. 내보내기만 csv 로 두면 **같은 결과가 경로에 따라 다른 형식으로 나간다.**
    게다가 표가 여러 개인 결과가 흔한데(실측) csv 는 그걸 담지 못해서, 기본값으로
    두면 첫 클릭에서 에러가 난다.

    csv 는 표가 하나인 대용량 결과를 받을 때 `?fmt=csv` 로 고르는 선택지로 남긴다 —
    그쪽은 행 단위로 흘려 써서 메모리가 행 수와 무관하게 상수다.

    strict=False 면 csv → xlsx 자동 승격
    ───────────────────────────────────────────────────────────────────────────
    토큰에 적힌 fmt 는 **발급할 때 우리가 추측한 값**이지 사용자가 고른 것이 아니다.
    그 값 때문에 거절하면 고르지도 않은 형식으로 막히는 셈이다(기본을 xlsx 로 바꾼
    뒤에도 그 전에 발급된 csv 토큰들이 계속 걸렸다).

    xlsx 로 바꾸는 것은 **잘라내는 게 아니다** — 표 2개가 시트 2개로 전부 담긴다.
    이 함수가 막으려던 것은 "csv 로 주면 첫 표만 나가고 나머지가 조용히 사라지는"
    쪽이지 형식 자체가 아니다. 사용자가 `?fmt=csv` 로 명시했을 때만 그대로 지킨다.
    """
    fmt = (fmt or "xlsx").lower()
    if fmt not in _WRITERS:
        raise ValueError(f"지원하지 않는 형식입니다: {fmt} (csv, xlsx, json)")
    if not enabled():
        raise RuntimeError(f"오브젝트 스토리지 설정이 없습니다: {', '.join(missing_config())}")

    client = _get_client()
    bucket = _env("QAI_S3_BUCKET")
    key = object_key(result_id, fmt)

    if not _exists(client, bucket, key):
        tabs = _read_tabs(result_id)

        # 여기서야 표 개수를 안다 — 승격 판정을 이 한 자리에서 한다.
        if fmt == "csv" and len(tabs) > 1 and not strict:
            fmt = "xlsx"
            key = object_key(result_id, fmt)
            print(f"[s3] csv→xlsx 승격 result_id={result_id} 표={len(tabs)}개", flush=True)

        # 승격했더니 이미 올라가 있을 수 있다(앞선 요청이 xlsx 로 받아 갔다면).
        if not _exists(client, bucket, key):
            # 임시 파일로 쓴 뒤 upload_file 로 넘긴다 — boto3 가 파일을 흘려 보내므로
            # 바이트열을 메모리에 통째로 들고 있지 않는다(CSV 경로의 핵심).
            with tempfile.TemporaryDirectory() as tmp:
                staged = Path(tmp) / f"{result_id}.{fmt}"
                _WRITERS[fmt](tabs, staged)
                client.upload_file(
                    str(staged), bucket, key,
                    ExtraArgs={"ContentType": _CONTENT_TYPES[fmt]},
                )
                print(f"[s3] 업로드 {key} ({staged.stat().st_size:,}B)", flush=True)

    name = filename or f"{result_id}.{fmt}"
    try:
        ttl = max(10, int(_env("QAI_S3_URL_TTL", "30")))
    except ValueError:
        ttl = 30
    return client.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": bucket,
            "Key": key,
            # 받는 쪽 파일명을 고정한다 — 안 주면 키 이름 그대로 저장된다.
            "ResponseContentDisposition": f'attachment; filename="{name}"',
        },
        ExpiresIn=ttl,
    )
