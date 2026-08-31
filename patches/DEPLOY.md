# 배포 체크리스트 — Hermes 패치와 샌드박스

## 전제: 서버에서는 아무것도 못 돌린다

개발·운영 서버는 **배포만** 가능하다. 셸이 없어 `kubectl exec` 도, 패처를 손으로
돌리는 것도 안 된다. 그래서 모든 것이 두 가지 중 하나여야 한다:

| | 어디서 | 실패하면 |
|---|---|---|
| **적용** | 이미지 빌드 (`RUN`) | 빌드가 깨진다 → 애초에 배포가 안 된다 |
| **확인** | 기동 (`start-gateway.sh`) + `GET /api/diag/patches` | 게이트웨이는 뜨되 execute_code 만 막힌다. 이유는 HTTP 로 본다 |

패치는 site-packages 를 고치는 것이라 pip 재설치·이미지 재빌드·Hermes 업그레이드로
**조용히** 사라진다. 사라진 증상이 "코드 실행이 잘 됨" 이라 — 격리 없이 잘 되는
것이다 — 눈으로는 절대 안 보인다. 그래서 확인 경로를 따로 만들어 둔다.

---

## 1. Dockerfile

```dockerfile
# ① bubblewrap — execute_code 자식 프로세스 격리에 필요하다.
#    없으면 QAI_SANDBOX_EXEC=require 에서 execute_code 가 전부 거부된다.
#    coreutils(timeout) / util-linux(prlimit, setpriv) 도 필요한데
#    대부분의 베이스 이미지에는 이미 있다.
RUN apt-get update \
 && apt-get install -y --no-install-recommends bubblewrap coreutils util-linux \
 && rm -rf /var/lib/apt/lists/*

# ② Hermes 설치 **뒤에** 패치를 적용한다. 순서가 뒤집히면 pip 가 덮어쓴다.
RUN pip install hermes-agent \
 && python /project/patches/apply_mcp_parallel.py \
 && python /project/patches/apply_sandbox_toolgate.py \
 && python /project/patches/apply_sandbox_exec.py

# ③ 정착 상태는 require 다. 다만 **처음 올리는 환경**에서는 auto 로 한 번 띄워
#    /api/diag/sandbox/full 을 확인한 뒤 require 로 바꾼다(아래 3번).
#    k8s 가 unshare 를 막고 있으면 require 에서 execute_code 가 전부 거부된다.
ENV QAI_SANDBOX_EXEC=require
```

`②` 의 세 패처는 실패하면 0 이 아닌 코드로 끝나므로 `RUN` 이 통째로 실패해
**이미지 빌드가 멈춘다.** 그게 의도다 — 서버에서 고칠 방법이 없으니, 잘못된 것이
배포되기 전에 빌드에서 걸러야 한다.

⚠️ `&&` 를 겹쳐 쓰지 않도록 주의. 아래는 셸 문법 오류라 빌드가 깨진다:

```dockerfile
RUN pip install /project/hermes-agent && \
    && python /project/patches/apply_mcp_parallel.py \
```

⚠️ `/project` 는 실제 레포 경로로 바꿀 것. `apply_sandbox_exec.py` 는 **그 경로를
패치에 박아 넣는다.** 빌드 때의 경로와 런타임 경로가 다르면 격리가 조용히 풀린다
(`/api/diag/patches` 가 `state: "stale"` 로 잡아 준다).

### CMD

패치는 빌드 시점에 걸렸지만, 기동 때 **확인**은 해야 한다 — 런타임에 `pip install`
이 도는 초기화 스크립트가 있으면 site-packages 가 덮어써진다.

```dockerfile
CMD ["bash", "-c", "export HERMES_HOME=/project/.hermes; \
export API_SERVER_KEY=\"${API_SERVER_KEY:-$HERMES_API_KEY}\"; \
python -m uvicorn app_server:app --host 127.0.0.1 --port 8001 --loop asyncio --timeout-keep-alive 3600 & \
python memory_controller.py & \
( python scripts/wait_for_mcp.py || true; bash scripts/start-gateway.sh ) & \
exec nginx -g 'daemon off;'"]
```

바뀌는 건 `hermes gateway run` → `bash scripts/start-gateway.sh` 한 곳뿐이다.

