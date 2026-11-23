"""문서 검색(RAG) 근거 페이지 이미지 — 파일명 해석과 S3 키 규칙을 **한곳에** 둔다.

RAGaaS 인덱스의 url 필드에는 링크가 아니라 문서를 파싱할 때 만든 **페이지 이미지 파일명**
이 들어 있다(예: "I52: Defect 등록 규칙_02.png"). 실제 이미지는 오브젝트 스토리지(S3)에
표준별 폴더로 올라간다:

    {QAI_RAG_IMAGE_PREFIX}{문서명}/{파일명}
    quality-standard/I52: Defect 등록 규칙/I52: Defect 등록 규칙_02.png

문서명 = 파일명에서 끝의 "_NN.png" 를 뗀 부분. 올리는 쪽(업로드 스크립트)과 읽는 쪽
(app_server /api/rag-images)이 **같은 함수(image_key)** 를 써야 어긋나지 않는다.

⚠️ 접두는 임시 다운로드 접두(QAI_S3_PREFIX, 기본 qai-exports/)와 **겹치면 안 된다** —
   s3_export.purge_old_exports 가 그 아래를 시간이 지나면 지운다.

⚠️ Windows 는 파일·폴더 이름에 ':' 등을 못 쓴다. PC 에 올린 실제 이름이 RAGaaS 값과
   다르면 QAI_RAG_IMAGE_CHAR_MAP 으로 바꿀 글자를 정한다(예: ":=_" 또는 ":=_,?=_").
   키를 만들 때 문서명·파일명 양쪽에 같은 규칙을 적용한다.
"""
from __future__ import annotations

import os
import re
from typing import Any

_PAGE_RE = re.compile(r"^(?P<stem>.+?)_(?P<page>\d{1,4})\.(?P<ext>png|jpe?g|webp|gif)$", re.I)
_EXT_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
              "webp": "image/webp", "gif": "image/gif"}
_BAD = re.compile(r"[\x00-\x1f\x7f/\\]")
MAX_NAME = 255


def prefix() -> str:
    p = (os.getenv("QAI_RAG_IMAGE_PREFIX") or "quality-standard/").strip()
    return p if not p or p.endswith("/") else p + "/"


def _char_map() -> list[tuple[str, str]]:
    raw = os.getenv("QAI_RAG_IMAGE_CHAR_MAP", "").strip()
    pairs = []
    for part in raw.split(","):
        if "=" in part:
            a, b = part.split("=", 1)
            if a:
                pairs.append((a, b))
    return pairs


def _apply_map(text: str) -> str:
    for a, b in _char_map():
        text = text.replace(a, b)
    return text


def split_files(value: Any) -> list[str]:
    """url 필드 값 → 파일명 목록. 목록이면 그대로, 문자열이면 쉼표로 나눈다. 순서 유지·중복 제거."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    out: list[str] = []
    for it in items:
        name = str(it or "").strip()
        if name and name not in out:
            out.append(name)
    return out


def parse(name: str) -> tuple[str, int | None]:
    """파일명 → (문서명, 쪽 번호). 규칙에 안 맞으면 (확장자 뗀 이름, None) — 쪽수를 지어내지 않는다."""
    m = _PAGE_RE.match(str(name or "").strip())
    if m:
        return m.group("stem").strip(), int(m.group("page"))
    return re.sub(r"\.[A-Za-z0-9]+$", "", str(name or "").strip()), None


def is_safe(name: str) -> bool:
    """화면이 보낸 파일명이 키로 써도 되는 모양인가 — 경로 조작·제어문자·이상한 확장자를 막는다."""
    name = str(name or "")
    if not name or len(name) > MAX_NAME or ".." in name or _BAD.search(name):
        return False
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext in _EXT_TYPES


def content_type(name: str) -> str:
    return _EXT_TYPES.get(str(name).rsplit(".", 1)[-1].lower(), "application/octet-stream")


def image_key(name: str) -> str:
    """RAGaaS 의 파일명 → S3 키. 업로드와 조회가 이 함수 하나를 쓴다."""
    title, _ = parse(name)
    return f"{prefix()}{_apply_map(title)}/{_apply_map(str(name).strip())}"


def evidence_docs(urls: list[Any]) -> list[dict[str, Any]]:
    """문서별 url 값 목록(검색 결과 순서) → 화면 카드용 [{title, files:[{name, page}], pages}].

    url 이 없는 문서는 뺀다(보여줄 이미지가 없다). 파일은 쪽 번호 순으로 정렬한다.
    """
    docs: list[dict[str, Any]] = []
    for value in urls:
        files = [n for n in split_files(value) if is_safe(n)]
        if not files:
            continue
        parsed = [(n, *parse(n)) for n in files]
        parsed.sort(key=lambda t: (t[2] is None, t[2] or 0, t[0]))
        title = parsed[0][1]
        docs.append({
            "title": title,
            "files": [{"name": n, "page": p} for n, _, p in parsed],
            "pages": [p for _, _, p in parsed if p is not None],
        })
    return docs


def pages_of(value: Any) -> list[int]:
    """모델에 줄 쪽 번호 목록 — 파일명에서 숫자만. 못 뽑는 파일은 건너뛴다."""
    pages = sorted({p for n in split_files(value) for _, p in [parse(n)] if p is not None})
    return pages
