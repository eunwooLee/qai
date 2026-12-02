"""오래 안 쓴 세션 끝내기 — qai_store._session_idle_expired."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import qai_store  # noqa: E402


def test_유휴_기간이_지나면_만료(monkeypatch):
    monkeypatch.setattr(qai_store, "SESSION_IDLE_DAYS", 30)
    now = datetime.now(qai_store._KST)
    assert not qai_store._session_idle_expired((now - timedelta(days=29)).isoformat())
    assert qai_store._session_idle_expired((now - timedelta(days=31)).isoformat())


def test_0이면_끄기_이상한_값은_그대로(monkeypatch):
    monkeypatch.setattr(qai_store, "SESSION_IDLE_DAYS", 0)
    assert not qai_store._session_idle_expired("2000-01-01T00:00:00+09:00")
    monkeypatch.setattr(qai_store, "SESSION_IDLE_DAYS", 30)
    assert not qai_store._session_idle_expired("모양이 낯선 값")
    assert not qai_store._session_idle_expired(None)
    assert qai_store._session_idle_expired("2000-01-01T00:00:00")   # 시간대 없는 옛 값은 KST 로 본다
