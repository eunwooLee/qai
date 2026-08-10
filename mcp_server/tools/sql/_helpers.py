"""카드를 띄울지 말지 판정하는 규칙.

여기 규칙이 하나 어긋나면 증상이 둘 중 하나로 나타난다 —
"표 없는 쿼리 카드가 남는다"(느슨함) / "정상 결과의 카드가 사라진다"(과함).
후자가 훨씬 나쁘므로 판단이 애매하면 **카드를 띄우는 쪽**으로 기울인다.
"""

from __future__ import annotations

import json

# 카드를 만들면 안 되는 종료 사유. 결과 파일은 있어도 내용이 쓸모없다.
_FAILED_REASONS = {"timeout", "max_trial_limit_reached"}


def _has_table(result_id: str) -> bool:
    """저장된 결과에 실제로 표가 들어 있는가.

    화면 렌더를 결정하는 **바로 그 값**을 본다 — save_result 가 남긴 tabs.
    조회가 0행이면 _to_tabs_sync 가 빈 DataFrame 을 건너뛰어 tabs 가 [] 가 되고,
    TablesCard 는 아무것도 안 그린다. 그때 SqlCard 만 남아 '표 없는 쿼리 카드'가 뜬다.

    data_profile 로 판정하지 않는 이유: 그래프 상태를 거쳐 오는 값이라 최종 결과까지
    제대로 실려 온다는 보장이 없다(실측에서 정상 결과도 exists=False 로 와서
    카드가 전부 사라졌다). 파일은 우리가 방금 쓴 것이라 거짓말하지 않는다.

    대형 조회 결과는 수백 MB 라 여기서 파싱하면 그게 더 큰 문제다 →
    **작은 파일만 읽는다**. 빈 결과는 {"tabs": []} 수준이라 항상 이 안에 든다.
    """
    try:
        from qai_utils.common import RESULT_DIR
        path = RESULT_DIR / f"{result_id}.json"
        if not path.exists():
            return False
        if path.stat().st_size > 4096:
            return True          # 이 크기면 표가 확실히 있다 — 열어볼 필요 없다
        return bool(json.loads(path.read_text(encoding="utf-8")).get("tabs"))
    except Exception:
        return True              # 판단 불가 → 카드를 띄운다(정상 결과를 잃는 쪽이 더 나쁘다)


def _is_failed(result: dict) -> bool:
    """카드를 띄우면 안 되는 결과인가.

    ① 하드 실패 — error / timeout / max_trial / result_id 없음.
    ② 표가 없는 결과 — 그래프는 정상 종료했는데 조회 결과가 0행인 경우.
       error 도 없고 termination_reason 도 실패 값이 아니라 ① 로는 안 걸린다.
       실사용에서 제일 자주 보이는 케이스이고, 에이전트가 이어서 재조회하면
       그 껍데기가 성공한 표 옆에 나란히 남는다.
    """
    if bool(result.get("error")) or not result.get("result_id"):
        return True
    if (result.get("termination_reason") or "") in _FAILED_REASONS:
        return True
    return not _has_table(result["result_id"])


def _discard(thread_id: str, ref: str) -> None:
    """버려진 시도의 카드와 결과 파일을 치운다(현재 턴의 것만)."""
    try:
        from hermes_bridge.fine_progress import drop_artifact
        removed = drop_artifact(thread_id, ref)
    except Exception as e:
        print(f"[MCP][sql] 카드 회수 실패(무시) ref={ref}: {e!r}", flush=True)
        return
    if not removed:
        # 현재 턴에 없던 슬롯 — 저장된 답변의 것일 수 있어 건드리지 않는다.
        print(f"[MCP][sql] supersedes={ref} — 현재 턴에 없는 슬롯이라 무시", flush=True)
        return
    print(f"[MCP][sql] 카드 회수 ref={ref} (재조회로 대체됨)", flush=True)
    rid = removed.get("result_id")
    if not rid:
        return
    try:
        from qai_utils.common import RESULT_DIR
        # rid 는 우리가 만든 값이지만, 경로 조작 여지를 남기지 않는다.
        if "/" not in rid and "\\" not in rid and ".." not in rid:
            (RESULT_DIR / f"{rid}.json").unlink(missing_ok=True)
    except Exception as e:
        # 파일이 잠겨 있으면(Windows) 지워지지 않는다 — 카드는 이미 걷혔으니 치명적이진
        # 않지만, "파일은 있는데 카드가 없다" 를 디버깅할 때 이 로그가 결정적이다.
        print(f"[MCP][sql] 버려진 결과 파일 삭제 실패 {rid}: {e!r}", flush=True)
