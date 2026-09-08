"""mail — 사내 Knox 메일 발송.

이 패키지에는 툴이 **하나뿐이고, 그 툴은 메일을 보내지 않는다.** 준비만 한다.
실제 발송은 사용자가 화면에서 [보내기] 를 눌렀을 때 app_server 가 하고, Knox API
클라이언트(qai_utils/knox_mail_api.py)는 그 경로에서만 불린다.

이유는 prepare_mail.py 상단에 적어 뒀다 — 요약하면, 툴에 confirm 인자를 두면
그것을 채우는 게 LLM 이라 확인 단계가 실제로는 없는 것과 같기 때문이다.
"""

from __future__ import annotations

from . import prepare_mail


def register(server) -> None:
    prepare_mail.register(server)
