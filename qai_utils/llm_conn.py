"""모델 이름 → LLM 접속 설정. **직접 LLM 을 부르는 곳은 전부 여기를 쓴다.**

왜 한 곳에 모으나
───────────────────────────────────────────────────────────────────────────────
직접 ChatOpenAI 를 만드는 곳이 여럿이다(SQL 파이프라인, RAG 리랭킹). 각자 헤더를
박아 두면 모델을 바꿀 때 한쪽만 고쳐진다 — 실제로 그랬다. GPT-OSS 를 목록에서
빼자 리랭커만 옛 환경변수를 보고 있어서, 아무 에러 없이 **리랭킹이 꺼진 채로**
1차 검색 순서가 그대로 나갔다. 조용한 고장이라 아무도 모른다.

접속 방식이 두 가지다
───────────────────────────────────────────────────────────────────────────────
  apigw   : 사내 APIGW. x-dep-ticket 헤더로 인증한다(OPENAI_API_KEY 는 가짜).
  codellm : 별도 게이트웨이(llm-gateway). JWT 로 인증하고 X-Client-API-Key 를
            같이 보내며 **TLS 검증을 끈다**. x-dep-ticket 은 안 쓴다.

방식 자체를 표에 넣는 이유는, 예전처럼 헤더를 박아 두면 CodeLLM 에도 x-dep-ticket 을
들고 가서 401 을 받기 때문이다.

게이트웨이(웹 대화) 설정은 따로다
───────────────────────────────────────────────────────────────────────────────
이 파일은 **우리가 직접 띄우는 LLM** 만 정한다. 웹 대화는 Hermes 게이트웨이를 지나가고
그쪽은 .hermes/config.yaml 의 custom_providers + model_routes 를 본다. 한쪽만 바꾸면
UI 에서 골라도 한쪽만 바뀐다. tests/test_model_list.py 가 둘이 어긋나는지 검사한다.

프록시: LLM 호스트가 NO_PROXY 에 **반드시** 들어가야 한다
───────────────────────────────────────────────────────────────────────────────
HTTPS_PROXY/HTTP_PROXY 가 설정된 환경에서 LLM 호스트가 NO_PROXY 에 없으면,
요청이 사내 프록시로 나가 차단 안내 **HTML** 을 받는다. openai SDK 는 JSON 을
기대하다 그것을 받고 403 으로 올린다:

    PermissionDeniedError: <!DOCTYPE html ...><title>전사 차단</title>...

에러가 인증 문제처럼 보여서 토큰만 한참 의심하게 된다. 실제로 SQL 파이프라인의
모든 LLM 노드가 이걸로 죽었고, 증상은 "SQL 이 안 만들어진다" 로만 보였다.

    NO_PROXY=openapi.samsung.net,apigw.samsungds.net,llm-gateway.samsungds.net,localhost,127.0.0.1
             └ 메일 게이트웨이      └ APIGW(GaussO4.1)  └ CodeLLM 게이트웨이

⚠️ **메일과 LLM 은 도메인이 다르다.** 메일은 samsung.net, LLM 은 samsungds.net 이다.
   `.samsung.net` 을 적어도 samsungds.net 은 매칭되지 않는다 — 실제로 메일만 나가고
   SQL 만 차단되는 상태가 이렇게 만들어졌다. 도메인으로 적으려면 둘 다 필요하다
   (.samsung.net,.samsungds.net).

표기는 세 형태를 모두 받는다(samsungds.net / .samsungds.net / *.samsungds.net) —
판정은 qai_utils/proxy_bypass.py 가 하고, 우회할 때는 httpx 가 환경변수를 아예 못
보게 한다(trust_env=False). httpx 스스로는 `*.도메인` 을 못 알아본다.

기동 후 첫 호출에 어떤 경로로 나가는지 한 줄 찍는다 — "NO_PROXY 를 고쳤나" 가
아니라 "이 프로세스가 실제로 우회하나" 가 알고 싶은 것이다:

    [llm] GaussO4.1 프록시 경로: 직접 연결(trust_env=off) ... NO_PROXY=...

⚠️ 이 모듈은 무거운 의존성을 module-level 로 import 하지 않는다(os/uuid/httpx 만).
   RAG MCP 서버처럼 langchain 을 늦게 부르는 곳에서도 그대로 쓸 수 있어야 한다.
"""

from __future__ import annotations

import os
import uuid

