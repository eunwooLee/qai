"""메일 본문(HTML)과 **발송 대기** 메일을 파일로 보관한다.

왜 저장소가 필요한가 — 본문에는 손잡이가 없다
───────────────────────────────────────────────────────────────────────────────
조회 결과(표)는 save_result 가 qai_result/{result_id}.json 으로 남기므로 나중에
어디서든 되찾을 수 있다. 그런데 메일 **본문 HTML** 은 exec_output 이 수거해서
카드에 직접 실어 보낼 뿐 어디에도 남지 않았다 — 화면에는 떠 있는데 발송 툴이
집을 수 있는 id 가 없었다.

그래서 표와 같은 방식으로 본문에도 id 를 준다:

    save_body(html) → body_id      qai_mailbody/{body_id}.html

LLM 은 이 id 만 들고 다니면 된다. 본문(최대 1MB)이 컨텍스트를 두 번 지나가지
않는다.

왜 "발송 대기" 를 파일로 두나 — 확인 단계를 진짜로 만들기 위해
───────────────────────────────────────────────────────────────────────────────
메일 발송은 되돌릴 수 없다. 그런데 툴 인자로 confirm=true 를 두면 그 값을 쓰는
것은 **LLM 이다.** 사용자가 아니다. LLM 이 혼자 두 번째 호출을 하면 확인 단계는
없는 것과 같다(실제로 espec 툴에서 LLM 이 인자를 바꿔가며 재시도하는 것이 관측됐다).

그래서 툴은 **발송하지 않는다.** 여기에 "대기" 로 적어 두고 화면에 카드를 띄울
뿐이다. 실제 발송은 사용자가 카드의 [보내기] 를 눌렀을 때 app_server 가 한다.
그 경로에는 세션 토큰이 실리므로 **누가 눌렀는지가 확실**하다.

  · LLM 은 준비만 한다 (send_mail 을 부를 수 없다)
  · 발송은 브라우저 → app_server 로만 일어난다
  · 발신자는 발송 시점에 **세션에서 다시 확인**한다 — LLM 이 적어 둔 값을 믿지 않는다

TTL 을 두는 이유: 대기 건이 영원히 살아 있으면, 몇 주 전 대화에서 준비된 메일이
어느 날 눌려서 나갈 수 있다. 지나면 만료로 본다.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_BASE = Path(__file__).resolve().parent.parent
BODY_DIR = _BASE / "qai_mailbody"
PENDING_DIR = _BASE / "qai_mailpending"

KST = timezone(timedelta(hours=9))

# 대기 건 유효기간. 지나면 발송을 거절한다.
PENDING_TTL_HOURS = int(os.environ.get("QAI_MAIL_PENDING_TTL_HOURS", "24").strip() or "24")

# 사내 메일 API 의 본문 제한(exec_output.MAIL_BODY_LIMIT 과 같은 값이어야 한다).
MAIL_BODY_LIMIT = 1024 * 1024

# id 는 우리가 만든 것만 받는다 — 경로 조작(../)을 원천 차단한다.
_ID_RE = re.compile(r"[A-Za-z0-9_\-]{1,120}")


def _new_id(prefix: str) -> str:
    ts = datetime.now(KST).strftime("%Y%m%d_%H%M%S")
    return f"{prefix}_{ts}_{uuid.uuid4().hex[:12]}"


def _safe(kind: str, ident: str) -> str:
    """id 검증. 형식이 아니면 곧바로 거절한다."""
    ident = str(ident or "").strip()
    if not _ID_RE.fullmatch(ident):
        raise ValueError(f"잘못된 {kind}: {ident!r}")
    return ident


def _write_atomic(path: Path, data: str) -> None:
    """반쯤 쓰인 파일이 읽히지 않게 임시 파일에 쓴 뒤 바꿔치기한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(data, encoding="utf-8")
    tmp.replace(path)


# ── 본문 HTML ────────────────────────────────────────────────────────────────