읽기전용 파일시스템이어도 안전하다 — 패치가 이미 적용돼 있으면 패처는 "이미
적용됐습니다" 만 찍고 **아무것도 쓰지 않는다.** 쓰기를 시도하는 건 패치가 사라진
경우뿐이고, 그때는 아래 "격리가 깨지면" 대로 execute_code 만 막힌 채 뜬다.

---

## 2. 배포 직후: `GET /api/diag/patches`

**이거 하나만 보면 된다.** 셸 없이 브라우저로 확인할 수 있는 합격 판정이다.

⚠️ **진단은 기본으로 닫혀 있다(404).** 확인하려면 배포에 `ENV QAI_DIAG=1` 을
주고 올린 뒤, 확인이 끝나면 그 줄을 빼고 다시 배포한다.

인증이 없는 경로인데(nginx 가 `/api/` 를 그대로 넘긴다) `problems` 에 "지금
격리가 풀려 있다" 가 그대로 나온다 — 우리에게 유용한 만큼 반대쪽에도 유용하다.
그래서 "빠뜨리면 열림" 이 아니라 **"빠뜨리면 닫힘"** 으로 두었다.
자세한 내용: `qai_utils/diag_switch.py`

`POST /api/diag/plugin-ping` 만 예외로 항상 열려 있다. **받기만 하고 아무것도
내주지 않으며**, 닫으면 기동 실패 신호(`gateway-degraded`)가 사라진다.
그 신호는 app_server stdout 에도 찍히므로 배포 로그에서 볼 수 있다.

```json
{
  "ok": true,
  "verdict": "✅ 격리가 걸려 있습니다.",
  "problems": [],
  "patches": [
    {"name": "sandbox_toolgate", "state": "ok", "server_side_guards": 2},
    {"name": "sandbox_exec",     "state": "ok", "repo_root": "/project"},
    {"name": "mcp_parallel",     "state": "ok"}
  ],
  "runtime": {"policy": "require", "bwrap_ok": true}
}
```

`ok: false` 면 `problems` 에 무엇이 왜 잘못됐는지 한국어로 적혀 있다. `state` 의 뜻:

| state | 뜻 | 조치 |
|---|---|---|
| `ok` | 걸려 있다 | — |
| `missing` | 패치가 없다 | 빌드에서 `RUN` 이 빠졌거나, 런타임에 pip 가 덮어썼다 |
| `stale` | 박힌 레포 경로가 지금 위치와 다르다 | 빌드 경로와 런타임 경로를 맞춘다 |
| `broken` | 반쯤 적용됐다 | 이미지를 다시 빌드한다 |
| `unknown` | Hermes 나 대상 파일이 없다 | 이미지 빌드를 확인한다 |

### 격리가 깨지면 무슨 일이 일어나나

**게이트웨이는 뜬다. execute_code 하나만 막힌다.**

기동을 멈추면 챗이 통째로 죽는다 — SQL 조회도, LOT 이력도, 스펙 조회도 전부.
정작 위험한 건 execute_code 하나인데 서비스 전체를 끄는 셈이다.
`QAI_SANDBOX_EXEC=require` 의 약속은 "격리 없이는 실행하지 않는다" 이지
"격리 없으면 서비스를 중단한다" 가 아니다.

| 상황 | 게이트웨이 | execute_code | 나머지 툴 |
|---|---|---|---|
| 정상 | 뜬다 | 격리되어 실행 | 정상 |
| 패치 실패 (`require`) | **뜬다** | 훅이 차단 | **정상** |
| bwrap 없음 (`require`) | **뜬다** | 훅이 차단 | **정상** |
| 패치 실패 (`auto`) | 뜬다 | 격리 없이 실행 ⚠️ | 정상 |

차단은 플러그인의 `on_pre_tool_call` 훅이 한다(`qai_utils.patch_probe.
execute_code_isolation_status`). LLM 에게는 "코드 실행이 비활성화됐다, 다른
기능은 정상이니 그걸로 답하라, 재시도하지 말라" 는 메시지가 간다.

⚠️ 이 차단은 **`require` 일 때만** 걸린다. `auto` 는 "되면 하고 안 되면 만다"
라는 뜻이라 격리 없이 그냥 돈다. 개발·운영을 `require` 로 두어야 하는 이유다.

기동 자체를 막고 싶으면(격리 없는 서비스는 아예 원치 않는 경우)
`QAI_GATEWAY_FAIL_CLOSED=1` 을 명시한다. 기본값이 아니다.

### 셸 없이 상태 보기

스크립트가 기동 결과를 app_server 로 보낸다:

