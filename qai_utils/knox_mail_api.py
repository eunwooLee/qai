"""Samsung Knox Mail API 클라이언트
- 일반 메일 발신 (내부/외부 수신인)
- 첨부 파일 지원 (multipart/form-data)
- 예약 발신 지원
- 발신함 저장

API: POST /mail/api/v2.0/mails/send?userId={knoxId}
인증: Authorization(Bearer) + System-ID Header

DSDN 참고:
  - https://dsdn.samsungds.net/question/1632675151487176704
  - https://dsdn.samsungds.net/question/1643082363028115456
  - https://dsdn.samsungds.net/question/1647452947153424384

⚠️ WAVE 서버에서는 KNOX_USER_ID / KNOX_SENDER_EMAIL 을 쓰지 않는다
───────────────────────────────────────────────────────────────────────────────
발신자는 **로그인한 실제 사용자**여야 한다. app_server 의 발송 경로는 세션에서
loginid 를 꺼내 user_id / sender_email 을 매번 명시로 넘기므로, 아래 두 기본값은
그 경로에서 절대 쓰이지 않는다(둘 다 인자가 비었을 때만 쓰이는 폴백이다).

env 의 고정 계정으로 떨어지면 누가 보내든 **같은 이름으로** 나가고, 그것이 조용히
일어나 눈으로는 안 보인다. tests/test_prepare_mail.py 가 호출부에서 두 인자를
빠뜨리지 않는지 지킨다. 아래 둘은 이 파일을 CLI 로 직접 테스트할 때만 쓴다.

환경변수:
  KNOX_MAIL_API_URL    — API base URL (기본: https://openapi.samsung.net)
  KNOX_SYSTEM_ID       — 연계 시스템 아이디 (Header System-ID, 필수)
  KNOX_AUTH_TOKEN      — 인증 토큰 (Header Authorization: Bearer ..., 필수)
  KNOX_USER_ID         — 발신자 Knox 아이디 (Query userId). **CLI 테스트 전용** —
                         서버 발송 경로는 로그인 사용자로 덮어쓴다.
  KNOX_SENDER_EMAIL    — 발신자 이메일. **CLI 테스트 전용** — 위와 같다.
  KNOX_MAIL_VERIFY     — SSL verify (기본: false, 직접 연결 환경에서 true 설정)
  HTTP_PROXY           — HTTP 프록시 (선택)
  HTTPS_PROXY          — HTTPS 프록시 (선택, Samsung 프록시 환경에서 필요)
  NO_PROXY             — 프록시를 거치지 않을 호스트 (쉼표 구분).
                         **메일 게이트웨이 호스트가 반드시 들어가야 한다:**
                             NO_PROXY=openapi.samsung.net,localhost,127.0.0.1
                         안 넣으면 프록시로 나가서 502 를 받는다
                         (:state 26:Application response 502 cannotconnect).
                         상위 도메인(.samsung.net)으로 적어도 매칭된다.
                         사유는 _should_bypass_proxy 주석 참고.
  KNOX_MAIL_TIMEOUT    — 기본 HTTP 타임아웃 초 (기본: 60)
  KNOX_MAIL_MAX_RETRIES — 연결 실패 시 최대 재시도 횟수 (기본: 3)
"""
import os
import json
import mimetypes
import re
import urllib.parse as _urlparse
import requests
import time
import ssl
from typing import Optional, Union, List
from dotenv import load_dotenv

load_dotenv()

# ── 설정 ──
API_URL = os.environ.get("KNOX_MAIL_API_URL", "https://openapi.samsung.net").strip()
SYSTEM_ID = os.environ.get("KNOX_SYSTEM_ID", "").strip()
AUTH_TOKEN = os.environ.get("KNOX_AUTH_TOKEN", "").strip()
DEFAULT_USER_ID = os.environ.get("KNOX_USER_ID", "").strip()
DEFAULT_SENDER_EMAIL = os.environ.get("KNOX_SENDER_EMAIL", "").strip()
SSL_VERIFY = os.environ.get("KNOX_MAIL_VERIFY", "false").strip().lower() == "true"
DEFAULT_TIMEOUT = int(os.environ.get("KNOX_MAIL_TIMEOUT", "60").strip())
MAX_RETRIES = int(os.environ.get("KNOX_MAIL_MAX_RETRIES", "3").strip())

