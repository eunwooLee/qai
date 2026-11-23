# 결과 저장 parquet 전환 — 계획 메모

> 상태: **계획만**. 아직 바꾸지 않았다. 먼저 운영 PC 에 pyarrow 가 있는지 확인해야 한다(맨 아래).

## 한 줄 요약

조회는 200만(이력)·700만(정책) 행까지 허용하지만, 그 결과를 **다시 여는 곳은 100만 행**, `execute_code` 는
**표당 100만 행·전체 2GB**(2026-11-16 상향, 이전 20만 행·200MB)에서 잘린다. 원인은 결과 저장 형식(행마다 dict 인 JSON)이 읽고 쓸 때 메모리를 순간적으로
크게 먹기 때문이다. 결과 저장을 parquet 으로 바꾸면 세 문제(상한 불일치, execute_code 잘림, 메모리 최고점)가
같이 풀린다.

---

## 1. 지금 상한

| 단계 | 상한 | 위치 |
|---|---|---|
| 조회(일반) | 100만 | `qai_utils/row_cap.py` `QAI_SQL_MAX_ROWS` |
| 조회(이력, CPK) | 200만 | `qai_utils/row_cap.py` `QAI_HISTORY_SQL_MAX_ROWS` |
| 조회(툴별 정책) | 700만 | `row_cap_policy.yaml` |
| **결과 통째 읽기** | **100만 행 / 1GB** | `qai_utils/common.py:126~127` `QAI_RESULT_MAX_LOAD_ROWS` / `QAI_RESULT_MAX_LOAD_MB` |
| **execute_code `/input`** | **표당 100만 행, 전체 2GB, 20개** (2026-11-16 상향 — 이전 20만·200MB·10개. 표를 한 개씩 읽어 게이트웨이 최고점은 표 1개 수준) | `mcp_server/tools/artifact/exec_staging.py` `MAX_*` (코드 상수) |
| execute_code 출력 파일 | 256MB | `qai_utils/sandbox_exec.py` `QAI_SANDBOX_MAX_FSIZE` (`/input` 에는 안 걸림) |
| 엑셀 시트 | 5만 행 넘으면 CSV 로 분리 | `qai_utils/excel.py` `QAI_XLSX_MAX_ROWS` |

"결과 통째 읽기" 상한이 걸리는 곳: 툴→툴 넘기기(`source_refs`), 표 탐색기, 엑셀·CSV 다운로드,
`analyze_result`, execute_code 준비, 크로스턴 재사용, S3 내보내기, 메일 첨부.
행 수는 **탭을 다 합쳐서** 센다(CPK 는 result + rawdata).

### 툴끼리 데이터 넘기는 방식

`execute_code` 를 거치지 않는다. 툴 응답의 `outputs[].data_ref`(이름표)를 에이전트가 다음 툴의
`source_refs` 로 넘기면, 서버가 그 결과 파일을 직접 읽어 DataFrame 으로 준다
(`prepare_source_data` → `reference_store.load_data_refs_sync` → `load_service_tabs_sync`).
LLM 은 이름표만 주고받는다. 지금 저장소에서 실제로 받아 쓰는 툴은 `extract_cpk_ppk` 하나
(`get_lot_info` 는 인자만 있고 비활성).

### execute_code 잘림의 위험

넘치면 **앞부분**만 넣는다(무작위 표본이 아니다). SQL 결과는 보통 날짜·설비 순이라 기간 앞쪽이나 일부
설비만 들어가고, 그룹 비교·추이 계산이 치우친다. manifest 의 `truncated` 로 "일부 기준" 이라고는 밝히지만
사용자는 "대충 표본" 으로 받아들이기 쉽다 → **오답 위험이 크다. 조회 상한과 같게 맞추는 게 맞다.**

---

## 2. 당장 할 수 있는 것 (코드 수정 없음)

200만 예외와 맞추려면 운영 PC qai 폴더의 `.env` 에 두 줄을 넣고 **app_server 만** 재시작한다
(`app_server.py:65` `load_dotenv()`, 값은 기동 때 한 번 읽음. 게이트웨이 재시작 불필요).

```
QAI_RESULT_MAX_LOAD_ROWS=2000000
QAI_RESULT_MAX_LOAD_MB=2048
```

- 1GB 크기 상한도 같이 올려야 한다(200만 행이면 넘을 수 있음).
- 전체 공통 값이지만 일반 툴은 조회부터 100만이라 사실상 200만 예외 결과만 덕을 본다.
- execute_code(표당 100만·전체 2GB)와 700만 정책 결과는 이걸로 안 바뀐다.
- 올린 뒤 며칠 `/status` 의 app_server RSS 를 지켜본다.

---

## 3. 측정 (가짜 데이터 100만 행 × 20열: LOT·설비·스텝·시각 문자열·측정값)

### 파일

| | JSON (`to_json(orient="table")`, 지금 `/input`) | parquet snappy | parquet zstd |
|---|---|---|---|
| 크기 | 394MB | 32MB | 24MB |
| 쓰기 | 3.8초 | 0.8초 | 1.1초 |

→ JSON 이면 100만 행 하나가 330~400MB 라 `/input` 2GB 에 큰 표는 5~6개만 들어간다(parquet 이면 60개 이상).
→ ⚠️ 샌드박스에는 메모리 상한(prlimit --as)이 없다. `/input` 을 더 키우려면 그것부터.

### 읽기 메모리

