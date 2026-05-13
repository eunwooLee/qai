from __future__ import annotations

import json
import math
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).with_name("qai_app.sqlite3")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS app_users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                loginid TEXT,
                sabun TEXT,
                deptname TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS customers (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                segment TEXT NOT NULL,
                city TEXT NOT NULL,
                revenue INTEGER NOT NULL,
                last_order_date TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_sessions (
                token TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                sso_token TEXT,
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES app_users(id)
            );

            CREATE TABLE IF NOT EXISTS chat_threads (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                loginid TEXT NOT NULL DEFAULT '',
                sabun TEXT NOT NULL DEFAULT '',
                deptname TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                last_preview TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                favorite INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (user_id) REFERENCES app_users(id)
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                user_id TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                loginid TEXT NOT NULL DEFAULT '',
                sabun TEXT NOT NULL DEFAULT '',
                deptname TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                payload_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (thread_id) REFERENCES chat_threads(id)
            );

            CREATE TABLE IF NOT EXISTS message_feedback (
                id TEXT PRIMARY KEY,
                message_id TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                loginid TEXT NOT NULL DEFAULT '',
                sabun TEXT NOT NULL DEFAULT '',
                deptname TEXT NOT NULL DEFAULT '',
                question_id TEXT,
                question_content TEXT,
                answer_content TEXT,
                reaction TEXT,
                comment TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (message_id) REFERENCES chat_messages(id)
            );
            """
        )
        # 기존 DB 마이그레이션
        fb_cols = [r[1] for r in conn.execute("PRAGMA table_info(message_feedback)").fetchall()]
        if "question_id" not in fb_cols:
            conn.execute("ALTER TABLE message_feedback ADD COLUMN question_id TEXT")

        user_cols = [r[1] for r in conn.execute("PRAGMA table_info(app_users)").fetchall()]
        for col, col_type in [("loginid", "TEXT"), ("sabun", "TEXT"), ("deptname", "TEXT")]:
            if col not in user_cols:
                conn.execute(f"ALTER TABLE app_users ADD COLUMN {col} {col_type}")

        sess_cols = [r[1] for r in conn.execute("PRAGMA table_info(user_sessions)").fetchall()]
        if "sso_token" not in sess_cols:
            conn.execute("ALTER TABLE user_sessions ADD COLUMN sso_token TEXT")

        _user_snapshot_cols = [("username", "TEXT NOT NULL DEFAULT ''"), ("loginid", "TEXT NOT NULL DEFAULT ''"),
                                ("sabun", "TEXT NOT NULL DEFAULT ''"), ("deptname", "TEXT NOT NULL DEFAULT ''")]
        for tbl in ("chat_threads", "chat_messages", "message_feedback"):
            existing = [r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()]
            for col, col_type in _user_snapshot_cols:
                if col not in existing:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {col_type}")
        msg_cols = [r[1] for r in conn.execute("PRAGMA table_info(chat_messages)").fetchall()]
        if "user_id" not in msg_cols:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN user_id TEXT NOT NULL DEFAULT ''")
        fb_cols2 = [r[1] for r in conn.execute("PRAGMA table_info(message_feedback)").fetchall()]
        for col in ("question_content", "answer_content"):
            if col not in fb_cols2:
                conn.execute(f"ALTER TABLE message_feedback ADD COLUMN {col} TEXT")
    seed_demo_data()
    ensure_demo_user()


def ensure_demo_user() -> None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM app_users WHERE username = ?",
            ("admin",),
        ).fetchone()
        if row:
            return

        conn.execute(
            "INSERT INTO app_users (id, username, password, created_at) VALUES (?, ?, ?, ?)",
            (str(uuid.uuid4()), "admin", "admin123", utc_now()),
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
        count = conn.execute("SELECT COUNT(*) AS count FROM customers").fetchone()["count"]
        if count:
            return
        conn.executemany(
            """
            INSERT INTO customers (name, segment, city, revenue, last_order_date)
            VALUES (?, ?, ?, ?, ?)
            """,
            rows,
        )


def authenticate_user(username: str, password: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, created_at FROM app_users WHERE username = ? AND password = ?",
            (username, password),
        ).fetchone()
    return dict(row) if row else None


def upsert_sso_user(loginid: str, username: str, sabun: str, deptname: str) -> dict[str, Any]:
    now = utc_now()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM app_users WHERE loginid = ?", (loginid,)
        ).fetchone()
        if row:
            user_id = row["id"]
            conn.execute(
                "UPDATE app_users SET username = ?, sabun = ?, deptname = ? WHERE id = ?",
                (username, sabun, deptname, user_id),
            )
        else:
            user_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO app_users (id, username, loginid, sabun, deptname, password, created_at) VALUES (?,?,?,?,?,?,?)",
                (user_id, username, loginid, sabun, deptname, "", now),
            )
        result = conn.execute(
            "SELECT id, username, loginid, sabun, deptname, created_at FROM app_users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return dict(result)


def create_session(user_id: str, sso_token: str | None = None) -> str:
    token = uuid.uuid4().hex
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO user_sessions (token, user_id, sso_token, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (token, user_id, sso_token, now, now),
        )
    return token


def delete_session(token: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM user_sessions WHERE token = ?", (token,))


def get_user_by_session(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None

    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.username, u.loginid, u.sabun, u.deptname, u.created_at,
                   s.sso_token
            FROM user_sessions s
            JOIN app_users u ON u.id = s.user_id
            WHERE s.token = ?
            """,
            (token,),
        ).fetchone()

        if row:
            conn.execute(
                "UPDATE user_sessions SET last_seen_at = ? WHERE token = ?",
                (utc_now(), token),
            )
    return dict(row) if row else None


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
            """
            INSERT INTO chat_threads (id, user_id, username, loginid, sabun, deptname, title, last_preview, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (thread_id, user_id, username, loginid, sabun, deptname, title, "No messages yet", now, now),
        )
    return get_thread(user_id, thread_id)


def list_threads(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT
                t.id,
                t.title,
                t.last_preview,
                t.created_at,
                t.updated_at,
                t.favorite,
                COUNT(m.id) AS message_count
            FROM chat_threads t
            LEFT JOIN chat_messages m ON m.thread_id = t.id
            WHERE t.user_id = ?
            GROUP BY t.id
            ORDER BY t.favorite DESC, t.updated_at DESC, t.created_at DESC
            """,
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def update_thread(
    user_id: str,
    thread_id: str,
    *,
    title: str | None = None,
    favorite: bool | None = None,
) -> dict[str, Any] | None:
    fields = []
    values: list[Any] = []
    if title is not None:
        fields.append("title = ?")
        values.append(title.strip() or "New chat")
    if favorite is not None:
        fields.append("favorite = ?")
        values.append(1 if favorite else 0)
    if not fields:
        return get_thread(user_id, thread_id)
    fields.append("updated_at = ?")
    values.append(utc_now())
    values.extend([thread_id, user_id])
    with get_conn() as conn:
        conn.execute(
            f"UPDATE chat_threads SET {', '.join(fields)} WHERE id = ? AND user_id = ?",
            values,
        )
    return get_thread(user_id, thread_id)