# 모델을 추가하려면 **여기 한 줄**만 넣는다. UI 목록(frontend/src/App.jsx 의 MODELS)과
# 이름이 정확히 같아야 한다 — 다르면 조회가 빗나가 기본 모델로 돈다.
MODEL_ENV: dict[str, dict] = {
    "GaussO4.1": {
        "auth": "apigw",
        "base_url_env": "API_BASE_URL_GAUSSO4.1",
        "model_env": "LLM_MODEL_GAUSSO4.1",
    },
    # CodeLLM 3종은 게이트웨이가 같고 모델 이름만 다르다. 모델 이름은 .env 에 또 적게
    # 하지 않는다 — .hermes/config.yaml 의 model 값과 같은 글자다.
    "CodeLLMMax": {
        "auth": "codellm",
        "base_url_env": "API_BASE_URL_CODELLM",
        "model": "CodeLLMMax",
    },
    "CodeLLMPro": {
        "auth": "codellm",
        "base_url_env": "API_BASE_URL_CODELLM",
        "model": "CodeLLMPro",
    },
    "CodeLLMFast": {
        "auth": "codellm",
        "base_url_env": "API_BASE_URL_CODELLM",
        "model": "CodeLLMFast",
        # SQL 파이프라인에서 제외한다. 뒤에 붙은 모델(ornith-1.5-35b)이 제약 디코딩
        # 문법 Tier 1 만 지원해서, 노드마다 Pydantic 스키마로 답을 받는 이 파이프라인을
        # 못 돈다(열린 dict 를 400 으로 거절 — structured_output_method 주석 참고).
        # Max·Pro 는 같은 질의가 멀쩡히 돈다. 빠른 대신 간단한 답변용으로 쓴다.
        "structured_output": False,
    },
}

# 아무것도 안 골랐을 때 쓰는 모델. 웹(app_server.py)·게이트웨이(.hermes/config.yaml)와
# 같아야 한다 — 다르면 "고르지 않았을 때" 웹과 SQL 이 서로 다른 모델로 답한다.
DEFAULT_MODEL_NAME = "GaussO4.1"


_WARNED: set = set()


def _warn_once(key: str, message: str) -> None:
    """같은 경고는 프로세스당 한 번만 찍는다.

    initialize_sql_agent_graph 는 **질의마다** 불리고, 그 안에서 build_llm_kwargs 를
    두 번(llm, validator_llm) 부른다. 그대로 두면 질의 하나에 같은 줄이 두 번 찍히고,
    질의가 쌓이면 로그가 이 줄로 덮여 정작 봐야 할 것이 묻힌다. 설정이 비었다는
    사실은 한 번만 알면 충분하다(고치려면 재기동해야 하므로 그때 다시 찍힌다).

    key 에 변수 이름을 넣으므로 **다른** 문제는 따로 한 번씩 찍힌다.
    """
    if key in _WARNED:
        return
    _WARNED.add(key)
    try:
        print(message, flush=True)
    except Exception:                                             # noqa: BLE001
        pass                                  # 로그가 본 기능을 깨뜨리면 안 된다


_HTTP_CLIENTS: dict = {}


def _http_clients(verify: bool = True, trust_env: bool = True):
    """httpx 클라이언트 한 쌍. (verify, trust_env) 조합마다 하나씩 재사용한다.

    ⚠️ 매번 새로 만들면 안 된다. initialize_sql_agent_graph 는 **질의마다** 불리고
       여기서 만든 클라이언트는 아무도 닫지 않는다 — 커넥션 풀이 계속 쌓여 소켓과
       파일 디스크립터가 샌다. 재사용해도 안전하다(상태가 없다).

    trust_env=False 는 프록시 우회다. httpx 는 NO_PROXY 의 `*.도메인` 표기를
    못 알아본다(all://**.도메인 으로 번역돼 매칭이 안 된다) — 그러면 값을 제대로
    넣고도 사내 프록시로 나가 전사 차단 HTML 을 받고, openai SDK 가 그것을
    PermissionDeniedError 로 올린다. 판정은 우리가 하고, 우회할 때는 라이브러리가
    환경변수를 아예 못 보게 한다.
    """
    key = (bool(verify), bool(trust_env))
    if key not in _HTTP_CLIENTS:
        import httpx
        _HTTP_CLIENTS[key] = (
            httpx.Client(verify=verify, trust_env=trust_env),
            httpx.AsyncClient(verify=verify, trust_env=trust_env),
        )
    return _HTTP_CLIENTS[key]


