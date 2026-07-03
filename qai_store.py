from __future__ import annotations

import json
import math
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from utils.json_encoder import SafeEncoder as _SafeEncoder

from sqlalchemy import text

from db_connect import get_engine_eve


def now_kst() -> str:
    # DB에는 한국시간(KST, +09:00) 기준으로 저장한다.
    KST = timezone(timedelta(hours=9))
    return datetime.now(KST).isoformat()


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

    seed_demo_data()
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
            {"id": str(uuid.uuid4()), "u": "admin", "pw": "admin123", "ca": now_kst()},
        )


def seed_demo_data() -> None:
    rows = [
        ("Aster Retail", "Retail", "Seoul", 180000, "2026-04-17"),
        ("Blue Harbor", "Logistics", "Busan", 420000, "2026-04-22"),
        ("Cinder Labs", "Tech", "Pangyo", 950000, "2026-04-28"),
        ("Dawn Foods", "Manufacturing", "Incheon", 315000, "2026-04-11"),
        ("Ever Green", "Retail", "Daegu", 128000, "2026-04-19"),
        ("Focal Point", "Finance", "Seoul", 670000, "2026-04-21"),
        ("Golden Bell", "Education", "Daejeon", 87000, "2026-04-09"),
        ("Helix Bio", "Healthcare", "Osong", 780000, "2026-04-24"),
        ("Ion Works", "Manufacturing", "Ulsan", 510000, "2026-04-18"),
        ("Jupiter Stay", "Hospitality", "Jeju", 155000, "2026-04-14"),
    ]
    with get_conn() as conn:
        cnt = conn.execute(text("SELECT COUNT(*) AS cnt FROM customers")).fetchone().cnt
        if cnt:
            return
        conn.execute(
            text("INSERT INTO customers (name, segment, city, revenue, last_order_date) VALUES (:n, :s, :c, :r, :d)"),
            [{"n": n, "s": s, "c": c, "r": r, "d": d} for n, s, c, r, d in rows],
        )


def authenticate_user(username: str, password: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            text("SELECT id, username, created_at FROM app_users WHERE username = :u AND password = :pw"),
            {"u": username, "pw": password},
        ).fetchone()
    return row._asdict() if row else None


def upsert_sso_user(loginid: str, username: str, sabun: str, deptname: str) -> dict[str, Any]:
    now = now_kst()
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
    now = now_kst()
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
                {"ts": now_kst(), "t": token},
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
    now = now_kst()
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
    params["ua"] = now_kst()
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


def delete_message_pair(user_id: str, thread_id: str, user_message_id: str) -> dict[str, Any]:
    """Delete a Q&A pair (user message + following assistant message) and its feedback.

    Returns {"assistant_message_id": ..., "result_id": ...} so the caller can clean up files.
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
        result_id = None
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
                        result_id = pj.get("result_id")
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

    return {"assistant_message_id": assistant_message_id, "result_id": result_id}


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


def _update_thread_after_message(conn, thread_id: str, *, title: str | None, preview: str) -> None:
    now = now_kst()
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
    created_at = now_kst()
    payload_json = json.dumps(payload, ensure_ascii=True, cls=_SafeEncoder) if payload is not None else None

    def _do():
        with get_conn() as conn:
            conn.execute(
                text("""
                    INSERT INTO chat_messages (id, thread_id, user_id, username, loginid, sabun, deptname, role, content, payload_json, created_at)
                    VALUES (:id,:tid,:uid,:un,:lid,:s,:d,:role,:content,:pj,:ca)
                """),
                {"id": message_id, "tid": thread_id, "uid": user_id, "un": username,
                 "lid": loginid, "s": sabun, "d": deptname, "role": role,
                 "content": content, "pj": payload_json, "ca": created_at},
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
    now = now_kst()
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


def get_all_customers() -> list[dict[str, Any]]:
    return search_customers()


@dataclass
class DemoResponse:
    content: str
    payload: dict[str, Any]


def build_demo_response(message: str) -> DemoResponse:
    text_msg = (message or "").strip()
    lowered = text_msg.lower()

    if any(keyword in lowered for keyword in ("chart", "trend", "12 month", "12-month", "enterprise")):
        return build_trend_response(text_msg)
    if any(keyword in lowered for keyword in ("search", "customer", "seoul", "tech", "retail", "finance")):
        return build_customer_search_response(text_msg)
    return build_segment_analysis_response(text_msg)


def build_customer_search_response(message: str) -> DemoResponse:
    keyword = ""
    lowered = message.lower()
    for token in ["seoul", "tech", "retail", "finance", "manufacturing", "busan"]:
        if token in lowered:
            keyword = token.title() if token != "tech" else "Tech"
            break

    rows = search_customers(keyword=keyword)
    if not rows:
        rows = get_all_customers()[:5]

    sql = """SELECT id, name, segment, city, revenue, last_order_date
