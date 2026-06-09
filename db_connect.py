from __future__ import annotations

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from functools import lru_cache

from settings import settings

_engine_adam: Engine | None = None
_engine_eve: Engine | None = None


def get_engine_adam() -> Engine:
    global _engine_adam
    if _engine_adam is None:
        db_url = (
            f"mysql+pymysql://{settings.ADAM_USER}:{settings.ADAM_PASSWORD}"
            f"@{settings.ADAM_HOST}:{settings.ADAM_PORT}/{settings.ADAM_DATABASE}"
        )
        _engine_adam = create_engine(
            db_url,
            pool_pre_ping=True,
            pool_recycle=1800,
            future=True,
        )
    return _engine_adam


def get_engine_eve() -> Engine:
    global _engine_eve
    if _engine_eve is None:
        db_url = (
            f"mysql+pymysql://{settings.EVE_USER}:{settings.EVE_PASSWORD}"
            f"@{settings.EVE_HOST}:{settings.EVE_PORT}/{settings.EVE_DATABASE}"
        )
        _engine_eve = create_engine(
            db_url,
            pool_pre_ping=True,
            pool_recycle=1800,
            future=True,
        )
    return _engine_eve
