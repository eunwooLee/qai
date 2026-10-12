"""카드를 띄울지 말지 판정하는 규칙.

여기 규칙이 하나 어긋나면 증상이 둘 중 하나로 나타난다 —
"표 없는 쿼리 카드가 남는다"(느슨함) / "정상 결과의 카드가 사라진다"(과함).
후자가 훨씬 나쁘므로 판단이 애매하면 **카드를 띄우는 쪽**으로 기울인다.
"""

from __future__ import annotations

from ..._shared import has_table

# 카드를 만들면 안 되는 종료 사유. 결과 파일은 있어도 내용이 쓸모없다.
_FAILED_REASONS = {"timeout", "max_trial_limit_reached"}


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
    return not has_table(result["result_id"])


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
        from qai_utils.common import RESULT_DIR, RESULT_HEAD_DIR
        # rid 는 우리가 만든 값이지만, 경로 조작 여지를 남기지 않는다.
        if "/" not in rid and "\\" not in rid and ".." not in rid:
            (RESULT_DIR / f"{rid}.json").unlink(missing_ok=True)
            # 앞부분 파일도 같이 — 원본 없이 남으면 보관기간까지 쓸모없이 남는다.
            (RESULT_HEAD_DIR / f"{rid}.json").unlink(missing_ok=True)
    except Exception as e:
        # 파일이 잠겨 있으면(Windows) 지워지지 않는다 — 카드는 이미 걷혔으니 치명적이진
        # 않지만, "파일은 있는데 카드가 없다" 를 디버깅할 때 이 로그가 결정적이다.
        print(f"[MCP][sql] 버려진 결과 파일 삭제 실패 {rid}: {e!r}", flush=True)
