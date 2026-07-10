"""뽑은 이전 결과 위에서 코드로 집계/필터/그룹별을 계산해 답을 '확정'한다.

약한 모델이 샘플을 눈대중해 "가장 많은 공법"을 못 세는 문제를 해결하기 위해,
전체 결과 파일 기준으로 pure-python 계산 결과를 만들어 프롬프트에 주입한다.
집계 의도가 없으면 빈 문자열을 반환한다(그때는 기존 컨텍스트로).
"""
from __future__ import annotations
import re
from typing import List

from utils.csv_history import csv_manager
from utils.domain_context import column_alias_map

# ── 트리거 키워드 ────────────────────────────────────────────────
_MODE      = ["가장 많이", "제일 많이", "가장 많은", "제일 많은", "최다", "가장 흔", "제일 흔"]
_MODE_MIN  = ["가장 적게", "제일 적게", "가장 드문", "가장 적은", "최소 빈도"]
_MAX       = ["가장 큰", "가장 높", "제일 큰", "제일 높", "최댓값", "최고값", "최대값", "최대"]
_MIN       = ["가장 작은", "가장 낮", "제일 작은", "제일 낮", "최솟값", "최저값", "최소값", "최소"]
_MEAN      = ["평균", "average", "avg"]
_SUM       = ["합계", "총합", "다 더", "sum", "총 합"]
_UNIQ      = ["유니크", "종류", "어떤 값", "몇 종류", "unique", "distinct", "무슨 값", "어떤 게 있"]
_COUNT     = ["몇 개", "몇개", "몇 건", "몇건", "총 건", "몇 행", "건수", "개수", "총 몇", "총건수"]
_DUP       = ["중복", "겹치"]
_OOS       = ["oos", "스펙", "규격", "spec", "규격 초과", "스펙 아웃", "스펙아웃"]   # USL/LSL 기준
_OOC       = ["ooc", "관리한계", "컨트롤", "control", "관리 한계", "관리 이탈"]      # UCL/LCL 기준
_SPEC      = _OOS + ["이상치"]   # 일반 스펙아웃 트리거(진입용)
_OVER      = ["넘", "초과", "벗어", "이상", "over", "exceed"]
_UNDER     = ["미만", "이하", "미달", "under", "below"]

_ROW_CAP = 15   # 필터/샘플 출력 최대 행

# 코드로 아직 지원하지 않는 계산 단어(감지되면 '지원 안 함'을 솔직히 안내)
_UNSUPPORTED = ["표준편차", "편차", "분산", "std", "variance", "중앙값", "median",
                "상관", "correlation", "회귀", "regression", "누적", "cumulative",
                "분위", "백분위", "percentile", "quantile", "정규화", "가중", "weighted",
                "추세", "기울기", "공분산"]


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).casefold())


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _to_num(v):
    if _is_num(v):
        return float(v)
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _load_rows_cols(paths):
    for p in paths or []:
        tabs = csv_manager.load_result_data(p)
        if not tabs:
            continue
        for tab in tabs:
            rows = tab.get("rows", [])
            if rows:
                cols = [c.get("field", c) if isinstance(c, dict) else c for c in tab.get("columns", [])]
                if not cols:
                    cols = list(rows[0].keys())
                return cols, rows
    return [], []


def _numeric_cols(cols, rows):
    out = []
    for c in cols:
        vals = [r.get(c) for r in rows if r.get(c) is not None]
        if vals and all(_to_num(v) is not None for v in vals):
            out.append(c)
    return out


def _resolve_col(cols, q, rows=None, want_numeric=None, exclude=None):
    """질문 언급 → 도메인 별칭 → 유일 후보 순으로 컬럼을 찾는다."""
    exclude = exclude or set()
    cand_cols = [c for c in cols if c not in exclude]
    ql = (q or "").casefold()
    qn = _norm(q)
    for c in cand_cols:                       # 1) 직접 이름 매칭
        if _norm(c) and _norm(c) in qn:
            return c
    cbn = {_norm(c): c for c in cand_cols}      # 2) 도메인 별칭
    for alias, target in column_alias_map().items():
        if alias in ql and _norm(target) in cbn:
            return cbn[_norm(target)]
    if want_numeric is not None and rows is not None:   # 3) 유일 후보
        nums = set(_numeric_cols(cols, rows))
        cand = [c for c in cand_cols if (c in nums) == want_numeric]
        if len(cand) == 1:
            return cand[0]
    return None


