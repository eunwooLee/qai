"""Hermes **세션-네이티브** stream_agent — langgraph_agent.stream_agent 의 드롭인 대체 (A1).

hermes_agent.py(/v1/runs, stateless)와 **출력 계약은 100% 동일**하되, 백엔드를 Hermes 의
세션 엔드포인트로 바꾼 버전이다. **app_server 가 쓰는 유일한 엔진**이다.

왜 세션인가 (A1)
────────────────────────────────────────────────────────────────────────────
- /v1/runs 는 stateless → 매 요청 conversation_history 를 우리가 통째로 주입해야 함.
- 세션(/api/sessions/{id}/chat/stream)은 Hermes 가 SessionDB 로 대화이력을 **직접 관리** →
  멀티턴/재질문이 Hermes 기본 machinery 로 처리되고, 뒤에 A2(멀티모델 턴 전환)로 확장 가능.

세션 경로 이벤트 스키마 — 실제 소스(gateway/platforms/api_server._handle_session_chat_stream)로 확인:
    run.started            {"user_message":{...}}
    message.started        {"message":{"id","role"}}
    assistant.delta        {"message_id","delta"}          ← 답변 토큰(=/v1/runs 의 message.delta)
    tool.progress          {"message_id","tool_name","delta"}  ← 추론(reasoning.available 을 여기로)
    tool.started           {"message_id","tool_name","preview","args"}
    tool.completed         {"message_id","tool_name",...}
    assistant.completed    {"content", ...}                ← 최종 답변 본문
    run.completed          {"messages"(턴 전사),"usage"}
    error                  {"message"}
    done                   {}                              ← 종료 센티넬
  프레이밍: `data: {json}\n\n` (SSE). chat/stream 은 **POST 1회로 바로 스트리밍**(runs 처럼
  POST 후 별도 GET /events 아님).

주의(실측 #2): reasoning 토큰단위 실시간 여부는 tool.progress 가 증분이냐 완결본이냐에 달림.
  이 파서는 **둘 다 안전**하다(증분이면 조각들이 누적, 완결본이면 한 조각). PoC 로 확정.

환경변수:
    HERMES_API_URL   기본 http://127.0.0.1:8642
    HERMES_API_KEY   = 게이트웨이 API_SERVER_KEY (Bearer)
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from urllib.parse import urlparse
from typing import AsyncGenerator, Optional

import httpx

from qai_utils.brand import BRAND as _BRAND

HERMES_API_URL = os.getenv("HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/")
HERMES_API_KEY = os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY", "")

# 게이트웨이는 보통 같은 서버(루프백)다. httpx 는 기본으로 HTTP(S)_PROXY 환경변수를 따르므로,
# 서버에 사내 프록시가 잡혀 있으면 127.0.0.1 호출까지 프록시로 나가 프록시가 403 으로 막는다
# ("The requested URL could not be retrieved … access control settings" → 세션 생성 실패 403).
# 루프백이면 환경변수의 프록시를 쓰지 않는다. 다른 호스트를 가리키면 예전처럼 따른다.
GATEWAY_TRUST_ENV = (urlparse(HERMES_API_URL).hostname or "") not in ("127.0.0.1", "localhost", "::1")

# 401 디버깅용 — 값은 절대 안 남기고 길이/앞자리만. uvicorn 이 실제로 이 프로세스에서
# 어떤 키를 물고 있는지(파일 내용이 아니라 "지금 메모리에 로드된 값")를 기동 로그로 즉시 확인.
if HERMES_API_KEY:
    print(f"[hermes] HERMES_API_URL={HERMES_API_URL}  "
          f"HERMES_API_KEY len={len(HERMES_API_KEY)} prefix={HERMES_API_KEY[:4]!r}", flush=True)
else:
    print("[hermes] WARNING: HERMES_API_KEY / API_SERVER_KEY 가 비어 있습니다 "
          "(.env 를 못 찾았거나 로드 전에 import 된 상태일 수 있음)", flush=True)


def _headers() -> dict:
    return {"Authorization": f"Bearer {HERMES_API_KEY}", "Content-Type": "application/json"}


# Hermes 툴 이름 → (material-symbol 아이콘, 한글 라벨).
# MCP 툴은 게이트웨이가 mcp__{서버}__ 접두사를 붙여 보내므로 모든 형태를 매핑한다
# (플러그인에 남아 있는 툴은 접두사 없이 온다).
#
# ⚠️ 키는 **등록명**(register 의 name=)과 글자 그대로 같아야 한다. 조회는
#    _TOOL_STAGE.get(tool, _DEFAULT_TOOL_STAGE) 라 안 맞아도 안 터지고 그냥
#    "Tool 실행 중" 으로 조용히 떨어진다 — 그래서 오래 안 들킨다. 실제로
#    "get_lot_info" 로 적혀 있었는데 등록명은 quality_lot_get_lot_info 라
#    LOT 조회 내내 라벨이 안 떴다. tests/test_tool_names.py 가 이걸 지킨다.
_TOOL_STAGE = {
    "query_quality_data":           ("database",             "데이터 조회 중"),
    "analyze_result":               ("query_stats",          "결과 분석 중"),
    "qai_find_sources":             ("search",               "이전 결과 찾는 중"),
    "qai_calculator":               ("calculate",            "계산 중"),
    "quality_lot_get_lot_info":     ("inventory_2",          "LOT 이력 조회 중"),
    "quality_lot_affect_lot":       ("call_split",           "Affect LOT 조회 중"),
    "quality_product_product_info": ("inventory",            "제품 정보 조회 중"),
    "espec_process_flow_pro_id":    ("account_tree",         "공정흐름도 조회 중"),
    "resolve_process_group":        ("account_tree",         "공정 확인 중"),
    # metro/anomaly 등록명은 tests/test_tool_names.py 가 사내 모듈이 있는 환경에서
    # 실제로 긁어낸 값이다(이 저장소에는 그 모듈이 없어 여기서는 확인되지 않는다).
    "quality_metro_extract_cpk_ppk":        ("rule",         "공정능력(Cpk/Ppk) 계산 중"),
    "quality_metro_get_spc_grade_item":     ("tune",         "SPC 등급 조회 중"),
    "quality_metro_spc_integrated_setting": ("tune",         "SPC 설정 조회 중"),
    "quality_anomaly_detect_iqr":           ("troubleshoot", "이상치 탐지 중(IQR)"),
    "quality_anomaly_detect_zscore":        ("troubleshoot", "이상치 탐지 중(Z-score)"),
    # ── 계측(metro) 나머지 ────────────────────────────────────────────────
    "quality_metro_distinct_count":         ("numbers",      "계측 WF 수 집계 중"),
    "quality_metro_metro_rate":             ("donut_small",  "계측률 조회 중"),
    "quality_metro_yms_fab_trend":          ("trending_up",  "YMS FAB 추이 조회 중"),
    "quality_metro_yms_fab_trend_joined":   ("stacked_line_chart", "YMS FAB 추이(결합) 조회 중"),
    "quality_metro_fab_metro_history":      ("straighten",   "FAB 계측 이력 조회 중"),
    # TMR-IL — 설비(Tool) 간 계측 산포 지수
    "quality_metro_tmr_il":                 ("scatter_plot", "TMR-IL 계산 중"),
    # ── 이상/인터락(abnormal) ─────────────────────────────────────────────
    "quality_abnormal_fmea_info":           ("checklist",    "FMEA 정보 조회 중"),
    "quality_abnormal_interlock":           ("block",        "인터락 조회 중"),
    "quality_abnormal_interlock_rate":      ("percent",      "인터락율 조회 중"),
    # ── 설비(eqp) ─────────────────────────────────────────────────────────
    "quality_eqp_eqp_info":                 ("precision_manufacturing", "설비 기준정보 조회 중"),
    "quality_eqp_eqp_down":                 ("power_off",    "설비 DOWN 이력 조회 중"),
    "quality_eqp_eqp_moving":               ("swap_horiz",   "설비 MOVING 조회 중"),
    "quality_eqp_eqp_step_arrg":            ("compare_arrows", "STEP 호환설비 조회 중"),
    "quality_eqp_fab_tracking_history":     ("history",      "FAB 트래킹 이력 조회 중"),
    "quality_eqp_workorder_pbm":            ("build_circle", "설비 작업지시(PBM) 조회 중"),
    # ── 사고(excursion) ───────────────────────────────────────────────────
    "quality_excursion_structured_excursion_list": ("list_alt", "사고 목록 조회 중"),
    "quality_excursion_tbt":                ("manage_search", "Excursion TBT 검색 중"),
    # ── 센서(fdc) ─────────────────────────────────────────────────────────
    "quality_fdc_sensor_integrated_spec":   ("sensors",      "FDC 센서 SPEC 조회 중"),
    # ── 제품/재공(product) ────────────────────────────────────────────────
    "quality_product_fab_inout":            ("import_export", "FAB 투입·산출 조회 중"),
    "quality_product_wip_summary":          ("pending_actions", "재공 현황 조회 중"),
    "quality_product_fra_list":             ("list",         "FRA 목록 조회 중"),
    # ── 수율(eds) ─────────────────────────────────────────────────────────
    "quality_eds_bin":                      ("grid_view",    "EDS 수율·BIN 조회 중"),
    "quality_eds_et_test":                  ("science",      "ET 테스트 데이터 조회 중"),
    "quality_eds_et_spc_integrated_setting": ("tune",        "ET SPC 설정 조회 중"),
    # ── 웨이퍼 LOSS(loss) ─────────────────────────────────────────────────
    "quality_loss_wafer_loss_tpss":         ("remove_circle", "웨이퍼 LOSS(TPSS) 조회 중"),
    # ── STEP 기준/매핑 ────────────────────────────────────────────────────
    "quality_step_seq":                     ("format_list_numbered", "STEP 기준정보 조회 중"),
    "quality_step_prc_metro_step_map":      ("alt_route",    "계측·생산 STEP 매핑 조회 중"),
    # ── 변경점/검증 ───────────────────────────────────────────────────────
    "quality_change_racb_info":             ("manage_history", "RACB 변경점 조회 중"),
    "quality_validation_column_check":      ("fact_check",   "컬럼값 검증 중"),
    "quality_validation_fdc_tttm":          ("monitor_heart", "FDC TTTM 검증 데이터 조회 중"),
    # ── 내부감사(internal_audit) ──────────────────────────────────────────
    "quality_internal_audit_action":        ("assignment",   "내부감사 조치 현황 조회 중"),
    # TTTM(Tool-To-Tool Matching) 검증 — 데이터 종류마다 아이콘을 달리 둔다.
    "quality_tmax_apc_tttm":          ("settings_suggest",       "TMAX APC TTTM 검증 데이터 조회 중"),
    "quality_tmax_alarm_tttm":        ("notification_important", "TMAX ALARM TTTM 검증 데이터 조회 중"),
    "quality_tmax_ec_tttm":           ("settings_applications",  "TMAX EC TTTM 검증 데이터 조회 중"),
    "quality_tmax_fdc_tttm":          ("monitor_heart",          "TMAX FDC TTTM 검증 데이터 조회 중"),
    "quality_tmax_mcc_tttm":          ("developer_board",        "TMAX MCC TTTM 검증 데이터 조회 중"),
    # NPW(비제품 웨이퍼) 검증 — NAMAS S3 데이터 통합 조회
    "quality_npw_namas":                    ("layers",                 "NAMAS 데이터 조회 중"),
    # 라벨이 "발송 중" 이면 안 된다 — 이 툴은 보내지 않는다. 확인 카드를 띄울 뿐이고
    # 실제 발송은 사용자가 [보내기] 를 누른 뒤 app_server 가 한다.
    "qai_prepare_mail":             ("outgoing_mail",        "메일 준비 중"),
    # 아직 등록된 툴이 없는 이름들 — quality/__init__ 의 _PENDING 도메인이
    # 들어오면 살아난다. 등록명을 확인할 방법이 없어 그대로 둔다.
    "audit_alarm":                  ("notifications_active", "알람 이력 조회 중"),
    "search_quality_documents":     ("auto_stories",         "문서 검색 중"),
}
# MCP 서버가 셋이라 접두사도 셋이다
# (qai=가벼운 툴 /mcp, qaisql=SQL /mcp-sql, qairag=문서 검색 /mcp-rag).
# 서버를 나눈 이유는 동시성 예산 분리다 — mcp_server/__init__.py 상단 참고.
# ⚠️ 서버를 추가하면 이 목록에도 넣어야 한다. 안 넣으면 라벨이 조용히
#    "Tool 실행 중" 으로 떨어진다(위 경고의 그 사각지대).
for _p in ("mcp__qai__", "mcp__qaisql__", "mcp__qairag__"):
    _TOOL_STAGE.update({f"{_p}{k}": v for k, v in list(_TOOL_STAGE.items())
                        if not k.startswith("mcp__")})

# ── 플랫폼 툴(우리 MCP 서버 것이 아니다) ─────────────────────────────────────
# execute_code 는 Hermes 가 제공하는 툴이라 mcp__qai__ 접두가 붙지 않는다. 그래서
# 위 반복문 **뒤에** 넣는다 — 앞에 두면 붙을 일 없는 접두 변형만 두 개 늘어난다.
# 게이트웨이 버전에 따라 접두가 붙는 경우도 있어 그 형태까지 함께 깔아 둔다
# (.hermes/plugins/qai-data-reference 의 _is_execute_code 와 같은 판정 규칙이다 —
#  프로세스가 달라 상수를 공유할 수 없다. 한쪽을 고치면 다른 쪽도 볼 것).
_EXEC_TOOL_STAGE = ("terminal", "코드 실행 중")
for _name in ("execute_code", "code_execution"):
    _TOOL_STAGE[_name] = _EXEC_TOOL_STAGE
    for _p in ("mcp__qai__", "mcp__qaisql__", "mcp__qairag__"):
        _TOOL_STAGE[f"{_p}{_name}"] = _EXEC_TOOL_STAGE

# clarify(되묻기)도 Hermes 기본 툴이다. 답을 기다리는 동안 이 단계가 떠 있다 —
# 기본 라벨("Tool 실행 중")이면 사용자는 뭔가 도는 줄 알고 질문 카드를 지나친다.
_TOOL_STAGE["clarify"] = ("contact_support", "확인 요청 — 질문에 답해 주세요")
# 첨부 이미지·캡처 판독(Hermes vision_analyze — auxiliary.vision 모델). 기본 라벨이면 "Tool 실행 중" 으로 떠서
# 그림을 읽는 중인지 알 수 없다.
_TOOL_STAGE["vision_analyze"] = ("image_search", "이미지 판독 중")

_DEFAULT_TOOL_STAGE = ("build", "Tool 실행 중")
_ANALYZE_STAGE = ("psychology", "질문 분석 중")

# AGENTS.md 로드 여부나 Tool 결과 언어와 무관하게 최종 사용자 응답을 한국어로 고정한다.
_KOREAN_RESPONSE_INSTRUCTION = """[필수 응답 언어 지침]
최종 답변과 Tool 결과의 해석·요약은 반드시 자연스러운 한국어로 작성한다.
Tool 결과, 문서 원문, 오류 메시지 또는 이전 답변이 영어여도 설명과 결론은 한국어로 작성한다.
SQL, 코드, 컬럼명, LOT ID, 고유명사 등 원문 유지가 필요한 식별자만 그대로 둔다.
영어로 사고 과정이나 답변을 이어 쓰지 않는다."""


def _done(answer: str, *, label: str, detail: str, model: Optional[str],
          last_node: Optional[str], usage: Optional[dict] = None,
          reasoning: Optional[list] = None, artifacts: Optional[list] = None) -> dict:
    """프론트가 받는 최종 이벤트를 만든다(턴당 1회)."""
    # detail 은 상태줄(AssistantStatus)에 그대로 뜨는 **짧은 문구**다. 답변 본문을 넣으면
    # 안 된다(답변은 message.content / insights 로 렌더된다). 안전하게 한 줄·길이 제한.
    detail_line = (detail or "").splitlines()[0][:80] if detail else ""
    payload = {"status": {"label": label, "detail": detail_line, "model": model or "gpt-oss"}}
    if usage:
        payload["usage"] = usage
    # 추론 누적본을 payload 에 실으면 app_server 가 메시지에 그대로 저장한다
    # → 새로고침/재접속 후에도 '추론 과정' 패널이 남는다(영속).
    if reasoning:
        payload["reasoning"] = reasoning
    # 답변은 **항상** insights 로 싣는다 → 기존 InsightCard(마크다운 카드)에 담긴다.
    # (insights 가 있으면 프론트가 answer-group 카드를 렌더 → 인사말/일반답변도 카드로 뜸)
    if answer:
        payload["insights"] = [answer]
    # 툴이 되쏜 카드 재료 — **배열**로 싣는다(질문 1개 → 툴 여러 개 → 카드 여러 장).
    # 각 원소: {"id"(8자리 핸들), "sql", "result_id", "tabs", "keywords", "title", "rows"}
    # 순서 = 툴 호출 순서 = 화면 카드 순서.
    # (예전엔 payload 최상위에 sql/result_id 를 하나씩 얹어 두 번째 툴 결과가 첫 번째를
    #  덮어썼다. 프론트는 옛 메시지도 읽어야 하므로 그 형태를 계속 이해한다 —
    #  App.jsx 의 normalizeArtifacts 참고.)
    if artifacts:
        payload["artifacts"] = artifacts
    return {"event": "done", "answer": answer, "payload": payload, "last_node": last_node}


def _dedup_reasoning(parts: list, answer: str) -> list:
    """최종 답변과 중복인 '추론' 조각 제거.

    Hermes(conversation_loop)는 reasoning 을 content 가 있는 **모든** assistant 메시지에
    대해 발화한다 — 최종 답변 텍스트도 500자 컷으로 한 번 더 온다. 그대로 두면 추론
    패널에 답변이 복제되어 보이므로, 답변의 앞부분과 일치하는 조각은 걷어낸다.
    """
    if not parts:
        return parts
    a = (answer or "").strip()
    out = []
    for p in parts:
        ps = (p or "").strip()
        if ps and a and (a.startswith(ps[:400]) or ps.startswith(a[:400])):
            continue  # 답변 중복분
        out.append(p)
    return out


# 프론트/앱이 보내는 모델 표기(대소문자·공백 제각각)를 config 의 model_routes alias 로
# 정규화한다. 매칭되는 route 가 게이트웨이에 없으면(=아직 미설정) 게이트웨이가 무시하고
# 기본 모델로 답하므로, 값이 뭐든 보내도 안전하다.
#
# 모델별 짝은 **models.yaml** 에서 만든다(name·alias 와 그 변형: GaussO3.7 → gausso3.7 /
# gausso3-7 / gausso37). 여기 남는 건 models.yaml 에 없는 옛 표기뿐이다.
_MODEL_ALIAS_EXTRA = {
    "gpt-oss": "gpt-oss", "gpt_oss": "gpt-oss", "gptoss": "gpt-oss",
    "codellm": "CodeLLMMax",
    "codellm-max": "CodeLLMMax", "codellm-pro": "CodeLLMPro", "codellm-fast": "CodeLLMFast",
}


def _alias_table() -> dict:
    from qai_utils import model_registry
    table = dict(_MODEL_ALIAS_EXTRA)
    table.update(model_registry.alias_map())
    # 버전 없이 "Gauss" 라고만 오면 기본 모델의 별칭으로.
    default = model_registry.get(model_registry.default_model())
    if default:
        table.setdefault("gauss", str(default["alias"]))
    return table


# 테스트·진단용 스냅숏(실제 정규화는 _model_alias 가 매번 models.yaml 을 본다).
_MODEL_ALIAS = _alias_table()


def _model_alias(model: Optional[str]) -> Optional[str]:
    if not model or not isinstance(model, str) or not model.strip():
        return None
    key = model.strip().lower().replace(" ", "-")
    # ⚠️ 모르는 이름은 **낮추지 않고 그대로** 돌려준다. route 키는 대소문자를 가리는데
    #    예전엔 소문자로 낮춰서 내보내 CodeLLMMax 같은 이름이 영영 안 맞았다.
    #    맞는 route 가 없으면 게이트웨이가 기본 모델을 쓰므로, 그대로 보내도 안전하다.
    return _alias_table().get(key, model.strip())


# ── 도메인 그라운딩 (langgraph_agent 에 있던 것을 세션 경로로 이식) ────────────
# 기존 LangGraph 경로는 앞단에서 도메인 용어·개념(domain_overview)과 값 해석 규칙
# (common_context)을 프롬프트에 주입하고, 질문 자체에도 용어집 매핑(apply_grounding)을
# 적용했다. 세션 경로(A1)엔 이게 빠져 있어 "스노우 제품" 같은 사내 용어를 못 알아듣거나
# 코드값을 지어내는 문제가 있었다. 여기서 동일하게 주입한다.
#
# 여기 넣는 것은 **매 질문에 필요한 것만**이다. 사용법·데이터 안내(capabilities,
# guide.md+data.md ≈4KB)는 "뭘 할 수 있어?" 류 메타 질문에만 필요하므로 매 턴 붙이지
# 않고 qai-capabilities 스킬로 뺐다(Hermes progressive disclosure — 필요할 때만 로드).
# 반면 도메인 용어·개념은 질문 해석의 전제라 스킬로 빼면 순환 문제가 생겨(도메인을
# 몰라야 도메인이 필요한지 판단) 여기서 매 턴 준다. ≈800토큰.


def _thread_id_instruction(thread_id: str) -> str:
    """MCP 툴에 상관키(thread_id)를 넘기게 하는 지시문.

    왜 프롬프트로 주는가
    ───────────────────────────────────────────────────────────────────────────
    MCP 툴은 **선언한 파라미터만** 받고, Hermes 는 MCP 서버로 세션 정보를 보내지 않는다
    (tools/mcp_tool.py 확인 — config 의 정적 headers + protocol version 만 전송).
    반면 게이트웨이 내장 플러그인은 kwargs['session_id'] 로 이 값을 공짜로 받았다.
    → MCP 경로에서는 에이전트가 파라미터로 채워주는 수밖에 없어, 여기서 값을 알려준다.

    이 값이 없으면 조회 자체는 되지만 **진행 표시와 결과 표/SQL 카드가 화면에 안 뜬다**
    (app_server 가 thread_id 로 아티팩트를 해당 대화에 매칭하기 때문).
    """
    return (
        "[대화 ID — 도구 호출 시 필수]\n"
        f"현재 대화 ID: {thread_id}\n"
        "데이터 조회 도구에 thread_id 파라미터가 있으면 **반드시 위 값을 그대로** 전달한다.\n"
        "이 값이 있어야 조회 진행 상황과 결과 표가 사용자 화면에 표시된다.\n"
        "값을 지어내거나 바꾸지 않는다. 사용자에게 이 ID 를 언급하지도 않는다."
    )


# 결과 손잡이(ref) 사용법. 조회 툴이 표를 파일로 저장하고 요약만 돌려주므로,
# 표 자체를 더 봐야 하는 후속 질문은 analyze_result 로 다시 열어야 답할 수 있다.
# 매 턴 들어가는 문구라 짧게 유지한다.
_RESULT_REF_INSTRUCTION = (
    "[결과 손잡이(ref)]\n"
    "조회 도구는 결과를 파일로 저장하고 8자리 ref 를 돌려준다(표 전체는 반환하지 않는다).\n"
    "저장된 표를 더 들여다봐야 하면 analyze_result 에 그 ref 를 **글자 그대로** 전달한다.\n"
    "결과가 여러 개면 각 결과의 title 을 보고 알맞은 ref 를 고른다. ref 를 지어내지 않는다.\n"
    "조회가 **잘못돼서 다시 조회**하는 경우에는 supersedes 에 그 잘못된 조회의 ref 를 넣는다 "
    "(버려진 표가 화면에 남지 않게). 서로 다른 것을 조회할 때는 넣지 않는다 — 둘 다 보여야 한다.\n"
    "사용자에게 ref 값을 노출하지 않는다."
)


def _domain_system_prompt(thread_id: Optional[str] = None) -> str:
    """한국어 지침 + 값 해석 규칙 + 도메인 배경지식(+대화 ID)을 합쳐 반환.

    도메인 파일이 없거나 import 가 실패해도 한국어 지침만으로 안전하게 동작한다
    (그라운딩은 '있으면 더 좋은' 부가 정보이지 필수 의존성이 아니다).
    """
    parts = [_KOREAN_RESPONSE_INSTRUCTION]
    try:
        from qai_utils.domain_context import common_context, domain_overview
        for fn in (common_context, domain_overview):
            try:
                text = (fn() or "").strip()
            except Exception as e:
                print(f"[hermes] 도메인 컨텍스트 조각 실패(건너뜀) "
                      f"{getattr(fn, '__name__', fn)}: {e!r}", flush=True)
                text = ""
            if text:
                parts.append(text)
    except Exception as e:
        # 도메인 컨텍스트 없이도 동작한다. 다만 통째로 빠지면 답변 품질이
        # 떨어지는데 화면에는 표시가 없다 — 로그가 유일한 단서다.
        print(f"[hermes] 도메인 컨텍스트 없이 진행: {e!r}", flush=True)
    if thread_id:
        parts.append(_thread_id_instruction(thread_id))
    parts.append(_RESULT_REF_INSTRUCTION)
    return "\n\n".join(parts)


def _ground_question(text: str) -> str:
    """질문에 용어집 매핑을 적용한다(예: "스노우 제품" → "SNOW(스노우) 제품").
    LLM 없이 코드로 확정 처리하므로 정확·무비용. 실패 시 원문 그대로."""
    try:
        from qai_utils.domain_context import apply_grounding
        return apply_grounding(text) or text
    except Exception as e:
        # 원문으로 넘기는 건 맞다(질문이 막히면 안 된다). 다만 용어 치환이
        # 통째로 안 먹는데 화면에는 표시가 없어, 로그가 유일한 단서다.
        print(f"[hermes] 용어집 적용 실패(원문 사용): {e!r}", flush=True)
        return text


def _parse_sse_block(block: str) -> Optional[dict]:
    """SSE 블록에서 data: JSON 파싱. event: 라인이 따로 있으면 data 에 병합.

    세션 스트림은 payload.event 로 종류를 실어주지만(_event_payload), 방어적으로
    `event:` 라인도 함께 읽어 data 에 없으면 채운다. keepalive(`: ...`)/빈 블록 → None.
    """
    event_name = None
    data_line = None
    for line in block.split("\n"):
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_line = line[5:].strip()
    if not data_line:
        return None
    try:
        data = json.loads(data_line)
    except Exception:
        return None
    if isinstance(data, dict) and not data.get("event") and event_name:
        data["event"] = event_name
    return data


async def _ensure_session(client: httpx.AsyncClient, session_id: str,
                          model: Optional[str]) -> Optional[str]:
    """세션이 없으면 생성. 있으면(409) 그대로 재사용 → 멀티턴 이력이 이어진다.

    반환: 에러 메시지(문자열) 또는 None(성공).
    """
    body: dict = {"id": session_id}
    if model:
        body["model"] = model
    try:
        r = await client.post(f"{HERMES_API_URL}/api/sessions", headers=_headers(),
                              json=body, timeout=30)
    except httpx.HTTPError as e:
        return f"세션 생성 연결 오류: {e}"
    if r.status_code == 409:
        return None  # 이미 존재 = 정상(같은 thread 의 다음 턴)
    if r.status_code >= 400:
        return f"세션 생성 실패 {r.status_code}: {r.text[:200]}"
    return None


async def stream_agent(
    content: str,
    model: Optional[str] = None,
    history=None,
    thread_id: Optional[str] = None,
) -> AsyncGenerator[dict, None]:
    """Hermes 세션으로 한 턴을 돌리며 진행 stage/token/reasoning → 최종 done 을 yield.

    출력 계약은 hermes_agent.stream_agent 와 동일(프론트 무변경):
        {"event":"stage",  "node","icon","label"}
        {"event":"token",  "delta"}
        {"event":"reasoning","delta"}
        {"event":"answer_reset"}            ← 툴 호출 직전의 중간 말을 추론으로 옮겼다
        {"event":"done",   "answer","payload","last_node"}

    중간 말 처리 — 왜 추론 패널로 옮기나
    ───────────────────────────────────────────────────────────────────────────
    한 질문 안에서 모델은 여러 번 말한다("조회해 보겠습니다" → 툴 → … → 최종 답변).
    Hermes 는 그 말들을 전부 assistant.delta 로 이어서 흘리고, 끝에는 assistant.completed
    로 **마지막 답변만** 준다. 그래서 진행 중에는 해석 칸에 중간 말이 보이다가 done 에서
    최종 답변으로 바뀌는 순간 사라졌다.

    툴이 시작되면 그 직전까지 쌓인 말은 중간 말이 확실하다. 그 조각을 추론에 붙이고
    (reasoning 이벤트 — 재접속 때 replay 되고, done 에서 영속된다) 화면에는
    answer_reset 을 보내 해석 칸을 비운다. 해석 칸에는 최종 답변만 남는다.
    """
    # 세션 id = thread_id (상관키). fine_progress(quality_plugin) 도 이 값으로 되쏜다.
    session_id = thread_id or f"qai_{int(time.time())}_{uuid.uuid4().hex[:8]}"

    # 답변 언어 고정 + 도메인 그라운딩은 ephemeral system_message 로 준다
    # (대화이력 DB 를 오염시키지 않으면서 매 턴 확실히 적용된다).
    # history 는 세션이 native 로 관리하므로 여기서 주입하지 않는다(A1 의 핵심).
    # 질문 자체에도 용어집 매핑을 적용해 사내 용어를 코드와 함께 전달한다.
    body: dict = {"message": _ground_question(content),
                  "system_message": _domain_system_prompt(session_id)}
    # 멀티모델(A2): 선택 모델을 model_routes alias 로 실어보낸다. model_route_patch 가
    # 세션 경로에서 이 값을 route 로 주입한다(미설정이면 게이트웨이가 무시 → 기본 모델).
    alias = _model_alias(model)
    if alias:
        body["model"] = alias
    # 모델이 안 바뀔 때 1단계 확인용 — 화면이 보낸 이름과 게이트웨이로 보내는 별칭
    print(f"[model] 화면 선택={model!r} → 게이트웨이 model={alias!r}", flush=True)

    # segment = 마지막 툴 이후로 쌓인 답변 델타. 툴이 시작되면 중간 말로 보고 추론에 옮긴다.
    state = {"answer": "", "answer_stream": "", "segment": "", "reasoning_stream": "",
             "usage": {}, "errored": None}
    reasoning_parts: list = []          # tool.progress 완결본 폴백용
    artifacts: list = []                # 툴이 되쏜 답변 카드 재료(툴 호출당 1개)
    last_node_box = {"v": None}
    _SENTINEL = object()

    try:
        async with httpx.AsyncClient(timeout=None, trust_env=GATEWAY_TRUST_ENV) as client:
            err = await _ensure_session(client, session_id, model)
            if err:
                yield _done(f"AI 응답 오류: {err}", label=f"{_BRAND} · Error",
                            detail=err, model=model, last_node=None)
                return

            merged: "asyncio.Queue" = asyncio.Queue()

            async def _coarse() -> None:
                """세션 chat/stream(POST) SSE 를 파싱해 merged 로 흘린다."""
                try:
                    async with client.stream(
                        "POST", f"{HERMES_API_URL}/api/sessions/{session_id}/chat/stream",
                        headers=_headers(), json=body,
                    ) as resp:
                        if resp.status_code >= 400:
                            txt = (await resp.aread()).decode("utf-8", "replace")
                            state["errored"] = f"chat/stream {resp.status_code}: {txt[:200]}"
                            return
                        buffer = ""
                        async for chunk in resp.aiter_text():
                            buffer += chunk
                            while "\n\n" in buffer:
                                block, buffer = buffer.split("\n\n", 1)
                                evt = _parse_sse_block(block)
                                if not evt:
                                    continue
                                etype = evt.get("event")
                                if etype == "assistant.delta":
                                    # 답변 토큰 — 실시간 스트리밍(=/v1/runs message.delta).
                                    delta = evt.get("delta")
                                    if delta:
                                        state["answer_stream"] += delta
                                        state["segment"] += delta
                                        await merged.put({"event": "token", "delta": delta})
                                elif etype == "tool.progress":
                                    # tool.progress 는 두 종류로 온다(tool_name 으로 구분):
                                    #  · "_cot"      → 진짜 사고과정(reasoning_stream_patch 가
                                    #                  agent.reasoning_callback 로 흘린 실시간 CoT델타)
                                    #  · "_thinking" → 답변 content echo(reasoning.available 원본).
                                    #                  answer 와 중복이라 추론패널엔 안 씀(무시).
                                    delta = evt.get("delta") or ""
                                    if delta and evt.get("tool_name") == "_cot":
                                        state["reasoning_stream"] += delta
                                        reasoning_parts.append(delta)
                                        await merged.put({"event": "reasoning", "delta": delta})
                                elif etype == "tool.started":
                                    # 툴 직전까지의 말 = 중간 말 → 추론으로 옮기고 해석 칸을 비운다.
                                    interim = state["segment"].strip()
                                    state["segment"] = ""
                                    if interim:
                                        moved = f"\n\n{interim}\n\n"
                                        state["reasoning_stream"] += moved
                                        reasoning_parts.append(moved)
                                        await merged.put({"event": "reasoning", "delta": moved})
                                        await merged.put({"event": "answer_reset"})
                                    tool = evt.get("tool_name") or ""   # 세션은 tool_name 필드
                                    icon, label = _TOOL_STAGE.get(tool, _DEFAULT_TOOL_STAGE)
                                    last_node_box["v"] = tool or last_node_box["v"]
                                    await merged.put({"event": "stage", "node": tool,
                                                      "icon": icon, "label": label})
                                elif etype == "assistant.completed":
                                    state["answer"] = evt.get("content", "") or state["answer"]
                                elif etype == "run.completed":
                                    state["usage"] = evt.get("usage", {}) or state["usage"]
                                    if not state["answer"]:
                                        # 폴백: 턴 전사에서 마지막 assistant 메시지.
                                        msgs = evt.get("messages")
                                        if isinstance(msgs, list):
                                            for m in reversed(msgs):
                                                if isinstance(m, dict) and m.get("role") == "assistant" \
                                                        and isinstance(m.get("content"), str):
                                                    state["answer"] = m["content"]
                                                    break
                                elif etype == "error":
                                    state["errored"] = evt.get("message") or "session chat failed"
                finally:
                    await merged.put(_SENTINEL)

            async def _fine() -> None:
                """quality_plugin 이 되쏜 SQL 세부 진행(fine_progress 큐)을 merged 로 합류."""
                if not thread_id:
                    return
                try:
                    from hermes_bridge.fine_progress import get_fine_queue
                except Exception:
                    return
                q = get_fine_queue(thread_id)
                try:
                    while True:
                        item = await q.get()
                        if item:
                            await merged.put(item)  # 이미 {event:stage,...} 로 매핑돼 옴
                except asyncio.CancelledError:
                    pass

            coarse_task = asyncio.create_task(_coarse())
            fine_task = asyncio.create_task(_fine())

            # 시작 즉시 '질문 분석 중' 한 컷(기존 UX 동일).
            yield {"event": "stage", "node": "agent",
                   "icon": _ANALYZE_STAGE[0], "label": _ANALYZE_STAGE[1]}
            try:
                while True:
                    item = await merged.get()
                    if item is _SENTINEL:   # coarse 종료 = 턴 완료
                        break
                    yield item
            finally:
                for t in (coarse_task, fine_task):
                    t.cancel()
                await asyncio.gather(coarse_task, fine_task, return_exceptions=True)
                if thread_id:
                    try:
                        from hermes_bridge.fine_progress import drop_fine_queue, pop_artifacts
                        artifacts = pop_artifacts(thread_id)
                        drop_fine_queue(thread_id)
                    except Exception as e:
                        print(f"[hermes] 카드 회수/정리 실패(무시) "
                              f"thread={thread_id!r}: {e!r}", flush=True)
    except httpx.HTTPError as e:
        yield _done(f"Hermes 연결 오류: {e}", label=f"{_BRAND} · Error",
                    detail=str(e), model=model, last_node=last_node_box["v"])
        return

    if state["errored"]:
        yield _done(f"AI 응답 오류: {state['errored']}", label=f"{_BRAND} · Error",
                    detail=str(state["errored"]), model=model, last_node=last_node_box["v"])
        return

    # completed 가 비었을 때의 폴백은 **마지막 조각**이다. answer_stream 은 중간 말까지
    # 다 이어 붙인 것이라, 그걸 쓰면 추론으로 옮긴 말이 답변에 다시 들어간다.
    answer = state["answer"] or state["segment"].strip() or "분석 완료"
    # 추론 패널 영속본: 스트리밍으로 누적한 추론. 답변과 중복인 조각(완결본 echo)은 제거.
    reasoning_final = None
    if state["reasoning_stream"].strip():
        cleaned = _dedup_reasoning([state["reasoning_stream"]], answer)
        reasoning_final = cleaned or None
    elif reasoning_parts:
        reasoning_final = _dedup_reasoning(reasoning_parts, answer) or None
    # 카드가 여러 장이면 개수를 붙인다("데이터 응답 · 2건").
    status_detail = f"데이터 응답 · {len(artifacts)}건" if len(artifacts) > 1 else (
        "데이터 응답" if artifacts else "일반 응답")
    yield _done(answer, label=f"{_BRAND} · Hermes", detail=status_detail,
                model=model, last_node=last_node_box["v"], usage=state["usage"],
                reasoning=reasoning_final, artifacts=artifacts)
