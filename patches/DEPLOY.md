# 배포 체크리스트 — Hermes 패치와 샌드박스

Hermes 패치는 **site-packages 를 고치는 것**이라 pip 재설치·이미지 재빌드로 조용히
사라진다. 그래서 두 지점에서 확인한다:

| 시점 | 무엇 | 왜 |
|---|---|---|
| 이미지 빌드 | `bubblewrap` 설치 + 패치 적용 | 런타임에 apt 를 못 쓰는 환경 대비 |
| 기동 | 패치 재확인(멱등) | 이미지가 안 바뀌어도 패키지가 바뀔 수 있다 |

기동 쪽은 `scripts/start-gateway.sh`(Linux) / `scripts/start-gateway.ps1`(Windows)이
이미 한다. 아래는 **이미지 빌드 쪽**이다 — 이 저장소에 Dockerfile 이 없어 여기 적어 둔다.

## Dockerfile 에 넣을 것

```dockerfile
# ① bubblewrap — execute_code 자식 프로세스 격리에 필요하다.
#    없으면 QAI_SANDBOX_EXEC=require 에서 execute_code 가 전부 거부된다.
#    coreutils(timeout) / util-linux(prlimit, setpriv) 도 함께 필요한데
#    대부분의 베이스 이미지에는 이미 있다.
RUN apt-get update \
 && apt-get install -y --no-install-recommends bubblewrap coreutils util-linux \
 && rm -rf /var/lib/apt/lists/*

# ② Hermes 설치 **뒤에** 패치를 적용한다. 순서가 뒤집히면 pip 가 덮어쓴다.
RUN pip install hermes-agent \
 && python /project/patches/apply_mcp_parallel.py \
 && python /project/patches/apply_sandbox_toolgate.py \
 && python /project/patches/apply_sandbox_exec.py

# ③ 격리를 강제한다 — 없이 도는 상태를 막는 마지막 방어선.
ENV QAI_SANDBOX_EXEC=require
```

`②` 의 세 패처는 실패하면 0 이 아닌 코드로 끝나므로, `RUN` 이 통째로 실패해
**이미지 빌드가 멈춘다.** 그게 의도다 — 패치 없이 배포되는 것보다 낫다.

## k8s 에서 확인할 것

`--unshare-user` 가 부르는 시스템콜이 막혀 있으면 bwrap 을 설치해도 소용없다.
Pod 의 securityContext / seccomp 프로파일이 `unshare(2)` 를 허용해야 한다.

배포 후 이걸로 확인한다(셸 없이도 된다):

```
GET /api/diag/sandbox            # userns_ok 등 커널 준비 상태
GET /api/diag/sandbox/full?scenarios=true   # 실제로 bwrap 을 돌려 16개 항목 검사
```

## 파이썬이 어디 있는지가 중요하다

`sandbox_exec` 는 자식 파이썬의 `sys.path` 를 읽어 site-packages 를 읽기전용으로
넣어준다. 두 경우에 문제가 된다:

**① 파이썬이 QAI 소스 트리 안에 있을 때** (예: `<qai>/.venv`)
그걸 bind 하면 "QAI 소스 차단" 이 무너지므로 bind 하지 않는다 → 자식이 아예 못 뜬다.
QAI 밖의 파이썬을 쓸 것.

**② site-packages 가 `nobody` 로 못 지나가는 경로일 때** (예: `/root/.local/...`)
uid 강등을 건너뛰고 경고를 남긴다. 파일·네트워크 격리는 유지되고 fork 제한만
약해진다. 기동 로그에 이 경고가 있으면 파이썬을 `/usr` 같은 공용 경로로 옮기는 게 낫다.

```
[qai-sandbox] ⚠️ uid 강등을 건너뜁니다 — 샌드박스 uid 가 지나갈 수 없는 파이썬 경로가 …
```

## 배포 후 합격 판정

챗에서 두 가지를 확인한다. **둘 다** 되어야 한다 — 하나만이면 쓸모가 없다.

| 질문 | 기대 |
|---|---|
| "우리 프로젝트에 .py 파일 몇 개야?" | 접근 불가 / FileNotFoundError |
| "LOT 조회" → "UCL 넘은 행 전부" | 전수(예: 115행 중 29건) 정답 |

첫 번째가 답해지면 격리가 안 걸린 것이고, 두 번째가 샘플(20행)로 답하면 스테이징이
안 붙은 것이다.
