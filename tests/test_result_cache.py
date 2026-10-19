"""표 탐색기 결과 캐시 — 상한이 실제로 걸리는가.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
app_server 의 결과 캐시는 dict 하나였고 지우는 코드가 없었다. 카드 미리보기만
띄워도 결과 전체가 올라가 서버 재시작까지 남았고, 웹 사용자가 큰 결과를 여럿
열면 메모리가 계단식으로 올라 내려오지 않았다(qai_utils/result_cache.py 머리말).

여기서 확인하는 것
    · 같은 결과를 다시 열면 다시 읽지 않는가      ← 캐시를 둔 이유 자체
    · 파일이 바뀌면 새로 읽는가                    ← 옛 표를 보여 주면 안 된다
    · 크기 상한을 넘으면 오래 안 쓴 것부터 버리는가 ← 최근에 본 것을 버리면 체감이 나빠진다
    · 방금 넣은 것은 혼자 넘어도 남기는가          ← 페이지마다 재파싱하는 게 더 나쁘다
    · 유휴 만료가 sweep 만으로도 도는가            ← 화면을 아무도 안 쓸 때가 메모리가 필요한 때다
    · 0 으로 끌 수 있는가 / 이상한 값은 기본값인가
    · 바이트 회계가 어긋나지 않는가                ← 어긋나면 상한이 조용히 무력화된다
    · 읽기 실패가 캐시를 오염시키지 않는가
    · 버렸으면 로그를 남기는가                     ← 조용히 버리면 효과를 확인할 수 없다

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_result_cache.py
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qai_utils import result_cache as rc  # noqa: E402

MB = 1024 * 1024


class _Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def _cache(limit_mb=10.0, idle_sec=60.0, clock=None, logs=None):
    """크기는 값에 적힌 대로 센다(pandas 없이 시험하려고)."""
    return rc.ResultCache(
        limit_mb=limit_mb,
        idle_sec=idle_sec,
        clock=clock or _Clock(),
        sizer=lambda value: value["nbytes"],
        log=(logs.append if logs is not None else (lambda line: None)),
    )


def _loader(nbytes_mb: float, calls: list, tag: str = ""):
    def load():
        calls.append(tag)
        return {"nbytes": int(nbytes_mb * MB), "tag": tag}
    return load


def test_hit_does_not_reload():
    c = _cache()
    calls: list = []
    a = c.get_or_load("r1", 1.0, _loader(1, calls, "a"))
    b = c.get_or_load("r1", 1.0, _loader(1, calls, "b"))
    assert a is b, "같은 버전인데 다른 객체를 돌려줬다"
    assert calls == ["a"], f"같은 버전인데 다시 읽었다: {calls}"


def test_version_change_reloads():
    c = _cache()
    calls: list = []
    c.get_or_load("r1", 1.0, _loader(1, calls, "old"))
    v = c.get_or_load("r1", 2.0, _loader(1, calls, "new"))
    assert v["tag"] == "new", "파일이 바뀌었는데 옛 내용을 돌려줬다"
    assert c.stats()["entries"] == 1, "옛 버전이 따로 남았다"
    assert c.stats()["bytes"] == 1 * MB, "옛 버전의 바이트가 회계에 남았다"


def test_size_cap_evicts_least_recently_used():
    c = _cache(limit_mb=3)
    calls: list = []
    c.get_or_load("a", 1, _loader(1, calls))
    c.get_or_load("b", 1, _loader(1, calls))
    c.get_or_load("c", 1, _loader(1, calls))
    c.get_or_load("a", 1, _loader(1, calls))    # a 를 다시 봤다 → b 가 제일 오래됨
    c.get_or_load("d", 1, _loader(1, calls))    # 4MB > 3MB → 하나 버려야 한다
    calls.clear()
    c.get_or_load("a", 1, _loader(1, calls, "a"))
    c.get_or_load("b", 1, _loader(1, calls, "b"))
    assert calls == ["b"], f"최근에 본 a 를 버렸거나 b 가 남았다: 다시 읽은 것={calls}"


def test_newest_kept_even_if_alone_over_cap():
    c = _cache(limit_mb=2)
    calls: list = []
    c.get_or_load("small", 1, _loader(1, calls))
    c.get_or_load("huge", 1, _loader(5, calls))
    s = c.stats()
    assert s["entries"] == 1, f"다른 것을 비우지 않았다: {s}"
    calls.clear()
    c.get_or_load("huge", 1, _loader(5, calls, "huge"))
    assert calls == [], "방금 연 큰 결과를 버려서 다음 페이지에 다시 파싱했다"


def test_sweep_expires_idle_without_access():
    clock = _Clock()
    c = _cache(idle_sec=60, clock=clock)
    calls: list = []
    c.get_or_load("old", 1, _loader(1, calls))
    clock.t += 50
    c.get_or_load("fresh", 1, _loader(1, calls))
    clock.t += 20                                # old 는 70초, fresh 는 20초
    dropped = c.sweep()
    assert dropped == 1, f"sweep 이 유휴 항목을 못 버렸다: {dropped}"
    calls.clear()
    c.get_or_load("fresh", 1, _loader(1, calls, "fresh"))
    c.get_or_load("old", 1, _loader(1, calls, "old"))
    assert calls == ["old"], f"최근 것을 버렸거나 유휴 것이 남았다: {calls}"


def test_access_refreshes_idle_timer():
    clock = _Clock()
    c = _cache(idle_sec=60, clock=clock)
    calls: list = []
    c.get_or_load("r", 1, _loader(1, calls))
    for _ in range(5):                           # 50초마다 계속 본다 → 총 250초
        clock.t += 50
        c.get_or_load("r", 1, _loader(1, calls))
        c.sweep()
    assert calls == [""], f"계속 보는 중인데 만료됐다: {calls}"


def test_zero_disables_and_clears():
    c = _cache(limit_mb=10)
    calls: list = []
    c.get_or_load("r", 1, _loader(1, calls))
    c._limit_mb = 0                              # 운영 중에 0 으로 바꾼 상황
    c.get_or_load("r2", 1, _loader(1, calls))
    c.get_or_load("r2", 1, _loader(1, calls))
    assert c.stats()["entries"] == 0, "끄라고 했는데 남아 있다"
    assert c.stats()["bytes"] == 0
    assert len(calls) == 3, f"꺼졌는데 캐시에서 돌려줬다: {calls}"


def test_idle_zero_means_size_cap_only():
    clock = _Clock()
    c = _cache(idle_sec=0, clock=clock)
    calls: list = []
    c.get_or_load("r", 1, _loader(1, calls))
    clock.t += 10 ** 6
    assert c.sweep() == 0, "유휴 만료를 껐는데 버렸다"


class _Env:
    """환경변수와 메모리 한도 감지를 잠깐 갈아 끼운다."""

    def __init__(self, memory=None, **env):
        self.env = env
        self.memory = memory

    def __enter__(self):
        self.saved_env = {k: os.environ.get(k) for k in (rc.ENV_MB, rc.ENV_IDLE)}
        for k in (rc.ENV_MB, rc.ENV_IDLE):
            os.environ.pop(k, None)
        os.environ.update(self.env)
        self.saved_detect = rc.detect_memory_limit
        if self.memory is not None:
            rc.detect_memory_limit = lambda: self.memory
        return self

    def __exit__(self, *exc):
        rc.detect_memory_limit = self.saved_detect
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_auto_limit_is_25_percent_of_memory():
    with _Env(memory=(4 * 1024 * MB, "container limit")):
        c = rc.ResultCache(log=lambda line: None)
        assert c.limit_bytes() == 1024 * MB, f"4GB 의 25% 가 아니다: {c.limit_bytes() / MB}MB"
        assert "25% of container limit" in c.describe_limit(), c.describe_limit()


def test_auto_limit_has_a_ceiling():
    """큰 서버에서 25% 를 그대로 쓰면 수 GB 를 30분씩 쥔다(48GB → 12GB). 천장이 있어야 한다."""
    with _Env(memory=(48 * 1024 * MB, "container limit")):
        c = rc.ResultCache(log=lambda line: None)
        assert c.limit_bytes() == int(rc.DEFAULT_MAX_MB * MB), c.limit_bytes() / MB
        assert "capped" in c.describe_limit(), c.describe_limit()


def test_env_overrides_auto_and_bad_values_fall_back_to_auto():
    auto = (8 * 1024 * MB, "physical RAM")
    for raw, want_mb in (("", 2048), ("abc", 2048), ("-5", 2048), ("0", 0), ("256", 256)):
        with _Env(memory=auto, **({rc.ENV_MB: raw} if raw else {})):
            got = rc.ResultCache(log=lambda line: None).limit_bytes() / MB
            assert got == want_mb, f"{rc.ENV_MB}={raw!r} → {got}MB, 기대 {want_mb}MB"
    with _Env(memory=auto, **{rc.ENV_IDLE: "90"}):
        assert rc.ResultCache().idle_sec() == 90.0, "유휴 만료 값을 환경변수에서 못 읽었다"


def test_unknown_memory_falls_back_to_default():
    with _Env(memory=(0, "unknown")):
        c = rc.ResultCache(log=lambda line: None)
        assert c.limit_bytes() == int(rc.DEFAULT_MB * MB), "한도를 모를 때 기본값이 아니다"
        assert "unknown" in c.describe_limit(), c.describe_limit()


def test_memory_limit_is_read_only_once():
    """요청마다 cgroup 파일을 읽으면 안 된다 — 한도는 실행 중에 안 바뀐다."""
    counts = {"cgroup": 0, "physical": 0}
    saved = (rc._cgroup_limit, rc._physical_ram)

    def fake_cgroup(paths=rc.CGROUP_LIMIT_FILES):
        counts["cgroup"] += 1
        return 4 * 1024 * MB

    def fake_physical():
        counts["physical"] += 1
        return 16 * 1024 * MB

    rc._cgroup_limit, rc._physical_ram = fake_cgroup, fake_physical
    rc.detect_memory_limit.cache_clear()
    try:
        with _Env():
            c = _cache(limit_mb=None, logs=[])
            c._sizer = lambda value: value["nbytes"]
            calls: list = []
            for i in range(200):
                c.get_or_load(f"r{i % 5}", 1, _loader(1, calls))
                c.limit_bytes()
            c.sweep()
            c.describe_limit()
        assert counts == {"cgroup": 1, "physical": 1}, f"한도를 여러 번 읽었다: {counts}"
    finally:
        rc._cgroup_limit, rc._physical_ram = saved
        rc.detect_memory_limit.cache_clear()


def test_pick_smaller_of_container_and_physical():
    G = 1024 * MB
    assert rc._pick_memory_limit(4 * G, 16 * G) == (4 * G, "container limit")
    assert rc._pick_memory_limit(64 * G, 16 * G) == (16 * G, "physical RAM"), \
        "컨테이너 한도가 물리 RAM 보다 크면 의미가 없다"
    assert rc._pick_memory_limit(4 * G, 0) == (4 * G, "container limit")
    assert rc._pick_memory_limit(0, 16 * G) == (16 * G, "physical RAM")
    assert rc._pick_memory_limit(0, 0) == (0, "unknown")


def test_cgroup_file_parsing():
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="qai_cgroup_test_"))

    def f(name, text):
        p = d / name
        p.write_text(text, encoding="ascii")
        return str(p)

    missing = str(d / "nope")
    assert rc._cgroup_limit((f("v2", "max\n"),)) == 0, "v2 'max' 는 한도 없음이다"
    assert rc._cgroup_limit((f("v1", "9223372036854771712\n"),)) == 0, "v1 거대수는 한도 없음이다"
    assert rc._cgroup_limit((f("ok", "8589934592\n"),)) == 8589934592
    assert rc._cgroup_limit((missing, f("ok2", "1073741824"))) == 1073741824, "없는 파일 다음을 안 봤다"
    assert rc._cgroup_limit((f("junk", "garbage"), f("ok3", "2147483648"))) == 2147483648
    assert rc._cgroup_limit((missing,)) == 0


def test_byte_accounting_never_drifts():
    clock = _Clock()
    c = _cache(limit_mb=5, idle_sec=30, clock=clock)
    calls: list = []
    for i in range(40):
        c.get_or_load(f"r{i % 7}", i % 3, _loader(1 + (i % 4), calls))
        if i % 5 == 0:
            clock.t += 31
            c.sweep()
    s = c.stats()
    real = sum(e.nbytes for e in c._items.values())
    assert s["bytes"] == real, f"회계 {s['bytes']} ≠ 실제 {real} — 상한이 조용히 무력화된다"
    clock.t += 10 ** 6
    c.sweep()
    s = c.stats()
    assert s["entries"] == 0 and s["bytes"] == 0, f"다 버렸는데 남았다: {s}"


def test_loader_failure_does_not_poison():
    c = _cache()

    def boom():
        raise ValueError("깨진 JSON")
    try:
        c.get_or_load("r", 1, boom)
    except ValueError:
        pass
    else:
        raise AssertionError("읽기 실패를 삼켰다 — 호출부가 404/500 을 못 낸다")
    assert c.stats()["entries"] == 0, "실패한 결과가 캐시에 들어갔다"
    calls: list = []
    c.get_or_load("r", 1, _loader(1, calls))
    assert calls == [""], "실패 후 다시 열 때 읽지 않았다"


def test_logs_when_evicting_and_silent_otherwise():
    logs: list = []
    c = _cache(limit_mb=1, logs=logs)
    calls: list = []
    c.get_or_load("a", 1, _loader(1, calls))
    assert logs == [], f"버린 게 없는데 로그를 찍었다: {logs}"
    c.get_or_load("b", 1, _loader(1, calls))
    assert len(logs) == 1 and logs[0].startswith("[RESULT_CACHE]"), f"버렸는데 말이 없다: {logs}"
    assert "evicted=1" in logs[0], logs[0]


def test_concurrent_loads_keep_accounting_consistent():
    c = _cache(limit_mb=50)
    calls: list = []
    errors: list = []

    def worker(n: int):
        try:
            for i in range(30):
                c.get_or_load(f"k{(n * 7 + i) % 20}", 1, _loader(1, calls))
        except Exception as e:                   # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"동시 접근에서 예외: {errors[:1]}"
    real = sum(e.nbytes for e in c._items.values())
    assert c.stats()["bytes"] == real, "동시 접근 뒤 바이트 회계가 어긋났다"
    assert c.stats()["entries"] <= 20


def test_frames_nbytes_counts_strings_deep():
    try:
        import pandas as pd
    except Exception:
        print("        (pandas 없음 — 건너뜀)")
        return
    df = pd.DataFrame({"lot": [f"LOT{i:06d}" for i in range(10_000)], "v": range(10_000)})
    n = rc.frames_nbytes([df, df])
    shallow = int(df.memory_usage(deep=False).sum()) * 2
    assert n > shallow, "문자열 객체를 안 세서 실제보다 작게 잡았다 — 상한이 헐거워진다"
    assert rc.frames_nbytes([object()]) == 0, "크기를 못 재는 값에서 죽었다"



def test_default_sizer_counts_real_footprint():
    """기본 회계는 deep 측정 × FOOTPRINT_FACTOR 다 — deep 만 세면 실제의 1/3~1/4 다."""
    try:
        import pandas as pd
    except Exception:
        print("        (pandas 없음 — 건너뜀)")
        return
    df = pd.DataFrame({"lot": [f"LOT{i:06d}" for i in range(5_000)]})
    c = rc.ResultCache(limit_mb=1024, idle_sec=0, log=lambda line: None)
    c.get_or_load("a", 1, lambda: ([{}], [df]))
    assert rc.FOOTPRINT_FACTOR >= 2
    assert c.stats()["bytes"] == int(rc.frames_nbytes([df]) * rc.FOOTPRINT_FACTOR)


def _rss_mb() -> int:
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS"):
                return int(line.split()[1]) // 1024
    return 0


def test_process_memory_stays_near_the_limit_under_threaded_loads():
    """상한이 **프로세스 메모리**를 실제로 묶는가 — 운영처럼 스레드풀에서 여러 결과를 연다.

    예전 회계(deep 그대로)로는 같은 조건에서 상한의 3~4배가 잡혔다.
    """
    import gc
    import json as _json
    import os as _os
    from concurrent.futures import ThreadPoolExecutor
    try:
        import pandas as pd
    except Exception:
        print("        (pandas 없음 — 건너뜀)")
        return
    if not _os.path.exists("/proc/self/status"):
        print("        (/proc 없음 — 건너뜀)")
        return

    texts = {i: _json.dumps([{"lot": f"LOT{i}_{r:07d}", "step": f"STEP_{r % 500:03d}",
                              "item": f"ITEM_{r % 97}", "val": r * 0.1,
                              "desc": f"설명 텍스트 {r} 번째"} for r in range(100_000)],
                            ensure_ascii=False) for i in range(10)}
    gc.collect()
    base = _rss_mb()
    limit = 150
    c = rc.ResultCache(limit_mb=limit, idle_sec=0, log=lambda line: None)

    def job(i):
        _, dfs = c.get_or_load(f"r{i}", 1,
                               lambda: ([{}], [pd.DataFrame(_json.loads(texts[i]))]))
        return len(dfs[0].iloc[:50].to_dict(orient="records"))

    with ThreadPoolExecutor(max_workers=8) as ex:
        for _ in range(2):
            list(ex.map(job, range(10)))
            gc.collect()
    grown = _rss_mb() - base
    assert grown < limit * 2, f"상한 {limit}MB 인데 프로세스가 +{grown}MB 잡았다"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:
            failed += 1
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
