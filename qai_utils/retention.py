"""오래된 결과 파일을 지운다 — qai_result 는 지금까지 **무한히** 쌓였다.

무엇을 푸는가
───────────────────────────────────────────────────────────────────────────────
조회 결과는 qai_result/{result_id}.json 에 남는데, 지우는 코드가 레포 전체에서
한 군데뿐이었다(사용자가 메시지를 직접 삭제할 때 — app_server.remove_message_pair).
TTL 도 용량 상한도 없다. 실측 최대 파일이 0.57GB 이므로 운영 디스크를 언젠가 먹는다.
execute_code 의 /output 수거가 붙으면서 결과가 쌓이는 통로가 하나 더 늘었다.

qai_staging 과 qai_exec_output 은 각자 6시간 TTL 이 있다(중간 산출물이라 짧다).
여기서 다루는 것은 **최종 결과**다.

무엇을 지우나 — 그리고 왜 같이 지우나
───────────────────────────────────────────────────────────────────────────────
    qai_result/     표 본체.        디스크를 먹는 실체
    qai_reference/  메타·세션 색인.  result_id 를 **가리킨다**
    .graph_agent_logs/  SQL 그래프 실행 로그(디버깅용)

한쪽만 지우면 안 된다. 결과만 지우고 메타를 남기면 qai_find_sources 가 후보를
찾아 놓고 load_data_refs_sync 가 파일을 못 읽는다 — 사용자에게는 "있다더니 없다"
로 보인다. 그래서 같은 시계로 함께 쓸어내되 **메타를 먼저** 지운다. 중간에 죽으면
결과 파일만 남는데, 그건 다음 스윕이 주워 간다(어차피 오래된 것이다).

qai_csv_history 는 건드리지 않는다 — 스레드당 파일 하나에 경로 목록만 들어 있어
작고, 스레드 자체는 DB 의 사용자 데이터라 수명이 다르다.

⚠️ 지난 대화의 표는 깨진다 — 이건 TTL 의 값이 아니라 성질이다
───────────────────────────────────────────────────────────────────────────────
저장된 답변 카드는 result_id 만 들고 있고 표 데이터는 이 파일에 있다. 보관기간이
지난 대화를 열면 /api/result 가 404 를 주고 그 카드는 표를 못 그린다(답변 텍스트는
남는다). 며칠로 잡든 마찬가지이고, 안 지우면 디스크가 찬다 — 둘 중 하나를 고르는
문제다. QAI_RETENTION_DAYS=0 으로 끌 수 있게 열어 둔다.

정책 — QAI_RETENTION_DAYS
───────────────────────────────────────────────────────────────────────────────
    (미설정)  7일
    0 이하    끈다(예전처럼 무한히 쌓인다)
    QAI_RETENTION_SWEEP_HOURS 로 스윕 주기(기본 6시간)를 바꾼다.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

ENV_DAYS = "QAI_RETENTION_DAYS"
ENV_SWEEP_HOURS = "QAI_RETENTION_SWEEP_HOURS"

DEFAULT_DAYS = 7.0
DEFAULT_SWEEP_HOURS = 6.0


def _positive_float(name: str, default: float) -> float:
    """환경변수를 읽되 **절대 예외를 내지 않는다** — 오타 하나로 기동이 막히면 안 된다."""
    raw = str(os.getenv(name, "") or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        print(f"[retention] {name}={raw!r} 를 숫자로 읽지 못해 기본값 {default} 을 씁니다.",
              flush=True)
        return default


def retention_days() -> float:
    """0 이하면 '끔' 이다."""
    return _positive_float(ENV_DAYS, DEFAULT_DAYS)


def enabled() -> bool:
    return retention_days() > 0


def sweep_interval_seconds() -> float:
    hours = _positive_float(ENV_SWEEP_HOURS, DEFAULT_SWEEP_HOURS)
    # 너무 짧으면 디스크만 훑는다. 최소 10분.
    return max(600.0, hours * 3600.0)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def targets() -> list[Path]:
    """쓸어낼 폴더 — **순서가 계약이다.** 메타(qai_reference)가 결과보다 먼저다.

    메일 폴더도 여기 든다. qai_mailbody 는 사용자가 쓴 **메일 본문 원문**이고
    qai_mailpending 은 수신자 주소가 든 발송 대기 건이라, 조회 결과와 같은 이유로
    무한히 쌓이면 안 된다. 대기 건에는 따로 TTL(기본 24시간)이 있어 그 뒤로는
    눌러도 발송되지 않지만, TTL 은 **발송을 막을 뿐 파일을 지우지 않는다** —
    지우는 것은 여기다.
    """
    root = _repo_root()
    # 메타 → 데이터 순. qai_mailpending 은 body_id 와 result_id 를 **가리키는** 쪽이라
    # 가리켜지는 qai_mailbody·qai_result 보다 먼저 지운다(qai_reference 와 같은 이유).
    # .graph_agent_logs — SQL 그래프의 실행 로그(.log/.json/.sql/앞부분 .csv). 아무것도
    # 가리키지 않고 가리켜지지도 않아 순서와 무관하다. 예전엔 지우는 곳이 없었다.
    # 입력창에 붙인 이미지(qai_utils/chat_images.py) — 대화 기록에는 남기지 않고 파일만 있다.
    # Hermes 가 읽을 수 있는 HERMES_HOME/cache 아래라 레포 루트 바로 밑이 아니다.
    from qai_utils.chat_images import root as _chat_image_root
    return [root / "qai_reference", root / "qai_mailpending",
            root / "qai_result", root / "qai_mailbody", root / ".graph_agent_logs",
            _chat_image_root()]


def _expired_files(root: Path, cutoff: float) -> list[Path]:
    """cutoff 보다 오래된 정규 파일. 심볼릭 링크와 폴더 밖은 건드리지 않는다.

    ⚠️ 위험한 것은 링크된 **디렉터리**다 — 파일 링크가 아니다
    ───────────────────────────────────────────────────────────────────────────
    unlink(2) 는 심볼릭 링크를 따라가지 않는다. 링크 파일을 지워도 사라지는 것은
    링크뿐이라 원본은 무사하다(변이 시험으로 확인했다 — islink 검사를 빼도 원본은
    남는다). 그러니 exec_output._safe_files 의 이유를 여기 그대로 옮겨 적으면 안 된다.
    거기는 파일을 **여는** 쪽이라 링크를 따라가면 내용이 새지만, 여기는 지우는 쪽이다.

    진짜 구멍은 하위 디렉터리 링크다. qai_result 안에 다른 곳을 가리키는 디렉터리
    링크가 있으면, 따라 들어가는 순간 그 안의 **진짜 파일들**이 지워진다. 이걸
    세 겹으로 막는다 — 변이 시험에서 확인한 각 겹의 실제 역할:

        dirs.remove pruning   실제로 막고 있는 것. 이것만 남기고 나머지 둘을 빼도
                              안 뚫린다.
        followlinks=False     pruning 이 없을 때 대신 막는다.
        realpath 포함검사      앞의 둘이 다 없을 때 대신 막는다.

    셋을 **전부** 빼야 비로소 남의 파일이 지워진다(그때 테스트가 실패한다). 한 겹만
    두면 그 한 줄을 지우는 순간 조용히 뚫리므로 셋 다 남긴다.

    파일 링크를 거르는 것은 안전이 아니라 정확성 때문이다 — unlink 는 링크만
    지우므로 원본은 무사하지만, stat().st_size 가 링크를 따라가 원본 크기를 세면
    "몇 MB 정리했다" 가 틀린 값이 된다.
    """
    found: list[Path] = []
    try:
        real_root = os.path.realpath(str(root))
    except OSError:
        return found
    for parent, dirs, names in os.walk(str(root), followlinks=False):
        for name in list(dirs):
            if os.path.islink(os.path.join(parent, name)):
                dirs.remove(name)
        for name in names:
            path = Path(parent) / name
            try:
                info = os.lstat(str(path))
            except OSError:
                continue
            if not os.path.isfile(str(path)) or os.path.islink(str(path)):
                continue
            if info.st_mtime > cutoff:
                continue
            try:
                real = os.path.realpath(str(path))
            except OSError:
                continue
            if not real.startswith(real_root + os.sep):
                continue
            found.append(path)
    return found


def sweep(*, now: float | None = None, days: float | None = None,
          dry_run: bool = False) -> dict:
    """보관기간이 지난 결과를 지운다. **예외를 밖으로 내지 않는다.**

    반환 {"enabled", "days", "deleted", "bytes", "errors", "by_dir"}.

    청소가 서비스를 죽이면 안 된다 — 디스크가 차는 것보다 챗이 안 뜨는 게 나쁘다.
    """
    report: dict = {"enabled": True, "days": 0.0, "deleted": 0, "bytes": 0,
                    "errors": 0, "by_dir": {}}
    try:
        window = retention_days() if days is None else float(days)
        report["days"] = window
        if window <= 0:
            report["enabled"] = False
            return report

        cutoff = (time.time() if now is None else now) - window * 86400.0
        for root in targets():
            name = root.name
            report["by_dir"][name] = {"deleted": 0, "bytes": 0}
            if not root.is_dir():
                continue
            for path in _expired_files(root, cutoff):
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
                if dry_run:
                    report["by_dir"][name]["deleted"] += 1
                    report["by_dir"][name]["bytes"] += size
                    report["deleted"] += 1
                    report["bytes"] += size
                    continue
                try:
                    path.unlink()
                except OSError:
                    report["errors"] += 1
                    continue
                report["by_dir"][name]["deleted"] += 1
                report["by_dir"][name]["bytes"] += size
                report["deleted"] += 1
                report["bytes"] += size
    except Exception as e:                                       # noqa: BLE001
        report["errors"] += 1
        print(f"[retention] 스윕 중 오류(무시): {type(e).__name__}: {e}", flush=True)
    return report


def sweep_and_log(*, dry_run: bool = False) -> dict:
    """스윕하고 **한 줄 남긴다.**

    사용자 데이터를 조용히 지우면 안 된다 — "예전 대화 표가 왜 안 뜨죠" 의 유일한
    단서가 이 줄이다. 지운 게 없으면 시끄럽게 굴지 않는다.
    """
    report = sweep(dry_run=dry_run)

    # 만료된 다운로드 토큰 행도 같이 치운다 — 파일과 달리 DB 라 여기 붙인다.
    # ⚠️ 감사 이력(mcp_tool_calls)은 **건드리지 않는다.** 토큰은 상태고 이력은
    #    기록이라 수명이 다르다. 토큰이 사라져도 "누가 언제 받아갔나" 는 남아야 한다.
    if not dry_run:
        try:
            from qai_store import purge_expired_download_tokens
            gone = purge_expired_download_tokens()
            if gone:
                print(f"[retention] 만료 다운로드 토큰 {gone}건 정리", flush=True)
        except Exception as e:                                   # noqa: BLE001
            print(f"[retention] 토큰 정리 실패(계속 진행): {e!r}", flush=True)

    # 오브젝트 스토리지의 다운로드 사본 — 버킷에 라이프사이클 규칙이 없어 여기서 지운다.
    # 로컬 보관기간과 따로 간다(QAI_S3_KEEP_HOURS, 기본 24시간 — 사본은 임시 파일이다).
    if not dry_run:
        try:
            from qai_utils import s3_export
            s3 = s3_export.purge_old_exports()
            if s3["enabled"] and (s3["deleted"] or s3["errors"]):
                print(f"[retention] S3 사본 {s3['deleted']}개 정리"
                      f"({s3_export.keep_hours():g}시간 지난 것, 남은 {s3['kept']}개)"
                      + (f", 실패 {s3['errors']}건 {s3['reason']}" if s3["errors"] else ""),
                      flush=True)
            elif s3["reason"] == "empty-prefix":
                print("[retention] ⚠️ QAI_S3_PREFIX 가 비어 있어 S3 사본을 정리하지 않습니다"
                      "(버킷 전체를 지우지 않게)", flush=True)
        except Exception as e:                                   # noqa: BLE001
            print(f"[retention] S3 사본 정리 실패(계속 진행): {e!r}", flush=True)

    # 개인 스킬 초안 — 결과 파일과 같은 보관기간(QAI_RETENTION_DAYS, 기본 7일). 꺼져 있으면
    # 같이 안 지운다. 저장된 스킬은 다른 표(personal_skills)라 영향이 없다.
    if not dry_run and report["enabled"]:
        try:
            from qai_store import purge_old_skill_drafts
            gone = purge_old_skill_drafts(days=report["days"])
            if gone:
                print(f"[retention] {report['days']:g}일 지난 스킬 초안 {gone}건 정리", flush=True)
        except Exception as e:                                   # noqa: BLE001
            print(f"[retention] 스킬 초안 정리 실패(계속 진행): {e!r}", flush=True)

    if not report["enabled"]:
        print(f"[retention] 꺼짐({ENV_DAYS}={retention_days()}) — 결과 파일을 지우지 않습니다.",
              flush=True)
        return report
    if report["deleted"] or report["errors"]:
        detail = ", ".join(f"{k} {v['deleted']}개" for k, v in report["by_dir"].items())
        print(f"[retention] {report['days']:g}일 지난 결과 {report['deleted']}개 "
              f"({report['bytes'] / 1024 / 1024:.1f}MB) 정리{'(모의)' if dry_run else ''} "
              f"— {detail}"
              + (f", 실패 {report['errors']}건" if report["errors"] else ""), flush=True)
    return report


async def run_forever() -> None:
    """기동 직후 한 번 쓸고, 그 뒤 주기적으로 쓴다. app_server 의 lifespan 이 부른다.

    파일 IO 라 to_thread 로 돌린다 — 파일이 수만 개면 이벤트루프가 그만큼 멈춘다.
    """
    import asyncio

    while True:
        try:
            await asyncio.to_thread(sweep_and_log)
        except asyncio.CancelledError:
            raise
        except Exception as e:                                   # noqa: BLE001
            print(f"[retention] 주기 스윕 실패(계속 진행): {e!r}", flush=True)
        try:
            await asyncio.sleep(sweep_interval_seconds())
        except asyncio.CancelledError:
            raise