FROM customers
WHERE name LIKE :keyword OR city LIKE :keyword OR segment LIKE :keyword
ORDER BY revenue DESC, name ASC;"""

    payload = {
        "kind": "table",
        "status": {
            "label": "Q:AI Search",
            "detail": f"Customer search returned {len(rows)} rows",
            "latency_ms": 126,
        },
        "sql": sql,
        "table": {
            "title": f"Customer Search Results ({len(rows)})",
            "subtitle": f"Keyword: {keyword or 'all'}",
            "columns": [
                {"field": "name", "label": "Name"},
                {"field": "segment", "label": "Segment"},
                {"field": "city", "label": "City"},
                {"field": "revenue", "label": "Revenue"},
                {"field": "last_order_date", "label": "Last Order"},
            ],
            "rows": rows,
            "csv_name": "customer_search_results.csv",
        },
        "insights": [
            f"Top result by revenue is {rows[0]['name']}." if rows else "No direct matches were found.",
            "Use the history rail on the left to reopen this search.",
            "This card is persisted as structured JSON, not plain text, so the table re-renders exactly on resume.",
        ],
    }

    return DemoResponse(
        content="I searched the customer base and rebuilt the result table as a persistent history card.",
        payload=payload,
    )


def build_segment_analysis_response(message: str) -> DemoResponse:
    customers = get_all_customers()
    grouped: dict[str, dict[str, Any]] = {}
    segment_styles = {
        "Tech": {"churn": 1.1, "growth": 14.2, "seats": 245},
        "Healthcare": {"churn": 1.4, "growth": 10.6, "seats": 196},
        "Finance": {"churn": 1.8, "growth": 8.2, "seats": 175},
        "Manufacturing": {"churn": 2.7, "growth": 5.1, "seats": 212},
        "Logistics": {"churn": 2.3, "growth": 6.8, "seats": 143},
        "Retail": {"churn": 3.1, "growth": 4.3, "seats": 132},
        "Education": {"churn": 2.2, "growth": 3.6, "seats": 88},
        "Hospitality": {"churn": 4.4, "growth": -1.7, "seats": 74},
    }

    for row in customers:
        data = grouped.setdefault(
            row["segment"],
            {
                "segment_name": row["segment"],
                "revenue_usd": 0,
                "avg_churn": segment_styles[row["segment"]]["churn"],
                "active_seats": 0,
                "growth_mom": segment_styles[row["segment"]]["growth"],
            },
        )
        data["revenue_usd"] += row["revenue"]
        data["active_seats"] += segment_styles[row["segment"]]["seats"]

    rows = sorted(grouped.values(), key=lambda item: item["revenue_usd"], reverse=True)
    best = rows[0]
    highest_churn = max(rows, key=lambda item: item["avg_churn"])

    sql = """SELECT
    segment,
    SUM(revenue) AS revenue_usd,
    AVG(churn_rate) AS avg_churn,
    SUM(active_seats) AS active_seats,
    AVG(growth_mom) AS growth_mom
FROM curated_segment_performance
WHERE quarter = '2026-Q2'
GROUP BY segment
ORDER BY revenue_usd DESC;"""

    payload = {
        "kind": "analysis",
        "status": {
            "label": "Q:AI Query Engine",
            "detail": "Segment performance model generated successfully",
            "latency_ms": 242,
        },
        "sql": sql,
        "table": {
            "title": "Customer Segment Performance",
            "subtitle": "Q2 2026 analysis",
            "columns": [
                {"field": "segment_name", "label": "Segment Name"},
                {"field": "revenue_usd", "label": "Revenue (USD)"},
                {"field": "avg_churn", "label": "Churn Rate"},
                {"field": "active_seats", "label": "Active Seats"},
                {"field": "growth_mom", "label": "Growth MoM"},
            ],
            "rows": rows,
            "csv_name": "segment_performance.csv",
        },
        "insights": [
            f"{best['segment_name']} leads total revenue at ${best['revenue_usd']:,}.",
            f"{highest_churn['segment_name']} shows the highest churn at {highest_churn['avg_churn']}%.",
            "History preserves this SQL, table, and insight block together so reopened chats render exactly like the original response.",
        ],
    }

    return DemoResponse(
        content="I generated a segment-level performance breakdown with the SQL used, the ranked table, and a stored insight summary.",
        payload=payload,
    )


def build_trend_response(message: str) -> DemoResponse:
    today = datetime(2026, 9, 30, tzinfo=timezone.utc)
    base = [420, 438, 451, 488, 512, 548, 576, 612, 645, 671, 702, 734]
    labels: list[str] = []
    actual: list[int] = []
    forecast: list[int] = []

    for index in range(12):
        month = today - timedelta(days=(11 - index) * 30)
        labels.append(month.strftime("%b"))
        value = base[index]
        actual.append(value)
        projected = int(round(value * (1.035 + math.sin(index / 3) * 0.01), 0))
        forecast.append(projected)

    sql = """SELECT
    DATE_TRUNC('month', event_date) AS month,
    SUM(revenue) AS monthly_rev
FROM analytics_warehouse.enterprise_billing
WHERE event_date >= CURRENT_DATE - INTERVAL '12 months'
GROUP BY 1
ORDER BY 1 ASC;"""

    payload = {
        "kind": "chart",
        "status": {
            "label": "Q:AI Vision",
            "detail": "Trend chart generated via forecast model",
            "latency_ms": 188,
        },
        "sql": sql,
        "chart": {
            "title": "Enterprise Revenue Momentum",
            "subtitle": "12-month trailing comparison",
            "labels": labels,
            "actual": actual,
            "forecast": forecast,
            "summary": "Revenue is projected to increase 11-14% next month based on the current renewal curve and recent upsell activity.",
        },
        "insights": [
            "The most recent three months remain above the trailing six-month average.",
            "Forecast bars are persisted in history as raw arrays, so reopening the thread restores the exact chart.",
            "This layout mirrors the HTML concept more closely than Q:AI could without fighting the framework.",
        ],
    }

    return DemoResponse(
        content="I built a 12-month trend view with the generated SQL, a comparative chart, and a forecast summary.",
        payload=payload,
    )