# ── 프록시 설정 ──
# 환경변수 HTTP_PROXY/HTTPS_PROXY 를 읽어서 requests 에 전달
# Samsung 내부망 프록시(12.26.204.100:8080) 등에서 필요
_PROXIES = {}
_http_proxy = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
_https_proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
if _http_proxy:
    _PROXIES["http"] = _http_proxy
if _https_proxy:
    _PROXIES["https"] = _https_proxy


def _should_bypass_proxy(url: str) -> bool:
    """NO_PROXY 환경변수에 매칭되면 True (프록시 미사용).

    ⚠️ requests 가 알아서 해 줄 것 같지만 **안 해 준다.** NO_PROXY 는 requests 가
       환경변수에서 스스로 찾은 프록시에만 적용된다. 우리처럼 proxies= 를 명시로
       넘기면 그 값이 그대로 쓰여 사내망 주소까지 프록시로 나간다.
       메일 게이트웨이(openapi.samsung.net)가 그렇게 나가서 502 를 받았다:

           :state 26:Application response 502 cannotconnect

       프록시가 사내 호스트에 연결하지 못한 것이지 메일 서버가 죽은 게 아니었다.
    """
    no_proxy = os.environ.get("NO_PROXY", "") or os.environ.get("no_proxy", "")
    if not no_proxy:
        return False
    try:
        host = (_urlparse.urlparse(url).hostname or "").lower()
    except Exception:                                             # noqa: BLE001
        return False
    if not host:
        return False
    for pattern in no_proxy.split(","):
        pattern = pattern.strip().lower()
        if not pattern:
            continue
        if pattern == "*":              # 전부 우회
            return True
        # 같은 뜻으로 쓰이는 세 표기를 모두 받는다:
        #   samsung.net / .samsung.net / *.samsung.net
        # 도구마다 관례가 달라서, 한 형태만 받으면 값을 제대로 넣고도 안 먹는다.
        p = pattern[2:] if pattern.startswith("*.") else pattern.lstrip(".")
        if not p:
            continue
        # 호스트 경계로만 비교한다 — "amsung.net" 같은 부분일치로 새면 안 된다.
        if host == p or host.endswith("." + p):
            return True
    return False


def _post(url: str, **kwargs) -> requests.Response:
    """POST. 프록시를 탈지 여기서 정하고, 우회할 때는 **환경변수까지 확실히** 끈다.

    ⚠️ proxies={} 를 넘기는 것만으로는 프록시가 안 꺼진다. requests 는 trust_env 가
       켜져 있으면(기본값) 넘겨받은 proxies 에 **환경변수 프록시를 덧채운다**:

           Session.merge_environment_settings()
             → get_environ_proxies(url, no_proxy=proxies.get("no_proxy"))
             → for k, v in env_proxies.items(): proxies.setdefault(k, v)

       실측으로 확인했다 — HTTPS_PROXY 만 있고 NO_PROXY 가 os.environ 에 없으면
       proxies={} 로 불러도 결국 그 프록시로 나간다. 즉 .env 에 NO_PROXY 를 적어도
       그 값이 프로세스 환경까지 올라오지 않았으면 우리 판단이 통째로 무시된다.
       trust_env=False 면 환경변수를 아예 안 본다 — 우리가 정한 대로만 나간다.
       (부작용: REQUESTS_CA_BUNDLE 도 무시된다. verify 는 어차피 인자로 명시한다.)

    ⚠️ 결정 근거를 **매번 로그로 남긴다.** 502 가 계속 날 때 물어야 할 것은 "코드를
       고쳤나" 가 아니라 "이 프로세스가 NO_PROXY 를 실제로 보고 있나" 인데, .env 는
       시작할 때 한 번만 읽히므로 파일만 고치고 재기동을 안 하면 코드가 맞아도 그대로
       프록시로 나간다. 로그가 없으면 그 사실이 안 보인다.
    """
    bypass = _should_bypass_proxy(url)
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    try:
        host = _urlparse.urlparse(url).hostname or ""
    except Exception:                                             # noqa: BLE001
        host = ""
    shown = no_proxy if len(no_proxy) <= 120 else no_proxy[:117] + "..."
    print(f"[Knox Mail] 경로: host={host} "
          f"{'직접 연결(trust_env=off)' if bypass else '프록시 경유'} "
          f"NO_PROXY={shown or '(비어 있음)'} "
          f"PROXY={_PROXIES or '(없음)'}", flush=True)

    if bypass:
        with requests.Session() as s:
            s.trust_env = False
            return s.post(url, proxies={}, verify=SSL_VERIFY, **kwargs)
    return requests.post(url, proxies=_PROXIES, verify=SSL_VERIFY, **kwargs)


