from __future__ import annotations

import os

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

_engine: Engine | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        db_url = (
            f"mysql+pymysql://{os.environ.get('DB_USER', 'root')}:{os.environ.get('DB_PASSWORD', '')}"
            f"@{os.environ.get('DB_SERVER', 'localhost')}:{os.environ.get('DB_PORT', '3306')}"
            f"/{os.environ.get('DB_NAME', 'qai')}"
        )
        _engine = create_engine(
            db_url,
            pool_pre_ping=True,
            pool_recycle=1800,
            future=True,
        )
    return _engine
