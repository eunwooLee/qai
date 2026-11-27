"""되묻기(clarify) 카드 대기 시간 — 환경변수 없으면 10분, 있으면 그 값(최소 30초)."""
import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / ".hermes/plugins/quality_plugin/clarify_bridge.py"


def _mod():
    spec = importlib.util.spec_from_file_location("clarify_bridge_t", _PATH)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_환경변수가_없으면_10분(monkeypatch):
    monkeypatch.delenv("QAI_CLARIFY_TIMEOUT_SEC", raising=False)
    assert _mod()._timeout_sec() == 600.0


def test_환경변수가_있으면_그_값_최소_30초(monkeypatch):
    m = _mod()
    monkeypatch.setenv("QAI_CLARIFY_TIMEOUT_SEC", "120")
    assert m._timeout_sec() == 120.0
    monkeypatch.setenv("QAI_CLARIFY_TIMEOUT_SEC", "5")
    assert m._timeout_sec() == 30.0
    monkeypatch.setenv("QAI_CLARIFY_TIMEOUT_SEC", "abc")
    assert m._timeout_sec() == 600.0
