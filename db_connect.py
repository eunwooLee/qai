from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from settings import settings

_engine: Engine | None = None


def get_engine_eve() -> Engine:
    return get_engine()


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        db_url = (
            f"mysql+pymysql://{settings.EVE_USER}:{settings.EVE_PASSWORD}"
            f"@{settings.EVE_HOST}:{settings.EVE_PORT}/{settings.EVE_DATABASE}"
        )
        _engine = create_engine(
            db_url,
            pool_pre_ping=True,
            pool_recycle=1800,
            future=True,
        )
    return _engine
