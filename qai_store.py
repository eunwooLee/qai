from __future__ import annotations

import hashlib
import json
import os
import secrets
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from db_connect import get_engine_eve
from qai_utils.json_encoder import SafeEncoder as _SafeEncoder


# DB에는 한국시간(KST, +09:00) 기준으로 저장한다.
_KST = timezone(timedelta(hours=9))


def utc_now() -> str:
    return datetime.now(_KST).isoformat()


@contextmanager
def get_conn():
    engine = get_engine_eve()
    with engine.begin() as conn:
        yield conn


def _run_with_retry(fn):
    """MySQL gone-away(2006/10053) 발생 시 커넥션 풀을 리셋하고 한 번 재시도."""
    engine = get_engine_eve()
    try:
        return fn()
    except Exception as e:
        s = str(e)
        if "2006" in s or "gone away" in s.lower() or "10053" in s:
            engine.dispose()
            return fn()
        raise


def _col_exists(conn, table: str, column: str) -> bool:
    row = conn.execute(
        text("""
            SELECT COUNT(*) AS cnt
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME = :table
              AND COLUMN_NAME = :column
        """),
        {"table": table, "column": column},
    ).fetchone()
    return row.cnt > 0


def init_db() -> None:
    ddl_statements = [
        """
        CREATE TABLE IF NOT EXISTS app_users (
            id VARCHAR(36) PRIMARY KEY,
            username VARCHAR(255) NOT NULL,
            password VARCHAR(255) NOT NULL,
            loginid VARCHAR(255),
            sabun VARCHAR(255),
            deptname VARCHAR(255),
            created_at VARCHAR(64) NOT NULL,
            UNIQUE KEY uq_app_users_username (username)
        ) CHARACTER SET utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS customers (
            id INT AUTO_INCREMENT PRIMARY KEY,
            name VARCHAR(255) NOT NULL,
            segment VARCHAR(255) NOT NULL,
            city VARCHAR(255) NOT NULL,
            revenue INT NOT NULL,
            last_order_date VARCHAR(32) NOT NULL
        ) CHARACTER SET utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS user_sessions (
            token VARCHAR(64) PRIMARY KEY,
            user_id VARCHAR(36) NOT NULL,
            sso_token TEXT,
            created_at VARCHAR(64) NOT NULL,
            last_seen_at VARCHAR(64) NOT NULL,
            FOREIGN KEY (user_id) REFERENCES app_users(id)
        ) CHARACTER SET utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS chat_threads (
            id VARCHAR(36) PRIMARY KEY,
            user_id VARCHAR(36) NOT NULL,
            username VARCHAR(255) NOT NULL DEFAULT '',
            loginid VARCHAR(255) NOT NULL DEFAULT '',
            sabun VARCHAR(255) NOT NULL DEFAULT '',
            deptname VARCHAR(255) NOT NULL DEFAULT '',
            title VARCHAR(255) NOT NULL,
            last_preview TEXT NOT NULL,
            created_at VARCHAR(64) NOT NULL,
            updated_at VARCHAR(64) NOT NULL,
            favorite TINYINT NOT NULL DEFAULT 0,
            FOREIGN KEY (user_id) REFERENCES app_users(id)
        ) CHARACTER SET utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS chat_messages (
            id VARCHAR(36) PRIMARY KEY,
            thread_id VARCHAR(36) NOT NULL,
            user_id VARCHAR(255) NOT NULL DEFAULT '',
            username VARCHAR(255) NOT NULL DEFAULT '',
            loginid VARCHAR(255) NOT NULL DEFAULT '',
            sabun VARCHAR(255) NOT NULL DEFAULT '',
            deptname VARCHAR(255) NOT NULL DEFAULT '',
            role VARCHAR(32) NOT NULL,
            content LONGTEXT NOT NULL,
            payload_json LONGTEXT,
            model VARCHAR(64) NOT NULL DEFAULT '',
            source VARCHAR(16) NOT NULL DEFAULT '',
            site_origin VARCHAR(255) NOT NULL DEFAULT '',
            site_id VARCHAR(64) NOT NULL DEFAULT '',
            site_name VARCHAR(100) NOT NULL DEFAULT '',
            created_at VARCHAR(64) NOT NULL,
            FOREIGN KEY (thread_id) REFERENCES chat_threads(id)
        ) CHARACTER SET utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS message_feedback (
            id VARCHAR(36) PRIMARY KEY,
            message_id VARCHAR(36) NOT NULL,
            thread_id VARCHAR(36) NOT NULL,
            user_id VARCHAR(36) NOT NULL,
            username VARCHAR(255) NOT NULL DEFAULT '',
            loginid VARCHAR(255) NOT NULL DEFAULT '',
            sabun VARCHAR(255) NOT NULL DEFAULT '',
            deptname VARCHAR(255) NOT NULL DEFAULT '',
            question_id VARCHAR(36),
            question_content LONGTEXT,
            answer_content LONGTEXT,
            reaction VARCHAR(32),
            comment TEXT,
            source VARCHAR(16) NOT NULL DEFAULT '',
            site_origin VARCHAR(255) NOT NULL DEFAULT '',
            site_id VARCHAR(64) NOT NULL DEFAULT '',
            site_name VARCHAR(100) NOT NULL DEFAULT '',
            created_at VARCHAR(64) NOT NULL,
            updated_at VARCHAR(64) NOT NULL,
            FOREIGN KEY (message_id) REFERENCES chat_messages(id)
        ) CHARACTER SET utf8mb4
        """,
        # 결과 다운로드 토큰 — 밖으로 나가는 링크의 상태를 여기서 쥔다.
        #
        # ⚠️ token_hash 가 PK 다. **원문은 저장하지 않는다** — DB 가 새도 동작하는
        #    링크가 나오지 않게 한다(비밀번호와 같은 취급).
        # 외래키를 걸지 않는 이유: result_id 는 파일명이지 테이블이 아니다.
        """
        CREATE TABLE IF NOT EXISTS download_tokens (
            token_hash     CHAR(64) PRIMARY KEY,
            result_id      VARCHAR(255) NOT NULL,
            fmt            VARCHAR(16)  NOT NULL DEFAULT 'csv',
            issued_to      VARCHAR(255) NOT NULL DEFAULT '',
            issued_via     VARCHAR(32)  NOT NULL DEFAULT '',
            reference_id   VARCHAR(255),
            thread_id      VARCHAR(64),
            created_at     VARCHAR(64)  NOT NULL,
            expires_at     VARCHAR(64)  NOT NULL,
            max_downloads  INT NOT NULL DEFAULT 0,
            download_count INT NOT NULL DEFAULT 0,
            revoked        TINYINT NOT NULL DEFAULT 0,
            last_used_at   VARCHAR(64),
            last_used_ip   VARCHAR(64),
            KEY idx_download_tokens_expires (expires_at)
        ) CHARACTER SET utf8mb4
        """,
        # MCP 툴 호출 이력 — 누가 무슨 툴을 썼나.
        #
        # 토큰 테이블과 **따로** 둔다. 토큰 행은 만료되면 지우지만 이력은 남아야
        # 한다(retention 이 토큰만 쓸어도 감사는 안 지워지게).
        # 다운로드 발급/수령도 여기 같은 모양으로 쌓는다 — tool_name 자리에
        # 'download.issued' / 'download.redeemed' 를 적는다. 그래야 "조회 → 발급
        # → 수령" 이 한 테이블에서 시간순으로 읽힌다.
        """
        CREATE TABLE IF NOT EXISTS mcp_tokens (
            token          VARCHAR(64)  PRIMARY KEY,
            user_id        VARCHAR(36)  NOT NULL,
            loginid        VARCHAR(255) NOT NULL DEFAULT '',
            created_at     VARCHAR(64)  NOT NULL,
            last_used_at   VARCHAR(64),
            revoked_at     VARCHAR(64),
            KEY idx_mcp_tokens_user (user_id)
        ) CHARACTER SET utf8mb4
        """,
        # 외부 CLI 에이전트(hermes_ask, /mcp-hermes) 세션의 주인. 게이트웨이를 거쳐 품질
        # 툴이 불릴 때는 호출자가 '게이트웨이' 로만 보여 누가 물었는지 모른다 — 세션 ID(ext-…)로
        # 여기서 주인을 찾아 PRP 권한을 판정한다. 주인은 hermes_ask 를 부른 개인 토큰의 이름.
        """
        CREATE TABLE IF NOT EXISTS ext_sessions (
            session_id     VARCHAR(128) PRIMARY KEY,
            caller_name    VARCHAR(255) NOT NULL,
            user_id        VARCHAR(36),
            created_at     VARCHAR(64)  NOT NULL,
            last_used_at   VARCHAR(64)
        ) CHARACTER SET utf8mb4
        """,
        # 대화마다 마지막으로 쓴 스킬 — `/개인스킬수정` 이 이름 없이도 "방금 쓴 스킬" 을 찾게 한다.
        # `/스킬명` 으로 부른 것(app_server)과 에이전트가 스스로 연 것(플러그인)을 같은 자리에 적는다.
        """
        CREATE TABLE IF NOT EXISTS thread_skill_use (
            thread_id      VARCHAR(128) PRIMARY KEY,
            user_id        VARCHAR(36)  NOT NULL,
            kind           VARCHAR(16)  NOT NULL,
            name           VARCHAR(255) NOT NULL,
            skill_id       VARCHAR(64),
            used_at        VARCHAR(64)  NOT NULL
        ) CHARACTER SET utf8mb4
        """,
        # 스킬 사용 이력 — 쓸 때마다 한 줄(위 thread_skill_use 는 /개인스킬수정 용으로 대화당 하나뿐).
        # 공용 스킬은 파일이라 이름으로 남긴다. mcp_tool_calls 처럼 대화를 지워도 남는다.
        """
        CREATE TABLE IF NOT EXISTS skill_use_log (
            id             VARCHAR(36) PRIMARY KEY,
            kind           VARCHAR(16)  NOT NULL,
            name           VARCHAR(255) NOT NULL,
            skill_id       VARCHAR(64),
            opened_by      VARCHAR(16)  NOT NULL DEFAULT '',
            user_id        VARCHAR(36),
            loginid        VARCHAR(255) NOT NULL DEFAULT '',
            thread_id      VARCHAR(128) NOT NULL DEFAULT '',
            source         VARCHAR(16)  NOT NULL DEFAULT '',
            site_origin    VARCHAR(255) NOT NULL DEFAULT '',
            site_id        VARCHAR(64)  NOT NULL DEFAULT '',
            site_name      VARCHAR(100) NOT NULL DEFAULT '',
            created_at     VARCHAR(64)  NOT NULL,
            KEY idx_skill_use_log_created (created_at),
            KEY idx_skill_use_log_name (name)
        ) CHARACTER SET utf8mb4
        """,
        """
        CREATE TABLE IF NOT EXISTS mcp_tool_calls (
            id             VARCHAR(36) PRIMARY KEY,
            tool_name      VARCHAR(128) NOT NULL,
            server         VARCHAR(32)  NOT NULL DEFAULT '',
            caller_kind    VARCHAR(16)  NOT NULL DEFAULT '',
            caller_name    VARCHAR(255) NOT NULL DEFAULT '',
            user_id        VARCHAR(36),
            loginid        VARCHAR(255) NOT NULL DEFAULT '',
            reference_id   VARCHAR(255),
            thread_id      VARCHAR(64),
            result_id      VARCHAR(255),
            status         VARCHAR(16)  NOT NULL DEFAULT 'ok',
            duration_ms    INT NOT NULL DEFAULT 0,
            result_chars   INT NOT NULL DEFAULT 0,
            detail         VARCHAR(500) NOT NULL DEFAULT '',
            question       TEXT,
            source         VARCHAR(16)  NOT NULL DEFAULT '',
            site_origin    VARCHAR(255) NOT NULL DEFAULT '',
            site_id        VARCHAR(64)  NOT NULL DEFAULT '',
            site_name      VARCHAR(100) NOT NULL DEFAULT '',
            created_at     VARCHAR(64)  NOT NULL,
            KEY idx_mcp_tool_calls_created (created_at),
            KEY idx_mcp_tool_calls_login (loginid),
            KEY idx_mcp_tool_calls_tool (tool_name)
        ) CHARACTER SET utf8mb4
        """,
        # 개인 스킬 — **본인만 보인다.** 공용 스킬(SKILL.md 파일)과 따로 둔다.
        #
        # 모든 조회·수정이 user_id 로 거른다(아래 함수들). 이름은 사용자 안에서만
        # 겹치지 않으면 된다 — 남과 같은 이름이어도 서로 안 보이므로 문제없다.
        """
        CREATE TABLE IF NOT EXISTS personal_skills (
            id               VARCHAR(16)  PRIMARY KEY,
            user_id          VARCHAR(36)  NOT NULL,
            loginid          VARCHAR(255) NOT NULL DEFAULT '',
            name             VARCHAR(64)  NOT NULL,
            description      VARCHAR(500) NOT NULL,
            body             MEDIUMTEXT   NOT NULL,
            folder           VARCHAR(100) NOT NULL DEFAULT '',
            source_thread_id VARCHAR(36),
            site_origin      VARCHAR(255) NOT NULL DEFAULT '',
            site_only        TINYINT      NOT NULL DEFAULT 0,
            created_at       VARCHAR(64)  NOT NULL,
            updated_at       VARCHAR(64)  NOT NULL,
            UNIQUE KEY uq_personal_skills_user_name (user_id, name),
            KEY idx_personal_skills_user (user_id),
            FOREIGN KEY (user_id) REFERENCES app_users(id)
        ) CHARACTER SET utf8mb4
        """,
        # 개인 스킬 폴더 — 스킬북 화면 정리용. 스킬의 folder 값만으로는 **빈 폴더**를
        # 둘 수 없어서(새 폴더를 만들고 나중에 끌어다 넣는다) 폴더를 따로 적어 둔다.
        # 목록은 이 표 ∪ 스킬들의 folder 다(list_skill_folders).
        """
        CREATE TABLE IF NOT EXISTS personal_skill_folders (
            user_id    VARCHAR(36)  NOT NULL,
            path       VARCHAR(100) NOT NULL,
            created_at VARCHAR(64)  NOT NULL,
            PRIMARY KEY (user_id, path)
        ) CHARACTER SET utf8mb4
        """,
        # 스킬 공유 — 내 스킬을 공유하면 그 순간의 **사본**이 여기 올라간다(내 스킬을 고쳐도
        # 공유본은 그대로, '공유본 업데이트' 를 눌러야 바뀐다). 남이 가져가면 그 사람의
        # personal_skills 에 또 사본이 생긴다 — 실시간으로 묶지 않는다(남이 고친 절차가 내
        # 에이전트 동작을 몰래 바꾸면 안 된다). 작성자 이름·부서는 공유 시점 값을 적어 둔다.
        """
        CREATE TABLE IF NOT EXISTS shared_skills (
            id              VARCHAR(16)  PRIMARY KEY,
            owner_user_id   VARCHAR(36)  NOT NULL,
            source_skill_id VARCHAR(16),
            name            VARCHAR(64)  NOT NULL,
            description     VARCHAR(500) NOT NULL,
            body            MEDIUMTEXT   NOT NULL,
            author_name     VARCHAR(255) NOT NULL DEFAULT '',
            author_dept     VARCHAR(255) NOT NULL DEFAULT '',
            author_is_nickname TINYINT NOT NULL DEFAULT 0,
            owner_loginid   VARCHAR(255) NOT NULL DEFAULT '',
            import_count    INT NOT NULL DEFAULT 0,
            created_at      VARCHAR(64)  NOT NULL,
            updated_at      VARCHAR(64)  NOT NULL,
            UNIQUE KEY uq_shared_skills_source (owner_user_id, source_skill_id),
            KEY idx_shared_skills_updated (updated_at)
        ) CHARACTER SET utf8mb4
        """,
        # 공유 닉네임 — 실명 대신 쓸 이름. 계정당 하나, 사람끼리 겹치지 않는다(남인 척 방지).
        # ⚠️ 닉네임으로 올려도 shared_skills 에는 owner_user_id·owner_loginid 가 **항상** 남는다
        #    — 화면·API 로는 절대 내보내지 않지만 관리자는 DB 로 누가 올렸는지 찾을 수 있다.
        """
        CREATE TABLE IF NOT EXISTS skill_nicknames (
            user_id    VARCHAR(36) PRIMARY KEY,
            nickname   VARCHAR(30) NOT NULL,
            updated_at VARCHAR(64) NOT NULL,
            UNIQUE KEY uq_skill_nicknames_nickname (nickname)
        ) CHARACTER SET utf8mb4
        """,
        # 좋아요 — (공유 스킬, 사용자) 쌍이 PK 라 계정당 한 번만 된다(구조적으로).
        """
        CREATE TABLE IF NOT EXISTS shared_skill_likes (
            shared_id  VARCHAR(16) NOT NULL,
            user_id    VARCHAR(36) NOT NULL,
            created_at VARCHAR(64) NOT NULL,
            PRIMARY KEY (shared_id, user_id)
        ) CHARACTER SET utf8mb4
        """,
        # 가져간 사람 — 다운로드 수(import_count)를 **사람당 한 번만** 세려고 적어 둔다.
        # 사본을 지우고 다시 가져오거나 사본을 하나 더 받아도 숫자는 안 오른다.
        """
        CREATE TABLE IF NOT EXISTS shared_skill_imports (
            shared_id  VARCHAR(16) NOT NULL,
            user_id    VARCHAR(36) NOT NULL,
            created_at VARCHAR(64) NOT NULL,
            PRIMARY KEY (shared_id, user_id)
        ) CHARACTER SET utf8mb4
        """,
        # 개인 스킬 초안 — 대화 중 에이전트가 제안한 것. 사용자가 카드에서 [저장] 을
        # 눌러야 personal_skills 로 간다(메일의 발송 대기와 같은 구조 — 저장 결정을
        # LLM 이 아니라 사람이 한다). skill_id 가 있으면 기존 스킬 수정 제안이다.
        """
        CREATE TABLE IF NOT EXISTS personal_skill_drafts (
            id          VARCHAR(16)  PRIMARY KEY,
            user_id     VARCHAR(36)  NOT NULL,
            thread_id   VARCHAR(36),
            skill_id    VARCHAR(16),
            name        VARCHAR(64)  NOT NULL,
            description VARCHAR(500) NOT NULL,
            body        MEDIUMTEXT   NOT NULL,
            status      VARCHAR(16)  NOT NULL DEFAULT 'pending',
            saved_skill_id VARCHAR(16),
            site_origin VARCHAR(255) NOT NULL DEFAULT '',
            created_at  VARCHAR(64)  NOT NULL,
            decided_at  VARCHAR(64),
            KEY idx_personal_skill_drafts_user (user_id)
        ) CHARACTER SET utf8mb4
        """,
    ]

    migrations: list[tuple[str, str, str]] = [
        ("message_feedback", "question_id", "VARCHAR(36)"),
        ("app_users", "loginid", "VARCHAR(255)"),
        ("app_users", "sabun", "VARCHAR(255)"),
        ("app_users", "deptname", "VARCHAR(255)"),
        ("user_sessions", "sso_token", "TEXT"),
        # 툴 호출의 입력(질문) — 무엇을 물었는지. 답변은 남기지 않는다.
        ("mcp_tool_calls", "question", "TEXT"),
        ("chat_threads", "username", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_threads", "loginid", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_threads", "sabun", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_threads", "deptname", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_messages", "user_id", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_messages", "username", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_messages", "loginid", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_messages", "sabun", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_messages", "deptname", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_messages", "model", "VARCHAR(64) NOT NULL DEFAULT ''"),
        # 어디서 물었나 — source 는 'web' | 'widget' | ''(이 칸이 생기기 전 기록). 위젯이면 띄운
        # 사이트의 주소와 그때의 id·이름(embed_sites.yaml). 대화가 아니라 메시지마다 적는다 — 위젯에서 시작한
        # 대화를 웹에서 이어갈 수 있다(qai_utils/embed.clean_source).
        ("chat_messages", "source", "VARCHAR(16) NOT NULL DEFAULT ''"),
        ("chat_messages", "site_origin", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("chat_messages", "site_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("chat_messages", "site_name", "VARCHAR(100) NOT NULL DEFAULT ''"),
        # 툴 호출은 그 호출을 일으킨 질문의 출처(call_source — 외부 MCP 클라이언트면 'mcp'),
        # 피드백은 평가받은 질문의 출처.
        ("mcp_tool_calls", "source", "VARCHAR(16) NOT NULL DEFAULT ''"),
        ("mcp_tool_calls", "site_origin", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("mcp_tool_calls", "site_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("mcp_tool_calls", "site_name", "VARCHAR(100) NOT NULL DEFAULT ''"),
        ("message_feedback", "source", "VARCHAR(16) NOT NULL DEFAULT ''"),
        ("message_feedback", "site_origin", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "site_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("message_feedback", "site_name", "VARCHAR(100) NOT NULL DEFAULT ''"),
        # 개인 스킬을 만든 사이트(site_origin, 웹이면 '')와, 그 사이트 위젯에서만 쓸지(site_only).
        # 만든 곳은 "전체" 로 바꿔도 남긴다 — 스킬북에서 다시 전용으로 돌릴 수 있게.
        ("personal_skills", "site_origin", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("personal_skills", "site_only", "TINYINT NOT NULL DEFAULT 0"),
        ("personal_skill_drafts", "site_origin", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "username", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "loginid", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "sabun", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "deptname", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "question_content", "LONGTEXT"),
        ("message_feedback", "answer_content", "LONGTEXT"),
        ("personal_skills", "folder", "VARCHAR(100) NOT NULL DEFAULT ''"),
        ("personal_skills", "source_shared_id", "VARCHAR(16)"),
        # 가져온 사본이 공유본의 어느 시점 내용인가(그 공유본의 updated_at). 공유자가 그 뒤에
        # 업데이트했으면 화면에 [최신 내용으로 업데이트] 가 뜬다. 예전 사본은 비어 있다 →
        # 사본을 만든 시각(created_at)으로 본다.
        ("personal_skills", "source_synced_at", "VARCHAR(64)"),
        ("shared_skills", "author_is_nickname", "TINYINT NOT NULL DEFAULT 0"),
        ("shared_skills", "owner_loginid", "VARCHAR(255) NOT NULL DEFAULT ''"),
    ]

    # DDL은 트랜잭션 밖에서 커넥션 단위로 실행 (MySQL DDL은 암묵적 commit)
    with get_engine_eve().connect() as conn:
        for stmt in ddl_statements:
            conn.execute(text(stmt))
            conn.commit()
        for table, column, col_type in migrations:
            if not _col_exists(conn, table, column):
                conn.execute(text(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {col_type}"))
                conn.commit()

    ensure_demo_user()


def ensure_demo_user() -> None:
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT id FROM app_users WHERE username = :u"),
            {"u": "admin"},
        ).fetchone()
        if row:
            return
        conn.execute(
            text("INSERT INTO app_users (id, username, password, created_at) VALUES (:id, :u, :pw, :ca)"),
            {"id": str(uuid.uuid4()), "u": "admin", "pw": "admin123", "ca": utc_now()},
        )




def authenticate_user(username: str, password: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT id, username, created_at FROM app_users WHERE username = :u AND password = :pw"),
            {"u": username, "pw": password},
        ).fetchone()
    return row._asdict() if row else None


def upsert_sso_user(loginid: str, username: str, sabun: str, deptname: str) -> dict[str, Any]:
    now = utc_now()
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT id FROM app_users WHERE loginid = :lid"),
            {"lid": loginid},
        ).fetchone()
        if row:
            user_id = row.id
            conn.execute(
                text("UPDATE app_users SET username = :u, sabun = :s, deptname = :d WHERE id = :id"),
                {"u": username, "s": sabun, "d": deptname, "id": user_id},
            )
        else:
            user_id = str(uuid.uuid4())
            conn.execute(
                text("INSERT INTO app_users (id, username, loginid, sabun, deptname, password, created_at) VALUES (:id,:u,:lid,:s,:d,:pw,:ca)"),
                {"id": user_id, "u": username, "lid": loginid, "s": sabun, "d": deptname, "pw": "", "ca": now},
            )
        result = conn.execute(
            text("SELECT id, username, loginid, sabun, deptname, created_at FROM app_users WHERE id = :id"),
            {"id": user_id},
        ).fetchone()
    return result._asdict()


def create_session(user_id: str, sso_token: str | None = None) -> str:
    token = uuid.uuid4().hex
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            text("INSERT INTO user_sessions (token, user_id, sso_token, created_at, last_seen_at) VALUES (:t,:uid,:st,:ca,:ls)"),
            {"t": token, "uid": user_id, "st": sso_token, "ca": now, "ls": now},
        )
    return token


def delete_session(token: str) -> None:
    with get_conn() as conn:
        conn.execute(text("DELETE FROM user_sessions WHERE token = :t"), {"t": token})


# 오래 안 쓴 세션은 끝낸다 — 마지막 사용(last_seen_at)에서 이 날수가 지나면 다시 로그인(SSO 는 대개 자동).
# 토큰이 한 번 새도 영구로 쓰이지 않게. 0 이면 끄기(예전처럼 무기한).
SESSION_IDLE_DAYS = float(os.getenv("QAI_SESSION_IDLE_DAYS", "30") or 0)


def _session_idle_expired(last_seen: Any) -> bool:
    if SESSION_IDLE_DAYS <= 0 or not last_seen:
        return False
    try:
        seen = datetime.fromisoformat(str(last_seen))
    except ValueError:
        return False                      # 모양이 낯선 옛 값은 그대로 둔다(다음 사용 때 새 값으로 바뀐다)
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=_KST)
    return datetime.now(_KST) - seen > timedelta(days=SESSION_IDLE_DAYS)


def get_user_by_session(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    with get_conn() as conn:
        row = conn.execute(
            text("""
                SELECT u.id, u.username, u.loginid, u.sabun, u.deptname, u.created_at, s.sso_token,
                       s.last_seen_at AS session_last_seen
                FROM user_sessions s
                JOIN app_users u ON u.id = s.user_id
                WHERE s.token = :t
            """),
            {"t": token},
        ).fetchone()
        if row and _session_idle_expired(row.session_last_seen):
            conn.execute(text("DELETE FROM user_sessions WHERE token = :t"), {"t": token})
            return None
        if row:
            conn.execute(
                text("UPDATE user_sessions SET last_seen_at = :ts WHERE token = :t"),
                {"ts": utc_now(), "t": token},
            )
    if not row:
        return None
    user = row._asdict()
    user.pop("session_last_seen", None)
    return user


def derive_title(content: str) -> str:
    compact = " ".join((content or "").split())
    if not compact:
        return "New chat"
    return compact[:44] + ("..." if len(compact) > 44 else "")


def create_thread(
    user_id: str,
    title: str = "New chat",
    *,
    username: str = "",
    loginid: str = "",
    sabun: str = "",
    deptname: str = "",
) -> dict[str, Any]:
    thread_id = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            text("""
                INSERT INTO chat_threads (id, user_id, username, loginid, sabun, deptname, title, last_preview, created_at, updated_at)
                VALUES (:id,:uid,:un,:lid,:s,:d,:title,:lp,:ca,:ua)
            """),
            {"id": thread_id, "uid": user_id, "un": username, "lid": loginid,
             "s": sabun, "d": deptname, "title": title, "lp": "No messages yet", "ca": now, "ua": now},
        )
    return get_thread(user_id, thread_id)


# 사이드바가 기본으로 보여 줄 기간(일). 넘은 대화도 DB 에는 그대로 남고, 프론트가
# "이전 대화 더 보기" 로 days=0(전체)을 다시 요청하면 나온다.
try:
    THREAD_WINDOW_DAYS = float((os.getenv("QAI_THREAD_WINDOW_DAYS") or "7").strip() or 7)
except ValueError:
    THREAD_WINDOW_DAYS = 7.0

# 대화 하나를 열 때 기본으로 실어 보낼 메시지 수(최근 것부터). 넘으면 has_more 가 서고,
# 프론트가 "이전 대화 더 보기" 로 전체를 다시 받는다.
try:
    THREAD_MESSAGE_LIMIT = int((os.getenv("QAI_THREAD_MESSAGE_LIMIT") or "60").strip() or 60)
except ValueError:
    THREAD_MESSAGE_LIMIT = 60


def list_threads(user_id: str, *, days: float | None = None) -> list[dict[str, Any]]:
    """사이드바 목록. days 를 주면 그 기간 안에 갱신된 것만 (0/None 이면 전체).

    ⚠️ 예전엔 `LEFT JOIN chat_messages ... COUNT(m.id) AS message_count` 가 붙어 있었다.
       사용자의 **모든 메시지를 세는** 쿼리가 사이드바를 열 때마다 돌았는데,
       그 값을 읽는 곳이 프론트·백엔드 어디에도 없었다(실측: 참조 0곳).
       조인을 통째로 걷어냈다 — 이제 chat_threads 를 user_id 인덱스로만 훑는다.

    즐겨찾기는 기간과 무관하게 항상 남긴다. 오래됐다고 사라지면 즐겨찾기의 뜻이 없다.
    """
    clauses = ["user_id = :uid"]
    params: dict[str, Any] = {"uid": user_id}
    if days and days > 0:
        cutoff = (datetime.now(_KST) - timedelta(days=days)).isoformat()
        # ISO-8601 문자열은 같은 오프셋끼리 사전순 비교가 곧 시간순 비교다
        # (저장을 KST 고정으로 하므로 성립한다 — utc_now 참고).
        clauses.append("(updated_at >= :cut OR favorite = 1)")
        params["cut"] = cutoff
    with get_conn() as conn:
        rows = conn.execute(
            text(f"""
                SELECT id, title, last_preview, created_at, updated_at, favorite
                FROM chat_threads
                WHERE {' AND '.join(clauses)}
                ORDER BY favorite DESC, updated_at DESC, created_at DESC
            """),
            params,
        ).fetchall()
    return [row._asdict() for row in rows]


def count_threads(user_id: str) -> int:
    """전체 대화 수 — "더 보기" 를 띄울지 판단할 때만 쓴다(인덱스 하나로 끝난다)."""
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT COUNT(*) AS cnt FROM chat_threads WHERE user_id = :uid"),
            {"uid": user_id},
        ).fetchone()
    return int(row.cnt if row else 0)


def update_thread(
    user_id: str,
    thread_id: str,
    *,
    title: str | None = None,
    favorite: bool | None = None,
) -> dict[str, Any] | None:
    fields = []
    params: dict[str, Any] = {}
    if title is not None:
        fields.append("title = :title")
        params["title"] = title.strip() or "New chat"
    if favorite is not None:
        fields.append("favorite = :favorite")
        params["favorite"] = 1 if favorite else 0
    if not fields:
        return get_thread(user_id, thread_id)
    fields.append("updated_at = :ua")
    params["ua"] = utc_now()
    params["tid"] = thread_id
    params["uid"] = user_id
    with get_conn() as conn:
        conn.execute(
            text(f"UPDATE chat_threads SET {', '.join(fields)} WHERE id = :tid AND user_id = :uid"),
            params,
        )
    return get_thread(user_id, thread_id)


def thread_owned(user_id: str, thread_id: str) -> bool:
    """이 대화가 이 사용자 것인가. 메시지를 읽지 않는 가벼운 확인(삭제·취소 전 권한 검사용)."""
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT id FROM chat_threads WHERE id = :tid AND user_id = :uid"),
            {"tid": thread_id, "uid": user_id},
        ).fetchone()
    return row is not None


def delete_thread(user_id: str, thread_id: str) -> bool:
    """대화 하나를 지운다 — 피드백 → 메시지 → 대화 순서로, 한 트랜잭션에서.

    ⚠️ **주인 확인을 먼저 한다.** 예전엔 메시지를 확인 없이 먼저 지우고 대화만 user_id 로
       걸렀다 — 남의 대화 id 로 부르면 404 를 받으면서도 그 대화의 메시지는 이미 지워졌다.
    ⚠️ 피드백을 먼저 지운다. message_feedback.message_id 가 chat_messages(id) 를 외래키로
       물고 있어서(ON DELETE CASCADE 없음), 피드백이 남은 대화는 메시지 삭제가 외래키
       오류로 실패했다. thread_id 로도, 메시지 id 로도 지운다(어느 한쪽만 맞는 옛 행 대비).
    """
    params = {"tid": thread_id, "uid": user_id}
    with get_conn() as conn:
        owned = conn.execute(
            text("SELECT id FROM chat_threads WHERE id = :tid AND user_id = :uid"), params,
        ).fetchone()
        if owned is None:
            return False
        conn.execute(
            text("""DELETE FROM message_feedback
                     WHERE thread_id = :tid
                        OR message_id IN (SELECT id FROM chat_messages WHERE thread_id = :tid)"""),
            params,
        )
        conn.execute(text("DELETE FROM chat_messages WHERE thread_id = :tid"), params)
        # 이 대화에서 마지막으로 쓴 스킬 기록(/개인스킬수정 용) — 대화가 없으면 쓸 일이 없다.
        conn.execute(text("DELETE FROM thread_skill_use WHERE thread_id = :tid AND user_id = :uid"), params)
        conn.execute(text("DELETE FROM chat_threads WHERE id = :tid AND user_id = :uid"), params)
    return True


def _payload_result_ids(payload: dict) -> list[str]:
    """Collect every result file id referenced by an assistant payload.

    한 답변에 툴이 여러 번 불릴 수 있어 결과 파일도 여러 개다(payload["artifacts"]).
    예전 메시지는 최상위에 result_id 가 하나 있으므로 그 형태도 함께 읽는다.
    """
    ids: list[str] = []
    for art in payload.get("artifacts") or []:
        rid = isinstance(art, dict) and art.get("result_id")
        if rid and rid not in ids:
            ids.append(rid)
    legacy = payload.get("result_id")
    if legacy and legacy not in ids:
        ids.append(legacy)
    return ids


def delete_message_pair(user_id: str, thread_id: str, user_message_id: str) -> dict[str, Any]:
    """Delete a Q&A pair (user message + following assistant message) and its feedback.

    Returns {"assistant_message_id": ..., "result_ids": [...]} so the caller can clean up
    files. 결과 파일이 여러 개일 수 있어 **목록**으로 돌려준다.
    """
    with get_conn() as conn:
        # Verify thread ownership
        owner = conn.execute(
            text("SELECT id FROM chat_threads WHERE id = :tid AND user_id = :uid"),
            {"tid": thread_id, "uid": user_id},
        ).fetchone()
        if not owner:
            return {}

        # Load messages in order to find the assistant reply immediately after user_message_id
        rows = conn.execute(
            text("""
                SELECT id, role, payload_json
                FROM chat_messages
                WHERE thread_id = :tid
                ORDER BY created_at ASC, id ASC
            """),
            {"tid": thread_id},
        ).fetchall()

        ids_to_delete = []
        result_ids: list[str] = []
        assistant_message_id = None

        for i, row in enumerate(rows):
            if row.id == user_message_id and row.role == "user":
                ids_to_delete.append(row.id)
                # Check next message
                if i + 1 < len(rows) and rows[i + 1].role == "assistant":
                    assistant_message_id = rows[i + 1].id
                    ids_to_delete.append(assistant_message_id)
                    try:
                        pj = json.loads(rows[i + 1].payload_json or "{}")
                        result_ids = _payload_result_ids(pj)
                    except Exception:
                        pass
                break

        if not ids_to_delete:
            return {}

        # Delete feedback first (FK)
        for mid in ids_to_delete:
            conn.execute(
                text("DELETE FROM message_feedback WHERE message_id = :mid"),
                {"mid": mid},
            )

        # Delete messages one by one (safe with any count)
        for mid in ids_to_delete:
            conn.execute(
                text("DELETE FROM chat_messages WHERE id = :mid"),
                {"mid": mid},
            )

    return {"assistant_message_id": assistant_message_id, "result_ids": result_ids}


def get_thread(user_id: str, thread_id: str, *, limit: int | None = None) -> dict[str, Any] | None:
    """대화 하나. limit 을 주면 **최근** limit 개만 싣고 has_more 를 세운다.

    왜 상한이 필요한가
    ───────────────────────────────────────────────────────────────────────────
    메시지의 payload_json 에는 표 카드(artifacts)와 추론 전문(reasoning)이 들어간다.
    reasoning 은 길이 제한이 없어서, 답변이 수십 개 쌓인 대화를 열면 그게 전부 한
    번에 날아온다. 화면에 보이는 것은 마지막 몇 턴인데 전송·파싱은 전량이었다.

    ⚠️ 자르는 방향은 **최신 쪽을 남기는** 것이다. ORDER BY DESC + LIMIT 으로 뽑고
       파이썬에서 뒤집는다 — SQL 에서 ASC 로 뽑아 앞을 버리면 어차피 전량을 읽는다.
    """
    with get_conn() as conn:
        thread = conn.execute(
            text("""
                SELECT id, title, last_preview, created_at, updated_at, favorite
                FROM chat_threads
                WHERE id = :tid AND user_id = :uid
            """),
            {"tid": thread_id, "uid": user_id},
        ).fetchone()
        if not thread:
            return None

        params: dict[str, Any] = {"uid": user_id, "tid": thread_id}
        if limit and limit > 0:
            # 상한보다 하나 더 읽어 "더 있는지" 를 COUNT 없이 판정한다.
            params["lim"] = int(limit) + 1
            tail = "ORDER BY m.created_at DESC, m.id DESC LIMIT :lim"
        else:
            tail = "ORDER BY m.created_at ASC, m.id ASC"
        messages = conn.execute(
            text(f"""
                SELECT m.id, m.role, m.content, m.payload_json, m.created_at,
                       f.reaction, f.comment
                FROM chat_messages m
                LEFT JOIN message_feedback f ON f.message_id = m.id AND f.user_id = :uid
                WHERE m.thread_id = :tid
                {tail}
            """),
            params,
        ).fetchall()

    result = thread._asdict()
    has_more = False
    if limit and limit > 0:
        has_more = len(messages) > limit
        messages = list(reversed(messages[:limit]))   # 최신순으로 뽑았으니 되돌린다
        # 자르는 지점이 질문·답변 쌍 한가운데일 수 있다. 맨 앞이 답변이면 그 짝인
        # 질문이 잘려 나간 것이라 버린다 — 프론트는 질문을 기준으로 쌍을 묶으므로,
        # 남겨 두면 그 답변만 조용히 화면에서 사라진다.
        if messages and messages[0].role == "assistant":
            messages = messages[1:]
            has_more = True
    result["has_more"] = has_more
    result["messages"] = [
        {
            "id": row.id,
            "role": row.role,
            "content": row.content,
            "payload": json.loads(row.payload_json) if row.payload_json else None,
            "created_at": row.created_at,
            "reaction": row.reaction,
            "comment": row.comment or "",
        }
        for row in messages
    ]
    return result


def get_thread_owner(thread_id: str) -> dict[str, Any] | None:
    """thread_id 로 그 대화를 만든 **로그인 계정**을 찾는다.

    get_thread 와 달리 user_id 를 받지 않는다 — 부르는 쪽(메일 발신자 결정)이
    아직 사용자가 누구인지 모르는 상태이기 때문이다. 대화 소유자가 곧 발신자다.

    ⚠️ 이 함수는 **권한 검사가 아니다.** 소유자가 누구인지 알려줄 뿐이라, 실제
       발송처럼 권한이 필요한 자리에서는 세션 토큰으로 확인한 사용자와 여기서
       나온 user_id 가 같은지 반드시 대조해야 한다.

    ⚠️ loginid 는 **app_users 를 우선**한다. chat_threads 에도 같은 값이 복사돼 있지만
       그 컬럼이 추가되기 전에 만들어진 스레드는 빈 문자열이다. 발송 경로
       (app_server.send_pending_mail)는 세션 사용자, 즉 app_users.loginid 로 발신자를
       정하므로, 여기서 chat_threads 쪽을 쓰면 오래된 스레드에서 두 값이 갈린다 —
       준비는 되는데 누르면 "본인이 아니다" 로 거절되는 메일이 생긴다.
    """
    with get_conn() as conn:
        row = conn.execute(
            text("""
                SELECT t.user_id,
                       COALESCE(NULLIF(u.loginid, ''), t.loginid)   AS loginid,
                       COALESCE(NULLIF(u.username, ''), t.username) AS username,
                       COALESCE(NULLIF(u.sabun, ''), t.sabun)       AS sabun,
                       COALESCE(NULLIF(u.deptname, ''), t.deptname) AS deptname
                FROM chat_threads t
                LEFT JOIN app_users u ON u.id = t.user_id
                WHERE t.id = :tid
            """),
            {"tid": thread_id},
        ).fetchone()
    return row._asdict() if row else None


def get_user_by_loginid(loginid: str) -> dict[str, Any] | None:
    """loginid 로 계정을 찾는다. **만들지 않는다.**

    감사 이력에서 외부 호출자(MCP 토큰 이름)를 실제 계정에 붙일 때 쓴다.
    upsert_sso_user 를 쓰지 않는 이유: 토큰 이름이 사람이 아닐 수도 있는데
    (예: 'ci-bot', 'TEST') 그때마다 app_users 에 유령 계정이 생긴다.
    못 찾으면 못 찾은 대로 둔다 — loginid 자체는 이력에 남으므로 추적은 된다.
    """
    if not loginid:
        return None
    with get_conn() as conn:
        row = conn.execute(
            text("""SELECT id, username, loginid, sabun, deptname
                      FROM app_users WHERE loginid = :lid"""),
            {"lid": loginid},
        ).fetchone()
    return row._asdict() if row else None


# ── 외부 CLI 에이전트 세션(ext-…)의 주인 ────────────────────────────────────────
EXT_SESSION_PREFIX = "ext-"


def get_ext_session_owner(session_id: str) -> dict[str, Any] | None:
    """ext 세션의 주인(caller_name·user_id·loginid·sabun …). 기록이 없으면 None.

    get_thread_owner 와 같은 자리다 — 이것도 **권한 검사가 아니라** 주인을 알려줄 뿐이다.
    """
    if not session_id:
        return None
    with get_conn() as conn:
        row = conn.execute(
            text("""
                SELECT s.caller_name, s.user_id,
                       COALESCE(u.loginid, '')  AS loginid,
                       COALESCE(u.username, '') AS username,
                       COALESCE(u.sabun, '')    AS sabun,
                       COALESCE(u.deptname, '') AS deptname
                  FROM ext_sessions s
                  LEFT JOIN app_users u ON u.id = s.user_id OR u.loginid = s.caller_name
                 WHERE s.session_id = :sid
                 LIMIT 1
            """),
            {"sid": session_id},
        ).fetchone()
    return row._asdict() if row else None


def claim_ext_session(session_id: str, caller_name: str) -> str:
    """세션 주인을 정하거나 확인한다 — **돌려준 주인 이름이 caller_name 과 다르면 거절할 것.**

    처음 보는 세션이면 caller_name 을 주인으로 적고 그 이름을 돌려준다. 이미 주인이 있으면
    그 주인을 돌려준다(같으면 쓴 시각만 갱신). 같은 새 세션을 두 호출이 동시에 잡으면
    하나는 기본키 충돌로 실패하는데, 그때는 먼저 잡은 주인을 다시 읽어 돌려준다.
    """
    now = utc_now()

    def _do() -> str:
        with get_conn() as conn:
            row = conn.execute(
                text("SELECT caller_name FROM ext_sessions WHERE session_id = :sid"),
                {"sid": session_id},
            ).fetchone()
            if row:
                if row.caller_name == caller_name:
                    conn.execute(
                        text("UPDATE ext_sessions SET last_used_at = :now WHERE session_id = :sid"),
                        {"now": now, "sid": session_id},
                    )
                return row.caller_name
            user = conn.execute(
                text("SELECT id FROM app_users WHERE loginid = :n OR id = :n LIMIT 1"),
                {"n": caller_name},
            ).fetchone()
            conn.execute(
                text("""
                    INSERT INTO ext_sessions (session_id, caller_name, user_id, created_at, last_used_at)
                    VALUES (:sid, :name, :uid, :now, :now)
                """),
                {"sid": session_id, "name": caller_name[:255],
                 "uid": user.id if user else None, "now": now},
            )
            return caller_name

    try:
        return _run_with_retry(_do)
    except Exception:
        owner = get_ext_session_owner(session_id)      # 동시 생성 충돌이면 먼저 잡은 쪽
        if owner:
            return owner["caller_name"]
        raise


def _update_thread_after_message(conn, thread_id: str, *, title: str | None, preview: str) -> None:
    now = utc_now()
    if title:
        conn.execute(
            text("UPDATE chat_threads SET title = :title, last_preview = :lp, updated_at = :ua WHERE id = :tid"),
            {"title": title, "lp": preview, "ua": now, "tid": thread_id},
        )
    else:
        conn.execute(
            text("UPDATE chat_threads SET last_preview = :lp, updated_at = :ua WHERE id = :tid"),
            {"lp": preview, "ua": now, "tid": thread_id},
        )


def slim_payload_for_storage(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """DB 에 넣기 전에 레포트·메일 **본문 HTML** 을 빼고 body_id 만 남긴다.

    왜: 본문은 하나에 최대 2MB, 한 답변에 레포트 3개 + 메일 본문까지 실릴 수 있다.
    그대로 넣으면 INSERT 하나가 MySQL max_allowed_packet 을 넘어 서버가 연결을 끊고
    ("MySQL server has gone away"), 재시도해도 같은 크기라 또 끊긴다 — 답변이 저장되지
    않는다. 대화방을 열 때마다 수 MB 를 읽어 오는 것도 이것 때문이었다.

    본문은 이미 qai_mailbody/{body_id}.html 에 파일로 있다(mail_store.save_body). 화면은
    본문이 없으면 /api/body/{body_id} 로 불러온다(App.jsx useStoredBody).

    ⚠️ body_id 가 없는 본문(파일 저장이 실패한 경우)은 그대로 둔다 — 빼면 되찾을 길이 없다.
    ⚠️ 원본을 고치지 않는다. 같은 payload 를 다른 데서도 쓴다.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("artifacts"), list):
        return payload
    arts = []
    for a in payload["artifacts"]:
        if not isinstance(a, dict):
            arts.append(a)
            continue
        # 화면(App.jsx ArtifactCards·normalizeArtifacts·mergeArtifact)이 쓰는 칸만 남긴다.
        # 툴이 카드에 함께 싣는 summary(LLM 용 표본)·content 등은 화면이 안 쓰는데,
        # 셀이 큰 표에서는 표본만으로 카드 한 장이 26MB 였다(실측 53MB 저장).
        a = {k: v for k, v in a.items() if k in _ARTIFACT_KEEP}
        if isinstance(a.get("html"), list):
            a["html"] = [
                {k: v for k, v in d.items() if k != "html"}
                if isinstance(d, dict) and d.get("body_id") else d
                for d in a["html"]
            ]
        mail = a.get("mail")
        if isinstance(mail, dict) and mail.get("body_id") and "body_html" in mail:
            a["mail"] = {k: v for k, v in mail.items() if k != "body_html"}
        # 표 — LOT·CPK·ESPEC 등은 카드에 result_id 와 **표 전체**를 함께 싣는다(셀에 HTML 이
        # 든 표도 있다 — 실측 7MB). 화면의 표 카드는 tabs 가 없으면 result_id 로 미리보기를
        # 불러오므로(TablesCard) result_id 가 있으면 tabs 는 저장할 필요가 없다.
        tabs = a.get("tabs")
        if isinstance(tabs, list) and tabs:
            if a.get("result_id"):
                a.pop("tabs", None)
            else:
                # 되찾을 파일이 없는 표 — 버리면 카드가 사라지므로 앞부분만 남긴다.
                a["tabs"] = [_cap_tab(t) for t in tabs]
        arts.append(a)
    return {**payload, "artifacts": arts}


# 저장하는 카드 칸 — 화면이 읽는 것만. 화면에서 새 칸을 쓰게 되면 여기에도 넣는다.
_ARTIFACT_KEEP = frozenset({"id", "result_id", "sql", "tabs", "html", "mail", "clarify", "skill_draft",
                            "notice", "title", "removed", "evidence"})

STORE_TAB_ROWS = 200        # result_id 없는 표를 저장할 때 남기는 행 수(카드 미리보기용)


def _cap_tab(tab: Any) -> Any:
    if not isinstance(tab, dict) or not isinstance(tab.get("rows"), list):
        return tab
    rows = tab["rows"]
    if len(rows) <= STORE_TAB_ROWS:
        return tab
    return {**tab, "rows": rows[:STORE_TAB_ROWS],
            "total_rows": tab.get("total_rows") or len(rows), "truncated": True}


# 메시지 한 건 payload 의 저장 상한. MySQL max_allowed_packet(5.7 기본 4MB)을 content 와
# 함께 넘지 않게 여유를 둔다. 넘으면 _fit_payload 가 단계적으로 줄인다.
PAYLOAD_MAX_BYTES = int(os.environ.get("QAI_PAYLOAD_MAX_BYTES", str(2 * 1024 * 1024)))
_REASONING_KEEP_CHARS = 20_000


def _fit_payload(payload: dict[str, Any]) -> str:
    """payload 를 JSON 으로 만들되 PAYLOAD_MAX_BYTES 를 넘으면 단계적으로 줄인다.

    왜 상한이 필요한가: 무엇이 커질지 미리 다 알 수 없다(본문 HTML → 표 → 다음엔 또 다른
    것). 넘치면 INSERT 하나가 연결을 끊어 **답변 자체가 저장되지 않는다.** 일부를 버려도
    답변은 남는 쪽이 낫다. 줄이는 순서는 화면에서 잃는 것이 적은 것부터:

      1. 카드 안에 그대로 실린 표·본문(되찾을 파일이 없는 것) → 뺀다
      2. 추론(reasoning) → 마지막 2만 자만
      3. 그래도 넘으면 → 상태·답변·카드 손잡이(result_id/sql/body_id 등)만
      4. 그래도 넘으면 → 답변 사본(insights)까지 — 답변은 content 컬럼에 그대로 있다
    """
    out = _dump_payload(payload)
    if len(out.encode("utf-8", "surrogatepass")) <= PAYLOAD_MAX_BYTES:
        return out
    before = len(out.encode("utf-8", "surrogatepass"))
    p = dict(payload)
    steps = []

    if isinstance(p.get("artifacts"), list):
        arts = []
        for a in p["artifacts"]:
            if isinstance(a, dict):
                a = {k: v for k, v in a.items() if k != "tabs"}
                if isinstance(a.get("html"), list):
                    a["html"] = [{k: v for k, v in d.items() if k != "html"} if isinstance(d, dict) else d
                                 for d in a["html"]]
                if isinstance(a.get("mail"), dict):
                    a["mail"] = {k: v for k, v in a["mail"].items() if k != "body_html"}
            arts.append(a)
        p["artifacts"] = arts
        steps.append("카드 안 표·본문")
        out = _dump_payload(p)

    if len(out.encode("utf-8", "surrogatepass")) > PAYLOAD_MAX_BYTES and p.get("reasoning"):
        r = p["reasoning"]
        text_r = "".join(r) if isinstance(r, list) else str(r)
        p["reasoning"] = ["…(앞부분 생략)\n" + text_r[-_REASONING_KEEP_CHARS:]]
        steps.append("추론 앞부분")
        out = _dump_payload(p)

    if len(out.encode("utf-8", "surrogatepass")) > PAYLOAD_MAX_BYTES:
        keep = ("id", "result_id", "sql", "title", "body_id", "mail", "clarify", "html", "evidence")
        slim_arts = [{k: v for k, v in a.items() if k in keep} if isinstance(a, dict) else a
                     for a in (p.get("artifacts") or [])]
        p = {"status": p.get("status"), "insights": p.get("insights"), "artifacts": slim_arts,
             "interrupted": p.get("interrupted")}
        p = {k: v for k, v in p.items() if v not in (None, [], {})}
        steps.append("나머지 부가 정보")
        out = _dump_payload(p)

    if len(out.encode("utf-8", "surrogatepass")) > PAYLOAD_MAX_BYTES and p.get("insights"):
        # 답변 사본이다 — 같은 글이 content 컬럼에 있다. 표시(insights_in_content)를 남겨
        # 화면이 content 를 답변 카드로 그리게 한다(App.jsx AssistantMessageImpl) — 표시가
        # 없으면 카드가 있는 메시지에서는 content 를 안 그려 답변이 사라진다.
        p = {k: v for k, v in p.items() if k != "insights"}
        p["insights_in_content"] = True
        steps.append("답변 사본(insights)")
        out = _dump_payload(p)

    after = len(out.encode("utf-8", "surrogatepass"))
    print(f"[qai_store] payload 가 커서 줄여 저장 {before / 1048576:.2f}MB → {after / 1048576:.2f}MB "
          f"(뺀 것: {', '.join(steps)})", flush=True)
    return out


def _dump_payload(payload: dict[str, Any]) -> str:
    """한글을 이스케이프하지 않고 저장한다(ensure_ascii=False) — \\uXXXX 6바이트가 아니라
    UTF-8 3바이트라 크기가 절반 가까이 준다. 테이블·연결 모두 utf8mb4 다(content 컬럼은
    원래부터 한글을 그대로 넣는다).

    짝 없는 서로게이트(깨진 유니코드 조각)가 섞이면 UTF-8 로 못 보낸다 — 그때만 예전처럼
    이스케이프해서 저장한다. 읽는 쪽은 json.loads 라 두 형태를 똑같이 읽는다."""
    s = json.dumps(payload, ensure_ascii=False, cls=_SafeEncoder)
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        s = json.dumps(payload, ensure_ascii=True, cls=_SafeEncoder)
    return s


def _source_vals(src: dict[str, Any] | None) -> dict[str, str]:
    """출처(source·site_origin·site_id·site_name)를 INSERT 바인딩으로. 없으면 모두 ''."""
    src = src or {}
    return {"src": src.get("source") or "", "so": src.get("site_origin") or "",
            "si": src.get("site_id") or "", "sn": src.get("site_name") or ""}


def append_message(
    thread_id: str,
    role: str,
    content: str,
    payload: dict[str, Any] | None = None,
    *,
    user_id: str = "",
    username: str = "",
    loginid: str = "",
    sabun: str = "",
    deptname: str = "",
    src: dict[str, str] | None = None,
) -> dict[str, Any]:
    """src = 어디서 물었나(qai_utils/embed.clean_source). 답변에도 그 질문의 출처를 적는다."""
    message_id = str(uuid.uuid4())
    created_at = utc_now()
    payload_json = _fit_payload(slim_payload_for_storage(payload)) if payload is not None else None
    # 답변 payload의 status.model에서 어떤 모델로 생성한 대화인지 추출해 별도 컬럼에도 저장
    model = ""
    if payload and isinstance(payload, dict):
        model = ((payload.get("status") or {}).get("model") or "")
    def _do():
        with get_conn() as conn:
            conn.execute(
                text("""
                    INSERT INTO chat_messages (id, thread_id, user_id, username, loginid, sabun, deptname, role, content, payload_json, model,
                                               source, site_origin, site_id, site_name, created_at)
                    VALUES (:id,:tid,:uid,:un,:lid,:s,:d,:role,:content,:pj,:model,:src,:so,:si,:sn,:ca)
                """),
                {"id": message_id, "tid": thread_id, "uid": user_id, "un": username,
                 "lid": loginid, "s": sabun, "d": deptname, "role": role,
                 "content": content, "pj": payload_json, "model": model,
                 **_source_vals(src), "ca": created_at},
            )
            if role == "user":
                cnt = conn.execute(
                    text("SELECT COUNT(*) AS cnt FROM chat_messages WHERE thread_id = :tid AND role = 'user'"),
                    {"tid": thread_id},
                ).fetchone().cnt
                title = derive_title(content) if cnt == 1 else None
                _update_thread_after_message(conn, thread_id, title=title, preview=content[:120] or "User message")
            else:
                _update_thread_after_message(conn, thread_id, title=None, preview=content[:120] or "Assistant message")

    try:
        _run_with_retry(_do)
    except Exception:
        # 크기 때문에 끊긴 것인지(max_allowed_packet) 로그만 보고도 가를 수 있게 남긴다.
        size = len((payload_json or "").encode("utf-8", "surrogatepass")) + len((content or "").encode("utf-8", "surrogatepass"))
        print(f"[qai_store] 메시지 저장 실패 role={role} thread={thread_id} "
              f"payload+content={size / 1024 / 1024:.2f}MB", flush=True)
        raise

    return {
        "id": message_id,
        "role": role,
        "content": content,
        "payload": payload,
        "created_at": created_at,
    }


def _last_question_source(thread_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            text("""
                SELECT source, site_origin, site_id, site_name FROM chat_messages
                 WHERE thread_id = :tid AND role = 'user'
                 ORDER BY created_at DESC LIMIT 1
            """),
            {"tid": thread_id},
        ).fetchone()
    return row._asdict() if row else None


def get_thread_site(thread_id: str) -> str:
    """이 대화의 **마지막 질문**이 온 사이트 주소. 웹이면 ''.

    게이트웨이 플러그인이 "지금 어느 사이트에서 쓰고 있나" 를 알 때 쓴다 — 툴은 대화 id 밖에
    모른다. 질문은 에이전트를 돌리기 전에 저장되므로 마지막 질문이 곧 이번 턴이다."""
    row = _last_question_source(thread_id)
    return row["site_origin"] if row and row["source"] == "widget" else ""


def upsert_feedback(
    message_id: str,
    thread_id: str,
    user_id: str,
    reaction: str | None = None,
    comment: str | None = None,
    *,
    username: str = "",
    loginid: str = "",
    sabun: str = "",
    deptname: str = "",
) -> dict[str, Any]:
    now = utc_now()
    with get_conn() as conn:
        ans_row = conn.execute(
            text("SELECT created_at, content FROM chat_messages WHERE id = :mid"),
            {"mid": message_id},
        ).fetchone()

        question_id: str | None = None
        question_content: str | None = None
        answer_content: str | None = ans_row.content if ans_row else None
        src = _source_vals(None)

        if ans_row:
            q_row = conn.execute(
                text("""
                    SELECT id, content, source, site_origin, site_id, site_name FROM chat_messages
                    WHERE thread_id = :tid AND role = 'user' AND created_at <= :ca
                    ORDER BY created_at DESC LIMIT 1
                """),
                {"tid": thread_id, "ca": ans_row.created_at},
            ).fetchone()
            if q_row:
                question_id = q_row.id
                question_content = q_row.content
                src = _source_vals(q_row._asdict())

        existing = conn.execute(
            text("SELECT id FROM message_feedback WHERE message_id = :mid AND user_id = :uid"),
            {"mid": message_id, "uid": user_id},
        ).fetchone()

        if existing:
            conn.execute(
                text("""
                    UPDATE message_feedback
                    SET reaction=:reaction, comment=:comment, question_id=:qid,
                        question_content=:qc, answer_content=:ac, updated_at=:ua
                    WHERE id=:id
                """),
                {"reaction": reaction, "comment": comment, "qid": question_id,
                 "qc": question_content, "ac": answer_content, "ua": now, "id": existing.id},
            )
        else:
            fid = str(uuid.uuid4())
            conn.execute(
                text("""
                    INSERT INTO message_feedback
                    (id, message_id, thread_id, user_id, username, loginid, sabun, deptname,
                     question_id, question_content, answer_content, reaction, comment,
                     source, site_origin, site_id, site_name, created_at, updated_at)
                    VALUES (:id,:mid,:tid,:uid,:un,:lid,:s,:d,:qid,:qc,:ac,:reaction,:comment,
                            :src,:so,:si,:sn,:ca,:ua)
                """),
                {"id": fid, "mid": message_id, "tid": thread_id, "uid": user_id,
                 "un": username, "lid": loginid, "s": sabun, "d": deptname,
                 "qid": question_id, "qc": question_content, "ac": answer_content,
                 "reaction": reaction, "comment": comment, **src, "ca": now, "ua": now},
            )
    return get_feedback(message_id, user_id)


def log_skill_use(thread_id: str, kind: str, name: str, skill_id: str = "", *,
                  user_id: str = "", opened_by: str = "") -> None:
    """스킬 사용 이력(skill_use_log)에 한 줄 쌓는다. **예외를 올리지 않는다.**

    kind = personal | public, opened_by = user(`/스킬명`) | agent(에이전트가 스스로 엶).
    user_id 를 안 주면 외부 MCP 세션(ext-)으로 보고 그 주인을 찾는다."""
    if not name or kind not in ("personal", "public"):
        return
    src = _source_vals(call_source(thread_id))
    try:
        if user_id:
            with get_conn() as conn:
                loginid = conn.execute(text("SELECT loginid FROM app_users WHERE id = :uid"),
                                       {"uid": str(user_id)}).scalar() or ""
        else:
            owner = get_ext_session_owner(thread_id) or {}
            user_id, loginid = owner.get("user_id") or "", owner.get("caller_name") or ""
        with get_conn() as conn:
            conn.execute(text("""
                INSERT INTO skill_use_log (id, kind, name, skill_id, opened_by, user_id, loginid, thread_id,
                                           source, site_origin, site_id, site_name, created_at)
                VALUES (:id, :k, :n, :sid, :by, :uid, :lid, :tid, :src, :so, :si, :sn, :ca)
            """), {"id": str(uuid.uuid4()), "k": kind, "n": str(name)[:255],
                   "sid": str(skill_id)[:64] or None, "by": opened_by, "uid": str(user_id)[:36] or None,
                   "lid": loginid[:255], "tid": str(thread_id or "")[:128], **src, "ca": utc_now()})
    except Exception as e:                                        # noqa: BLE001
        print(f"[skill-use] 이력 기록 실패(무시) thread={thread_id}: {e!r}", flush=True)


def record_skill_use(thread_id: str, user_id: str, kind: str, name: str, skill_id: str = "",
                     *, opened_by: str = "") -> None:
    """이 대화에서 스킬을 썼다고 적는다 — 이력(log_skill_use)에 한 줄, 그리고 대화당 마지막 하나.
    kind = personal | public.
    기록은 편의 기능이다 — 실패해도 예외를 올리지 않는다(스킬 사용 자체를 막으면 안 된다)."""
    if not thread_id or not user_id or not name or kind not in ("personal", "public"):
        return
    log_skill_use(thread_id, kind, name, skill_id, user_id=user_id, opened_by=opened_by)
    now = utc_now()
    vals = {"tid": str(thread_id)[:128], "uid": str(user_id)[:36], "k": kind,
            "n": str(name)[:255], "sid": (str(skill_id)[:64] or None), "now": now}
    try:
        with get_conn() as conn:
            hit = conn.execute(text("SELECT 1 FROM thread_skill_use WHERE thread_id = :tid"),
                               {"tid": vals["tid"]}).fetchone()
            if hit:
                conn.execute(text("""
                    UPDATE thread_skill_use SET user_id = :uid, kind = :k, name = :n,
                           skill_id = :sid, used_at = :now
                     WHERE thread_id = :tid
                """), vals)
            else:
                conn.execute(text("""
                    INSERT INTO thread_skill_use (thread_id, user_id, kind, name, skill_id, used_at)
                    VALUES (:tid, :uid, :k, :n, :sid, :now)
                """), vals)
    except Exception as e:                                        # noqa: BLE001
        print(f"[skill-use] 기록 실패(무시) thread={thread_id}: {e!r}", flush=True)


def get_last_skill_use(user_id: str, thread_id: str) -> dict[str, Any] | None:
    """이 대화에서 마지막으로 쓴 스킬 {kind, name, skill_id, used_at}. 본인 대화가 아니면 None."""
    if not user_id or not thread_id:
        return None
    try:
        with get_conn() as conn:
            row = conn.execute(text("""
                SELECT kind, name, skill_id, used_at FROM thread_skill_use
                 WHERE thread_id = :tid AND user_id = :uid
            """), {"tid": str(thread_id), "uid": str(user_id)}).fetchone()
    except Exception:                                             # noqa: BLE001
        return None
    return dict(row._mapping) if row else None


def recent_slash_messages(user_id: str, thread_id: str, limit: int = 100) -> list[str]:
    """이 대화에서 사용자가 친 `/` 메시지 원문(최근 것부터). `/스킬반영` 이 "방금 쓴 스킬" 을
    찾을 때 쓴다(qai_utils/slash_skills.py). 본인 대화가 아니면 빈 목록."""
    if not user_id or not thread_id:
        return []
    with get_conn() as conn:
        rows = conn.execute(
            text("""
                SELECT content FROM chat_messages
                 WHERE thread_id = :tid AND user_id = :uid AND role = 'user' AND content LIKE '/%'
                 ORDER BY created_at DESC
                 LIMIT :n
            """),
            {"tid": thread_id, "uid": str(user_id), "n": int(limit)},
        ).fetchall()
    return [str(r[0] or "") for r in rows]


def get_feedback(message_id: str, user_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT * FROM message_feedback WHERE message_id = :mid AND user_id = :uid"),
            {"mid": message_id, "uid": user_id},
        ).fetchone()
    return row._asdict() if row else None


def list_feedback(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            text("""
                SELECT f.*,
                       m.content AS message_content,
                       q.content AS question_content,
                       t.title   AS thread_title
                FROM message_feedback f
                JOIN chat_messages m ON m.id = f.message_id
                LEFT JOIN chat_messages q ON q.id = f.question_id
                JOIN chat_threads t ON t.id = f.thread_id
                WHERE f.user_id = :uid
                ORDER BY f.updated_at DESC
            """),
            {"uid": user_id},
        ).fetchall()
    return [row._asdict() for row in rows]


def search_customers(keyword: str = "", segment: str = "", city: str = "") -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}

    if keyword:
        like = f"%{keyword}%"
        clauses.append("(name LIKE :kw1 OR city LIKE :kw2 OR segment LIKE :kw3)")
        params.update({"kw1": like, "kw2": like, "kw3": like})
    if segment:
        clauses.append("segment = :segment")
        params["segment"] = segment
    if city:
        clauses.append("city = :city")
        params["city"] = city

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_conn() as conn:
        rows = conn.execute(
            text(f"""
                SELECT id, name, segment, city, revenue, last_order_date
                FROM customers
                {where}
                ORDER BY revenue DESC, name ASC
            """),
            params,
        ).fetchall()
    return [row._asdict() for row in rows]


# ── 결과 다운로드 토큰 ────────────────────────────────────────────────────────
#
# 밖으로 나가는 링크의 수명·횟수·폐기를 여기서 쥔다. 설계 요지 셋:
#
#   ① 원문을 저장하지 않는다        DB 가 새도 동작하는 링크가 나오지 않게.
#   ② result_id 는 토큰에만 있다    URL 경로에 넣으면 "토큰은 맞는데 경로만
#                                    바꿔치기"를 막으려 양쪽을 대조해야 한다.
#                                    토큰에서만 읽으면 변조할 여지가 없다.
#   ③ 수령은 원자적으로 센다        탭 두 개가 동시에 눌러도 한 번만 세지게
#                                    (mail_store.claim_pending 과 같은 이유).

def _sha256(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_download_token(
    *,
    result_id: str,
    fmt: str = "csv",
    issued_to: str = "",
    issued_via: str = "",
    reference_id: str | None = None,
    thread_id: str | None = None,
    ttl_seconds: int = 3600,
    max_downloads: int = 0,
) -> str:
    """토큰 **원문**을 돌려준다. 이 값은 여기서만 존재하고 DB 에는 해시만 남는다.

    max_downloads=0 은 "TTL 안에서 무제한". 올리는 쪽(S3)은 우리 부하가 아니라
    횟수를 조일 이유가 없다 — 민감한 건만 1 로 준다.
    """
    raw = secrets.token_urlsafe(32)
    now = datetime.now(_KST)
    with get_conn() as conn:
        conn.execute(
            text("""
                INSERT INTO download_tokens
                    (token_hash, result_id, fmt, issued_to, issued_via,
                     reference_id, thread_id, created_at, expires_at, max_downloads)
                VALUES (:h,:rid,:fmt,:to,:via,:ref,:tid,:ca,:ea,:maxd)
            """),
            {"h": _sha256(raw), "rid": result_id, "fmt": fmt, "to": issued_to,
             "via": issued_via, "ref": reference_id, "tid": thread_id,
             "ca": now.isoformat(),
             "ea": (now + timedelta(seconds=max(60, ttl_seconds))).isoformat(),
             "maxd": max(0, max_downloads)},
        )
    return raw


def claim_download_token(raw: str, *, client_ip: str = "") -> dict[str, Any] | None:
    """토큰을 **소비**한다. 쓸 수 있으면 그 행을, 아니면 None.

    ⚠️ 검사와 증가를 한 UPDATE 로 한다. 따로 하면 탭 두 개가 거의 동시에 눌렀을 때
       둘 다 통과한다(검사와 증가 사이에 틈이 생긴다 — claim_pending 과 같은 문제).
       영향받은 행이 0 이면 만료·폐기·횟수초과 중 하나다.
    """
    if not raw:
        return None
    h = _sha256(raw)
    now = datetime.now(_KST).isoformat()
    with get_conn() as conn:
        updated = conn.execute(
            text("""
                UPDATE download_tokens
                   SET download_count = download_count + 1,
                       last_used_at = :now, last_used_ip = :ip
                 WHERE token_hash = :h
                   AND revoked = 0
                   AND expires_at > :now
                   AND (max_downloads = 0 OR download_count < max_downloads)
            """),
            {"h": h, "now": now, "ip": (client_ip or "")[:64]},
        ).rowcount
        if not updated:
            return None
        row = conn.execute(
            text("""SELECT token_hash, result_id, fmt, issued_to, issued_via,
                           reference_id, thread_id, download_count
                      FROM download_tokens WHERE token_hash = :h"""),
            {"h": h},
        ).fetchone()
    return row._asdict() if row else None


def revoke_download_token(raw: str) -> bool:
    """링크를 즉시 죽인다. 유출됐을 때 쓴다."""
    with get_conn() as conn:
        return bool(conn.execute(
            text("UPDATE download_tokens SET revoked = 1 WHERE token_hash = :h"),
            {"h": _sha256(raw)},
        ).rowcount)


def purge_expired_download_tokens(*, grace_days: float = 1.0) -> int:
    """만료된 지 grace_days 지난 토큰 행을 지운다.

    감사 이력(mcp_tool_calls)은 **건드리지 않는다** — 토큰은 상태고 이력은 기록이라
    수명이 다르다. retention 이 이걸 부른다.
    """
    cutoff = (datetime.now(_KST) - timedelta(days=max(0.0, grace_days))).isoformat()
    with get_conn() as conn:
        return conn.execute(
            text("DELETE FROM download_tokens WHERE expires_at < :cut"),
            {"cut": cutoff},
        ).rowcount


def purge_old_skill_drafts(*, days: float = 7.0) -> int:
    """만든 지 days 지난 개인 스킬 초안을 지운다(저장·취소·방치 모두). retention 이 부른다.

    초안은 [저장] 을 누르기 전 잠깐 두는 곳이라 오래 둘 이유가 없다. 저장된 스킬은
    personal_skills 에 따로 있으므로 지워도 남는다. 오래된 대화의 카드는 "초안을 찾을 수
    없습니다" 로 바뀐다(SkillDraftCard 가 404 를 그렇게 보여 준다).
    """
    cutoff = (datetime.now(_KST) - timedelta(days=max(0.0, days))).isoformat()
    with get_conn() as conn:
        return conn.execute(
            text("DELETE FROM personal_skill_drafts WHERE created_at < :cut"),
            {"cut": cutoff},
        ).rowcount


# ── MCP 툴 호출 이력 ──────────────────────────────────────────────────────────

# ── 개인 MCP 토큰 ────────────────────────────────────────────────────────────
#
# 외부 MCP 클라이언트(OpenCode·Roo)용 토큰을 **사람마다** 발급한다(사이드바 [MCP 가이드]).
# 공용 키 하나로는 누가 불렀는지 알 수 없었다 — 실측: 1,600만 행 조회가 서버를 죽였는데
# 호출자를 특정하지 못했다. 개인 토큰이면 호출자 이름이 loginid 로 이력·로그에 남는다.
#
# 원문을 저장하고 본인에게만 다시 보여 준다 — 해시만 두면 다른 PC 에서 설정할 때마다
# 재발급해야 하고, 그 순간 기존 PC 설정이 끊긴다(사내 부서용이라 편의를 택했다).
# 한 사람당 유효한 토큰은 하나다. 재발급하면 이전 것은 revoked_at 이 찍혀 즉시 끊긴다.
# 관리자가 끊을 때는 revoked_at 만 채우면 된다(최대 1분 — mcp_auth 의 기억 시간).

MCP_TOKEN_PREFIX = "wave_"


def get_mcp_token(user_id: str) -> dict[str, Any] | None:
    """내 유효한 토큰(없으면 None)."""
    with get_conn() as conn:
        row = conn.execute(
            text("""
                SELECT token, loginid, created_at, last_used_at FROM mcp_tokens
                 WHERE user_id = :uid AND revoked_at IS NULL
                 ORDER BY created_at DESC LIMIT 1
            """),
            {"uid": user_id},
        ).fetchone()
    return row._asdict() if row else None


def issue_mcp_token(user_id: str, loginid: str = "") -> tuple[dict[str, Any], list[str]]:
    """새 토큰을 발급하고 이전 것을 폐기한다. (새 토큰 정보, 폐기한 토큰 목록)."""
    now = utc_now()
    token = MCP_TOKEN_PREFIX + secrets.token_urlsafe(24)
    with get_conn() as conn:
        old = [r.token for r in conn.execute(
            text("SELECT token FROM mcp_tokens WHERE user_id = :uid AND revoked_at IS NULL"),
            {"uid": user_id},
        ).fetchall()]
        if old:
            conn.execute(
                text("UPDATE mcp_tokens SET revoked_at = :now WHERE user_id = :uid AND revoked_at IS NULL"),
                {"now": now, "uid": user_id},
            )
        conn.execute(
            text("""
                INSERT INTO mcp_tokens (token, user_id, loginid, created_at)
                VALUES (:t, :uid, :lid, :now)
            """),
            {"t": token, "uid": user_id, "lid": (loginid or "")[:255], "now": now},
        )
    return {"token": token, "loginid": loginid, "created_at": now, "last_used_at": None}, old


def lookup_mcp_token(token: str) -> str | None:
    """유효한 개인 토큰이면 주인의 loginid(없으면 user_id), 아니면 None. 쓴 시각을 남긴다.

    mcp_auth 가 1분 동안 기억해 두므로 MCP 요청마다 불리지 않는다.
    """
    if not token or not token.startswith(MCP_TOKEN_PREFIX) or len(token) > 64:
        return None
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT user_id, loginid FROM mcp_tokens WHERE token = :t AND revoked_at IS NULL"),
            {"t": token},
        ).fetchone()
        if not row:
            return None
        conn.execute(text("UPDATE mcp_tokens SET last_used_at = :now WHERE token = :t"),
                     {"now": utc_now(), "t": token})
    return row.loginid or row.user_id


# 질문(입력) 최대 글자 수 — 긴 SQL·문서 원문이 통째로 들어오는 툴도 있다.
TOOL_CALL_QUESTION_MAX = 4000


def call_source(thread_id: str | None, caller_kind: str = "") -> dict[str, Any]:
    """이 툴 호출이 어디서 시작됐나 — {source, site_origin, site_id, site_name}. 모르면 {}.

    source 는 'web' | 'widget'(대화의 마지막 질문을 따른다 — 질문은 에이전트를 돌리기 전에
    저장된다) | 'mcp'(외부 MCP 클라이언트. hermes_ask 안에서 게이트웨이가 부른 툴도 여기다 —
    그 호출은 내부로 보이지만 세션이 ext- 로 시작한다).
    위임된 하위 세션은 대화 id 가 다르므로 처음 세션까지 거슬러 찾는다.
    **예외를 올리지 않는다** — 출처를 몰라도 이력은 남아야 한다.
    """
    tid = str(thread_id or "")
    if caller_kind == "external" or tid.startswith(EXT_SESSION_PREFIX):
        return {"source": "mcp"}
    if not tid:
        return {}
    try:
        found = _last_question_source(tid)
        if found is None:
            from qai_utils.hermes_lineage import root_session_id, state_db_path
            root = root_session_id(tid) if state_db_path().exists() else None
            if root and root.startswith(EXT_SESSION_PREFIX):
                return {"source": "mcp"}
            if root and root != tid:
                found = _last_question_source(root)
        return found or {}
    except Exception as e:                                        # noqa: BLE001
        print(f"[audit] ⚠️ 출처 확인 실패(빈칸으로 남긴다) thread={tid!r}: {e!r}", flush=True)
        return {}


def start_tool_call(
    *,
    tool_name: str,
    server: str = "",
    caller_kind: str = "",
    caller_name: str = "",
    user_id: str | None = None,
    loginid: str = "",
    reference_id: str | None = None,
    thread_id: str | None = None,
    question: str = "",
) -> str | None:
    """호출이 **시작될 때** 'running' 으로 한 줄 먼저 남긴다. 끝나면 record_tool_call(call_id=)
    이 그 줄을 갱신한다. **절대 예외를 올리지 않는다**(실패하면 None — 끝날 때 새로 쓴다).

    왜 시작에 쓰나 — 예전엔 끝날 때만 썼다. 실측: 1,600만 행 조회가 서버를 죽였는데
    호출이 끝나지 못해 **누가 무엇을 물었는지 아무 기록이 없었다.**
    """
    call_id = str(uuid.uuid4())
    src = _source_vals(call_source(thread_id, caller_kind))
    try:
        with get_conn() as conn:
            conn.execute(
                text("""
                    INSERT INTO mcp_tool_calls
                        (id, tool_name, server, caller_kind, caller_name, user_id,
                         loginid, reference_id, thread_id, result_id, status,
                         duration_ms, result_chars, detail, question,
                         source, site_origin, site_id, site_name, created_at)
                    VALUES (:id,:tn,:sv,:ck,:cn,:uid,:lid,:ref,:tid,NULL,'running',
                            0,0,'',:q,:src,:so,:si,:sn,:ca)
                """),
                {"id": call_id, "tn": tool_name[:128], "sv": server[:32],
                 "ck": caller_kind[:16], "cn": caller_name[:255], "uid": user_id,
                 "lid": loginid[:255], "ref": reference_id, "tid": thread_id,
                 "q": (question or "")[:TOOL_CALL_QUESTION_MAX] or None, **src, "ca": utc_now()},
            )
        return call_id
    except Exception as e:                                        # noqa: BLE001
        print(f"[audit] ⚠️ 툴 시작 기록 실패 tool={tool_name!r}: {e!r}", flush=True)
        return None


def record_tool_call(
    *,
    tool_name: str,
    server: str = "",
    caller_kind: str = "",
    caller_name: str = "",
    user_id: str | None = None,
    loginid: str = "",
    reference_id: str | None = None,
    thread_id: str | None = None,
    result_id: str | None = None,
    status: str = "ok",
    duration_ms: int = 0,
    result_chars: int = 0,
    detail: str = "",
    call_id: str | None = None,
    question: str = "",
) -> None:
    """호출 한 건을 남긴다. **절대 예외를 올리지 않는다.**

    call_id 가 있으면(start_tool_call 이 시작 때 남긴 줄) 그 줄을 결과로 갱신한다.
    없으면(또는 그 줄이 없으면) 새로 쓴다.

    이력이 툴을 죽이면 안 된다 — _guard 의 원칙("하나가 죽어도 나머지는 산다")이
    여기에도 적용된다. 다만 **조용히 죽는 것도 문제**라 실패는 로그로 남긴다.
    감사가 안 쌓이고 있는데 아무도 모르는 상태를 만들지 않기 위해서다.
    """
    try:
        with get_conn() as conn:
            if call_id:
                n = conn.execute(
                    text("""
                        UPDATE mcp_tool_calls
                           SET result_id = :rid, status = :st, duration_ms = :dur,
                               result_chars = :rc, detail = :dt,
                               user_id = COALESCE(user_id, :uid),
                               loginid = CASE WHEN loginid = '' THEN :lid ELSE loginid END
                         WHERE id = :id
                    """),
                    {"id": call_id, "rid": result_id, "st": status[:16], "dur": int(duration_ms),
                     "rc": int(result_chars), "dt": (detail or "")[:500], "uid": user_id,
                     "lid": loginid[:255]},
                ).rowcount or 0
                if n:
                    return
        src = _source_vals(call_source(thread_id, caller_kind))
        with get_conn() as conn:
            conn.execute(
                text("""
                    INSERT INTO mcp_tool_calls
                        (id, tool_name, server, caller_kind, caller_name, user_id,
                         loginid, reference_id, thread_id, result_id, status,
                         duration_ms, result_chars, detail, question,
                         source, site_origin, site_id, site_name, created_at)
                    VALUES (:id,:tn,:sv,:ck,:cn,:uid,:lid,:ref,:tid,:rid,:st,
                            :dur,:rc,:dt,:q,:src,:so,:si,:sn,:ca)
                """),
                {"id": call_id or str(uuid.uuid4()), "tn": tool_name[:128], "sv": server[:32],
                 "ck": caller_kind[:16], "cn": caller_name[:255], "uid": user_id,
                 "lid": loginid[:255], "ref": reference_id, "tid": thread_id,
                 "rid": result_id, "st": status[:16], "dur": int(duration_ms),
                 "rc": int(result_chars), "dt": (detail or "")[:500],
                 "q": (question or "")[:TOOL_CALL_QUESTION_MAX] or None, **src,
                 "ca": utc_now()},
            )
    except Exception as e:                                        # noqa: BLE001
        print(f"[audit] ⚠️ 툴 이력 기록 실패 tool={tool_name!r}: {e!r}", flush=True)


def list_tool_calls(
    *,
    loginid: str = "",
    tool_name: str = "",
    since: str = "",
    limit: int = 200,
) -> list[dict[str, Any]]:
    """이력 조회 — 운영에서 셸 없이 확인할 수 있게 하는 것이 목적이다.

    내부 호출은 기록 시점에 loginid 를 비워 둔다(툴마다 SELECT 를 하나씩 더 때리지
    않으려고). 대신 thread_id 를 남겨 뒀으므로 **여기서 join 해 채운다** —
    외부 호출은 caller_name 이 곧 loginid 라 그대로 쓰인다.
    """
    resolved = "COALESCE(NULLIF(c.loginid, ''), t.loginid, '')"
    clauses, params = [], {"lim": max(1, min(int(limit), 1000))}
    if loginid:
        clauses.append(f"{resolved} = :lid")
        params["lid"] = loginid
    if tool_name:
        clauses.append("c.tool_name = :tn")
        params["tn"] = tool_name
    if since:
        clauses.append("c.created_at >= :since")
        params["since"] = since
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_conn() as conn:
        rows = conn.execute(
            text(f"""
                SELECT c.*, {resolved} AS resolved_loginid
                  FROM mcp_tool_calls c
                  LEFT JOIN chat_threads t ON t.id = c.thread_id
                  {where}
                 ORDER BY c.created_at DESC
                 LIMIT :lim
            """),
            params,
        ).fetchall()
    return [row._asdict() for row in rows]


# ── 개인 스킬 ─────────────────────────────────────────────────────────────────
#
# ⚠️ **모든 함수가 user_id 를 받고 그걸로 거른다.** id 만으로 찾는 함수를 만들지 않는다 —
#    "이 id 가 누구 것인가" 를 부르는 쪽이 따로 확인하게 두면 언젠가 한 곳에서 빠진다.
#    게이트웨이 툴은 user_id 를 세션 계보(qai_utils/hermes_lineage)로, app_server 는
#    로그인 세션으로 정한다. **LLM 이 넣은 값으로 정하지 않는다.**

PERSONAL_SKILL_NAME_MAX = 64
PERSONAL_SKILL_DESC_MAX = 300
# 본문은 스킬을 쓸 때마다 통째로 에이전트 컨텍스트에 실린다 — 무제한으로 두지 않는다.
# 20,000 은 짧은 절차 메모 기준이라 코드 블록이 든 스킬(FB-MTS 2만2천 자)이 걸려 40,000 으로 올렸다.
# 운영에서 바꾸려면 env QAI_PERSONAL_SKILL_BODY_MAX.
PERSONAL_SKILL_BODY_MAX = max(1000, int(os.environ.get("QAI_PERSONAL_SKILL_BODY_MAX", "40000") or "40000"))
PERSONAL_SKILL_LIMIT = 50          # 사용자당 개수 — 목록이 매 대화 첫 턴에 실린다
PERSONAL_SKILL_FOLDER_MAX = 30     # 폴더 이름 한 마디 길이. "계측/공정능력" 처럼 두 단계까지


class SkillValidationError(ValueError):
    """사용자/모델에게 그대로 보여 줄 수 있는 검증 실패(한국어 메시지)."""


def _skill_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(5)}"


def validate_skill_fields(name: Any, description: Any, body: Any) -> tuple[str, str, str]:
    """이름·설명·본문을 다듬고 검사한다. 문제가 있으면 SkillValidationError."""
    name = " ".join(str(name or "").split())
    description = " ".join(str(description or "").split())
    body = str(body or "").replace("\r\n", "\n").strip()
    if not name:
        raise SkillValidationError("스킬 이름이 비었습니다.")
    if len(name) > PERSONAL_SKILL_NAME_MAX:
        raise SkillValidationError(f"스킬 이름은 {PERSONAL_SKILL_NAME_MAX}자 이하여야 합니다(지금 {len(name)}자).")
    if not description:
        raise SkillValidationError("설명이 비었습니다 — 언제 쓰는 스킬인지 한 줄로 적어 주세요.")
    if len(description) > PERSONAL_SKILL_DESC_MAX:
        raise SkillValidationError(f"설명은 {PERSONAL_SKILL_DESC_MAX}자 이하여야 합니다(지금 {len(description)}자).")
    if not body:
        raise SkillValidationError("본문(절차)이 비었습니다.")
    if len(body) > PERSONAL_SKILL_BODY_MAX:
        raise SkillValidationError(f"본문은 {PERSONAL_SKILL_BODY_MAX:,}자 이하여야 합니다(지금 {len(body):,}자).")
    return name, description, body


def validate_folder(folder: Any) -> str:
    """스킬북 화면의 폴더 — 정리용 이름일 뿐 경로가 아니다. "" 는 폴더 없음.

    공용 스킬 폴더와 같게 두 단계까지("계측/공정능력"). 앞뒤 공백·빈 마디는 지운다.
    """
    parts = [" ".join(p.split()) for p in str(folder or "").replace("\\", "/").split("/")]
    parts = [p for p in parts if p]
    if len(parts) > 2:
        raise SkillValidationError("폴더는 두 단계까지 만들 수 있습니다(예: 계측/공정능력).")
    for part in parts:
        if len(part) > PERSONAL_SKILL_FOLDER_MAX:
            raise SkillValidationError(f"폴더 이름은 {PERSONAL_SKILL_FOLDER_MAX}자 이하여야 합니다: {part}")
    return "/".join(parts)


def skill_usable(skill: dict[str, Any], site: str) -> bool:
    """이 개인 스킬을 지금 있는 곳(site — 위젯이 뜬 사이트 주소, 웹이면 '')에서 쓸 수 있나."""
    from qai_utils.embed import same_site
    return not skill.get("site_only") or same_site(skill.get("site_origin") or "", site)


def _with_site_name(skill: dict[str, Any]) -> dict[str, Any]:
    """보일 사이트 이름을 붙인다. 저장하지 않고 그때그때 찾는다 — 목록(embed_sites.yaml)에서 이름을
    나중에 넣거나 바꿔도 예전 스킬에 바로 보인다."""
    from qai_utils.embed import site_label
    return {**skill, "site_name": site_label(skill["site_origin"])}


def list_personal_skills(user_id: str) -> list[dict[str, Any]]:
    """본인 스킬 목록 — 본문은 싣지 않는다(목록은 가볍게, 본문은 열 때만)."""
    with get_conn() as conn:
        rows = conn.execute(
            text("""
                SELECT id, name, description, folder, source_shared_id,
                       site_origin, site_only, created_at, updated_at
                  FROM personal_skills
                 WHERE user_id = :uid
                 ORDER BY updated_at DESC
            """),
            {"uid": user_id},
        ).fetchall()
    return [_with_site_name(row._asdict()) for row in rows]


def get_personal_skill(user_id: str, key: str) -> dict[str, Any] | None:
    """id 또는 이름으로 **본인** 스킬 하나. 남의 것이면 없는 것과 같다(None)."""
    key = str(key or "").strip()
    if not user_id or not key:
        return None
    with get_conn() as conn:
        row = conn.execute(
            text("""
                SELECT id, name, description, body, folder, source_thread_id, source_shared_id,
                       site_origin, site_only, created_at, updated_at
                  FROM personal_skills
                 WHERE user_id = :uid AND (id = :key OR name = :key)
                 ORDER BY (id = :key) DESC
                 LIMIT 1
            """),
            {"uid": user_id, "key": key},
        ).fetchone()
    return _with_site_name(row._asdict()) if row else None


def check_reserved_name(name: str) -> None:
    """개인 스킬이 쓰면 안 되는 이름이면 SkillValidationError — 공용 스킬 이름·입력창 명령과 같거나
    '/' 로 시작하면 `/이름` 이 무엇을 가리키는지 모호해진다(qai_utils/slash_skills.py)."""
    if name.startswith("/"):
        raise SkillValidationError("스킬 이름은 '/' 로 시작할 수 없습니다.")
    try:
        from qai_utils.slash_skills import command_names, reserved_names
        reserved = reserved_names()
        is_cmd = name in command_names()
    except Exception:                                             # noqa: BLE001
        return                                # 목록을 못 읽으면 막지 않는다(저장이 우선)
    if name.casefold() in reserved:
        what = "입력창 명령" if is_cmd else "공용 스킬"
        raise SkillValidationError(f"'{name}' 은(는) {what} 이름과 같아 쓸 수 없습니다. 다른 이름을 써 주세요.")


def _name_taken(conn, user_id: str, name: str, *, except_id: str | None = None) -> bool:
    row = conn.execute(
        text("SELECT id FROM personal_skills WHERE user_id = :uid AND name = :name"),
        {"uid": user_id, "name": name},
    ).fetchone()
    return row is not None and row.id != except_id


def create_personal_skill(
    user_id: str,
    *,
    name: str,
    description: str,
    body: str,
    loginid: str = "",
    source_thread_id: str | None = None,
    folder: str = "",
    source_shared_id: str | None = None,
    site_origin: str = "",
    site_only: bool = False,
) -> dict[str, Any]:
    name, description, body = validate_skill_fields(name, description, body)
    check_reserved_name(name)
    folder = validate_folder(folder)
    skill_id = _skill_id("sk")
    now = utc_now()
    with get_conn() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) AS cnt FROM personal_skills WHERE user_id = :uid"),
            {"uid": user_id},
        ).fetchone().cnt
        if cnt >= PERSONAL_SKILL_LIMIT:
            raise SkillValidationError(
                f"개인 스킬은 {PERSONAL_SKILL_LIMIT}개까지 만들 수 있습니다. 스킬북에서 안 쓰는 것을 지워 주세요.")
        if _name_taken(conn, user_id, name):
            raise SkillValidationError(f"'{name}' 이름의 스킬이 이미 있습니다. 다른 이름을 쓰거나 기존 스킬을 수정해 주세요.")
        conn.execute(
            text("""
                INSERT INTO personal_skills
                    (id, user_id, loginid, name, description, body, folder, source_thread_id,
                     source_shared_id, site_origin, site_only, created_at, updated_at)
                VALUES (:id, :uid, :lid, :name, :desc, :body, :folder, :tid, :ssid, :so, :only, :ca, :ua)
            """),
            {"id": skill_id, "uid": user_id, "lid": loginid or "", "name": name,
             "desc": description, "body": body, "folder": folder, "tid": source_thread_id,
             "ssid": source_shared_id, "so": site_origin,
             # 사이트를 모르면 전용으로 두지 않는다 — 어디서도 못 쓰는 스킬이 된다.
             "only": 1 if site_only and site_origin else 0, "ca": now, "ua": now},
        )
    return get_personal_skill(user_id, skill_id)


def set_skill_site_only(user_id: str, skill_id: str, site_only: bool) -> dict[str, Any] | None:
    """적용 범위 변경 — 만든 사이트 전용(True) / 전체(False). 없거나 남의 것이면 None."""
    skill = get_personal_skill(user_id, skill_id)
    if skill is None or skill["id"] != skill_id:
        return None
    if site_only and not skill["site_origin"]:
        raise SkillValidationError("위젯에서 만든 스킬만 그 사이트 전용으로 변경할 수 있습니다.")
    with get_conn() as conn:
        conn.execute(
            text("UPDATE personal_skills SET site_only = :v WHERE id = :sid AND user_id = :uid"),
            {"v": 1 if site_only else 0, "sid": skill_id, "uid": user_id},
        )
    return get_personal_skill(user_id, skill_id)


def update_personal_skill(
    user_id: str,
    skill_id: str,
    *,
    name: str,
    description: str,
    body: str,
    folder: str | None = None,
) -> dict[str, Any] | None:
    """본인 스킬을 고친다. 없거나 남의 것이면 None. folder 가 None 이면 폴더는 그대로 둔다."""
    name, description, body = validate_skill_fields(name, description, body)
    folder = None if folder is None else validate_folder(folder)
    with get_conn() as conn:
        owned = conn.execute(
            text("SELECT id, name FROM personal_skills WHERE id = :sid AND user_id = :uid"),
            {"sid": skill_id, "uid": user_id},
        ).fetchone()
        if owned is None:
            return None
        if name != owned.name:
            check_reserved_name(name)
        if _name_taken(conn, user_id, name, except_id=skill_id):
            raise SkillValidationError(f"'{name}' 이름의 스킬이 이미 있습니다.")
        conn.execute(
            text("""
                UPDATE personal_skills
                   SET name = :name, description = :desc, body = :body,
                       folder = COALESCE(:folder, folder), updated_at = :ua
                 WHERE id = :sid AND user_id = :uid
            """),
            {"name": name, "desc": description, "body": body, "folder": folder,
             "ua": utc_now(), "sid": skill_id, "uid": user_id},
        )
    return get_personal_skill(user_id, skill_id)


def delete_personal_skill(user_id: str, skill_id: str) -> bool:
    with get_conn() as conn:
        res = conn.execute(
            text("DELETE FROM personal_skills WHERE id = :sid AND user_id = :uid"),
            {"sid": skill_id, "uid": user_id},
        )
    return (res.rowcount or 0) > 0


def create_skill_draft(
    user_id: str,
    *,
    name: str,
    description: str,
    body: str,
    thread_id: str | None = None,
    skill_id: str | None = None,
    site_origin: str = "",
) -> dict[str, Any]:
    """대화 중 제안된 초안을 대기로 둔다. 저장은 사용자가 카드에서 한다.

    skill_id 를 주면 기존 스킬 수정 제안이다 — **본인 것인지 여기서 확인한다.**
    """
    name, description, body = validate_skill_fields(name, description, body)
    if skill_id:
        current = get_personal_skill(user_id, skill_id)
        if current is None:
            raise SkillValidationError(f"수정할 스킬을 찾지 못했습니다: {skill_id}")
        if name != current["name"]:
            check_reserved_name(name)
    else:
        check_reserved_name(name)
    draft_id = _skill_id("skd")
    with get_conn() as conn:
        conn.execute(
            text("""
                INSERT INTO personal_skill_drafts
                    (id, user_id, thread_id, skill_id, name, description, body, status,
                     site_origin, created_at)
                VALUES (:id, :uid, :tid, :sid, :name, :desc, :body, 'pending', :so, :ca)
            """),
            {"id": draft_id, "uid": user_id, "tid": thread_id, "sid": skill_id or None,
             "name": name, "desc": description, "body": body,
             "so": site_origin, "ca": utc_now()},
        )
    return get_skill_draft(user_id, draft_id)


def get_skill_draft(user_id: str, draft_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            text("""
                SELECT id, thread_id, skill_id, name, description, body, status,
                       saved_skill_id, site_origin, created_at, decided_at
                  FROM personal_skill_drafts
                 WHERE id = :did AND user_id = :uid
            """),
            {"did": draft_id, "uid": user_id},
        ).fetchone()
    return row._asdict() if row else None


def decide_skill_draft(
    user_id: str,
    draft_id: str,
    *,
    save: bool,
    loginid: str = "",
    name: str | None = None,
    description: str | None = None,
    body: str | None = None,
    site_only: bool = False,
) -> dict[str, Any] | None:
    """[저장]/[취소]. 저장이면 personal_skills 에 만들거나(새 스킬) 고친다(수정 제안).

    카드에서 사용자가 고친 값(name/description/body)이 오면 그걸로 저장한다.
    site_only 는 새 스킬에만 쓴다 — 어느 사이트인지는 초안에 적어 둔 값이다(화면 값을 안 믿는다).
    이미 결정된 초안은 다시 결정하지 않는다(두 번 눌러 두 개가 생기지 않게).
    반환: {"draft": ..., "skill": ...} — 없거나 남의 것이면 None.
    """
    draft = get_skill_draft(user_id, draft_id)
    if draft is None:
        return None
    if draft["status"] != "pending":
        skill = get_personal_skill(user_id, draft["saved_skill_id"]) if draft["saved_skill_id"] else None
        return {"draft": draft, "skill": skill, "already": True}

    # 먼저 선점한다 — 두 번 눌러 동시에 와도 하나만 'saving' 으로 바꾼다(나머지는 이미 결정됨).
    with get_conn() as conn:
        claimed = conn.execute(
            text("""
                UPDATE personal_skill_drafts SET status = 'saving'
                 WHERE id = :did AND user_id = :uid AND status = 'pending'
            """),
            {"did": draft_id, "uid": user_id},
        ).rowcount
    if not claimed:
        draft = get_skill_draft(user_id, draft_id)
        skill = get_personal_skill(user_id, draft["saved_skill_id"]) if draft and draft["saved_skill_id"] else None
        return {"draft": draft, "skill": skill, "already": True}

    skill = None
    try:
        if save:
            n = draft["name"] if name is None else name
            d = draft["description"] if description is None else description
            b = draft["body"] if body is None else body
            if draft["skill_id"]:
                skill = update_personal_skill(user_id, draft["skill_id"], name=n, description=d, body=b)
                if skill is None:
                    raise SkillValidationError("수정할 스킬이 그사이 지워졌습니다.")
            else:
                skill = create_personal_skill(user_id, name=n, description=d, body=b,
                                              loginid=loginid, source_thread_id=draft["thread_id"],
                                              site_origin=draft["site_origin"], site_only=site_only)
    except Exception:
        # 이름 중복 등 — 대기로 되돌려 사용자가 고쳐서 다시 누를 수 있게.
        with get_conn() as conn:
            conn.execute(
                text("UPDATE personal_skill_drafts SET status = 'pending' "
                     "WHERE id = :did AND user_id = :uid AND status = 'saving'"),
                {"did": draft_id, "uid": user_id},
            )
        raise
    with get_conn() as conn:
        conn.execute(
            text("""
                UPDATE personal_skill_drafts
                   SET status = :st, saved_skill_id = :ssid, decided_at = :da
                 WHERE id = :did AND user_id = :uid AND status = 'saving'
            """),
            {"st": "saved" if save else "discarded", "ssid": (skill or {}).get("id"),
             "da": utc_now(), "did": draft_id, "uid": user_id},
        )
    return {"draft": get_skill_draft(user_id, draft_id), "skill": skill, "already": False}


# ── 개인 스킬 폴더 ───────────────────────────────────────────────────────────
#
# 폴더는 스킬북 화면 정리용 이름이다(에이전트가 스킬을 찾는 데는 안 쓰인다). 두 단계까지
# ("계측/공정능력"). 스킬의 folder 칸이 곧 소속이고, personal_skill_folders 는 빈 폴더를
# 남겨 두기 위한 표다.

PERSONAL_SKILL_FOLDER_LIMIT = 100


def _parents(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


def list_skill_folders(user_id: str) -> list[str]:
    """본인 폴더 전부(빈 폴더 포함, 상위 폴더 포함) — 경로 순."""
    with get_conn() as conn:
        rows = conn.execute(
            text("SELECT path FROM personal_skill_folders WHERE user_id = :uid"), {"uid": user_id},
        ).fetchall()
        used = conn.execute(
            text("SELECT DISTINCT folder FROM personal_skills WHERE user_id = :uid AND folder <> ''"),
            {"uid": user_id},
        ).fetchall()
    out: set[str] = set()
    for path in [r.path for r in rows] + [r.folder for r in used]:
        out.update(_parents(path))
    return sorted(out)


def create_skill_folder(user_id: str, path: str) -> str:
    path = validate_folder(path)
    if not path:
        raise SkillValidationError("폴더 이름이 비었습니다.")
    existing = list_skill_folders(user_id)
    if path in existing:
        raise SkillValidationError(f"'{path}' 폴더가 이미 있습니다.")
    if len(existing) >= PERSONAL_SKILL_FOLDER_LIMIT:
        raise SkillValidationError(f"폴더는 {PERSONAL_SKILL_FOLDER_LIMIT}개까지 만들 수 있습니다.")
    with get_conn() as conn:
        conn.execute(
            text("INSERT INTO personal_skill_folders (user_id, path, created_at) VALUES (:uid, :p, :ca)"),
            {"uid": user_id, "p": path, "ca": utc_now()},
        )
    return path


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def rename_skill_folder(user_id: str, old: str, new: str) -> str:
    """이름 바꾸기 = 옮기기. 하위 폴더와 그 안의 스킬도 함께 간다."""
    old, new = validate_folder(old), validate_folder(new)
    if not old or not new:
        raise SkillValidationError("폴더 이름이 비었습니다.")
    if old == new:
        return new
    folders = list_skill_folders(user_id)
    if old not in folders:
        raise SkillValidationError(f"'{old}' 폴더를 찾지 못했습니다.")
    if new in folders:
        raise SkillValidationError(f"'{new}' 폴더가 이미 있습니다.")
    if _under(new, old):
        raise SkillValidationError("폴더를 자기 안으로 옮길 수 없습니다.")
    moved = [f for f in folders if _under(f, old)]
    remap = {f: new + f[len(old):] for f in moved}
    if any(len(v.split("/")) > 2 for v in remap.values()):
        raise SkillValidationError("하위 폴더가 있는 폴더는 다른 폴더 안으로 넣을 수 없습니다(두 단계까지).")
    with get_conn() as conn:
        for src, dst in remap.items():
            conn.execute(
                text("UPDATE personal_skills SET folder = :dst WHERE user_id = :uid AND folder = :src"),
                {"dst": dst, "uid": user_id, "src": src},
            )
            conn.execute(
                text("DELETE FROM personal_skill_folders WHERE user_id = :uid AND path = :src"),
                {"uid": user_id, "src": src},
            )
            conn.execute(
                text("INSERT INTO personal_skill_folders (user_id, path, created_at) VALUES (:uid, :p, :ca)"),
                {"uid": user_id, "p": dst, "ca": utc_now()},
            )
    return new


def delete_skill_folder(user_id: str, path: str) -> int:
    """폴더를 지운다. 안의 스킬(하위 폴더 것까지)은 **지우지 않고** 위 폴더로 옮긴다.

    반환: 옮긴 스킬 수.
    """
    path = validate_folder(path)
    if not path:
        raise SkillValidationError("폴더 이름이 비었습니다.")
    parent = "/".join(path.split("/")[:-1])
    folders = [f for f in list_skill_folders(user_id) if _under(f, path)]
    moved = 0
    with get_conn() as conn:
        for f in folders:
            moved += conn.execute(
                text("UPDATE personal_skills SET folder = :parent WHERE user_id = :uid AND folder = :f"),
                {"parent": parent, "uid": user_id, "f": f},
            ).rowcount or 0
            conn.execute(
                text("DELETE FROM personal_skill_folders WHERE user_id = :uid AND path = :f"),
                {"uid": user_id, "f": f},
            )
    return moved


def move_personal_skill(user_id: str, skill_id: str, folder: str) -> dict[str, Any] | None:
    """스킬 하나를 폴더로 옮긴다(끌어다 놓기). 없거나 남의 것이면 None. "" = 분류 없음."""
    folder = validate_folder(folder)
    with get_conn() as conn:
        res = conn.execute(
            text("UPDATE personal_skills SET folder = :f WHERE id = :sid AND user_id = :uid"),
            {"f": folder, "sid": skill_id, "uid": user_id},
        )
    if not (res.rowcount or 0):
        return None
    return get_personal_skill(user_id, skill_id)


# ── 스킬 공유 ───────────────────────────────────────────────────────────────
#
# 공유본은 **사본**이다(shared_skills). 고치기·지우기는 공유한 사람만, 가져오기·좋아요는
# 공유한 사람 말고 누구나. 남의 공유본을 고치는 길은 없다 — 가져가서 내 사본을 고친다.

SHARED_SORTS = {
    "likes": "likes DESC, s.updated_at DESC",
    "recent": "s.updated_at DESC",
    "imports": "s.import_count DESC, s.updated_at DESC",
}


def list_shared_skills(viewer_id: str, *, sort: str = "likes") -> list[dict[str, Any]]:
    """공유 탭 목록 — 본문은 싣지 않는다. 좋아요 수·내가 눌렀는지·내 것인지를 붙인다."""
    order = SHARED_SORTS.get(sort, SHARED_SORTS["likes"])
    with get_conn() as conn:
        rows = conn.execute(
            text(f"""
                SELECT s.id, s.name, s.description, s.author_name, s.author_dept,
                       s.author_is_nickname,
                       s.import_count, s.created_at, s.updated_at, s.owner_user_id,
                       s.source_skill_id,
                       (SELECT COUNT(*) FROM shared_skill_likes l WHERE l.shared_id = s.id) AS likes,
                       (SELECT COUNT(*) FROM shared_skill_likes l
                         WHERE l.shared_id = s.id AND l.user_id = :uid) AS liked
                  FROM shared_skills s
                 ORDER BY {order}
            """),
            {"uid": viewer_id},
        ).fetchall()
    copies = _my_copies(viewer_id)
    return [_attach_copy(_shared_view(r._asdict(), viewer_id), copies) for r in rows]


def _my_copies(user_id: str, shared_id: str | None = None) -> dict[str, dict[str, Any]]:
    """{공유본 id: 내 사본} — 가져온 사본 중 가장 최근에 고친 것 하나씩.
    사본은 이름을 바꾸거나 내용을 고쳐도 source_shared_id 로 알아본다."""
    sql = """
        SELECT id, name, source_shared_id, updated_at,
               COALESCE(source_synced_at, created_at) AS synced_at
          FROM personal_skills
         WHERE user_id = :uid AND source_shared_id IS NOT NULL
    """
    params: dict[str, Any] = {"uid": user_id}
    if shared_id:
        sql += " AND source_shared_id = :ssid"
        params["ssid"] = shared_id
    out: dict[str, dict[str, Any]] = {}
    with get_conn() as conn:
        for r in conn.execute(text(sql + " ORDER BY updated_at DESC"), params).fetchall():
            out.setdefault(r.source_shared_id, {"id": r.id, "name": r.name, "synced_at": r.synced_at})
    return out


def _attach_copy(view: dict[str, Any], copies: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """my_copy = {id, name, outdated} 또는 None. outdated — 사본을 만든(업데이트한) 뒤에
    공유자가 공유본을 업데이트했다."""
    c = copies.get(view.get("id"))
    view["my_copy"] = None if c is None else {
        "id": c["id"], "name": c["name"],
        "outdated": str(view.get("updated_at") or "") > str(c["synced_at"] or ""),
    }
    return view


def _shared_view(row: dict[str, Any], viewer_id: str) -> dict[str, Any]:
    """밖으로 내보낼 모양 — owner_user_id 는 빼고 '내 것인가' 만 남긴다."""
    owner = row.pop("owner_user_id", None)
    row.pop("owner_loginid", None)           # 추적용 — 화면·API 로는 절대 내보내지 않는다
    row["mine"] = owner == viewer_id
    row["author_is_nickname"] = bool(row.get("author_is_nickname"))
    if "likes" in row:
        row["likes"] = int(row["likes"] or 0)
        row["liked"] = bool(row.get("liked"))
    if not row["mine"]:
        row.pop("source_skill_id", None)     # 남의 개인 스킬 id 는 보일 이유가 없다
    return row


def get_shared_skill(viewer_id: str, shared_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            text("""
                SELECT s.*,
                       (SELECT COUNT(*) FROM shared_skill_likes l WHERE l.shared_id = s.id) AS likes,
                       (SELECT COUNT(*) FROM shared_skill_likes l
                         WHERE l.shared_id = s.id AND l.user_id = :uid) AS liked
                  FROM shared_skills s WHERE s.id = :sid
            """),
            {"sid": shared_id, "uid": viewer_id},
        ).fetchone()
    if not row:
        return None
    return _attach_copy(_shared_view(row._asdict(), viewer_id), _my_copies(viewer_id, shared_id))


def my_shares(user_id: str) -> dict[str, str]:
    """{내 개인 스킬 id: 공유본 id} — 내 스킬 화면의 '공유됨' 표시와 공유 대상 고르기용."""
    with get_conn() as conn:
        rows = conn.execute(
            text("SELECT id, source_skill_id FROM shared_skills WHERE owner_user_id = :uid"),
            {"uid": user_id},
        ).fetchall()
    return {r.source_skill_id: r.id for r in rows if r.source_skill_id}


SKILL_NICKNAME_MIN, SKILL_NICKNAME_MAX = 2, 20


def get_skill_nickname(user_id: str) -> str:
    with get_conn() as conn:
        row = conn.execute(text("SELECT nickname FROM skill_nicknames WHERE user_id = :uid"),
                           {"uid": user_id}).fetchone()
    return row.nickname if row else ""


def set_skill_nickname(user_id: str, nickname: str) -> str:
    """닉네임을 정하거나 바꾼다. 남이 쓰는 닉네임이면 SkillValidationError.

    바꾸면 내가 닉네임으로 올린 공유본의 작성자 표시도 함께 바뀐다(한 사람이 여러
    닉네임으로 보이지 않게).
    """
    nickname = " ".join(str(nickname or "").split())
    if not (SKILL_NICKNAME_MIN <= len(nickname) <= SKILL_NICKNAME_MAX):
        raise SkillValidationError(f"닉네임은 {SKILL_NICKNAME_MIN}~{SKILL_NICKNAME_MAX}자로 적어 주세요.")
    with get_conn() as conn:
        other = conn.execute(
            text("SELECT user_id FROM skill_nicknames WHERE nickname = :n AND user_id <> :uid"),
            {"n": nickname, "uid": user_id},
        ).fetchone()
        if other is not None:
            raise SkillValidationError(f"'{nickname}' 은(는) 다른 사람이 쓰고 있습니다.")
        mine = conn.execute(text("SELECT nickname FROM skill_nicknames WHERE user_id = :uid"),
                            {"uid": user_id}).fetchone()
        if mine is None:
            conn.execute(
                text("INSERT INTO skill_nicknames (user_id, nickname, updated_at) VALUES (:uid, :n, :ua)"),
                {"uid": user_id, "n": nickname, "ua": utc_now()},
            )
        elif mine.nickname != nickname:
            conn.execute(text("UPDATE skill_nicknames SET nickname = :n, updated_at = :ua WHERE user_id = :uid"),
                         {"n": nickname, "ua": utc_now(), "uid": user_id})
            conn.execute(
                text("UPDATE shared_skills SET author_name = :n "
                     "WHERE owner_user_id = :uid AND author_is_nickname = 1"),
                {"n": nickname, "uid": user_id},
            )
    return nickname


def share_personal_skill(user_id: str, skill_id: str, *, author_name: str = "",
                         author_dept: str = "", loginid: str = "",
                         nickname: str | None = None) -> dict[str, Any]:
    """내 스킬의 **지금 내용**을 공유본으로 올린다. 이미 공유했으면 SkillValidationError.

    nickname 을 주면 실명 대신 그 닉네임으로 보인다(계정당 하나 — set_skill_nickname).
    어느 쪽이든 owner_user_id·owner_loginid 는 남는다(추적용, 밖으로 안 나간다).
    """
    use_nick = nickname is not None
    if use_nick:
        author_name, author_dept = set_skill_nickname(user_id, nickname), ""
    skill = get_personal_skill(user_id, skill_id)
    if skill is None or skill["id"] != skill_id:
        raise SkillValidationError("공유할 스킬을 찾지 못했습니다.")
    if skill.get("source_shared_id"):
        # 남이 공유한 걸 가져온 사본을 내 이름으로 다시 올리면 원작자가 지워진다.
        raise SkillValidationError("공유에서 가져온 스킬은 다시 공유할 수 없습니다(원본 공유를 이용하세요).")
    if skill_id in my_shares(user_id):
        raise SkillValidationError("이미 공유한 스킬입니다. 공유 탭에서 '공유본 업데이트' 를 쓰세요.")
    shared_id = _skill_id("ss")
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            text("""
                INSERT INTO shared_skills
                    (id, owner_user_id, source_skill_id, name, description, body,
                     author_name, author_dept, author_is_nickname, owner_loginid,
                     import_count, created_at, updated_at)
                VALUES (:id, :uid, :src, :name, :desc, :body, :an, :ad, :nick, :lid, 0, :ca, :ua)
            """),
            {"id": shared_id, "uid": user_id, "src": skill_id, "name": skill["name"],
             "desc": skill["description"], "body": skill["body"], "an": author_name[:255],
             "ad": author_dept[:255], "nick": 1 if use_nick else 0, "lid": (loginid or "")[:255],
             "ca": now, "ua": now},
        )
    return get_shared_skill(user_id, shared_id)


def refresh_shared_skill(user_id: str, shared_id: str) -> dict[str, Any] | None:
    """공유본을 원본(내 스킬)의 지금 내용으로 바꾼다. 내 공유본이 아니면 None."""
    cur = get_shared_skill(user_id, shared_id)
    if cur is None or not cur["mine"]:
        return None
    skill = get_personal_skill(user_id, cur.get("source_skill_id") or "")
    if skill is None:
        raise SkillValidationError("원본 스킬이 지워져 업데이트할 수 없습니다. 공유를 취소하고 다시 공유하세요.")
    with get_conn() as conn:
        conn.execute(
            text("""
                UPDATE shared_skills SET name = :name, description = :desc, body = :body, updated_at = :ua
                 WHERE id = :sid AND owner_user_id = :uid
            """),
            {"name": skill["name"], "desc": skill["description"], "body": skill["body"],
             "ua": utc_now(), "sid": shared_id, "uid": user_id},
        )
    return get_shared_skill(user_id, shared_id)


def unshare_skill(user_id: str, shared_id: str) -> bool:
    """공유 취소 — 내 공유본만. 이미 가져간 사람의 사본은 그대로 남는다."""
    with get_conn() as conn:
        n = conn.execute(
            text("DELETE FROM shared_skills WHERE id = :sid AND owner_user_id = :uid"),
            {"sid": shared_id, "uid": user_id},
        ).rowcount or 0
        if n:
            conn.execute(text("DELETE FROM shared_skill_likes WHERE shared_id = :sid"), {"sid": shared_id})
    return n > 0


def import_shared_skill(user_id: str, shared_id: str, *, loginid: str = "",
                        as_copy: bool = False) -> dict[str, Any] | None:
    """공유본을 내 스킬로 **복사**한다. 이름이 겹치면 '(작성자)' 를 붙인다. 없으면 None.

    이미 가져온 사본이 있으면(이름을 바꿨거나 고쳤어도 — source_shared_id 로 안다) 막는다.
    그때는 [최신 내용으로 업데이트](sync_imported_skill)를 쓰거나, 고친 버전을 남겨 두고
    원본도 따로 갖고 싶으면 as_copy=True 로 사본을 하나 더 받는다.
    다운로드 수는 **사람당 한 번만** 오른다(shared_skill_imports).
    """
    shared = get_shared_skill(user_id, shared_id)
    if shared is None:
        return None
    if shared["mine"]:
        raise SkillValidationError("내가 공유한 스킬은 이미 내 스킬에 있습니다.")
    if shared.get("my_copy") and not as_copy:
        raise SkillValidationError(
            f"이미 가져온 스킬입니다(내 스킬의 '{shared['my_copy']['name']}'). "
            "최신 내용으로 업데이트하거나 사본을 하나 더 받으세요.")
    taken = {s["name"] for s in list_personal_skills(user_id)}
    try:                                       # 공용 스킬·명령 이름도 피한다(check_reserved_name)
        from qai_utils.slash_skills import reserved_names
        _reserved = reserved_names()
    except Exception:                                             # noqa: BLE001
        _reserved = set()
    taken_cf = {n.casefold() for n in taken} | set(_reserved)
    base = shared["name"]
    name = base
    if name.casefold() in taken_cf:
        tag = shared.get("author_name") or "가져옴"
        name = f"{base} ({tag})"[:PERSONAL_SKILL_NAME_MAX]
        n = 2
        while name.casefold() in taken_cf:
            suffix = f" ({tag} {n})"
            name = base[:PERSONAL_SKILL_NAME_MAX - len(suffix)] + suffix
            n += 1
    skill = create_personal_skill(user_id, name=name, description=shared["description"],
                                  body=shared["body"], loginid=loginid, source_shared_id=shared_id)
    with get_conn() as conn:
        conn.execute(text("UPDATE personal_skills SET source_synced_at = :sa WHERE id = :sid AND user_id = :uid"),
                     {"sa": shared["updated_at"], "sid": skill["id"], "uid": user_id})
        counted = conn.execute(
            text("SELECT 1 FROM shared_skill_imports WHERE shared_id = :sid AND user_id = :uid"),
            {"sid": shared_id, "uid": user_id},
        ).fetchone()
        # 이 기능 전에 가져간 사람은 기록이 없다 — 그때 이미 셌으므로(사본이 있었다) 다시 안 센다.
        if counted is None:
            conn.execute(
                text("INSERT INTO shared_skill_imports (shared_id, user_id, created_at) VALUES (:sid, :uid, :ca)"),
                {"sid": shared_id, "uid": user_id, "ca": utc_now()},
            )
            if not shared.get("my_copy"):
                conn.execute(text("UPDATE shared_skills SET import_count = import_count + 1 WHERE id = :sid"),
                             {"sid": shared_id})
    return get_personal_skill(user_id, skill["id"])


def sync_imported_skill(user_id: str, shared_id: str) -> dict[str, Any] | None:
    """가져온 내 사본을 공유본 **최신 내용**으로 바꾼다 — 설명·본문만, 내가 바꾼 이름·폴더는
    그대로 둔다. 내가 고친 내용은 덮어써진다(화면이 먼저 확인을 받는다). 다운로드 수는 그대로.
    공유본이나 사본이 없으면 None."""
    shared = get_shared_skill(user_id, shared_id)
    if shared is None or not shared.get("my_copy"):
        return None
    copy_id = shared["my_copy"]["id"]
    _, description, body = validate_skill_fields(shared["my_copy"]["name"], shared["description"], shared["body"])
    with get_conn() as conn:
        conn.execute(
            text("""
                UPDATE personal_skills
                   SET description = :desc, body = :body, source_synced_at = :sa, updated_at = :ua
                 WHERE id = :cid AND user_id = :uid
            """),
            {"desc": description, "body": body, "sa": shared["updated_at"], "ua": utc_now(),
             "cid": copy_id, "uid": user_id},
        )
    return get_personal_skill(user_id, copy_id)


def toggle_shared_like(user_id: str, shared_id: str) -> dict[str, Any] | None:
    """좋아요 누르기/취소 — 계정당 한 번(PK). 내 공유본에는 못 누른다. 없으면 None."""
    shared = get_shared_skill(user_id, shared_id)
    if shared is None:
        return None
    if shared["mine"]:
        raise SkillValidationError("내가 공유한 스킬에는 좋아요를 누를 수 없습니다.")
    with get_conn() as conn:
        if shared["liked"]:
            conn.execute(text("DELETE FROM shared_skill_likes WHERE shared_id = :sid AND user_id = :uid"),
                         {"sid": shared_id, "uid": user_id})
        else:
            # 두 번 눌러 동시에 와도 PK 가 한 줄만 허용한다 — 중복이면 이미 누른 것이다.
            try:
                conn.execute(
                    text("INSERT INTO shared_skill_likes (shared_id, user_id, created_at) VALUES (:sid, :uid, :ca)"),
                    {"sid": shared_id, "uid": user_id, "ca": utc_now()},
                )
            except Exception as e:                                # noqa: BLE001
                if "uplicate" not in str(e) and "UNIQUE" not in str(e):
                    raise
    after = get_shared_skill(user_id, shared_id)
    return {"liked": after["liked"], "likes": after["likes"]}


def shared_skill_markdown(shared: dict[str, Any]) -> str:
    """관리자가 공용 스킬로 넣을 수 있게 SKILL.md 모양으로 — 머리말 + 본문."""
    def q(v: str) -> str:
        return '"' + str(v or "").replace("\\", "\\\\").replace('"', '\\"') + '"'
    return (
        "---\n"
        f"name: {q(shared['name'])}\n"
        f"description: {q(shared['description'])}\n"
        f"# 스킬북 공유본 {shared['id']} · 작성 {shared.get('author_name') or '-'}"
        f"({shared.get('author_dept') or '-'}) · 좋아요 {shared.get('likes', 0)} · "
        f"가져감 {shared.get('import_count', 0)} · 수정 {shared.get('updated_at', '')}\n"
        "---\n\n"
        f"{shared['body'].rstrip()}\n"
    )