def _clarify(cols, op_desc: str) -> str:
    """컬럼을 확정 못 했을 때, 실제 표 컬럼을 예시로 되묻는 메시지.
    '[확인]' 접두사를 보고 상위(normal)가 LLM 없이 그대로 사용자에게 되묻는다."""
    collist = ", ".join(str(c) for c in cols)
    return (f"[확인] '{op_desc}'을(를) 어느 컬럼 기준으로 할지 확실하지 않아요.\n"
            f"현재 결과 표의 컬럼: {collist}\n"
            f"이 중 어떤 컬럼(또는 비교할 컬럼)을 말씀하시는지 알려주시면 바로 계산해 드릴게요.")


def _fmt_rows(cols, rows, cap=_ROW_CAP):
    out = []
    for r in rows[:cap]:
        out.append("{" + ", ".join(f"{c}: {r.get(c)!r}" for c in cols) + "}")
    more = f"\n… 외 {len(rows) - cap}행" if len(rows) > cap else ""
    return "\n".join(out) + more


def analyze_result(paths: List[str], question: str) -> str:
    """집계/필터/그룹별 의도면 계산 결과 문자열, 아니면 ''."""
    q = question or ""
    ql = q.casefold()
    cols, rows = _load_rows_cols(paths)
    if not rows:
        return ""
    total = len(rows)
    try:
        # ── 1) 그룹별 ("X별 [집계] Y") ─────────────────────────────
        gm = re.search(r"([가-힣A-Za-z_]+)\s*별", q)
        if gm:
            gcol = _resolve_col(cols, gm.group(1), rows=rows)
            if gcol:
                groups: dict = {}
                for r in rows:
                    groups.setdefault(r.get(gcol), []).append(r)
                if any(w in ql for w in _COUNT) or not _numeric_cols(cols, rows):
                    items = sorted(groups.items(), key=lambda kv: len(kv[1]), reverse=True)
                    body = ", ".join(f"{k}: {len(v)}개" for k, v in items[:15])
                    return f"[집계] {gcol}별 건수 (전체 {total}행): {body}"
                vcol = _resolve_col(cols, q, rows=rows, want_numeric=True, exclude={gcol})
                if vcol:
                    if any(w in ql for w in _SUM):
                        op, fn = "합계", lambda vs: sum(vs)
                    elif any(w in ql for w in _MAX):
                        op, fn = "최대", lambda vs: max(vs)
                    elif any(w in ql for w in _MIN):
                        op, fn = "최소", lambda vs: min(vs)
                    else:
                        op, fn = "평균", lambda vs: sum(vs) / len(vs)
                    res = []
                    for k, v in groups.items():
                        nums = [_to_num(r.get(vcol)) for r in v if _to_num(r.get(vcol)) is not None]
                        if nums:
                            res.append((k, fn(nums)))
                    res.sort(key=lambda kv: kv[1], reverse=True)
                    body = ", ".join(f"{k}: {round(val, 4)}" for k, val in res[:15])
                    return f"[집계] {gcol}별 {vcol} {op} (전체 {total}행): {body}"

        # ── 2) OOS(규격, USL/LSL) / OOC(관리한계, UCL/LCL) / limit 필터 ──
        #     명시적 숫자가 있으면 3)의 고정숫자 필터로 양보.
        _has_num = bool(re.search(r"-?\d+(?:\.\d+)?", q))
        _spec_like = any(w in ql for w in _SPEC + _OOC) or (
            not _has_num and any(w in ql for w in _OVER + _UNDER)
            and any(k in " ".join(_norm(c) for c in cols) for k in ["limit", "usl", "lsl", "ucl", "lcl", "spec"]))
        if _spec_like:
            cn = {c: _norm(c) for c in cols}
            qn = _norm(q)
            # 상·하한 컬럼 이름 힌트 (usl/ucl뿐 아니라 spc_spec_high 같은 실제 명명도 커버)
            _HI = ["usl", "ucl", "high", "upper", "hi", "max"]
            _LO = ["lsl", "lcl", "low", "lower", "lo", "min"]
            def _hicol(pool): return next((c for c in pool if any(k in cn[c] for k in _HI)), None)
            def _locol(pool): return next((c for c in pool if any(k in cn[c] for k in _LO)), None)

            # (a) 질문에 컬럼을 명시하면 그대로 사용 ("spc_spec_high, value 비교해줘")
            mentioned = [c for c in cols if _norm(c) and _norm(c) in qn]
            hi, lo = _hicol(mentioned), _locol(mentioned)
            vcol = None
            if mentioned:
                vcol = (next((c for c in mentioned if "value" in cn[c]), None)
                        or next((c for c in mentioned if c not in (hi, lo)), None))
            label = "지정 컬럼 비교"

            # (b) 명시가 부족하면 OOS(spec/usl·lsl) / OOC(control/ucl·lcl) 자동 판정
            if not (vcol and (hi or lo)):
                spec_cols = [c for c in cols if any(k in cn[c] for k in ["spec", "usl", "lsl"])]
                ctrl_cols = [c for c in cols if any(k in cn[c] for k in ["ucl", "lcl", "control"])]
                want_oos = any(w in ql for w in _OOS)
                want_ooc = any(w in ql for w in _OOC)
                if want_ooc and not want_oos and ctrl_cols:
                    hi, lo, label = _hicol(ctrl_cols), _locol(ctrl_cols), "관리한계(OOC: UCL/LCL)"
                elif want_oos and not want_ooc and spec_cols:
                    hi, lo, label = _hicol(spec_cols), _locol(spec_cols), "규격(OOS)"
                elif spec_cols and ctrl_cols and not (want_oos or want_ooc):
                    return ("[확인] 규격 기준(OOS: 스펙)으로 볼까요, 관리한계 기준(OOC: 컨트롤)으로 볼까요?\n"
                            f"현재 컬럼: {', '.join(str(c) for c in cols)}\n"
                            "‘OOS’ 또는 ‘OOC’(또는 기준 컬럼)를 알려주시면 바로 계산해 드릴게요.")
                elif spec_cols:
                    hi, lo, label = _hicol(spec_cols), _locol(spec_cols), "규격(OOS)"
                elif ctrl_cols:
                    hi, lo, label = _hicol(ctrl_cols), _locol(ctrl_cols), "관리한계(OOC: UCL/LCL)"
                vcol = (vcol or next((c for c in cols if "value" in cn[c]), None)
                        or _resolve_col(cols, q, rows=rows, want_numeric=True, exclude={hi, lo}))

            if vcol and (hi or lo):
                bad = []
                for r in rows:
                    v = _to_num(r.get(vcol))
                    if v is None:
                        continue
                    h = _to_num(r.get(hi)) if hi else None
                    l = _to_num(r.get(lo)) if lo else None
                    if (h is not None and v > h) or (l is not None and v < l):
                        bad.append(r)
                parts = ([f"{vcol} > {hi}"] if hi else []) + ([f"{vcol} < {lo}"] if lo else [])
                cond = " 또는 ".join(parts)
                return (f"[필터] {label} 위반({cond}): 전체 {total}행 중 {len(bad)}행 해당.\n"
                        + (_fmt_rows(cols, bad) if bad else "(해당 없음)"))
            return _clarify(cols, f"{label} 위반 판정 — 비교할 값·한계 컬럼")

        # ── 3) 고정 숫자 기준 필터 ("VALUE 80 넘는") ──────────────
        num = re.search(r"(-?\d+(?:\.\d+)?)", q)
        if num and (any(w in ql for w in _OVER) or any(w in ql for w in _UNDER)):
            vcol = _resolve_col(cols, q, rows=rows, want_numeric=True)
            if vcol:
                thr = float(num.group(1))
                over = any(w in ql for w in _OVER)
                bad = [r for r in rows if _to_num(r.get(vcol)) is not None
                       and (_to_num(r.get(vcol)) > thr if over else _to_num(r.get(vcol)) < thr)]
                cond = f"{vcol} {'>' if over else '<'} {thr}"
                return (f"[필터] {cond}: 전체 {total}행 중 {len(bad)}행 해당.\n"
                        + (_fmt_rows(cols, bad) if bad else "(해당 없음)"))
            return _clarify(cols, "숫자 기준 필터 — 어느 컬럼")

        # ── 4) 중복 ───────────────────────────────────────────────
        if any(w in ql for w in _DUP):
            seen: dict = {}
            for r in rows:
                k = tuple(str(r.get(c)) for c in cols)
                seen[k] = seen.get(k, 0) + 1
            dups = [(k, n) for k, n in seen.items() if n > 1]
            if not dups:
                return f"[집계] 완전 중복 행 없음 (전체 {total}행)."
            body = "\n".join("{" + ", ".join(f"{c}: {v!r}" for c, v in zip(cols, k)) + f"}} (x{n})"
                             for k, n in dups[:_ROW_CAP])
            return f"[집계] 완전 중복 행 {len(dups)}종 (전체 {total}행):\n{body}"

        # ── 5) 유니크 / 종류 ─────────────────────────────────────
        if any(w in ql for w in _UNIQ):
            col = _resolve_col(cols, q, rows=rows)
            if col:
                uniq = []
                for r in rows:
                    v = r.get(col)
                    if v is not None and v not in uniq:
                        uniq.append(v)
                shown = ", ".join(str(v) for v in uniq[:50])
                more = f" … 외 {len(uniq) - 50}종" if len(uniq) > 50 else ""
                return f"[집계] {col} 고유값 {len(uniq)}종 (전체 {total}행): {shown}{more}"
            return _clarify(cols, "고유값(종류) — 어느 컬럼")

        # ── 6) 최빈 / 최소빈도 (범주형 빈도) ─────────────────────
        if any(w in ql for w in _MODE) or any(w in ql for w in _MODE_MIN):
            col = _resolve_col(cols, q, rows=rows)
            if col is None:
                cats = [c for c in cols if c not in _numeric_cols(cols, rows)]
                col = cats[0] if len(cats) == 1 else None
            if col:
                cnt: dict = {}
                for r in rows:
                    v = r.get(col)
                    if v is not None:
                        cnt[v] = cnt.get(v, 0) + 1
                if cnt:
                    want_min = any(w in ql for w in _MODE_MIN)
                    val, n = (min if want_min else max)(cnt.items(), key=lambda kv: kv[1])
                    label = "최소빈도" if want_min else "최다"
                    top = sorted(cnt.items(), key=lambda kv: kv[1], reverse=True)[:5]
                    dist = ", ".join(f"{k}: {c}회" for k, c in top)
                    return f"[집계] {col} {label} = {val} ({n}회). 상위 분포: {dist} (전체 {total}행)"
            return _clarify(cols, "가장 많은/적은 값(빈도) — 어느 컬럼")

        # ── 7) 최대 / 최소 (수치) ────────────────────────────────
        if any(w in ql for w in _MAX) or any(w in ql for w in _MIN):
            col = _resolve_col(cols, q, rows=rows, want_numeric=True)
            if col:
                pairs = [(i, _to_num(r.get(col))) for i, r in enumerate(rows) if _to_num(r.get(col)) is not None]
                if pairs:
                    want_max = any(w in ql for w in _MAX)
                    idx, val = (max if want_max else min)(pairs, key=lambda t: t[1])
                    label = "최대" if want_max else "최소"
                    row = "{" + ", ".join(f"{c}: {rows[idx].get(c)!r}" for c in cols) + "}"
                    return f"[집계] {col} {label} = {round(val, 4)} (전체 {total}행). 해당 행: {row}"
            return _clarify(cols, "최대/최소 — 어느 (숫자) 컬럼")

        # ── 8) 평균 / 합계 ───────────────────────────────────────
        if any(w in ql for w in _MEAN) or any(w in ql for w in _SUM):
            col = _resolve_col(cols, q, rows=rows, want_numeric=True)
            if col:
                nums = [_to_num(r.get(col)) for r in rows if _to_num(r.get(col)) is not None]
                if nums:
                    if any(w in ql for w in _SUM):
                        return f"[집계] {col} 합계 = {round(sum(nums), 4)} (유효 {len(nums)}/{total}행)"
                    return f"[집계] {col} 평균 = {round(sum(nums) / len(nums), 4)} (유효 {len(nums)}/{total}행)"
            return _clarify(cols, "평균/합계 — 어느 (숫자) 컬럼")

        # ── 9) 총 건수 ───────────────────────────────────────────
        if any(w in ql for w in _COUNT):
            return f"[집계] 전체 {total}행."

        # ── 10) 미지원 계산 감지 → 솔직히 "지원 안 함" 안내 ──────────
        #     계산 의도인데 위 어디에도 안 걸린 경우(표준편차·중앙값·상관 등).
        if any(w in ql for w in _UNSUPPORTED):
            return ("[확인] 요청하신 계산(표준편차·중앙값·상관 등)은 아직 코드로 지원하지 않아요.\n"
                    "지원되는 것: 최빈·분포 / 최대·최소 / 평균·합계 / 유니크·건수 / 중복 / "
                    "필터(OOS·OOC·숫자 기준) / 그룹별 집계.\n"
                    "전체 데이터로 정확히 필요하시면 SQL로 다시 조회를 요청해 주세요.")
    except Exception as e:
        print(f"[result_analyzer] 오류: {e}")
        return ""
    return ""
