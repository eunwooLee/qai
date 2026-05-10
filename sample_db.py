from __future__ import annotations

import random
import sqlite3
from pathlib import Path

SAMPLE_DB = Path(__file__).with_name("sample.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT,
    city TEXT,
    segment TEXT,
    tier TEXT,
    monthly_revenue INTEGER,
    joined_date TEXT
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT,
    unit_price INTEGER,
    stock INTEGER
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL,
    order_date TEXT NOT NULL,
    status TEXT NOT NULL,
    total_amount INTEGER NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES customers(id)
);

CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price INTEGER NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id),
    FOREIGN KEY (product_id) REFERENCES products(id)
);
"""

# (name, email, city, segment, tier, monthly_revenue, joined_date)
_CUSTOMERS = [
    ("Nexttrap Korea",      "contact@nexttrap.kr",   "Seoul",    "Tech",          "enterprise", 9900000, "2023-03-15"),
    ("Blue Harbor",         "bhl@blueharbor.kr",     "Busan",    "Logistics",     "pro",        2990000, "2023-07-22"),
    ("Cinder Labs",         "info@cinderlabs.com",   "Pangyo",   "Tech",          "enterprise", 9900000, "2022-11-08"),
    ("Dawn Foods Korea",    "ops@dawnfoods.kr",      "Incheon",  "Manufacturing", "pro",        2990000, "2024-01-20"),
    ("EverGreen Retail",    "biz@evergreen.kr",      "Daegu",    "Retail",        "free",             0, "2024-05-10"),
    ("Focal Point Finance", "info@focalpoint.kr",    "Seoul",    "Finance",       "enterprise", 9900000, "2023-02-28"),
    ("Golden Bell Edu",     "admin@goldenbell.kr",   "Daejeon",  "Education",     "pro",        2990000, "2024-03-15"),
    ("Helix Bio",           "research@helixbio.kr",  "Osong",    "Healthcare",    "enterprise", 9900000, "2023-09-01"),
    ("Ion Works",           "mfg@ionworks.kr",       "Ulsan",    "Manufacturing", "pro",        2990000, "2023-12-10"),
    ("Jupiter Stay",        "stay@jupiterstay.kr",   "Jeju",     "Hospitality",   "pro",        2990000, "2024-02-14"),
    ("Kion Analytics",      "data@kion.kr",          "Seoul",    "Tech",          "enterprise", 9900000, "2023-05-20"),
    ("Lumen Health",        "info@lumenhealth.kr",   "Incheon",  "Healthcare",    "pro",        2990000, "2024-04-01"),
    ("Metro Finance",       "finance@metro.kr",      "Seoul",    "Finance",       "pro",        2990000, "2023-08-15"),
    ("Nova Logistics",      "ops@novalogistics.kr",  "Busan",    "Logistics",     "free",             0, "2024-06-01"),
    ("Orbit Retail",        "sales@orbitretail.kr",  "Seoul",    "Retail",        "pro",        2990000, "2023-10-22"),
    ("Prism Tech",          "tech@prism.kr",         "Pangyo",   "Tech",          "enterprise", 9900000, "2022-12-01"),
    ("Quartz Mfg",          "ops@quartz.kr",         "Changwon", "Manufacturing", "free",             0, "2024-07-15"),
    ("Radiant Healthcare",  "care@radiant.kr",       "Seoul",    "Healthcare",    "pro",        2990000, "2024-01-10"),
    ("Stellar Retail",      "biz@stellar.kr",        "Busan",    "Retail",        "pro",        2990000, "2023-11-05"),
    ("Titan Finance",       "finance@titan.kr",      "Seoul",    "Finance",       "enterprise", 9900000, "2023-04-12"),
]

# (name, category, unit_price, stock)
_PRODUCTS = [
    ("QAI Starter Monthly",       "Software",  990000,  999),
    ("QAI Professional Monthly",  "Software",  2990000, 999),
    ("QAI Enterprise Monthly",    "Software",  9900000, 999),
    ("Onboarding Training",       "Service",   1500000,  50),
    ("Custom Integration",        "Service",   5000000,  20),
    ("Premium Support Package",   "Service",    800000, 100),
    ("Data Migration Service",    "Service",   3000000,  30),
    ("QAI Analysis Server",       "Hardware",  15000000, 10),
    ("Workstation Bundle",        "Hardware",  8000000,  15),
    ("API Access Pack (1M calls)","Software",   500000, 999),
    ("Advanced Analytics Add-on", "Software",  1500000, 999),
    ("Training Course License",   "Education",  300000, 200),
    ("QAI Mobile App License",    "Software",   400000, 999),
    ("Real-Time Streaming Add-on","Software",  2000000, 999),
    ("Compliance & Audit Module", "Software",  1800000, 999),
    ("Dedicated Cloud Instance",  "Hardware", 12000000,   8),
    ("GPU Compute Pack",          "Hardware", 18000000,   5),
    ("On-Site Training (1 Day)",  "Service",   2500000,  40),
    ("Quarterly Health Check",    "Service",   1200000,  60),
    ("24/7 Support Add-on",       "Service",   1800000, 100),
    ("Certification Program",     "Education",  600000, 150),
    ("Webinar Bundle",            "Education",  150000, 999),
    ("Backup & DR Service",       "Service",   2200000,  35),
    ("Security Hardening Kit",    "Software",   950000, 999),
]

# Each entry: (customer_id, order_date, status, [(product_id, qty), ...])
_ORDERS = [
    (1,  "2024-01-15", "completed", [(3,1),(5,1)]),
    (1,  "2024-04-10", "completed", [(3,1),(6,1)]),
    (1,  "2024-07-20", "completed", [(3,1),(10,5)]),
    (1,  "2024-10-05", "completed", [(3,1),(11,1)]),
    (1,  "2025-01-15", "completed", [(3,1)]),
    (1,  "2025-04-15", "completed", [(3,1),(4,1)]),
    (2,  "2024-02-20", "completed", [(2,1),(4,1)]),
    (2,  "2024-05-18", "completed", [(2,1)]),
    (2,  "2024-08-22", "completed", [(2,1),(6,1)]),
    (2,  "2024-11-10", "completed", [(2,1)]),
    (2,  "2025-02-15", "completed", [(2,1)]),
    (3,  "2024-01-08", "completed", [(3,1),(8,1)]),
    (3,  "2024-03-15", "completed", [(3,1)]),
    (3,  "2024-06-20", "completed", [(3,1),(5,1)]),
    (3,  "2024-09-12", "completed", [(3,1),(10,10)]),
    (3,  "2024-12-20", "completed", [(3,1)]),
    (3,  "2025-03-15", "completed", [(3,1),(11,2)]),
    (4,  "2024-02-01", "completed", [(2,1),(4,1)]),
    (4,  "2024-05-10", "completed", [(2,1)]),
    (4,  "2024-08-15", "pending",   [(2,1)]),
    (4,  "2024-11-20", "completed", [(2,1),(6,1)]),
    (5,  "2024-06-01", "completed", [(1,1)]),
    (5,  "2024-09-01", "cancelled", [(1,1)]),
    (5,  "2024-12-01", "completed", [(1,1)]),
    (6,  "2024-01-20", "completed", [(3,1),(5,1),(8,1)]),
    (6,  "2024-04-25", "completed", [(3,1),(11,3)]),
    (6,  "2024-07-30", "completed", [(3,1)]),
    (6,  "2024-10-22", "completed", [(3,1),(6,2)]),
    (6,  "2025-01-20", "completed", [(3,1),(10,5)]),
    (7,  "2024-04-01", "completed", [(2,1),(12,10)]),
    (7,  "2024-07-01", "completed", [(2,1)]),
    (7,  "2024-10-01", "completed", [(2,1),(12,5)]),
    (7,  "2025-01-15", "completed", [(2,1)]),
    (8,  "2024-01-25", "completed", [(3,1),(4,2),(8,2)]),
    (8,  "2024-04-20", "completed", [(3,1),(5,1)]),
    (8,  "2024-07-15", "completed", [(3,1)]),
    (8,  "2024-10-10", "completed", [(3,1),(7,1)]),
    (8,  "2025-01-25", "completed", [(3,1),(11,2)]),
    (8,  "2025-04-20", "pending",   [(3,1)]),
    (9,  "2024-01-15", "completed", [(2,1),(4,1)]),
    (9,  "2024-04-10", "completed", [(2,1)]),
    (9,  "2024-07-05", "completed", [(2,1),(9,1)]),
    (9,  "2024-10-01", "completed", [(2,1)]),
    (9,  "2025-01-10", "completed", [(2,1)]),
    (10, "2024-03-01", "completed", [(2,1),(4,1)]),
    (10, "2024-06-01", "cancelled", [(2,1)]),
    (10, "2024-09-01", "completed", [(2,1)]),
    (10, "2024-12-01", "completed", [(2,1),(12,3)]),
    (11, "2024-02-10", "completed", [(3,1),(5,2)]),
    (11, "2024-05-15", "completed", [(3,1),(10,20)]),
    (11, "2024-08-20", "completed", [(3,1)]),
    (11, "2024-11-25", "completed", [(3,1),(11,5)]),
    (11, "2025-02-10", "completed", [(3,1)]),
    (12, "2024-05-01", "completed", [(2,1)]),
    (12, "2024-08-01", "completed", [(2,1),(6,1)]),
    (12, "2024-11-01", "completed", [(2,1)]),
    (12, "2025-02-01", "completed", [(2,1),(4,1)]),
    (13, "2024-03-15", "completed", [(2,1),(6,1)]),
    (13, "2024-06-20", "completed", [(2,1)]),
    (13, "2024-09-25", "completed", [(2,1),(10,3)]),
    (13, "2024-12-15", "completed", [(2,1)]),
    (13, "2025-03-15", "completed", [(2,1)]),
    (14, "2024-07-01", "completed", [(1,1)]),
    (14, "2024-10-01", "cancelled", [(2,1)]),
    (14, "2025-01-01", "completed", [(1,1)]),
    (15, "2024-01-05", "completed", [(2,1),(4,1)]),
    (15, "2024-04-05", "completed", [(2,1)]),
    (15, "2024-07-05", "completed", [(2,1)]),
    (15, "2024-10-05", "completed", [(2,1),(6,1)]),
    (15, "2025-01-05", "completed", [(2,1)]),
    (16, "2024-01-01", "completed", [(3,1),(5,1),(7,1)]),
    (16, "2024-04-01", "completed", [(3,1),(10,15)]),
    (16, "2024-07-01", "completed", [(3,1),(8,1)]),
    (16, "2024-10-01", "completed", [(3,1)]),
    (16, "2025-01-01", "completed", [(3,1),(11,3)]),
    (17, "2024-08-01", "completed", [(1,1)]),
    (17, "2024-11-01", "completed", [(1,1)]),
    (17, "2025-02-01", "cancelled", [(2,1)]),
    (18, "2024-02-15", "completed", [(2,1),(4,1)]),
    (18, "2024-05-20", "completed", [(2,1)]),
    (18, "2024-08-25", "completed", [(2,1),(6,1)]),
    (18, "2024-11-30", "completed", [(2,1)]),
    (18, "2025-02-28", "completed", [(2,1)]),
    (19, "2024-01-10", "completed", [(2,1),(4,1)]),
    (19, "2024-04-10", "completed", [(2,1)]),
    (19, "2024-07-10", "completed", [(2,1)]),
    (19, "2024-10-10", "completed", [(2,1)]),
    (19, "2025-01-10", "completed", [(2,1)]),
    (20, "2024-01-20", "completed", [(3,1),(5,1)]),
    (20, "2024-04-20", "completed", [(3,1),(10,8)]),
    (20, "2024-07-20", "completed", [(3,1)]),
    (20, "2024-10-20", "completed", [(3,1),(6,2)]),
    (20, "2025-01-20", "completed", [(3,1),(11,2)]),
    (20, "2025-04-20", "pending",   [(3,1)]),
]


_CITIES = [
    "Seoul", "Busan", "Pangyo", "Incheon", "Daegu", "Daejeon", "Gwangju",
    "Ulsan", "Suwon", "Jeonju", "Jeju", "Sejong", "Cheongju", "Changwon",
    "Gimpo", "Bundang", "Ilsan", "Osong", "Ansan", "Pohang",
]
_SEGMENTS = ["Tech", "Logistics", "Manufacturing", "Retail", "Finance",
             "Education", "Healthcare", "Hospitality", "Media", "Energy"]
_TIER_MRR = {"enterprise": 9900000, "pro": 2990000, "free": 0}
_FIRST = ["Apex", "Bright", "Crystal", "Delta", "Echo", "Fusion", "Granite",
          "Horizon", "Ivory", "Juno", "Kepler", "Lyra", "Marble", "Neon",
          "Oasis", "Polar", "Quantum", "Ridge", "Solar", "Tundra", "Umbra",
          "Vector", "Willow", "Xeno", "Yonder", "Zephyr", "Atlas", "Beacon",
          "Cascade", "Drift", "Ember", "Falcon", "Glacier", "Halo", "Indigo",
          "Jade", "Krypton", "Lumen", "Mosaic", "Nimbus"]
_LAST = ["Korea", "Systems", "Group", "Holdings", "Partners", "Networks",
        "Industries", "Solutions", "Labs", "Works", "Tech", "Data",
        "Capital", "Ventures", "Studio", "Forge", "Foundry", "Dynamics",
        "Collective", "Hub"]


def _generate_extra_customers(count: int, rng: random.Random) -> list[tuple]:
    rows = []
    used_names = set(c[0] for c in _CUSTOMERS)
    for _ in range(count):
        for _ in range(20):
            name = f"{rng.choice(_FIRST)} {rng.choice(_LAST)}"
            if name not in used_names:
                used_names.add(name)
                break
        slug = name.lower().replace(" ", "")
        email = f"contact@{slug}.kr"
        city = rng.choice(_CITIES)
        segment = rng.choice(_SEGMENTS)
        tier = rng.choices(["enterprise", "pro", "free"], weights=[2, 5, 2])[0]
        mrr = _TIER_MRR[tier]
        year = rng.choice([2022, 2023, 2024])
        month = rng.randint(1, 12)
        day = rng.randint(1, 28)
        joined = f"{year:04d}-{month:02d}-{day:02d}"
        rows.append((name, email, city, segment, tier, mrr, joined))
    return rows


def _generate_orders(customer_count: int, product_count: int, rng: random.Random) -> list[tuple]:
    months = [(y, m) for y in (2024, 2025) for m in range(1, 13)
              if not (y == 2025 and m > 4)]
    statuses = ["completed"] * 9 + ["pending"] + ["cancelled"]
    orders = []
    for cust_id in range(1, customer_count + 1):
        n_orders = rng.randint(4, 12)
        chosen = rng.sample(months, min(n_orders, len(months)))
        for (y, m) in chosen:
            day = rng.randint(1, 28)
            order_date = f"{y:04d}-{m:02d}-{day:02d}"
            status = rng.choice(statuses)
            n_items = rng.randint(1, 4)
            items = []
            seen = set()
            for _ in range(n_items):
                pid = rng.randint(1, product_count)
                if pid in seen:
                    continue
                seen.add(pid)
                qty = rng.choice([1, 1, 1, 2, 3, 5, 10])
                items.append((pid, qty))
            if items:
                orders.append((cust_id, order_date, status, items))
    return orders


def init_sample_db() -> None:
    with sqlite3.connect(SAMPLE_DB) as conn:
        conn.executescript(_SCHEMA)

        if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]:
            return

        rng = random.Random(42)

        all_customers = list(_CUSTOMERS) + _generate_extra_customers(80, rng)

        conn.executemany(
            "INSERT INTO customers (name, email, city, segment, tier, monthly_revenue, joined_date) VALUES (?,?,?,?,?,?,?)",
            all_customers,
        )
        conn.executemany(
            "INSERT INTO products (name, category, unit_price, stock) VALUES (?,?,?,?)",
            _PRODUCTS,
        )

        product_prices = {i + 1: p[2] for i, p in enumerate(_PRODUCTS)}
        cur = conn.cursor()

        all_orders = list(_ORDERS) + _generate_orders(len(all_customers), len(_PRODUCTS), rng)

        for cust_id, order_date, status, items in all_orders:
            total = sum(product_prices.get(pid, 0) * qty for pid, qty in items)
            cur.execute(
                "INSERT INTO orders (customer_id, order_date, status, total_amount) VALUES (?,?,?,?)",
                (cust_id, order_date, status, total),
            )
            oid = cur.lastrowid
            for pid, qty in items:
                cur.execute(
                    "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (?,?,?,?)",
                    (oid, pid, qty, product_prices.get(pid, 0)),
                )


def get_schema_text() -> str:
    with sqlite3.connect(SAMPLE_DB) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()]
        parts = []
        for t in tables:
            cols = conn.execute(f"PRAGMA table_info({t})").fetchall()
            col_str = ", ".join(f"{c[1]} ({c[2]})" for c in cols)
            rows = conn.execute(f"SELECT * FROM {t} LIMIT 2").fetchall()
            col_names = [c[1] for c in cols]
            sample = " | ".join(
                "{" + ", ".join(f"{k}: {v}" for k, v in zip(col_names, row)) + "}"
                for row in rows
            )
            parts.append(f"Table: {t}\nColumns: {col_str}\nSample: {sample}")
    return "\n\n".join(parts)
