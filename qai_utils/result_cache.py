"""표 탐색기용 결과 캐시 — 상한이 있는.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
웹 화면은 결과 하나를 여러 번 읽는다. 카드 미리보기(`/api/result/{id}`)를 띄우고,
"전체 보기"에서 페이지를 넘기고, 검색·정렬을 바꿀 때마다 `/api/result/{id}/rows`
가 같은 결과를 다시 연다. 매번 JSON 을 파싱하면 큰 결과(실측 최대 0.57GB)는
페이지 하나 넘길 때마다 수 초가 걸리므로, 한 번 만든 DataFrame 을 들고 있는다.

예전에는 그 dict 에 **상한도 만료도 없었다.** 두 가지가 겹쳐 메모리가 계단식으로
올라 내려오지 않았다:

  · 카드는 미리보기 200행만 보여 주는데, 그걸 만들려고 **모든 탭의 전체 행**을
    올려 캐시에 넣었다. 10만 행 결과를 카드로 한 번 띄우기만 해도 10만 행이 남는다.
  · 지우는 코드가 어디에도 없어서 서버가 재시작될 때까지 남았다.

이 프로세스는 MCP 서버 3개와 에이전트 턴을 같이 이고 있다. 캐시가 바닥을 올려
놓은 상태에서 툴 호출의 순간 피크(다운로드 변환·analyze_result 등)가 얹히면
컨테이너 한도를 넘고, 그러면 **그 순간 쓰던 모든 사람의 대화가 같이 끊긴다.**

어떻게 묶나
───────────────────────────────────────────────────────────────────────────────
    크기 상한   메모리 한도의 25% (최대 2GB)  넘으면 가장 오래 안 쓴 것부터 버린다
    유휴 만료   QAI_RESULT_CACHE_IDLE_SEC  (기본 1800)  그동안 아무도 안 본 것은 버린다

버려진 결과는 다시 열 때 디스크에서 읽을 뿐이다 — **기능은 같고 첫 로딩만 느리다.**

크기 상한이 고정값이 아니라 비율인 이유: 운영(16GB)과 개발 PC 가 같은 코드를 쓴다.
고정값이면 한쪽에는 너무 크거나 다른 쪽에는 너무 작다. "메모리 한도" 는

    1. 컨테이너 한도(cgroup)         ← 실제로 OOM 이 걸리는 선
    2. 물리 RAM                      ← 컨테이너 한도가 없거나 그보다 클 때
    3. 둘 다 모르면 1024MB

중 작은 쪽이다. **처음 한 번만 읽는다** — 한도는 실행 중에 바뀌지 않는다.
나머지 75% 는 캐시가 아니라 툴 호출·다운로드의 순간 피크가 올라탈 여유다. 캐시는
최근에 보던 결과 몇 개만 들면 역할을 다 하고, 프로세스를 죽이는 건 그 피크다.

    QAI_RESULT_CACHE_MB=3072      비율 대신 이 값으로 고정한다
    QAI_RESULT_CACHE_MB=0         캐시를 끈다(매번 디스크에서 읽는다)
    QAI_RESULT_CACHE_IDLE_SEC=0   유휴 만료를 끈다(크기 상한만 남는다)

실제로 잡힌 값은 서버 기동 로그에 `[RESULT_CACHE] limit=…` 로 한 줄 남는다.

⚠️ 상한은 **프로세스가 실제로 잡는 메모리** 기준이다. DataFrame 의 deep 측정값을
   그대로 세면 실제의 1/3~1/4 만 센다 — FOOTPRINT_FACTOR 참고.

⚠️ 방금 넣은 항목은 혼자 상한을 넘어도 남긴다. 지금 그 표를 넘겨 보는 사람이
   있다는 뜻이고, 그 사람에게 페이지마다 수백 MB JSON 을 다시 파싱시키는 쪽이
   더 나쁘다. 대신 **나머지는 전부 비우고**, 그 항목도 유휴 만료로 빠진다.

⚠️ 유휴 만료는 접근할 때만 돌면 안 된다. 웹 사용자가 큰 결과를 열고 떠난 뒤 외부
   MCP 호출만 몰리면 캐시는 아무도 안 건드리니 그대로 남는다 — 바로 그때 메모리가
   필요하다. 그래서 app_server 의 주기 루프가 `sweep()` 을 따로 부른다.

동시성
───────────────────────────────────────────────────────────────────────────────
읽는 쪽(`def` 엔드포인트)은 스레드풀에서 동시에 돈다. dict 를 고치는 짧은 구간만
락으로 감싸고, **파싱은 락 밖에서** 한다 — 큰 JSON 하나를 읽는 수 초 동안 다른
결과 조회까지 줄 세우면 안 된다. 그 대가로 같은 결과를 두 요청이 동시에 처음 열면
둘 다 파싱할 수 있다(나중 것이 앞의 것을 갈아 끼운다). 드물고, 틀린 값이 나가지는
않는다.

실행 확인
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_result_cache.py
"""