def save_body(html: str, *, title: str = "", thread_id: str = "") -> dict[str, Any]:
    """본문 HTML 을 저장하고 {body_id, bytes, over_limit} 을 돌려준다.

    ⚠️ HTML 을 **손대지 않는다.** 정리하거나 다듬으면 화면 미리보기와 실제 메일이
       달라져서 미리보기를 보는 목적 자체가 없어진다(exec_output._html_from_file
       과 같은 원칙).

    크기 제한을 넘어도 여기서 막지 않는다 — 저장은 하고 over_limit 으로 알린다.
    자르면 미리보기와 실제 메일이 어긋나고, 거절하면 LLM 이 얼마나 넘었는지 모른 채
    헤맨다.

    thread_id 를 같이 적어 두는 이유는 `resolve_body_id` 참고 — 모델이 body_id 를
    잘못 넘겼을 때 "이 대화에서 만든 본문" 으로 되찾으려면 어느 대화 것인지 알아야 한다.
    """
    raw = (html or "").encode("utf-8")
    body_id = _new_id("mailbody")
    _write_atomic(BODY_DIR / f"{body_id}.html", html or "")
    meta: dict[str, str] = {}
    if title:
        meta["title"] = title
    if thread_id:
        meta["thread_id"] = str(thread_id)
    if meta:
        _write_atomic(BODY_DIR / f"{body_id}.meta.json",
                      json.dumps(meta, ensure_ascii=False))
    return {
        "body_id": body_id,
        "bytes": len(raw),
        "over_limit": len(raw) > MAIL_BODY_LIMIT,
    }


def load_body(body_id: str) -> str:
    """저장된 본문 HTML 원문. 없으면 FileNotFoundError."""
    path = BODY_DIR / f"{_safe('body_id', body_id)}.html"
    if not path.is_file():
        raise FileNotFoundError(f"본문을 찾을 수 없습니다: {body_id}")
    return path.read_text(encoding="utf-8")


def body_thread(body_id: str) -> str:
    """본문을 만든 대화의 thread_id. 기록이 없으면 "" — 화면 조회 API 의 권한 확인용."""
    path = BODY_DIR / f"{_safe('body_id', body_id)}.meta.json"
    if not path.is_file():
        return ""
    try:
        return str(json.loads(path.read_text(encoding="utf-8")).get("thread_id") or "")
    except Exception:                                             # noqa: BLE001
        return ""


def body_title(body_id: str) -> str:
    path = BODY_DIR / f"{_safe('body_id', body_id)}.meta.json"
    if not path.is_file():
        return ""
    try:
        return str(json.loads(path.read_text(encoding="utf-8")).get("title") or "")
    except Exception:                                             # noqa: BLE001
        return ""


# ── 본문을 첨부로도 붙이기 ──────────────────────────────────────────────────
#
# 본문은 메일 안에서 보이지만, 사내 메일 화면은 <style> 을 자르고 flex/grid 를
# 무시해 작성한 모양 그대로 보이지 않을 때가 있다. 전달(forward)하면서 또 깨지기도
# 한다. 그래서 **같은 HTML 을 파일로도 항상 붙인다** — 받은 사람이 브라우저로 열면
# 미리보기에서 본 그대로 보인다.
#
# 파일로 열 때는 메일 클라이언트가 주던 인코딩 정보가 없다. 본문이 조각(<div>…)
# 이면 브라우저가 한글을 깨뜨리므로, 문서 껍데기와 charset 을 씌운다.

BODY_ATTACHMENT_EXT = ".html"
_FILENAME_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def body_attachment_name(subject: str) -> str:
    """본문 첨부 파일명 — 제목에서 만든다. 표 첨부(.xlsx)와 확장자가 달라 겹치지 않는다."""
    name = _FILENAME_BAD.sub("_", str(subject or "").strip()).strip(" .")[:80].rstrip(" .")
    return f"{name or '메일본문'}{BODY_ATTACHMENT_EXT}"


_HAS_CHARSET = re.compile(r"<meta[^>]+charset", re.I)
_HAS_HTML_TAG = re.compile(r"<html[\s>]", re.I)
_HEAD_OPEN = re.compile(r"<head[^>]*>", re.I)
_HTML_OPEN = re.compile(r"<html[^>]*>", re.I)


def body_as_attachment(html: str, *, title: str = "") -> bytes:
    """본문 HTML 을 **혼자 열어도 깨지지 않는** 파일 바이트로 만든다.

    · 이미 charset 이 있으면 그대로 둔다(작성자가 정한 문서를 바꾸지 않는다)
    · <html> 은 있는데 charset 이 없으면 <head> 맨 앞에 넣는다
    · 조각이면 문서 껍데기를 씌운다
    """
    html = html or ""
    meta = '<meta charset="utf-8">'
    if _HAS_CHARSET.search(html):
        out = html
    elif _HAS_HTML_TAG.search(html):
        head = _HEAD_OPEN.search(html)
        if head:
            out = html[:head.end()] + meta + html[head.end():]
        else:
            tag = _HTML_OPEN.search(html)
            out = html[:tag.end()] + f"<head>{meta}</head>" + html[tag.end():]
    else:
        safe_title = (str(title or "").replace("&", "&amp;")
                      .replace("<", "&lt;").replace(">", "&gt;"))
        out = (f"<!doctype html>\n<html lang=\"ko\"><head>{meta}"
               f"<title>{safe_title}</title></head>\n<body>\n{html}\n</body></html>\n")
    return out.encode("utf-8")