# API 경로
MAIL_SEND_PATH = "/mail/api/v2.0/mails/send"

# 허용값
DOC_SECU_TYPES = ("PERSONAL", "OFFICIAL")
CONTENT_TYPES = ("TEXT", "MIME", "HTML")
RECIPIENT_TYPES = ("TO", "CC", "BCC")


def _headers() -> dict:
    """API 호출용 헤더 구성.

    DSDN 예시 기준:
        Content-Type: application/json
        Authorization: Bearer {token}
        System-ID: {system_id}
        Accept: application/json
    """
    if not SYSTEM_ID:
        raise ValueError("KNOX_SYSTEM_ID 환경변수가 설정되지 않았습니다.")
    if not AUTH_TOKEN:
        raise ValueError("KNOX_AUTH_TOKEN 환경변수가 설정되지 않았습니다.")

    # Bearer 접두어가 없으면 붙여줌
    token = AUTH_TOKEN
    if not token.startswith("Bearer "):
        token = f"Bearer {token}"

    return {
        "Content-Type": "application/json",
        "Authorization": token,
        "System-ID": SYSTEM_ID,
        "Accept": "application/json",
    }


def _build_recipients(
    to_emails: Union[str, List[str]],
    cc_emails: Optional[Union[str, List[str]]] = None,
    bcc_emails: Optional[Union[str, List[str]]] = None,
) -> list:
    """이메일 주소 리스트 → recipients 객체 리스트 변환."""
    def _normalize(emails) -> list:
        if emails is None:
            return []
        if isinstance(emails, str):
            return [emails]
        return list(emails)

    recipients = []
    for email in _normalize(to_emails):
        recipients.append({"emailAddress": email, "recipientType": "TO"})
    for email in _normalize(cc_emails):
        recipients.append({"emailAddress": email, "recipientType": "CC"})
    for email in _normalize(bcc_emails):
        recipients.append({"emailAddress": email, "recipientType": "BCC"})
    return recipients