from __future__ import annotations

import functools
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Optional

ENV_MB = "QAI_RESULT_CACHE_MB"
ENV_IDLE = "QAI_RESULT_CACHE_IDLE_SEC"
DEFAULT_PCT = 25.0          # 메모리 한도 대비 캐시 크기
DEFAULT_MB = 1024.0         # 한도를 알아내지 못했을 때
# 비율 상한의 천장. 48GB 컨테이너면 25% 가 12GB 라, 30분 유휴 만료 전까지 그만큼을 쥐고 있었다 —
# 메모리 바닥이 계단식으로 올라 보이는 원인 하나. 캐시는 최근에 보던 결과 몇 개면 충분하다.
DEFAULT_MAX_MB = 2048.0
# 이만큼 넘게 비웠으면 해제한 메모리를 운영체제에 돌려준다(qai_utils.common.trim_memory).
TRIM_AFTER_MB = 64.0
DEFAULT_IDLE_SEC = 1800.0

_MB = 1024 * 1024

# cgroup v2 → v1 순. app_server._read_mem_ratio 와 같은 파일이다(그쪽은 로그용 문자열).
CGROUP_LIMIT_FILES = (
    "/sys/fs/cgroup/memory.max",
    "/sys/fs/cgroup/memory/memory.limit_in_bytes",
)
# cgroup v1 은 한도가 없으면 "max" 대신 거대한 수(≈2^63)를 적는다.
_NO_LIMIT = 1 << 60


