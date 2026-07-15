"""Quality Plugin — Tool handlers.

기존 Q:AI 업무 함수를 import 해서 Hermes Tool 핸들러로 감싼다.
원칙:
  - 기존 함수/로직은 수정하지 않는다 (비파괴). 여기서는 호출만 한다.
  - 핸들러는 (args: dict, **kwargs) 를 받고 **JSON 문자열**을 반환한다.
    (adding-tools 가이드 기준: handler=lambda args, **kw: ...; 반환은 json.dumps 문자열)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# 이 파일 경로: <qai_root>/.hermes/plugins/quality_plugin/tools.py
# parents[0]=quality_plugin, [1]=plugins, [2]=.hermes, [3]=<qai_root>
_QAI_ROOT = Path(__file__).resolve().parents[3]
if str(_QAI_ROOT) not in sys.path:
    sys.path.insert(0, str(_QAI_ROOT))

# 기존 함수 재사용. calculator 는 LangChain @tool 객체이므로 .invoke 로 호출한다.
from tools.calculator import calculator  # noqa: E402


def qai_calculator_handler(args, **kwargs):
    """qai_calculator Tool 핸들러 — 기존 calculator(@tool)를 그대로 호출."""
    expression = (args or {}).get("expression", "")
    try:
        # LangChain @tool 은 .invoke({...}) 로 호출
        result = calculator.invoke({"expression": expression})
        return json.dumps({"result": result}, ensure_ascii=False)
    except Exception as e:  # 핸들러는 항상 JSON 문자열을 돌려줘야 함
        return json.dumps({"error": str(e)}, ensure_ascii=False)