def send_mail(
    subject: str,
    contents: str,
    recipients: list,
    *,
    user_id: str = "",
    doc_secu_type: str = "PERSONAL",
    content_type: str = "TEXT",
    sender_email: str = "",
    attachments: Optional[list] = None,
    reserved_time: Optional[str] = None,
    timeout: int = 0,
) -> dict:
    """일반 메일 발신.

    Args:
        subject:           메일 제목 (최대 300 bytes)
        contents:          메일 본문 (최대 1MB)
        recipients:        수신인 리스트 — [{"emailAddress": "...", "recipientType": "TO|CC|BCC"}, ...] (최대 100명)
        user_id:           Knox 아이디 (Query userId). 미지정 시 KNOX_USER_ID 환경변수 사용.
        doc_secu_type:     문서 타입 — "PERSONAL"(개인) | "OFFICIAL"(공문)
        content_type:      컨텐츠 타입 — "TEXT" | "MIME" | "HTML"
        sender_email:      발신인 이메일. 미지정 시 KNOX_SENDER_EMAIL 또는 {userId}@samsung.com 사용.
        attachments:       첨부 파일 경로 리스트 — ["/path/to/file.pdf", ...]
        reserved_time:     예약 발신 — "yyyy-MM-dd HH:mm" (10분 단위)
        timeout:           HTTP 타임아웃 (초). 0이면 DEFAULT_TIMEOUT 사용.

    Returns:
        {"result": "success", "mailId": "..."} 또는 에러 시 {{"result": "error", ...}

    Raises:
        ValueError: 필수값 누락 또는 값 검증 실패
        requests.HTTPError: HTTP 오류
    """
    # ── 필수값 검증 ──
    uid = (user_id or DEFAULT_USER_ID).strip()
    if not uid:
        raise ValueError("userId 가 필요합니다 (user_id 인자 또는 KNOX_USER_ID 환경변수).")

    if not subject:
        raise ValueError("subject(메일 제목)는 필수입니다.")
    if len(subject.encode("utf-8")) > 300:
        raise ValueError("메일 제목이 300 bytes를 초과했습니다.")

    if doc_secu_type not in DOC_SECU_TYPES:
        raise ValueError(f"doc_secu_type 은 {DOC_SECU_TYPES} 중 하나여야 합니다.")

    if content_type not in CONTENT_TYPES:
        raise ValueError(f"content_type 은 {CONTENT_TYPES} 중 하나여야 합니다.")

    if not recipients:
        raise ValueError("recipients(수신인)는 최소 1명 이상 필요합니다.")
    if len(recipients) > 100:
        raise ValueError("수신인은 최대 100명까지 가능합니다.")

    for r in recipients:
        if r.get("recipientType", "TO") not in RECIPIENT_TYPES:
            raise ValueError(f"recipientType 은 {RECIPIENT_TYPES} 중 하나여야 합니다.")

    sender_addr = (sender_email or DEFAULT_SENDER_EMAIL or f"{uid}@samsung.com").strip()

    timeout = timeout or DEFAULT_TIMEOUT

    # ── mail JSON 구성 (DSDN 예시 기준) ──
    mail_body = {
        "subject": subject,
        "contents": contents,
        "contentType": content_type,
        "docSecuType": doc_secu_type,
        "sender": {"emailAddress": sender_addr},
        "recipients": recipients,
    }
    if reserved_time:
        mail_body["reservedTime"] = reserved_time

    url = f"{API_URL}{MAIL_SEND_PATH}?userId={uid}"

    # ── 첨부 파일이 없는 경우: 단순 JSON POST (DSDN 표준 방식) ──
    if not attachments:
        return _post_json(url, mail_body, timeout)

    # ── 첨부 파일이 있는 경우: multipart/form-data ──
    files: list = [("mail", (None, json.dumps(mail_body, ensure_ascii=False), "application/json"))]
    for att_path in attachments:
        att_path = os.path.abspath(att_path)
        if not os.path.exists(att_path):
            raise FileNotFoundError(f"첨부 파일 없음: {att_path}")
        file_name = os.path.basename(att_path)
        mime = mimetypes.guess_type(att_path)[0] or "application/octet-stream"
        with open(att_path, "rb") as f:
            file_content = f.read()
        files.append(("attachments", (file_name, file_content, mime)))

    # multipart 전송 시에는 Content-Type을 requests가 자동 설정하도록 헤더에서 제외
    multipart_headers = {k: v for k, v in _headers().items() if k != "Content-Type"}
    return _post_files(url, multipart_headers, files, timeout)


def _post_json(url: str, body: dict, timeout: int) -> dict:
    """단순 JSON POST 전송 (재시도 포함). DSDN 표준 방식."""
    headers = _headers()
    last_error: Optional[Exception] = None
    r = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = _post(
                url,
                headers=headers,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                timeout=timeout,
            )
            break
        except requests.exceptions.SSLError as e:
            raise RuntimeError(
                f"SSL 오류 — 프록시/SSL 인터셉션 환경일 수 있습니다. "
                f"KNOX_MAIL_VERIFY=false 로 시도. 상세: {e}"
            )
        except (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
        ) as e:
            last_error = e
            if attempt < MAX_RETRIES:
                backoff = 2 ** (attempt - 1)
                time.sleep(backoff)
            continue
    else:
        raise ConnectionError(
            f"연결 실패 (최대 {MAX_RETRIES}회 재시도 후). 마지막 오류: {last_error}"
        )

    return _parse_response(r)


def _post_files(url: str, headers: dict, files: list, timeout: int) -> dict:
    """multipart/form-data POST 전송 (재시도 포함). 첨부 파일 있을 때 사용."""
    last_error: Optional[Exception] = None
    r = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = _post(
                url,
                headers=headers,
                files=files,
                timeout=timeout,
            )
            break
        except requests.exceptions.SSLError as e:
            raise RuntimeError(
                f"SSL 오류 — 프록시/SSL 인터셉션 환경일 수 있습니다. "
                f"KNOX_MAIL_VERIFY=false 로 시도. 상세: {e}"
            )
        except (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
        ) as e:
            last_error = e
            if attempt < MAX_RETRIES:
                backoff = 2 ** (attempt - 1)
                time.sleep(backoff)
            continue
    else:
        raise ConnectionError(
            f"연결 실패 (최대 {MAX_RETRIES}회 재시도 후). 마지막 오류: {last_error}"
        )

    return _parse_response(r)