# ── body_id 를 잘못 넘겼을 때 되찾기 ─────────────────────────────────────────
#
# 무엇을 푸는가: 메일을 요청하면 가끔 "본문을 못 찾는다" 로 한 바퀴를 더 돌았다.
# body_id 는 `mailbody_20261002_153012_a1b2c3d4e5f6` 처럼 길어서 모델이 옮겨 적다
# 틀리거나, id 대신 파일명(`메일본문.html`)을 넘긴다. 그런데 예전 안내는 "execute_code
# 로 다시 만들라" 뿐이라, **이미 만든 본문**을 두고 처음부터 다시 만들었다.
#
# 그래서 같은 대화에서 만든 본문으로 잇는다. 아무 본문이나 잡지 않도록 조건을 좁힌다:
#
#     1) 넘긴 id 가 그대로 있으면 그것                       "exact"
#     2) 이 대화의 본문 중 제목(=파일명) 이 같은 것이 하나   "title"
#     3) 이 대화에서 최근 ONLY_WINDOW_MIN 안에 만든 본문이
#        딱 하나                                             "only"
#
# 3) 의 창을 짧게 두는 이유: 오늘 새 본문을 만들다 실패했는데 어제 만든 본문이 하나
# 있다고 그걸 잡으면 엉뚱한 메일이 준비된다. 메일 요청은 보통 "본문 생성 → 바로
# 발송 준비" 라 몇 분 안이다. 그 밖이거나 후보가 여럿이면 잇지 않고 **후보 목록을
# 돌려줘** 모델이 골라 다시 부르게 한다(다시 만들 필요는 없다).
#
# 어느 경우든 사용자는 확인 카드에서 렌더된 본문을 보고 [보내기] 를 누른다 —
# 잘못 이어졌으면 거기서 걸린다.

CANDIDATE_WINDOW_HOURS = 24
ONLY_WINDOW_MIN = 30
_BODY_NAME_RE = re.compile(r"^mailbody_(\d{8}_\d{6})_[0-9a-f]{12}$")


def _body_created(body_id: str) -> datetime | None:
    m = _BODY_NAME_RE.match(body_id)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").replace(tzinfo=KST)
    except ValueError:
        return None