def _insecure_http_clients():
    """TLS 검증을 끈 클라이언트 한 쌍. 옛 이름 — _http_clients 로 위임한다."""
    return _http_clients(verify=False, trust_env=True)


def _bypass_proxy(base_url: str, model_name: str) -> bool:
    """이 주소를 프록시 없이 직접 부를지. 판정 규칙은 proxy_bypass 한 곳에 있다.

    왜 매 호출에서 로그를 남기지 않고 한 번만 남기나 — 질의마다 찍히면 시끄럽지만,
    한 번은 반드시 보여야 한다. "NO_PROXY 를 고쳤나" 가 아니라 "이 프로세스가
    실제로 우회하고 있나" 가 알고 싶은 것이기 때문이다(메일 쪽에서 같은 교훈).
    """
    from qai_utils.proxy_bypass import no_proxy_value, should_bypass_proxy

    bypass = should_bypass_proxy(base_url)
    proxy_env = next(
        (v for v in (os.getenv("HTTPS_PROXY"), os.getenv("https_proxy"),
                     os.getenv("HTTP_PROXY"), os.getenv("http_proxy")) if v),
        "",
    )
    if bypass:
        route = "직접 연결(trust_env=off)"
    elif proxy_env:
        # 프록시가 설정돼 있는데 이 호스트는 NO_PROXY 에 없다 — 차단될 자리다.
        # 여기서 시끄럽게 말해 두지 않으면, 나중에 PermissionDeniedError 안의
        # 차단 HTML 을 인증 오류로 읽고 토큰만 의심하게 된다.
        route = ("⚠️ 프록시 경유 — 이 호스트가 NO_PROXY 에 없다. 사내 프록시가 막으면 "
                 "차단 HTML 이 PermissionDeniedError 로 올라온다. "
                 ".env 의 NO_PROXY 에 이 호스트를 넣을 것")
    else:
        route = "직접 연결(프록시 환경변수 없음)"

    _warn_once(
        f"proxy:{model_name}:{base_url}",
        f"[llm] {model_name} 프록시 경로: {route} "
        f"base_url={base_url!r} "
        f"PROXY={proxy_env or '(없음)'} "
        f"NO_PROXY={no_proxy_value() or '(비어 있음)'}"
    )
    return bypass


def sql_model(model_name: str) -> str:
    """SQL 파이프라인에 **실제로** 쓸 모델 이름.

    구조화 출력을 못 하는 모델을 고르면 기본 모델로 바꿔 돌린다. 그 모델은 SQL 의
    모든 노드에서 400 을 받아 결과가 통째로 비는데, 사용자에게는 "데이터가 없다"
    처럼 보인다 — 답을 못 주느니 다른 모델로 답하는 편이 낫다.

    ⚠️ 웹 대화 자체는 사용자가 고른 모델 그대로 간다. 여기서 바뀌는 것은 SQL 툴
       안에서 도는 LLM 뿐이다(모델 선택이 툴까지 전달되는 경로는 model_handoff).
    """
    name = resolve(model_name)
    if MODEL_ENV[name].get("structured_output", True):
        return name
    _warn_once(f"nosql:{name}",
               f"[llm] {name} 은 SQL 파이프라인을 못 돈다(구조화 출력 미지원) — "
               f"이 툴 안에서는 {DEFAULT_MODEL_NAME} 으로 돌린다. "
               f"대화 자체는 고른 모델 그대로다")
    return DEFAULT_MODEL_NAME


def _norm_url(url: str | None) -> str:
    """주소 비교용 정규화. 끝 슬래시 하나로 갈리지 않게 한다.

    .env 에 적은 값과 ChatOpenAI 가 들고 있는 값은 끝 슬래시가 다를 수 있다
    (클라이언트가 붙인다). 그 차이로 게이트웨이 판별이 빗나가면 우회가 조용히
    꺼진다 — 에러는 엉뚱한 곳(구조화 출력 400)에서 난다.
    """
    return (url or "").strip().rstrip("/")