_LOOKS_HTML = re.compile(r"<\s*(?:!doctype\s+html|html\b|body\b)", re.I)


def _body_text(r: requests.Response) -> str:
    """응답 본문을 문자로. 헤더에 charset 이 없으면 requests 가 ISO-8859-1 로 찍어서
    한글이 'ì´ íì´ì§' 처럼 깨진다 — 그 경우 UTF-8 로 다시 읽는다."""
    try:
        if not r.encoding or r.encoding.lower() in ("iso-8859-1", "latin-1"):
            return r.content.decode("utf-8", "replace")
        return r.text
    except Exception:                                             # noqa: BLE001
        return ""


def _brief_error(r: requests.Response) -> str:
    """오류 본문을 **사람이 읽을 한 줄**로 줄인다.

    왜 필요한가 (실측)
    ───────────────────────────────────────────────────────────────────────────
    사내 게이트웨이가 502 를 낼 때 JSON 이 아니라 브라우저용 오류 **HTML 페이지**를
    돌려준다. 예전에는 그 본문을 그대로 error_message 에 실어서, 화면에

        메일 발송 실패: <!DOCTYPE HTML> <html> <head> <style> body { … 4KB …

    가 통째로 찍혔다. 무슨 일이 났는지 읽을 수가 없다. 상태코드와 게이트웨이가 적어
    준 사유 한 줄만 남긴다(전문은 서버 로그로 간다).
    """
    text = (_body_text(r) or "").strip()
    if not text:
        return f"HTTP {r.status_code}"

    if _LOOKS_HTML.search(text[:500]):
        bits = []
        m = re.search(r"Failure Description:\s*([^<\n]{1,200})", text)
        if m:
            bits.append(m.group(1).strip())
        t = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
        if t and t.group(1).strip():
            bits.append(t.group(1).strip()[:80])
        return f"HTTP {r.status_code} — " + (" / ".join(bits) if bits
                                             else "게이트웨이가 오류 페이지를 돌려줬습니다")

    return f"HTTP {r.status_code} — " + " ".join(text.split())[:300]


def _parse_response(r: requests.Response) -> dict:
    """API 응답 파싱."""
    if r.status_code == 200:
        try:
            data = r.json()
            return {
                "result": data.get("result", "success"),
                "mailId": data.get("mailId", ""),
                "raw": data,
            }
        except (ValueError, KeyError):
            # ⚠️ 200 이라고 무조건 성공으로 보면 안 된다. 프록시가 200 에 오류 **HTML**
            #    페이지를 실어 보내는 경우가 있는데, 그때 "보냈다"고 답하면 사용자는
            #    안 나간 메일을 나갔다고 믿는다. 메일에서 이보다 나쁜 실패는 없다.
            #    HTML 이 아닌 빈/짧은 본문은 예전대로 성공으로 둔다(Knox 가 실제로
            #    그렇게 답하는 경우가 있어 여기를 조이면 정상 발송이 막힌다).
            body = _body_text(r)
            if _LOOKS_HTML.search(body[:500]):
                return {
                    "result": "error",
                    "status_code": r.status_code,
                    "error_message": _brief_error(r),
                    "raw": body[:2000],
                }
            return {"result": "success", "raw": body}
    else:
        error_info = {"result": "error", "status_code": r.status_code}
        try:
            err_json = r.json()
            error_info["error_code"] = err_json.get("errorCode", "")
            error_info["error_message"] = err_json.get("errorMessage", "")
            error_info["raw"] = err_json
        except (ValueError, KeyError):
            # 전문은 로그로 보내고, 화면에는 한 줄만 준다.
            error_info["error_message"] = _brief_error(r)
            error_info["raw"] = _body_text(r)[:2000]
        return error_info


