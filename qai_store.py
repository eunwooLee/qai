from __future__ import annotations

import json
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
            created_at VARCHAR(64) NOT NULL,
            updated_at VARCHAR(64) NOT NULL,
            FOREIGN KEY (message_id) REFERENCES chat_messages(id)
        ) CHARACTER SET utf8mb4
        """,
    ]

    migrations: list[tuple[str, str, str]] = [
        ("message_feedback", "question_id", "VARCHAR(36)"),
        ("app_users", "loginid", "VARCHAR(255)"),
        ("app_users", "sabun", "VARCHAR(255)"),
        ("app_users", "deptname", "VARCHAR(255)"),
        ("user_sessions", "sso_token", "TEXT"),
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
        ("message_feedback", "username", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "loginid", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "sabun", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "deptname", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("message_feedback", "question_content", "LONGTEXT"),
        ("message_feedback", "answer_content", "LONGTEXT"),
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


def get_user_by_session(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    with get_conn() as conn:
        row = conn.execute(
            text("""
                SELECT u.id, u.username, u.loginid, u.sabun, u.deptname, u.created_at, s.sso_token
                FROM user_sessions s
                JOIN app_users u ON u.id = s.user_id
                WHERE s.token = :t
            """),
            {"t": token},
        ).fetchone()
        if row:
            conn.execute(
                text("UPDATE user_sessions SET last_seen_at = :ts WHERE token = :t"),
                {"ts": utc_now(), "t": token},
            )
    return row._asdict() if row else None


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


def list_threads(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            text("""
                SELECT t.id, t.title, t.last_preview, t.created_at, t.updated_at, t.favorite,
                       COUNT(m.id) AS message_count
                FROM chat_threads t
                LEFT JOIN chat_messages m ON m.thread_id = t.id
                WHERE t.user_id = :uid
                GROUP BY t.id, t.title, t.last_preview, t.created_at, t.updated_at, t.favorite
                ORDER BY t.favorite DESC, t.updated_at DESC, t.created_at DESC
            """),
            {"uid": user_id},
        ).fetchall()
    return [row._asdict() for row in rows]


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


def delete_thread(user_id: str, thread_id: str) -> bool:
    with get_conn() as conn:
        conn.execute(text("DELETE FROM chat_messages WHERE thread_id = :tid"), {"tid": thread_id})
        result = conn.execute(
            text("DELETE FROM chat_threads WHERE id = :tid AND user_id = :uid"),
            {"tid": thread_id, "uid": user_id},
        )
    return result.rowcount > 0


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


def get_thread(user_id: str, thread_id: str) -> dict[str, Any] | None:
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

        messages = conn.execute(
            text("""
                SELECT m.id, m.role, m.content, m.payload_json, m.created_at,
                       f.reaction, f.comment
                FROM chat_messages m
                LEFT JOIN message_feedback f ON f.message_id = m.id AND f.user_id = :uid
                WHERE m.thread_id = :tid
                ORDER BY m.created_at ASC, m.id ASC
            """),
            {"uid": user_id, "tid": thread_id},
        ).fetchall()

    result = thread._asdict()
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
) -> dict[str, Any]:
    message_id = str(uuid.uuid4())
    created_at = utc_now()
    payload_json = json.dumps(payload, ensure_ascii=True, cls=_SafeEncoder) if payload is not None else None
    # 답변 payload의 status.model에서 어떤 모델로 생성한 대화인지 추출해 별도 컬럼에도 저장
    model = ""
    if payload and isinstance(payload, dict):
        model = ((payload.get("status") or {}).get("model") or "")
    def _do():
        with get_conn() as conn:
            conn.execute(
                text("""
                    INSERT INTO chat_messages (id, thread_id, user_id, username, loginid, sabun, deptname, role, content, payload_json, model, created_at)
                    VALUES (:id,:tid,:uid,:un,:lid,:s,:d,:role,:content,:pj,:model,:ca)
                """),
                {"id": message_id, "tid": thread_id, "uid": user_id, "un": username,
                 "lid": loginid, "s": sabun, "d": deptname, "role": role,
                 "content": content, "pj": payload_json, "model": model, "ca": created_at},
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

    _run_with_retry(_do)

    return {
        "id": message_id,
        "role": role,
        "content": content,
        "payload": payload,
        "created_at": created_at,
    }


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

        if ans_row:
            q_row = conn.execute(
                text("""
                    SELECT id, content FROM chat_messages
                    WHERE thread_id = :tid AND role = 'user' AND created_at <= :ca
                    ORDER BY created_at DESC LIMIT 1
                """),
                {"tid": thread_id, "ca": ans_row.created_at},
            ).fetchone()
            if q_row:
                question_id = q_row.id
                question_content = q_row.content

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
                     question_id, question_content, answer_content, reaction, comment, created_at, updated_at)
                    VALUES (:id,:mid,:tid,:uid,:un,:lid,:s,:d,:qid,:qc,:ac,:reaction,:comment,:ca,:ua)
                """),
                {"id": fid, "mid": message_id, "tid": thread_id, "uid": user_id,
                 "un": username, "lid": loginid, "s": sabun, "d": deptname,
                 "qid": question_id, "qc": question_content, "ac": answer_content,
                 "reaction": reaction, "comment": comment, "ca": now, "ua": now},
            )
    return get_feedback(message_id, user_id)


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
