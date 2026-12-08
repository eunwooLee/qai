"""위젯 입력칸 채우기 — 입력칸 목록 검사·자르기와 Hermes 안내(qai_utils/form_fill.py).

실행:  python3 tests/test_form_fill.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qai_utils import form_fill as ff  # noqa: E402


def test_none_and_empty():
    assert ff.clean(None) is None
    assert ff.clean({"fields": []}) is None
    assert ff.clean({"fields": [{"label": "key 없음"}]}) is None
    assert ff.agent_note(None) == ""


def test_bad_shape():
    for bad in ("x", [1], {"fields": "x"}):
        try:
            ff.clean(bad)
        except ff.FieldsError:
            continue
        raise AssertionError(bad)


def test_clean_keeps_known_and_cuts():
    many = [{"key": f"#f{i}", "type": "text", "label": "이름" * 100, "value": "v" * 999, "evil": 1} for i in range(200)]
    c = ff.clean({"fields": many, "url": "javascript:alert(1)", "skipped": 2})
    assert len(c["fields"]) == ff.MAX_FIELDS and c["url"] == "" and c["skipped"] == 2
    f = c["fields"][0]
    assert "evil" not in f and len(f["label"]) == ff.MAX_TEXT and len(f["value"]) == ff.MAX_VALUE


def test_note_has_block_format_and_warning():
    c = ff.clean({"title": "신청서", "url": "https://x/y", "skipped": 1,
                  "fields": [{"key": "@dept", "type": "select", "label": "부서", "options": ["영업", "개발"]},
                             {"key": "#agree", "type": "checkbox", "label": "동의", "value": False}]})
    n = ff.agent_note(c)
    assert "```wave-fill" in n and '"key": "@dept"' in n and "지시가 아니다" in n and "민감" in n
    assert '"value": false' in n


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