def _env_number(name: str) -> Optional[float]:
    """설정 안 했거나 음수·오타면 None. 0 은 "끈다" 는 뜻이라 그대로 둔다."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def _env_float(name: str, default: float) -> float:
    value = _env_number(name)
    return default if value is None else value


def _cgroup_limit(paths=CGROUP_LIMIT_FILES) -> int:
    """컨테이너 메모리 한도(바이트). 한도가 없거나 못 읽으면 0."""
    for path in paths:
        try:
            raw = Path(path).read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if raw == "max":
            return 0
        try:
            value = int(raw)
        except ValueError:
            continue
        return value if 0 < value < _NO_LIMIT else 0
    return 0


def _physical_ram() -> int:
    """물리 RAM(바이트). 못 알아내면 0. psutil 은 Windows 개발 PC 용이다."""
    try:
        import psutil
        return int(psutil.virtual_memory().total)
    except Exception:
        pass
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, ValueError, OSError):
        return 0


def _pick_memory_limit(container: int, physical: int) -> tuple[int, str]:
    """둘 중 작은 쪽. 컨테이너 한도가 물리 RAM 보다 크게 잡혀 있으면 의미가 없다."""
    if container and physical:
        return (container, "container limit") if container <= physical else (physical, "physical RAM")
    if container:
        return container, "container limit"
    if physical:
        return physical, "physical RAM"
    return 0, "unknown"


@functools.lru_cache(maxsize=1)
def detect_memory_limit() -> tuple[int, str]:
    """(바이트, 출처). **처음 한 번만 읽는다** — 한도는 실행 중에 바뀌지 않는다."""
    return _pick_memory_limit(_cgroup_limit(), _physical_ram())


# 캐시 항목 하나가 프로세스 메모리(RSS)를 실제로 잡는 크기 ÷ DataFrame deep 측정값.
#
# deep 측정은 DataFrame 이 들고 있는 객체만 센다. 그런데 문자열 칸은 작은 객체 수십만
# 개라 메모리 곳곳에 흩어지고, 그 사이사이에 JSON 파싱 때 쓰고 버린 공간이 끼어 있다.
# 캐시가 그 문자열들을 붙들고 있는 한 그 공간은 OS 로 돌아가지 못한다. 스레드풀에서
# 여러 결과를 동시에 열면(운영이 그렇다) 더 심하다.
#
# 실측(20만 행 × 문자열 4칸, 스레드 8개로 12개 결과를 3바퀴):
#     deep 그대로 셈      상한 300MB → 캐시 deep 244MB, 프로세스 +1087MB   (3.6배 초과)
#     deep × 3 으로 셈    상한 300MB → 캐시 deep  61MB, 프로세스  +273MB   (상한 안)
#     캐시를 다 비우면    프로세스 +65MB 로 돌아온다 — 붙들던 것이 캐시였다
# 예전 계산으로는 16GB 서버에서 "4GB 까지" 가 실제로는 14GB 넘게 잡혔다.
FOOTPRINT_FACTOR = 3.0


def frames_nbytes(frames: list) -> int:
    """DataFrame 들이 실제로 잡고 있는 바이트(문자열 객체까지 deep 으로)."""
    total = 0
    for df in frames:
        try:
            total += int(df.memory_usage(deep=True).sum())
        except Exception:
            pass  # 크기를 못 재면 0 으로 — 캐시가 죽는 것보다 낫다
    return total


class _Entry:
    __slots__ = ("version", "value", "nbytes", "last_used")

    def __init__(self, version: Any, value: Any, nbytes: int, last_used: float):
        self.version = version
        self.value = value
        self.nbytes = nbytes
        self.last_used = last_used


class ResultCache:
    """result_id → (meta_tabs, dfs). LRU 순서로 들고, 크기·유휴로 버린다.

    `limit_mb` / `idle_sec` 를 주지 않으면 환경변수를 본다. 환경변수 확인은 이미
    메모리에 있는 표를 들여다보는 것이라 매번 해도 비용이 없다. 파일을 읽는 메모리
    한도 감지는 `detect_memory_limit` 가 처음 한 번만 한다.
    """

    def __init__(
        self,
        *,
        limit_mb: Optional[float] = None,
        idle_sec: Optional[float] = None,
        clock: Callable[[], float] = time.monotonic,
        sizer: Callable[[Any], int] = lambda value: int(frames_nbytes(value[1]) * FOOTPRINT_FACTOR),
        log: Callable[[str], None] = lambda line: print(line, flush=True),
    ):
        self._limit_mb = limit_mb
        self._idle_sec = idle_sec
        self._clock = clock
        self._sizer = sizer
        self._log = log
        self._lock = threading.Lock()
        self._items: "OrderedDict[str, _Entry]" = OrderedDict()
        self._bytes = 0

    # ── 설정 ──────────────────────────────────────────────────────────────────
    def limit_bytes(self) -> int:
        return self._limit()[0]

    def _limit(self) -> tuple[int, str]:
        """(바이트, 어떻게 정했나). 우선순위: 생성자 인자 > 환경변수 > 메모리 한도의 25%."""
        if self._limit_mb is not None:
            return int(self._limit_mb * _MB), "fixed"
        explicit = _env_number(ENV_MB)
        if explicit is not None:
            return int(explicit * _MB), ENV_MB
        total, source = detect_memory_limit()
        if total <= 0:
            return int(DEFAULT_MB * _MB), "default (memory limit unknown)"
        pct = int(total * DEFAULT_PCT / 100)
        if pct > DEFAULT_MAX_MB * _MB:
            return (int(DEFAULT_MAX_MB * _MB),
                    f"{DEFAULT_PCT:.0f}% of {source} {total / _MB:.0f}MB, capped at {DEFAULT_MAX_MB:.0f}MB")
        return pct, f"{DEFAULT_PCT:.0f}% of {source} {total / _MB:.0f}MB"

    def describe_limit(self) -> str:
        """기동 로그 한 줄. 운영에서 실제로 몇 MB 가 잡혔는지 여기서 확인한다."""
        limit, how = self._limit()
        state = "disabled" if limit <= 0 else f"{limit / _MB:.0f}MB"
        return f"[RESULT_CACHE] limit={state} ({how}) idle={self.idle_sec():.0f}s"

    def idle_sec(self) -> float:
        if self._idle_sec is not None:
            return self._idle_sec
        return _env_float(ENV_IDLE, DEFAULT_IDLE_SEC)

    # ── 읽기 ──────────────────────────────────────────────────────────────────
    def get_or_load(self, key: str, version: Any, loader: Callable[[], Any]) -> Any:
        """캐시에 같은 version 이 있으면 그것을, 없으면 loader() 로 만들어 넣는다.

        version 은 파일 mtime 처럼 "내용이 바뀌었는가" 를 가리는 값이다. 다르면
        옛것을 버리고 새로 읽는다.
        """
        now = self._clock()
        with self._lock:
            entry = self._items.get(key)
            if entry is not None and entry.version == version:
                entry.last_used = now
                self._items.move_to_end(key)
                return entry.value

        value = loader()                      # 락 밖 — 큰 파일은 수 초 걸린다

        limit = self.limit_bytes()
        if limit <= 0:
            with self._lock:                  # 꺼졌으면 남아 있던 것도 비운다
                dropped = self._drop_all()
            self._report(dropped, "disabled")
            return value

        nbytes = self._sizer(value)           # 락 밖 — deep 측정은 행 수에 비례한다
        with self._lock:
            self._drop(key)                   # 옛 버전이거나, 동시에 먼저 넣은 것
            self._items[key] = _Entry(version, value, nbytes, now)
            self._bytes += nbytes
            dropped = self._evict(now, keep=key)
        self._report(dropped, "insert")
        return value

    # ── 청소 ──────────────────────────────────────────────────────────────────
    def sweep(self) -> int:
        """유휴 만료 + 크기 상한을 적용한다. 주기 루프에서 부른다. 버린 개수를 돌려준다."""
        now = self._clock()
        with self._lock:
            if self.limit_bytes() <= 0:
                dropped = self._drop_all()
            else:
                dropped = self._evict(now, keep=None)
        count = len(dropped)                  # _report 가 비우기 전에 센다
        self._report(dropped, "sweep")
        return count

    def stats(self) -> dict:
        with self._lock:
            return {
                "entries": len(self._items),
                "bytes": self._bytes,
                "limit_bytes": self.limit_bytes(),
                "idle_sec": self.idle_sec(),
            }

    # ── 내부(락을 쥔 상태에서만 부른다) ─────────────────────────────────────────
    def _drop(self, key: str) -> Optional[_Entry]:
        entry = self._items.pop(key, None)
        if entry is not None:
            self._bytes -= entry.nbytes
        return entry

    def _drop_all(self) -> list:
        dropped = list(self._items.values())
        self._items.clear()
        self._bytes = 0
        return dropped

    def _evict(self, now: float, *, keep: Optional[str]) -> list:
        """버린 항목들을 돌려준다 — 실제 해제(큰 DataFrame 의 refcount 0)가 락 밖에서
        일어나도록 호출부가 잠시 쥐고 있다가 놓는다."""
        dropped: list = []
        idle = self.idle_sec()
        if idle > 0:
            # 앞쪽일수록 오래 안 쓴 것이다(접근할 때 맨 뒤로 보낸다).
            while self._items:
                key, entry = next(iter(self._items.items()))
                if key == keep or now - entry.last_used <= idle:
                    break
                dropped.append(self._drop(key))
        limit = self.limit_bytes()
        while self._bytes > limit and self._items:
            key = next(iter(self._items))
            if key == keep:
                break                         # 남은 건 방금 넣은 것뿐 — 위 ⚠️ 참고
            dropped.append(self._drop(key))
        return dropped

    def _report(self, dropped: list, reason: str) -> None:
        if not dropped:
            return
        freed = sum(e.nbytes for e in dropped if e is not None)
        s = self.stats()
        self._log(
            f"[RESULT_CACHE] {reason}: evicted={len(dropped)} freed={freed / _MB:.0f}MB "
            f"now entries={s['entries']} size={s['bytes'] / _MB:.0f}MB"
            f"/{s['limit_bytes'] / _MB:.0f}MB"
        )
        dropped.clear()                       # 여기서 마지막 참조를 놓는다(락 밖)
        if freed >= TRIM_AFTER_MB * _MB:
            # 놓기만 하면 메모리 사용량(RSS)은 그대로다 — glibc 가 빈 영역을 쥐고 있다.
            try:
                from qai_utils.common import trim_memory
                trim_memory()
            except Exception:                                     # noqa: BLE001
                pass
