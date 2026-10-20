"""VOC(사용자 의견) — 화면의 [VOC] 창에서 관리자에게 메일로 보낸다.

무엇을 하나
───────────────────────────────────────────────────────────────────────────────
    유형      데이터 추가 / UI 오류 / 기타 개선
    보내는 이  내 이름으로(본인 계정이 발신자 — 관리자가 바로 회신할 수 있다)
              익명(첫 번째 관리자 계정이 관리자들에게 보낸다 — 메일 어디에도 보낸 사람이 없다)
    첨부      캡처해 붙여넣은 이미지(최대 MAX_IMAGES 장)

⚠️ **아무것도 저장하지 않는다(DB·파일 모두).** 익명이라고 해 놓고 어딘가에 남기면 약속이
   깨진다. 그래서 실명 VOC 도 저장하지 않는다 — 기록은 관리자 메일함이 전부다.
   첨부 이미지는 발송하는 동안만 임시 폴더에 두고 바로 지운다.

받는 사람은 QAI_VOC_ADMINS(쉼표로 구분, 아이디 또는 메일 주소)로 바꾼다. 없으면 기본 두 명.
"""

from __future__ import annotations

import base64
import binascii
import html
import os
import re
import threading
import time

VOC_TYPES = ("데이터 추가", "UI 오류", "기타 개선")
# 시험 기간에는 한 명에게만 보낸다. 정식으로 열 때 아래 줄을 되살린다(또는 QAI_VOC_ADMINS).
# DEFAULT_ADMINS = ("eunwooo.lee@samsung.com", "jihyunio.ryu@samsung.com")
DEFAULT_ADMINS = ("eunwooo.lee@samsung.com",)

MAX_TITLE = 100
MAX_TEXT = 5000                 # 내용 글자 수
MAX_IMAGES = 5
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_TOTAL_BYTES = 15 * 1024 * 1024
MIN_INTERVAL_SEC = 30           # 같은 사람 연속 발송 간격(도배 방지)

_IMAGE_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
_DATA_URL = re.compile(r"^data:(image/[a-z+]+);base64,(.+)$", re.S)


class VocError(ValueError):
    """사용자에게 그대로 보여 줄 안내문."""


def admins() -> list[str]:
    """받는 사람 메일 주소들. 아이디만 적었으면 @samsung.com 을 붙인다."""
    raw = str(os.environ.get("QAI_VOC_ADMINS", "") or "").strip()
    items = [x.strip() for x in raw.split(",") if x.strip()] if raw else list(DEFAULT_ADMINS)
    return [x if "@" in x else f"{x}@samsung.com" for x in items]


def decode_images(images: list[dict] | None) -> list[tuple[str, bytes]]:
    """[{name, data_url}] → [(파일 이름, 바이트)]. 형식·개수·크기를 검사한다."""
    images = list(images or [])
    if len(images) > MAX_IMAGES:
        raise VocError(f"이미지는 {MAX_IMAGES}장까지 붙일 수 있습니다.")
    out: list[tuple[str, bytes]] = []
    total = 0
    for i, img in enumerate(images, 1):
        m = _DATA_URL.match(str((img or {}).get("data_url") or ""))
        if not m or m.group(1) not in _IMAGE_EXT:
            raise VocError("PNG·JPG·GIF·WEBP 이미지만 붙일 수 있습니다.")
        try:
            data = base64.b64decode(m.group(2), validate=False)
        except (binascii.Error, ValueError):
            raise VocError("이미지를 읽지 못했습니다. 다시 붙여넣어 주세요.")
        if len(data) > MAX_IMAGE_BYTES:
            raise VocError(f"이미지 한 장은 {MAX_IMAGE_BYTES // 1048576}MB 까지입니다.")
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise VocError(f"이미지는 합쳐서 {MAX_TOTAL_BYTES // 1048576}MB 까지입니다.")
        out.append((f"capture_{i}.{_IMAGE_EXT[m.group(1)]}", data))
    return out


def build_mail(*, voc_type: str, title: str, text: str, sender: str | None, sent_at: str,
               image_names: list[str], client: str = "") -> tuple[str, str]:
    """(제목, HTML 본문). sender=None 이면 익명. 메일 HTML 은 인라인 스타일만 쓴다."""
    subject = f"[WAVE VOC][{voc_type}] {title}"
    while len(subject.encode("utf-8")) > 290:          # Knox 제목 300 bytes 제한
        subject = subject[:-2] + "…"
    who = html.escape(sender) if sender else "익명"
    rows = [("유형", html.escape(voc_type)), ("제목", html.escape(title)), ("보낸 사람", who),
            ("보낸 시각", html.escape(sent_at))]
    if image_names:
        rows.append(("첨부 이미지", html.escape(", ".join(image_names))))
    if client:
        rows.append(("브라우저", html.escape(client[:200])))
    head = "".join(
        f'<tr><td style="padding:6px 12px;color:#64748b;white-space:nowrap;vertical-align:top">{k}</td>'
        f'<td style="padding:6px 12px;color:#0f172a">{v}</td></tr>' for k, v in rows)
    body = html.escape(text).replace("\n", "<br>")
    page = (
        '<div style="font-family:Malgun Gothic,Apple SD Gothic Neo,sans-serif;font-size:14px;line-height:1.7">'
        '<p style="margin:0 0 12px;font-size:16px;font-weight:700;color:#0f172a">WAVE VOC</p>'
        f'<table style="border-collapse:collapse;border:1px solid #e2e8f0;margin-bottom:14px">{head}</table>'
        f'<div style="padding:14px 16px;border:1px solid #e2e8f0;border-radius:6px;background:#f8fafc;'
        f'color:#0f172a">{body}</div></div>'
    )
    return subject, page


# ── 도배 방지 — 메모리에만(저장하지 않는다). 서버가 재시작되면 초기화된다. ─────────
_last_sent: dict[str, float] = {}
_lock = threading.Lock()


def check_interval(user_id: str) -> None:
    now = time.monotonic()
    with _lock:
        last = _last_sent.get(user_id)
        if last is not None and now - last < MIN_INTERVAL_SEC:
            raise VocError(f"조금 뒤에 다시 보내 주세요({int(MIN_INTERVAL_SEC - (now - last)) + 1}초).")
        for k in [k for k, v in _last_sent.items() if now - v > MIN_INTERVAL_SEC]:
            _last_sent.pop(k, None)


def mark_sent(user_id: str) -> None:
    with _lock:
        _last_sent[user_id] = time.monotonic()
