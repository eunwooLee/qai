"""[측정용] 동시 사용자 부하 + 프로세스 RAM 실측.

목적
────────────────────────────────────────────────────────────────────────────
"동시 N명일 때 RAM 얼마나 먹나"를 추정 대신 실측한다. 특히 **큰 결과 쿼리
(예: 10만 줄)** 를 넣어 SQL 결과 DataFrame + tabs 복제로 인한 메모리 스파이크를
직접 관찰하는 게 핵심. 게이트웨이 세션 엔드포인트를 직접 때리므로(품질툴 포함)
pandas 후처리가 도는 게이트웨이 프로세스의 RSS 가 그대로 잡힌다.

무엇을 재나
────────────────────────────────────────────────────────────────────────────
- 대상 프로세스(기본: hermes 게이트웨이 / uvicorn app_server / memory_controller /
  nginx)의 RSS 를 백그라운드 스레드에서 주기 샘플링 → 프로세스별 baseline·peak·Δ.
- 시스템 가용메모리(available) 의 최저점 → OOM 여유 판단.
- 턴별 지연(p50/p95/max), HTTP/에러, 툴 호출 카운트.

실행 (게이트웨이가 뜬 서버에서)
────────────────────────────────────────────────────────────────────────────
    # 리눅스
    export HERMES_API_URL="http://127.0.0.1:8642"
    export HERMES_API_KEY="<API_SERVER_KEY>"
    # 윈도우 PowerShell
    $env:HERMES_API_URL="http://127.0.0.1:8642"; $env:HERMES_API_KEY="<API_SERVER_KEY>"

    # 가벼운 질문으로 20명 동시(오케스트레이션 부하)
    python scripts/load_measure.py --users 20 --rounds 3

    # ★ 큰 결과셋 질문으로 DataFrame 스파이크 측정(대표적으로 행 많이 나오는 질문을 넣을 것)
    python scripts/load_measure.py --users 20 --rounds 2 \
        --question "최근 3개월 전체 로트의 계측 이력을 모두 보여줘"

    # 서서히 늘리며(ramp) 관찰, 타임라인 CSV 저장
    python scripts/load_measure.py --users 20 --ramp 10 --out ram_timeline.csv

주의: 실제 LLM 을 users*rounds 회 호출하고 실제 DB 쿼리를 돌린다. 운영 부하를
감안해 수치를 조절하라. --question 은 세션 엔드포인트로 그대로 전달된다.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import threading
import time
import uuid
from collections import Counter

import httpx

try:
    import psutil
except ImportError:
    psutil = None

API_URL = os.getenv("HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/")
API_KEY = os.getenv("HERMES_API_KEY") or os.getenv("API_SERVER_KEY", "")


def _headers() -> dict:
    return {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}


def _parse_sse_block(block: str):
    event_name = None
    data_line = None
    for line in block.split("\n"):
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_line = line[5:].strip()
    if not data_line:
        return None
    import json
    try:
        data = json.loads(data_line)
    except Exception:
        return None
    if isinstance(data, dict) and not data.get("event") and event_name:
        data["event"] = event_name
    return data


# ── RAM 샘플러 (백그라운드 스레드) ──────────────────────────────────────────
class RamSampler(threading.Thread):
    """대상 프로세스들의 RSS 와 시스템 가용메모리를 주기적으로 기록한다."""

    def __init__(self, match_patterns, interval=0.5, csv_path=None):
        super().__init__(daemon=True)
        self.patterns = [p.lower() for p in match_patterns if p]
        self.interval = interval
        self.csv_path = csv_path
        self._halt = threading.Event()
        # pid -> {"label":str, "peak":int, "base":int, "last":int}
        self.procs: dict[int, dict] = {}
        self.sys_avail_min = None
        self.sys_total = None
        self.samples = []  # (t, total_rss, sys_avail)
        self._t0 = time.monotonic()

    def _match(self, proc) -> str | None:
        try:
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            name = (proc.info.get("name") or "").lower()
        except Exception:
            return None
        hay = f"{name} {cmd}"
        for p in self.patterns:
            if p in hay:
                # 사람이 읽기 좋은 라벨
                if "hermes" in p or "gateway" in hay and "hermes" in hay:
                    return "hermes-gateway"
                return p
        return None

    def _scan_once(self):
        if psutil is None:
            return
        total = 0
        for proc in psutil.process_iter(attrs=["pid", "name", "cmdline"]):
            label = self._match(proc)
            if not label:
                continue
            try:
                rss = proc.memory_info().rss
            except Exception:
                continue
            total += rss
            rec = self.procs.get(proc.info["pid"])
            if rec is None:
                self.procs[proc.info["pid"]] = {
                    "label": label, "peak": rss, "base": rss, "last": rss}
            else:
                rec["last"] = rss
                if rss > rec["peak"]:
                    rec["peak"] = rss
        vm = psutil.virtual_memory()
        if self.sys_total is None:
            self.sys_total = vm.total
        if self.sys_avail_min is None or vm.available < self.sys_avail_min:
            self.sys_avail_min = vm.available
        self.samples.append((round(time.monotonic() - self._t0, 2), total, vm.available))

    def run(self):
        if psutil is None:
            return
        # baseline: 부하 전 첫 스캔값을 base 로 잡는다(외부에서 mark_baseline 호출).
        while not self._halt.is_set():
            self._scan_once()
            self._halt.wait(self.interval)

    def mark_baseline(self):
        """현재 last 값을 baseline 으로 고정(부하 시작 직전에 호출)."""
        for rec in self.procs.values():
            rec["base"] = rec["last"]

    def stop(self):
        self._halt.set()

    def write_csv(self):
        if not self.csv_path or not self.samples:
            return
        try:
            with open(self.csv_path, "w", encoding="utf-8") as f:
                f.write("t_sec,total_rss_bytes,sys_available_bytes\n")
                for t, tot, av in self.samples:
                    f.write(f"{t},{tot},{av}\n")
        except Exception as e:
            print(f"[warn] CSV 쓰기 실패: {e!r}")


def _mb(n) -> str:
    return f"{n / (1024*1024):.0f} MB" if n else "—"


def _gb(n) -> str:
    return f"{n / (1024*1024*1024):.2f} GB" if n else "—"


# ── 부하 구동 ────────────────────────────────────────────────────────────────
async def _ensure_session(client, sid, stats):
    try:
        r = await client.post(f"{API_URL}/api/sessions", headers=_headers(),
                              json={"id": sid}, timeout=30)
        if r.status_code not in (200, 201, 409):
            stats["errors"].append(f"{sid}: 세션생성 {r.status_code} {r.text[:120]}")
            return False
        return True
    except Exception as e:
        stats["errors"].append(f"{sid}: 세션생성 {e!r}")
        return False


async def _chat_turn(client, sid, message, stats):
    import json  # noqa
    t0 = time.monotonic()
    ok = False
    try:
        async with client.stream(
            "POST", f"{API_URL}/api/sessions/{sid}/chat/stream",
            headers=_headers(), json={"message": message}, timeout=None,
        ) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")[:160]
                stats["errors"].append(f"{sid}: HTTP {resp.status_code} {body}")
                return
            buffer = ""
            async for chunk in resp.aiter_text():
                buffer += chunk
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    evt = _parse_sse_block(block)
                    if not evt:
                        continue
                    et = evt.get("event") or "?"
                    if et == "tool.started":
                        stats["tools"][evt.get("tool_name") or "?"] += 1
                    elif et == "error":
                        stats["errors"].append(f"{sid}: {evt.get('message')}")
                    elif et == "done":
                        ok = True
    except Exception as e:
        stats["errors"].append(f"{sid}: {e!r}")
    finally:
        stats["latencies"].append(time.monotonic() - t0)
        if ok:
            stats["ok"] += 1


async def _user(client, idx, question, rounds, stats, ramp_delay):
    if ramp_delay:
        await asyncio.sleep(ramp_delay)
    sid = f"load_{int(time.time())}_{idx}_{uuid.uuid4().hex[:6]}"
    stats["sids"].append(sid)
    if not await _ensure_session(client, sid, stats):
        return
    for _ in range(rounds):
        await _chat_turn(client, sid, question, stats)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=20, help="동시 사용자 수")
    ap.add_argument("--rounds", type=int, default=3, help="사용자당 질문 반복 수")
    ap.add_argument("--question", default="안녕, 너는 무엇을 도와줄 수 있어? 한 문장으로.",
                    help="보낼 질문(큰 결과셋 측정 시 행 많이 나오는 SQL 질문을 넣을 것)")
    ap.add_argument("--ramp", type=float, default=0.0,
                    help="사용자 시작을 이 시간(초)에 걸쳐 균등 분산(0=동시)")
    ap.add_argument("--interval", type=float, default=0.5, help="RAM 샘플 주기(초)")
    ap.add_argument("--match", default="hermes,uvicorn,memory_controller,nginx",
                    help="RSS 측정할 프로세스 cmdline 패턴(쉼표구분)")
    ap.add_argument("--out", default="", help="RAM 타임라인 CSV 저장 경로")
    ap.add_argument("--keep", action="store_true", help="끝나고 세션 삭제 안 함")
    args = ap.parse_args()

    if not API_KEY:
        print("❌ HERMES_API_KEY(또는 API_SERVER_KEY)가 비어 있음.")
        return
    if psutil is None:
        print("⚠️ psutil 이 없어 RAM 측정 불가(부하만 돎). pip install psutil 후 재실행 권장.")

    print(f"대상: {API_URL}  users={args.users} rounds={args.rounds} "
          f"ramp={args.ramp}s\n질문: {args.question!r}\n")

    sampler = RamSampler(args.match.split(","), interval=args.interval,
                         csv_path=(args.out or None))
    sampler.start()
    time.sleep(2.0)          # baseline 스캔 시간
    sampler.mark_baseline()
    base_avail = psutil.virtual_memory().available if psutil else None

    stats = {"errors": [], "tools": Counter(), "latencies": [], "ok": 0, "sids": []}

    t0 = time.monotonic()
    async with httpx.AsyncClient() as client:
        tasks = []
        for i in range(args.users):
            delay = (args.ramp * i / max(1, args.users - 1)) if args.ramp else 0.0
            tasks.append(_user(client, i, args.question, args.rounds, stats, delay))
        await asyncio.gather(*tasks)
        elapsed = time.monotonic() - t0

        if not args.keep:
            for sid in stats["sids"]:
                try:
                    await client.delete(f"{API_URL}/api/sessions/{sid}",
                                        headers=_headers(), timeout=30)
                except Exception:
                    pass

    time.sleep(args.interval * 2)
    sampler.stop()
    sampler.join(timeout=3)
    sampler.write_csv()

    # ── 리포트 ──────────────────────────────────────────────────────────────
    total_turns = args.users * args.rounds
    lat = sorted(stats["latencies"])
    def pct(p):
        if not lat:
            return 0.0
        k = min(len(lat) - 1, int(round(p / 100 * (len(lat) - 1))))
        return lat[k]

    print("\n" + "=" * 64)
    print(f"부하 요약  총턴={total_turns}  완료(done)={stats['ok']}  "
          f"오류={len(stats['errors'])}  소요={elapsed:.1f}s")
    if lat:
        print(f"지연(초)  p50={pct(50):.1f}  p95={pct(95):.1f}  "
              f"max={max(lat):.1f}  평균={statistics.mean(lat):.1f}")
    if stats["tools"]:
        print("툴 호출  " + ", ".join(f"{k}×{v}" for k, v in stats["tools"].items()))

    print("\n[RAM] 프로세스별 RSS (baseline=부하직전, peak=부하중 최대)")
    if psutil is None or not sampler.procs:
        print("  (psutil 없음 또는 매칭 프로세스 없음 — --match 패턴 확인)")
    else:
        base_sum = peak_sum = 0
        # 라벨별로 합쳐서 보기 좋게(같은 라벨 여러 pid 합산)
        by_label: dict[str, dict] = {}
        for rec in sampler.procs.values():
            L = by_label.setdefault(rec["label"], {"base": 0, "peak": 0, "n": 0})
            L["base"] += rec["base"]
            L["peak"] += rec["peak"]
            L["n"] += 1
        for label, L in sorted(by_label.items()):
            d = L["peak"] - L["base"]
            base_sum += L["base"]
            peak_sum += L["peak"]
            print(f"  {label:<20} base={_mb(L['base']):>9}  peak={_mb(L['peak']):>9}  "
                  f"Δ={_mb(d):>8}  (pid×{L['n']})")
        print(f"  {'─'*20}")
        print(f"  {'합계':<20} base={_mb(base_sum):>9}  peak={_mb(peak_sum):>9}  "
              f"Δ={_mb(peak_sum - base_sum):>8}")

    if psutil is not None:
        vm = psutil.virtual_memory()
        print(f"\n[시스템] 총 {_gb(sampler.sys_total)}  "
              f"가용 최저 {_gb(sampler.sys_avail_min)}  "
              f"(부하 후 현재 가용 {_gb(vm.available)})")
        if base_avail and sampler.sys_avail_min:
            print(f"        부하로 인한 가용 감소 ≈ {_mb(base_avail - sampler.sys_avail_min)}")

    if stats["errors"]:
        print(f"\n[오류 샘플] (총 {len(stats['errors'])})")
        for e in stats["errors"][:8]:
            print("  - " + str(e)[:160])

    if args.out:
        print(f"\n타임라인 CSV → {args.out}")
    print("=" * 64)
    print("팁: --question 에 '행 많이 나오는 SQL 질문'을 넣고 users 를 늘리며 "
          "peak/가용최저 변화를 보면 10만 줄급 스파이크를 실측할 수 있음.")


if __name__ == "__main__":
    asyncio.run(main())
