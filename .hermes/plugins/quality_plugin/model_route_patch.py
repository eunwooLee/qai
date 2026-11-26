"""[선택 기능·제거 가능] 세션 경로(멀티모델/A2)용 model_routes 주입 몽키패치.

═══════════════════════════════════════════════════════════════════════════════
왜 필요한가
───────────────────────────────────────────────────────────────────────────────
Hermes 게이트웨이(0.18.2)는 요청 바디의 ``model`` 필드를 ``model_routes`` 설정과 매칭해
**한 게이트웨이가 여러 모델을 서빙**한다(gpt-oss / GaussO4.1 등). 그런데 이 라우팅은
/v1/runs·/v1/chat/completions·/v1/responses 핸들러에만 배선돼 있고,
**세션 엔드포인트**(POST /api/sessions/{id}/chat/stream)에는 배선돼 있지 않다
(설치된 소스로 확인 — _handle_session_chat_stream 은 _run_agent 를 route 없이 호출).

우리 웹 경로(React→FastAPI→Hermes)는 세션 엔드포인트(A1)를 쓰므로, 그대로면 프론트에서
어떤 모델을 골라 보내도 항상 기본 모델로만 답한다. 이 패치가 세션 경로에도 model_routes 를
연결해 **턴별 모델 선택 + 세션 맥락유지**(A2)를 가능케 한다.

═══════════════════════════════════════════════════════════════════════════════
무엇을 건드리나 (딱 두 곳, 핸들러 본체는 안 건드림 — 업그레이드 내성)
───────────────────────────────────────────────────────────────────────────────
1. 모듈 함수 gateway.platforms.api_server._session_chat_user_message
     세션 핸들러가 요청 바디를 파싱하며 호출하는 지점. 여기서 body["model"] 을
     ContextVar 에 포착한다(원본 동작은 그대로 위임).
2. APIServerAdapter._run_agent
     route 가 안 넘어왔을 때(=세션 경로) 위 ContextVar 의 model 로
     self._resolve_route(model) 를 불러 route 를 주입한다.
     (다른 경로는 이미 route 를 명시적으로 넘기므로 이 분기를 안 탄다)

두 곳 다 site-packages 를 **수정하지 않고** 런타임에서 감싸기만 한다. 이 파일과
__init__.py 의 apply 호출 한 줄만 지우면 완전 원복된다.

주의: ContextVar 는 요청별 asyncio 컨텍스트에 격리된다(세션 핸들러가 _session_chat_user_message
로 model 을 세팅한 뒤 asyncio.create_task 로 _run_agent 태스크를 만들 때 컨텍스트가 복사되어
전달됨). 세션이 아닌 경로는 이 함수를 안 부르므로 ContextVar 기본값(None)이라 무영향.

업그레이드 주의: 아래 심볼 의존.
  - gateway.platforms.api_server._session_chat_user_message(body, *, param=...)
  - APIServerAdapter._run_agent(self, ..., route=None)
  - APIServerAdapter._resolve_route(model_alias) -> route | None
방어적으로 감쌌으므로 심볼이 바뀌어 패치가 실패해도 게이트웨이는 정상 동작하고, 단지
세션 경로의 멀티모델 선택만 비활성(기본모델로 폴백)된다.
"""

from __future__ import annotations

import contextvars
import logging

logger = logging.getLogger(__name__)

_APPLIED = False

# 요청별로 세션 chat 의 body["model"](= model_routes alias)을 담는다.
_session_model: "contextvars.ContextVar[str | None]" = contextvars.ContextVar(
    "qai_session_model", default=None
)


def apply() -> bool:
    """게이트웨이 프로세스에서 1회 호출. 성공 True / 미적용(안전 실패) False."""
    global _APPLIED
    if _APPLIED:
        return True
    try:
        from gateway.platforms import api_server as _mod
        from gateway.platforms.api_server import APIServerAdapter
    except Exception as e:
        logger.debug("model_route_patch: API server 없음, 스킵 (%s)", e)
        return False

    if getattr(APIServerAdapter, "_qai_model_route_patched", False):
        _APPLIED = True
        return True

    # ── 패치 1: 세션 chat 바디 파싱 지점에서 model 포착 ────────────────────────
    _orig_user_msg = _mod._session_chat_user_message

    def _patched_user_msg(body, *, param: str = "message"):
        try:
            model = body.get("model") if isinstance(body, dict) else None
            _session_model.set(model.strip() if isinstance(model, str) and model.strip() else None)
        except Exception:
            _session_model.set(None)
        return _orig_user_msg(body, param=param)

    # ── 패치 2: route 미지정(세션 경로)일 때 포착한 model 로 route 주입 ──────────
    _orig_run_agent = APIServerAdapter._run_agent

    async def _patched_run_agent(self, *args, **kwargs):
        if kwargs.get("route") is None:
            try:
                alias = _session_model.get()
                if alias:
                    route = self._resolve_route(alias)
                    if route:
                        kwargs["route"] = route
                        logger.debug("model_route_patch: 세션 route 주입 alias=%s", alias)
                    # 모델이 안 바뀔 때 어디서 막혔는지 콘솔에서 바로 보이게(못 찾으면 조용히 기본 모델이라)
                    print(f"[model_route] 요청 model={alias!r} → "
                          + (f"route 적용 {str(route)[:160]}" if route
                             else "route 없음 → 기본 모델로 답함 (config.yaml model_routes 에 이 키가 있는지, 대소문자까지 확인)"),
                          flush=True)
            except Exception as e:
                print(f"[model_route] route 찾기 실패 → 기본 모델로 답함: {e!r}", flush=True)
        return await _orig_run_agent(self, *args, **kwargs)

    _mod._session_chat_user_message = _patched_user_msg
    APIServerAdapter._run_agent = _patched_run_agent
    APIServerAdapter._qai_model_route_patched = True
    _APPLIED = True
    logger.info("model_route_patch: 세션 경로 model_routes 주입 활성화(멀티모델)")
    print("[quality_plugin] model_route_patch 적용 — 세션 경로 멀티모델 ON", flush=True)
    return True