def structured_output_method(base_url: str | None) -> str | None:
    """with_structured_output 에 넘길 method. None 이면 라이브러리 기본값.

    왜 모델마다 달라야 하나 (실측 400)
    ───────────────────────────────────────────────────────────────────────────
    기본값은 response_format 에 json_schema 를 실어 보낸다. CodeLLM 게이트웨이는
    제약 디코딩 문법이 **Tier 1** 로 제한돼 있어 `properties` 가 없는 열린 객체를
    거부한다:

        response_format json_schema is not in the GPU grammar Tier 1 subset ...
        object must declare a 'properties' map in Tier 1

    우리 스키마에 그런 필드가 있다(둘 다 실제로 400 을 받은 노드다):

        KeywordCollectorOutput.keyword : Dict[str, Union[List[str], str]]
        SelectorOutput.join_plan       : List[Dict[str, Any]]

    Dict[str, X] 는 JSON Schema 로 {"type":"object","additionalProperties":…} 가
    되어 properties 가 없다. GaussO4.1(APIGW)은 받아 주지만 CodeLLM 은 못 받는다.

    그래서 CodeLLM 쪽만 function_calling 으로 보낸다 — 스키마를 response_format 이
    아니라 도구 인자로 싣는 방식이라 이 제약을 피할 수 있다.

    ⚠️ 이건 **우회**지 해결이 아니다. function_calling 으로도 같은 문법 제약에
       걸리면 스키마 자체를 고쳐야 한다(열린 dict → 항목 리스트). 그때는
       QAI_STRUCTURED_OUTPUT_METHOD=json_mode 로 임시로 넘길 수 있다.

    환경변수로 강제할 수 있다 — 게이트웨이 정책이 바뀌면 코드를 안 고치고 시험한다:
        QAI_STRUCTURED_OUTPUT_METHOD=function_calling | json_mode | json_schema
        QAI_STRUCTURED_OUTPUT_METHOD=default          (라이브러리 기본값으로)
    """
    forced = (os.getenv("QAI_STRUCTURED_OUTPUT_METHOD") or "").strip()
    if forced:
        return None if forced.lower() in ("default", "auto", "none") else forced

    url = _norm_url(base_url)
    if not url:
        return None                       # 모르면 건드리지 않는다

    # 모델 이름이 아니라 **주소**로 판단한다. 같은 프로세스에서 여러 질의가 서로
    # 다른 모델로 동시에 돌기 때문에, 모듈 전역에 "지금 모델"을 두면 섞인다.
    #
    # ⚠️ 주소는 **정규화해서** 비교한다. .env 값과 ChatOpenAI 가 들고 있는 값이
    #    끝 슬래시 하나로 달라질 수 있는데(클라이언트가 붙인다), 정확 일치로 보면
    #    그때 우회가 **조용히 꺼진다** — CodeLLM 에 json_schema 가 나가 모든 구조화
    #    출력 노드가 400 을 받고, 증상은 "SQL 이 안 만들어진다" 로만 보인다.
    codellm = {_norm_url(os.getenv(c["base_url_env"]))
               for c in MODEL_ENV.values() if c["auth"] == "codellm"}
    codellm.discard("")

    method = "function_calling" if url in codellm else None
    _warn_once(
        f"somethod:{url}",
        f"[llm] 구조화 출력 방식: {method or '라이브러리 기본값(json_schema)'} "
        f"(base_url={base_url!r}, CodeLLM 주소로 인식={url in codellm})"
    )
    return method


def resolve(model_name: str) -> str:
    """아는 이름이면 그대로, 모르면 기본 모델. 모를 때 조용히 넘기지 않는다."""
    if model_name in MODEL_ENV:
        return model_name
    print(f"[llm] 모르는 모델 이름 {model_name!r} — {DEFAULT_MODEL_NAME} 으로 실행합니다. "
          f"아는 이름: {', '.join(MODEL_ENV)}")
    return DEFAULT_MODEL_NAME