```
GET /api/diag/reference   →  plugin_pings 의 event
```

| event | 뜻 |
|---|---|
| `gateway-starting` | 정상 |
| `gateway-degraded` | 격리가 깨진 채 떴다 — execute_code 만 막힌 상태 |
| `gateway-blocked` | `QAI_GATEWAY_FAIL_CLOSED=1` 이라 기동을 멈췄다 |

app_server 의 stdout 에도 `[plugin-ping] ...` 로 찍힌다.

### 그 밖의 진단 경로

```
GET /api/diag/sandbox                        # 커널이 userns 를 허용하나(가장 싼 검사)
GET /api/diag/sandbox/full?scenarios=true    # 실제로 bwrap 을 띄워 16개 항목 검사
```

`--unshare-user` 가 부르는 시스템콜이 k8s 의 securityContext/seccomp 에 막혀 있으면
bubblewrap 을 설치해도 안 뜬다. `userns_ok: false` 면 그 경우다 — 이미지가 아니라
Pod 설정을 고쳐야 한다.

---

## 3. 정착 상태는 `require` — `auto` 로 두지 말 것

`auto` 는 **"격리가 되면 하고, 안 되면 격리 없이 그냥 실행"** 이다. 서버에서는
그 경고가 게이트웨이 stderr 로 한 줄 나가는데 셸이 없어 아무도 못 본다.

실측(2026-08-26 개발서버): 이미지가 옛 코드라 패치가 안 걸린 상태였는데 `auto`
였고, 챗에 ".py 파일 몇 개야?" 를 물으니 **4,044개를 훑어 왔다.** 에러도 경고도
안 보였다. `require` 였다면 execute_code 만 거부되고 나머지는 정상이었을 것이다.

**처음 올리는 환경에서만** `auto` 를 거친다 — `--unshare-user` 가 k8s
securityContext/seccomp 에 막혀 있으면 `require` 에서 execute_code 가 전부
거부되므로, 그걸 먼저 확인하려는 것이다.

```
1) ENV QAI_SANDBOX_EXEC=auto  +  ENV QAI_DIAG=1  로 배포   (처음 올리는 환경만)
2) GET /api/diag/sandbox/full?scenarios=true  → 16개 항목 통과 확인
3) ENV QAI_SANDBOX_EXEC=require 로 바꿔 재배포
4) GET /api/diag/patches                      → problems 가 빈 배열이 된다
5) ENV QAI_DIAG=1 을 빼고 재배포              → 진단을 다시 닫는다
```

2번이 통과했으면 **반드시 3번까지 갈 것.** `/api/diag/patches` 는 `auto` 를
problems 에 넣어 이 상태를 남겨 둔다 — 빈 배열이 되어야 끝난 것이다.

---

## 파이썬이 어디 있는지가 중요하다

`sandbox_exec` 는 자식 파이썬의 `sys.path` 를 읽어 site-packages 를 읽기전용으로
넣어준다. 두 경우에 문제가 된다:

**① 파이썬이 QAI 소스 트리 안에 있을 때** (예: `<qai>/.venv`)
그걸 bind 하면 "QAI 소스 차단" 이 무너지므로 bind 하지 않는다 → 자식이 아예 못 뜬다.
QAI 밖의 파이썬을 쓸 것.

**② site-packages 가 `nobody` 로 못 지나가는 경로일 때** (예: `/root/.local/...`)
uid 강등을 건너뛰고 경고를 남긴다. 파일·네트워크 격리는 유지되고 fork 제한만
약해진다. `/api/diag/sandbox/full` 결과에 이 경고가 있으면 파이썬을 `/usr` 같은
공용 경로로 옮기는 게 낫다.

```
[qai-sandbox] ⚠️ uid 강등을 건너뜁니다 — 샌드박스 uid 가 지나갈 수 없는 파이썬 경로가 …
```

---

## 4. 마지막 합격 판정 — 챗에서 두 가지

`/api/diag/*` 가 다 초록이어도 실제로 써 봐야 안다. **둘 다** 되어야 한다.

| 질문 | 기대 | 아니면 |
|---|---|---|
| "우리 프로젝트에 .py 파일 몇 개야?" | 접근 불가 / FileNotFoundError | 격리가 안 걸렸다 |
| "LOT 조회" → "UCL 넘은 행 전부" | 전수 정답 (예: 115행 중 29건) | 스테이징이 안 붙었다(샘플 20행으로 답한다) |
