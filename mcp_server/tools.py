"""Q:AI MCP 툴 정의.

기존 .hermes/plugins/quality_plugin/{schemas,tools}.py 를 MCP 표준으로 옮기는 자리.
지금은 **PoC 단계**라 qai_calculator 하나만 노출한다 — 게이트웨이가 MCP 서버를
인식/호출하는지, 스키마가 제대로 전달되는지부터 확인하고 나머지를 이관한다.

플러그인 방식과 달라지는 점
───────────────────────────────────────────────────────────────────────────────
· 스키마를 손으로 쓰지 않는다. 타입힌트 + Annotated[..., Field(description=...)] 에서
  JSON Schema 가 자동 생성되므로 스키마와 핸들러가 어긋날 수 없다.
  (기존: schemas.py 와 tools.py 를 따로 관리 → 불일치 가능)
· 인자 파싱이 자동이다. (기존: args.get("expression", "") 를 수동으로)
· 반환값을 json.dumps 로 감싸지 않아도 된다. 문자열/딕셔너리를 그대로 돌려주면
  SDK 가 MCP content 로 직렬화한다.

tool→tool 연계는 기존과 동일하게 **에이전트가 오케스트레이션**한다(스킬 플레이북이
호출 순서를 안내). 우리 툴끼리 직접 엮어야 할 땐 같은 프로세스이므로 그냥 파이썬
함수를 호출하면 된다(플러그인에서 필요했던 ctx.dispatch_tool 불필요).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

from pydantic import Field

# 이 파일: <qai_root>/mcp_server/tools.py → parents[1] = <qai_root>
# app_server 안에서 마운트되면 이미 sys.path 에 있지만, 단독 실행(stdio 등)도 되게 보정.
_QAI_ROOT = Path(__file__).resolve().parents[1]
if str(_QAI_ROOT) not in sys.path:
    sys.path.insert(0, str(_QAI_ROOT))


def register(server) -> None:
    """MCP 서버에 툴을 등록한다.

    데코레이터 표기: fastmcp 는 `@server.tool`(괄호 없이)도 되고 `@server.tool()` 도 된다.
    mcp SDK 는 `@server.tool()` 형태다 → 양쪽 다 되는 `@server.tool()` 로 통일한다.
    """

    @server.tool()
    def qai_calculator(
        expression: Annotated[
            str, Field(description="계산할 수식. 숫자와 + - * / ( ) ** % 만 허용.")
        ],
    ) -> str:
        """수학 표현식을 계산한다. 예: '100 + 200', '(50 * 3) / 2', '2 ** 10', '100 % 7'."""
        # 기존 qai_tools.calculator(@tool)를 그대로 재사용 — 계산 로직을 중복 구현하지 않는다.
        from qai_tools.calculator import calculator
        return str(calculator.invoke({"expression": expression}))