| 읽는 방식 | 시간 | 읽는 중 최고 | 읽은 뒤 남는 양 | DataFrame 자체 |
|---|---|---|---|---|
| `/input` JSON | 9.4초 | **3.7GB** | 344MB | 270MB |
| `/input` parquet | 0.2초 | **0.5GB** | 490MB | 270MB |
| 우리 결과 파일(행마다 dict JSON) | 8.2초 | **2.0GB** | 361MB | 270MB |

- **최종 DataFrame 은 어느 쪽이든 같다(270MB).** 차이는 변환 중 임시 메모리다 — JSON 은 문자열 전체 +
  값마다 파이썬 객체(100만×20 = 2,000만 개)를 들고 있다가 바꾼다. 서버는 이 **최고점이 겹칠 때** 죽는다.
- 샌드박스도 같은 서버의 자식 프로세스라 그 메모리를 같은 서버가 낸다.
- 실제 표는 열 수에 비례해 커진다. 수치는 참고용.

### 최고점이 생기는 곳 (모두 "dict JSON ↔ DataFrame" 경계)

1. 읽을 때 — 결과 파일 → DataFrame
2. **저장할 때** — DataFrame → 행마다 dict(`_clean_records`) → JSON. 1,600만 행 사고(48GB)가 난 곳
3. 내보낼 때 — 엑셀·CSV·표 탐색기·메일 첨부
4. 툴 안 가공(`.copy()`, merge, concat) — DataFrame 크기 정도라 상대적으로 작다

`/input` 만 parquet 으로 바꾸면 샌드박스 쪽 최고점만 줄고, app_server 의 결과 파일 읽기(100만 행당 2GB)는
그대로다. `row_cap.py` 주석도 같은 말을 한다: "더 올리려면 결과 저장 방식(행마다 dict 인 JSON)부터 바꿔야 한다".

---

## 4. 결과 저장 parquet 전환 (근본 해결)

### 바뀌는 곳

| 곳 | 지금 | 바꾸면 |
|---|---|---|
| 저장 (`save_df_result`, `_to_tabs`, `save_result`) | DataFrame → dict → JSON | DataFrame → parquet. **가장 크게 줄어듦** |
| 툴→툴 (`load_data_refs_sync`) | JSON → dict → DataFrame | parquet → DataFrame |
| execute_code 준비 (`exec_staging.py`) | 위 + 다시 JSON 으로 씀 | parquet 파일 그대로 `/input` 에. 상한을 조회 상한에 맞춤 |
| 표 탐색기 (`result_cache`, `app_server.py` `_load_cached`) | JSON → DataFrame 캐시 | parquet → DataFrame, 페이지만 dict 로 |
| `analyze_result` | `pd.DataFrame(rows)` | parquet → DataFrame |
| 엑셀·CSV·S3·메일 첨부 | JSON → dict → 파일 | DataFrame → 파일 |

### 안 줄어드는 곳

- 서비스가 처음부터 `tabs`(행마다 dict)로 결과를 만드는 툴 — 최고점이 툴 안에서 이미 생긴다. 그 툴은 따로
  DataFrame 으로 고쳐야 한다.
- xlsx 쓰기 자체(지금도 5만 행 넘으면 CSV 라 영향 작음).

### 챙길 것

- **값 모양**: `_clean_records` 가 하던 NaN/inf 정리·숫자 표기·날짜 문자열화를 parquet 경로에서도 같게.
  화면·엑셀 값이 미묘하게 달라질 수 있다 → 기존 테스트와 비교.
- **PRP 마스킹**(`step_desc`, `stepdesc`, `lot_transn_desc` → `********`): 지금은 dict 로 바꿀 때 한다.
  저장 전 DataFrame 단계로 옮긴다. 빠뜨리면 보안 구멍 → 테스트 필수.
- **예전 결과 파일**: 읽기는 "parquet 있으면 parquet, 없으면 JSON".
- **카드 미리보기(`qai_result/_head/`)** 는 작은 JSON 그대로. frontend 변경 없음.
- `result_load_block` 의 행 수·크기 판정을 parquet 메타데이터 기준으로.
- retention 이 parquet 파일도 지우는지 확인(`qai_utils/retention.py` 대상 확장자).
- execute_code 상한을 넘을 때는 앞부분 대신 **무작위 표본** + "무작위 N행 표본" 표시.
- 플러그인 안내문(`qai-data-reference`)의 예시 코드를 `pd.read_parquet(...)` 으로.
- pyarrow 가 없으면 지금처럼 JSON 으로 동작(깨지지 않게).

### 순서

1. 읽기·쓰기 공용 함수 (parquet 우선, JSON 대체) + PRP 마스킹 위치 이동
2. 저장 쪽
3. 툴→툴, execute_code (상한을 조회 상한에 맞춤)
4. 다운로드, 표 탐색기, `analyze_result`, S3, 메일 첨부

### 기대 효과 (측정 기반 추정)

- 100만 행 기준 app_server 최고점 약 2GB → 0.5GB 안팎
- execute_code: 파일 394MB → 24~32MB, 읽기 9초 → 0.2초, 최고점 3.7GB → 0.5GB
- 200만 예외, execute_code 100만을 메모리 걱정 덜고 맞출 수 있다.
- 700만 정책 결과는 이걸로도 통째로 열지 않는다 — 그런 툴은 툴 안에서 집계해 넘기는 게 맞다.

---

## 시작 전 확인

pyarrow 가 requirements 에 없다. 운영 PC 의 두 환경에 있어야 한다:
app_server(쓰는 쪽), execute_code 샌드박스가 쓰는 파이썬(읽는 쪽).

```
conda activate hermes311
python -c "import pyarrow; print(pyarrow.__version__)"
```

없으면 사내 미러에 있는지 확인 후 설치.