def recent_bodies(thread_id: str, *, within_hours: float = CANDIDATE_WINDOW_HOURS,
                  limit: int = 5, now: datetime | None = None) -> list[dict[str, Any]]:
    """이 대화에서 만든 본문, 최신순. [{body_id, title, created, age_min}].

    파일 이름이 시간순이라 최신부터 훑다가 창 밖으로 나가면 멈춘다 — 보관기간
    동안 쌓인 본문을 전부 읽지 않는다.
    """
    thread_id = str(thread_id or "").strip()
    if not thread_id or not BODY_DIR.is_dir():
        return []
    now = now or datetime.now(KST)
    cutoff = now - timedelta(hours=within_hours)
    names = sorted((p.name[:-len(".meta.json")] for p in BODY_DIR.glob("mailbody_*.meta.json")),
                   reverse=True)
    found: list[dict[str, Any]] = []
    for body_id in names:
        created = _body_created(body_id)
        if created is None:
            continue
        if created < cutoff:
            break
        try:
            meta = json.loads((BODY_DIR / f"{body_id}.meta.json").read_text(encoding="utf-8"))
        except Exception:                                         # noqa: BLE001
            continue
        if str(meta.get("thread_id") or "") != thread_id:
            continue
        if not (BODY_DIR / f"{body_id}.html").is_file():
            continue
        found.append({
            "body_id": body_id,
            "title": str(meta.get("title") or ""),
            "created": created.isoformat(),
            "age_min": max(0, int((now - created).total_seconds() // 60)),
        })
        if len(found) >= limit:
            break
    return found


def _as_title(value: str) -> str:
    """'/output/메일본문.html' · '메일본문.html' · '메일본문' → '메일본문'."""
    name = str(value or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    for ext in (".html", ".htm"):
        if name.lower().endswith(ext):
            name = name[: -len(ext)]
    return name.strip().casefold()


def resolve_body_id(given: str, thread_id: str, *,
                    now: datetime | None = None) -> tuple[str | None, str, list[dict[str, Any]]]:
    """넘겨받은 body_id 를 실제 본문으로 잇는다. (id 또는 None, 어떻게, 후보).

    **예외를 내지 않는다** — 형식이 틀린 값(파일명·경로)도 되찾기 대상이다.
    """
    given = str(given or "").strip()
    if _ID_RE.fullmatch(given) and (BODY_DIR / f"{given}.html").is_file():
        return given, "exact", []

    now = now or datetime.now(KST)
    candidates = recent_bodies(thread_id, now=now)
    if not candidates:
        return None, "none", []

    want = _as_title(given)
    if want:
        same = [c for c in candidates if _as_title(c["title"]) == want]
        if len(same) == 1:
            return same[0]["body_id"], "title", candidates

    fresh = [c for c in candidates if c["age_min"] < ONLY_WINDOW_MIN]
    if len(fresh) == 1:
        return fresh[0]["body_id"], "only", candidates
    return None, "ambiguous", candidates


# ── 발송 대기 ────────────────────────────────────────────────────────────────

def save_pending(record: dict[str, Any]) -> str:
    """발송 대기 건을 적고 pending_id 를 돌려준다."""
    pending_id = _new_id("mailpend")
    record = dict(record)
    record["id"] = pending_id
    record["status"] = "pending"
    record["created_at"] = datetime.now(KST).isoformat()
    _write_atomic(PENDING_DIR / f"{pending_id}.json",
                  json.dumps(record, ensure_ascii=False, indent=2))
    return pending_id


def load_pending(pending_id: str) -> dict[str, Any]:
    """대기 건을 읽는다. 없으면 FileNotFoundError."""
    path = PENDING_DIR / f"{_safe('pending_id', pending_id)}.json"
    if not path.is_file():
        raise FileNotFoundError(f"발송 대기 건을 찾을 수 없습니다: {pending_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def update_pending(pending_id: str, **fields: Any) -> dict[str, Any]:
    """대기 건의 상태를 갱신한다(발송 성공/실패 기록)."""
    record = load_pending(pending_id)
    record.update(fields)
    _write_atomic(PENDING_DIR / f"{_safe('pending_id', pending_id)}.json",
                  json.dumps(record, ensure_ascii=False, indent=2))
    return record


def claim_pending(pending_id: str) -> bool:
    """이 건을 보낼 권리를 **딱 한 번만** 준다. 이미 누가 잡았으면 False.

    왜 상태 확인만으로는 부족한가
    ───────────────────────────────────────────────────────────────────────────
    load_pending 으로 status 를 보고 → 발송하고 → status 를 바꾸는 사이에는 틈이
    있다. 탭 두 개에서 거의 동시에 누르면 둘 다 "아직 pending" 을 보고 둘 다
    보낸다. 같은 메일이 두 번 나가는 건 되돌릴 수 없다.

    O_CREAT|O_EXCL 은 "없을 때만 만들기" 를 **원자적으로** 한다 — 둘이 동시에
    시도해도 성공하는 쪽은 하나뿐이다. 파일시스템이 보장하므로 별도 락 서버가
    필요 없다.
    """
    lock = PENDING_DIR / f"{_safe('pending_id', pending_id)}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    os.close(fd)
    return True


def release_pending(pending_id: str) -> None:
    """발송 권리를 돌려준다 — **아무것도 안 나갔다고 확신할 때만** 부른다.

    ⚠️ 네트워크가 끊긴 뒤에는 부르지 말 것. 요청이 서버에 닿았는지 알 수 없어서,
       풀어 주면 사용자가 다시 눌러 **두 번 발송**될 수 있다. 확실한 경우는
       발송 전 검증 실패와, 서버가 응답으로 거절한 경우뿐이다.
    """
    lock = PENDING_DIR / f"{_safe('pending_id', pending_id)}.lock"
    try:
        lock.unlink()
    except FileNotFoundError:
        pass


def is_expired(record: dict[str, Any]) -> bool:
    """TTL 이 지났는가. 시각을 못 읽으면 만료로 본다(닫히는 쪽)."""
    try:
        created = datetime.fromisoformat(str(record.get("created_at") or ""))
    except ValueError:
        return True
    if created.tzinfo is None:
        created = created.replace(tzinfo=KST)
    return datetime.now(KST) - created > timedelta(hours=PENDING_TTL_HOURS)