def build_llm_kwargs(model_name: str) -> dict:
    """모델 이름 → ChatOpenAI(**kwargs).

    ⚠️ TLS 검증을 끄는 경우 http_client 와 http_async_client 를 **둘 다** 넘겨야 한다.
       SQL 그래프는 async 로 도는데 sync 쪽만 주면 async 호출은 langchain 이 기본
       클라이언트를 새로 만들어 검증을 켠 채로 나가 인증서 오류로 죽는다.
    """
    name = resolve(model_name)          # 한 번만 부른다 — 두 번 부르면 경고도 두 번 찍힌다
    cfg = MODEL_ENV[name]

    base_url = (os.getenv(cfg["base_url_env"]) or "").strip()
    llm_model = (os.getenv(cfg["model_env"]) if cfg.get("model_env") else cfg.get("model")) or ""
    llm_model = llm_model.strip()

    if not base_url or not llm_model:
        # 비어 있으면 base_url=None 으로 ChatOpenAI 가 만들어져 사내 GW 가 아니라
        # api.openai.com 으로 나간다 → 인증 실패로 한참 헤맨다.
        need = cfg["base_url_env"] + (f" / {cfg['model_env']}" if cfg.get("model_env") else "")
        _warn_once(f"empty:{name}",
                   f"[llm] ⚠️ {name} 설정이 비어 있다 — .env 에 {need} 이 필요하다")

    kwargs: dict = {
        "base_url": base_url or None,
        "model": llm_model,
        "temperature": 0.0,
    }

    # 진단 콜백은 있으면 붙이고 없으면 넘어간다 — 이 모듈이 langchain 없이도
    # import 되어야 한다(RAG 서버 기동 경로).
    try:
        from qai_utils.llm_diag import llm_timing_handler
        kwargs["callbacks"] = [llm_timing_handler]
    except Exception:                                             # noqa: BLE001
        pass

    if cfg["auth"] == "codellm":
        jwt = (os.getenv("JWT") or "").strip()
        xkey = (os.getenv("XKey") or "").strip()
        # 두 값 다 .hermes/config.yaml 이 ${JWT} / ${XKey} 로 쓰는 것과 같은 변수다.
        # 게이트웨이(웹 대화)와 여기(SQL·리랭킹)가 같은 .env 를 봐야 둘 다 붙는다.
        if not jwt:
            _warn_once("empty:JWT",
                       "[llm] ⚠️ JWT 가 비어 있다 — CodeLLM 게이트웨이가 401 을 준다. "
                       ".env 에 `JWT=...` 를 넣을 것(.hermes/config.yaml 의 ${JWT} 와 같은 값). "
                       "JWT 는 만료되므로 나중에 401 이 보이면 먼저 이걸 의심할 것")
        if not xkey:
            # JWT 만 보고 있다가 XKey 를 빠뜨리면 같은 401 을 놓고 토큰만 계속 의심하게 된다.
            _warn_once("empty:XKey",
                       "[llm] ⚠️ XKey 가 비어 있다 — X-Client-API-Key 헤더가 빈 채로 나간다. "
                       ".env 에 `XKey=...` 를 넣을 것(.hermes/config.yaml 의 ${XKey} 와 같은 값)")
        # api_key 로 넘긴다(직접 Authorization 헤더를 넣지 않는다). 헤더로 넣으면
        # SDK 가 만드는 Authorization 과 둘이 겹쳐 어느 쪽이 이길지가 버전에 달린다.
        kwargs["api_key"] = jwt or "unset"
        kwargs["default_headers"] = {
            "X-Client-API-Key": xkey,
            "Prompt-Msg-Id": str(uuid.uuid4()),
            "Completion-Msg-Id": str(uuid.uuid4()),
        }
        # config.yaml 의 ssl_verify: false 와 같은 뜻. ChatOpenAI 에는 그런 인자가
        # 없어서 클라이언트를 직접 만들어 넘긴다.
        kwargs["http_client"], kwargs["http_async_client"] = _http_clients(
            verify=False, trust_env=not _bypass_proxy(base_url, name)
        )
    else:
        kwargs["default_headers"] = {
            "x-dep-ticket": os.getenv("CREDENTIAL_KEY") or "",
            "Send-System-Name": os.getenv("SEND_SYSTEM_NAME") or "",
            "User-Id": os.getenv("USER_ID") or "",
            "User-Type": os.getenv("USER_ID") or "",
            "Prompt-Msg-Id": str(uuid.uuid4()),
            "Completion-Msg-Id": str(uuid.uuid4()),
        }
        # APIGW 쪽도 프록시를 우회해야 한다. 여기서 클라이언트를 안 넘기면 SDK 가
        # 기본 클라이언트를 trust_env=True 로 만들어 환경변수 프록시를 그대로 탄다
        # — CodeLLM 만 챙기고 이쪽을 두면 모델을 바꿔도 똑같이 차단된다.
        if _bypass_proxy(base_url, name):
            kwargs["http_client"], kwargs["http_async_client"] = _http_clients(
                verify=True, trust_env=False
            )

    return kwargs