def delete_thread(user_id: str, thread_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM chat_threads WHERE id = ? AND user_id = ?",
            (thread_id, user_id),
        )
        conn.execute("DELETE FROM chat_messages WHERE thread_id = ?", (thread_id,))
    return cur.rowcount > 0


def get_thread(user_id: str, thread_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        thread = conn.execute(
            """
            SELECT id, title, last_preview, created_at, updated_at, favorite
            FROM chat_threads
            WHERE id = ? AND user_id = ?
            """,
            (thread_id, user_id),
        ).fetchone()
        if not thread:
            return None

        messages = conn.execute(
            """
            SELECT m.id, m.role, m.content, m.payload_json, m.created_at,
                   f.reaction, f.comment
            FROM chat_messages m
            LEFT JOIN message_feedback f ON f.message_id = m.id AND f.user_id = ?
            WHERE m.thread_id = ?
            ORDER BY m.created_at ASC, m.id ASC
            """,
            (user_id, thread_id),
        ).fetchall()

    result = dict(thread)
    result["messages"] = [
        {
            "id": row["id"],
            "role": row["role"],
            "content": row["content"],
            "payload": json.loads(row["payload_json"]) if row["payload_json"] else None,
            "created_at": row["created_at"],
            "reaction": row["reaction"],
            "comment": row["comment"] or "",
        }
        for row in messages
    ]
    return result


def _update_thread_after_message(conn: sqlite3.Connection, thread_id: str, *, title: str | None, preview: str) -> None:
    now = utc_now()
    if title:
        conn.execute(
            "UPDATE chat_threads SET title = ?, last_preview = ?, updated_at = ? WHERE id = ?",
            (title, preview, now, thread_id),
        )
    else:
        conn.execute(
            "UPDATE chat_threads SET last_preview = ?, updated_at = ? WHERE id = ?",
            (preview, now, thread_id),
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
    payload_json = json.dumps(payload, ensure_ascii=True) if payload is not None else None
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO chat_messages (id, thread_id, user_id, username, loginid, sabun, deptname, role, content, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (message_id, thread_id, user_id, username, loginid, sabun, deptname, role, content, payload_json, created_at),
        )

        if role == "user":
            first_user_count = conn.execute(
                "SELECT COUNT(*) AS count FROM chat_messages WHERE thread_id = ? AND role = 'user'",
                (thread_id,),
            ).fetchone()["count"]
            title = derive_title(content) if first_user_count == 1 else None
            _update_thread_after_message(conn, thread_id, title=title, preview=content[:120] or "User message")
        else:
            _update_thread_after_message(conn, thread_id, title=None, preview=content[:120] or "Assistant message")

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
        # 답변 내용 조회
        ans_row = conn.execute(
            "SELECT created_at, content FROM chat_messages WHERE id=?", (message_id,)
        ).fetchone()
        question_id: str | None = None
        question_content: str | None = None
        answer_content: str | None = ans_row["content"] if ans_row else None

        if ans_row:
            q_row = conn.execute(
                """
                SELECT id, content FROM chat_messages
                WHERE thread_id=? AND role='user' AND created_at <= ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (thread_id, ans_row["created_at"]),
            ).fetchone()
            if q_row:
                question_id = q_row["id"]
                question_content = q_row["content"]

        row = conn.execute(
            "SELECT id FROM message_feedback WHERE message_id = ? AND user_id = ?",
            (message_id, user_id),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE message_feedback SET reaction=?, comment=?, question_id=?, question_content=?, answer_content=?, updated_at=? WHERE id=?",
                (reaction, comment, question_id, question_content, answer_content, now, row["id"]),
            )
            fid = row["id"]
        else:
            fid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO message_feedback (id, message_id, thread_id, user_id, username, loginid, sabun, deptname, question_id, question_content, answer_content, reaction, comment, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fid, message_id, thread_id, user_id, username, loginid, sabun, deptname, question_id, question_content, answer_content, reaction, comment, now, now),
            )
    return get_feedback(message_id, user_id)


def get_feedback(message_id: str, user_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM message_feedback WHERE message_id = ? AND user_id = ?",
            (message_id, user_id),
        ).fetchone()
    return dict(row) if row else None


def list_feedback(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT f.*,
                   m.content AS message_content,
                   q.content AS question_content,
                   t.title   AS thread_title
            FROM message_feedback f
            JOIN chat_messages m ON m.id = f.message_id
            LEFT JOIN chat_messages q ON q.id = f.question_id
            JOIN chat_threads t ON t.id = f.thread_id
            WHERE f.user_id = ?
            ORDER BY f.updated_at DESC
            """,
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def search_customers(keyword: str = "", segment: str = "", city: str = "") -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if keyword:
        like = f"%{keyword}%"
        clauses.append("(name LIKE ? OR city LIKE ? OR segment LIKE ?)")
        params.extend([like, like, like])
    if segment:
        clauses.append("segment = ?")
        params.append(segment)
    if city:
        clauses.append("city = ?")
        params.append(city)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = f"""
        SELECT id, name, segment, city, revenue, last_order_date
        FROM customers
        {where}
        ORDER BY revenue DESC, name ASC
    """
    with get_conn() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def get_all_customers() -> list[dict[str, Any]]:
    return search_customers()


@dataclass
class DemoResponse:
    content: str
    payload: dict[str, Any]


def build_demo_response(message: str) -> DemoResponse:
    text = (message or "").strip()
    lowered = text.lower()

    if any(keyword in lowered for keyword in ("chart", "trend", "12 month", "12-month", "enterprise")):
        return build_trend_response(text)
    if any(keyword in lowered for keyword in ("search", "customer", "seoul", "tech", "retail", "finance")):
        return build_customer_search_response(text)
    return build_segment_analysis_response(text)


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