def send_simple_mail(
    subject: str,
    contents: str,
    to_emails: Union[str, List[str]],
    *,
    cc_emails: Optional[Union[str, List[str]]] = None,
    bcc_emails: Optional[Union[str, List[str]]] = None,
    **kwargs,
) -> dict:
    """간편 발신 — 이메일 주소 리스트만으로 수신/참조/비밀참조 구성.

    Args:
        subject:    메일 제목
        contents:   메일 본문
        to_emails:  수신인 이메일 (단일 문자열 또는 리스트)
        cc_emails:  참조 이메일 (선택)
        bcc_emails: 비밀참조 이메일 (선택)
        **kwargs:   send_mail() 의 추가 파라미터 (user_id, attachments, reserved_time 등)

    Returns:
        send_mail() 과 동일
    """
    recipients = _build_recipients(to_emails, cc_emails, bcc_emails)
    return send_mail(subject, contents, recipients, **kwargs)


# ── CLI (테스트용) ──
if __name__ == "__main__":
    import sys

    # Windows 콘솔 UTF-8 설정
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass

    # .env 파일 수동 로드 (python-dotenv 없이)
    env_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "config",
        ".env",
    )
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, _, val = line.partition("=")
                    key = key.strip()
                    val = val.strip()
                    # 따옴표 제거
                    if val and val[0] in ('"', "'") and val[-1] == val[0]:
                        val = val[1:-1]
                    os.environ.setdefault(key, val)
        # 환경변수 재로드
        globals().update({
            "API_URL": os.environ.get("KNOX_MAIL_API_URL", API_URL).strip(),
            "SYSTEM_ID": os.environ.get("KNOX_SYSTEM_ID", SYSTEM_ID).strip(),
            "AUTH_TOKEN": os.environ.get("KNOX_AUTH_TOKEN", AUTH_TOKEN).strip(),
            "DEFAULT_USER_ID": os.environ.get("KNOX_USER_ID", DEFAULT_USER_ID).strip(),
            "DEFAULT_SENDER_EMAIL": os.environ.get("KNOX_SENDER_EMAIL", DEFAULT_SENDER_EMAIL).strip(),
            "SSL_VERIFY": os.environ.get("KNOX_MAIL_VERIFY", "false").strip().lower() == "true",
        })

    # 인자 파싱
    import argparse
    parser = argparse.ArgumentParser(description="Knox Mail API 테스트")
    parser.add_argument("--to", default="eunwooo.lee@samsung.com", help="수신자 이메일")
    parser.add_argument("--subject", default="[TEST] Knox Mail API 테스트", help="메일 제목")
    parser.add_argument("--body", default="Knox Mail API를 통한 테스트 메일입니다.", help="메일 본문")
    parser.add_argument("--html", action="store_true", help="HTML 형식으로 발송")
    args = parser.parse_args()

    content_type = "HTML" if args.html else "TEXT"

    print(f"[Knox Mail] API URL: {API_URL}")
    print(f"[Knox Mail] System-ID: {SYSTEM_ID}")
    print(f"[Knox Mail] User-ID: {DEFAULT_USER_ID}")
    print(f"[Knox Mail] Sender: {DEFAULT_SENDER_EMAIL or DEFAULT_USER_ID + '@samsung.com'}")
    print(f"[Knox Mail] Auth Token: {'설정됨' if AUTH_TOKEN else '미설정'}")
    print(f"[Knox Mail] SSL Verify: {SSL_VERIFY}")
    # 프록시 설정만 찍으면 "설정돼 있으니 됐네" 하고 넘어간다. 정작 알아야 할 것은
    # **이 주소가 프록시를 타느냐** 다 — 502 의 원인이 거기였다.
    _mail_url = f"{API_URL}{MAIL_SEND_PATH}"
    print(f"[Knox Mail] Proxy: {_PROXIES or '없음'}"
          f" → 이 주소({_urlparse.urlparse(_mail_url).hostname})는 "
          f"{'직접 연결(NO_PROXY 매칭)' if _should_bypass_proxy(_mail_url) else '프록시 경유'}")
    print(f"[Knox Mail] 수신자: {args.to}")
    print(f"[Knox Mail] 제목: {args.subject}")
    print()

    result = send_simple_mail(
        subject=args.subject,
        contents=args.body,
        to_emails=args.to,
        content_type=content_type,
    )
    print(f"[결과] {json.dumps(result, ensure_ascii=False, indent=2)}")
