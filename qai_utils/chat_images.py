"""입력창에 붙인 이미지 — 저장해 두고 Hermes 에 경로로 넘긴다(이미지 분석 요청).

흐름
───────────────────────────────────────────────────────────────────────────────
    화면  Ctrl+V 로 캡처를 붙이거나 [+] 로 골라서 → 질문과 함께 data URL 로 보낸다
    서버  이 모듈이 검사·저장 → 질문 끝에 "첨부 이미지: 경로" 안내를 붙여 Hermes 에
    Hermes vision_analyze(image_url=경로) 로 그림을 본다
          (.hermes/config.yaml — platform_toolsets.api_server 에 vision, auxiliary.vision 에 GaussO3.7)

어디에 두나 — HERMES_HOME/cache/images/wave/<thread_id>/
───────────────────────────────────────────────────────────────────────────────
Hermes 의 이미지 읽기(tools/image_source.py)는 터미널 백엔드가 로컬이 아니면 **미디어
캐시(HERMES_HOME/cache 등) 안의 파일만** 호스트에서 읽는다. 다른 경로는 샌드박스 안에서
읽으려다 실패한다. 그래서 백엔드 설정과 상관없이 읽히는 cache/ 아래에 둔다.

보관 — 대화 기록에는 이미지를 남기지 않는다(말풍선에 "이미지 N장 첨부" 한 줄만).
파일은 조회 결과와 같은 보관기간으로 지운다(qai_utils/retention.py 가 이 폴더도 쓴다).
"""

from __future__ import annotations

import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from qai_utils.voc import MAX_IMAGE_BYTES, MAX_IMAGES, MAX_TOTAL_BYTES, VocError, decode_images

__all__ = ["MAX_IMAGES", "MAX_IMAGE_BYTES", "MAX_TOTAL_BYTES", "ImageError", "root", "save", "agent_note", "stored_note"]


class ImageError(ValueError):
    """사용자에게 그대로 보여 줄 안내문."""


def root() -> Path:
    home = os.getenv("HERMES_HOME") or str(Path(__file__).resolve().parents[1] / ".hermes")
    return Path(home) / "cache" / "images" / "wave"


def save(thread_id: str, images: list[dict[str, Any]] | None) -> list[Path]:
    """[{name, data_url}] → 저장한 절대 경로들. 형식·장수·크기가 틀리면 ImageError."""
    if not images:
        return []
    try:
        decoded = decode_images(images)               # VOC 와 같은 규칙: PNG·JPG·GIF·WEBP, 5장, 장당 5MB, 합 15MB
    except VocError as e:
        raise ImageError(str(e)) from None
    safe_thread = re.sub(r"[^A-Za-z0-9_-]", "", str(thread_id))[:64] or "thread"
    folder = root() / safe_thread
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    paths = []
    for i, (name, data) in enumerate(decoded, 1):
        ext = name.rsplit(".", 1)[-1]
        path = folder / f"{stamp}_{uuid.uuid4().hex[:8]}_{i}.{ext}"
        path.write_bytes(data)
        paths.append(path.resolve())
    return paths


def agent_note(paths: list[Path]) -> str:
    """Hermes 에 보낼 질문 끝에 붙이는 안내. 경로를 그대로 vision_analyze 에 넘기게 한다."""
    if not paths:
        return ""
    lines = "\n".join(f"- {p}" for p in paths)
    return (
        f"\n\n[첨부 이미지 {len(paths)}장 — 사용자가 화면에 붙여 넣었다]\n{lines}\n"
        "이미지 내용이 필요하면 vision_analyze 에 위 경로를 image_url 로 넘겨 직접 본다. "
        "보지 않고 내용을 짐작하지 않는다. vision_analyze 를 쓸 수 없거나 실패하면 그 사실을 그대로 알린다."
    )


def stored_note(count: int) -> str:
    """대화 기록(내 말풍선)에 남기는 한 줄 — 이미지는 남기지 않는다."""
    return f"\n\n[이미지 {count}장 첨부]" if count else ""
