"""뽑은 이전 결과 위에서 코드로 집계/필터/그룹별을 계산해 답을 '확정'한다.

약한 모델이 샘플을 눈대중해 "가장 많은 공법"을 못 세는 문제를 해결하기 위해,
전체 결과 파일 기준으로 pure-python 계산 결과를 만들어 프롬프트에 주입한다.
집계 의도가 없으면 빈 문자열을 반환한다(그때는 기존 컨텍스트로).
"""
from __future__ import annotations
import re
from typing import List

from qai_utils.csv_history import csv_manager
from qai_utils.domain_context import column_alias_map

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


def _load_all_tabs(paths):
    """선택된 결과 파일들의 모든 데이터 탭을 (title, cols, rows) 리스트로."""
    out = []
    for p in paths or []:
        tabs = csv_manager.load_result_data(p) or []
        for tab in tabs:
            rows = tab.get("rows", [])
            if rows:
                cols = [c.get("field", c) if isinstance(c, dict) else c for c in tab.get("columns", [])]
                if not cols:
                    cols = list(rows[0].keys())
                out.append((tab.get("title", ""), cols, rows))
    return out


def _pick_tab(alltabs, q):
    """질문에 맞는 테이블 하나를 고른다: 언급 컬럼 → 별칭 컬럼 → 테이블명 → 첫 탭."""
    from qai_utils.domain_context import column_alias_map
    qn = _norm(q)
    ql = (q or "").casefold()
    # 1) 질문이 특정 컬럼명을 명시 → 그 컬럼을 가진 탭
    #    (여러 탭·컬럼이 substring으로 겹치면 '가장 긴 매칭 컬럼'을 가진 탭 우선)
    best = None  # (match_len, tab)
    for tab in alltabs:
        for c in tab[1]:
            nc = _norm(c)
            if nc and nc in qn and (best is None or len(nc) > best[0]):
                best = (len(nc), tab)
    if best:
        return best[1]
    # 2) 도메인 별칭(공법→process_id)이 가리키는 컬럼을 가진 탭
    alias = column_alias_map()
    for title, cols, rows in alltabs:
        cbn = {_norm(c) for c in cols}
        for a, tcol in alias.items():
            if a in ql and _norm(tcol) in cbn:
                return title, cols, rows
    # 3) 테이블 이름 언급 → 그 탭
    for title, cols, rows in alltabs:
        if title and _norm(title) and _norm(title) in qn:
            return title, cols, rows
    # 4) 폴백: 첫 탭
    return alltabs[0]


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
    # 1) 직접 이름 매칭 — 여러 컬럼명이 substring으로 겹칠 때(예: eqp_status ⊂
    #    eqp_status_change_reason_code) 짧은 접두사 컬럼이 가로채지 않도록
    #    '가장 긴(가장 구체적인)' 매칭을 우선한다.
    direct = [c for c in cand_cols if _norm(c) and _norm(c) in qn]
    if direct:
        return max(direct, key=lambda c: len(_norm(c)))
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


def _clarify(colhint: str, op_desc: str) -> str:
    """컬럼을 확정 못 했을 때, 실제 표 컬럼을 예시로 되묻는 메시지.
    '[확인]' 접두사를 보고 상위(normal)가 LLM 없이 그대로 사용자에게 되묻는다.
    colhint는 (여러 테이블 대응) 미리 만든 컬럼 안내 문자열."""
    return (f"[확인] '{op_desc}'을(를) 어느 컬럼 기준으로 할지 확실하지 않아요.\n"
            f"{colhint}\n"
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
    alltabs = _load_all_tabs(paths)
    if not alltabs:
        return ""
    title, cols, rows = _pick_tab(alltabs, q)   # 질문에 맞는 테이블 선택(여러 tabs 대응)
    if not rows:
        return ""
    total = len(rows)
    # 되물음용 컬럼 힌트: 여러 테이블이면 표별로 나열
    if len(alltabs) > 1:
        _colhint = "결과에 여러 테이블이 있어요. 어느 표·컬럼인지 알려주세요:\n" + "\n".join(
            f"- {t or ('표' + str(i + 1))}: {', '.join(str(c) for c in cs)}"
            for i, (t, cs, rs) in enumerate(alltabs))
    else:
        _colhint = "현재 결과 표의 컬럼: " + ", ".join(str(c) for c in cols)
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

        # ── 2) 필터 ─────────────────────────────────────────────
        #  우선순위:
        #   (A) 사용자가 컬럼을 명시 → 그 컬럼끼리 그대로 비교 (OOS/OOC 판단 안 함)
        #   (B) 숫자 기준 ("value 80 넘는")
        #   (C) 추상 OOS/OOC ("스펙 벗어난") → spec/control 컬럼 자동
        cn = {c: _norm(c) for c in cols}
        qn = _norm(q)
        _num = re.search(r"(-?\d+(?:\.\d+)?)", q)
        _cmp_over  = any(w in ql for w in _OVER)    # 넘/초과/이상/큰
        _cmp_under = any(w in ql for w in _UNDER)   # 미만/이하/작
        _filter_kw = _cmp_over or _cmp_under or any(w in ql for w in _SPEC + _OOC + ["비교", "위반"])

        def _is_lim(c):   # 한계/기준 컬럼처럼 보이나
            return any(k in cn[c] for k in ["usl", "lsl", "ucl", "lcl", "spec", "limit",
                                            "upper", "lower", "high", "low", "max", "min"])
        def _dir(lc):     # 비교 방향: 질문 우선, 없으면 컬럼 이름
            if _cmp_over and not _cmp_under:
                return ">"
            if _cmp_under and not _cmp_over:
                return "<"
            if any(k in cn[lc] for k in ["low", "lower", "lsl", "lcl", "min"]):
                return "<"
            return ">"   # high/upper/usl/ucl 등 → 상한 초과

        if _filter_kw:
            mentioned = [c for c in cols if _norm(c) and _norm(c) in qn]
            lim_m = [c for c in mentioned if _is_lim(c)]
            val_m = [c for c in mentioned if not _is_lim(c)]
            vcol = (next((c for c in val_m if "value" in cn[c]), None) or (val_m[0] if val_m else None)
                    or next((c for c in cols if "value" in cn[c]), None))

            # (A) 컬럼 명시 → 그대로 비교
            if vcol and lim_m:
                conds = [(lc, _dir(lc)) for lc in lim_m]
                bad = []
                for r in rows:
                    v = _to_num(r.get(vcol))
                    if v is None:
                        continue
                    for lc, op in conds:
                        lv = _to_num(r.get(lc))
                        if lv is not None and ((op == ">" and v > lv) or (op == "<" and v < lv)):
                            bad.append(r)
                            break
                cond_s = " 또는 ".join(f"{vcol} {op} {lc}" for lc, op in conds)
                return (f"[필터] {cond_s}: 전체 {total}행 중 {len(bad)}행 해당.\n"
                        + (_fmt_rows(cols, bad) if bad else "(해당 없음)"))

            # (B) 숫자 기준
            if _num and (_cmp_over or _cmp_under):
                vcol2 = vcol or _resolve_col(cols, q, rows=rows, want_numeric=True)
                if vcol2:
                    thr = float(_num.group(1))
                    op = "<" if (_cmp_under and not _cmp_over) else ">"
                    bad = [r for r in rows if _to_num(r.get(vcol2)) is not None
                           and ((_to_num(r.get(vcol2)) > thr) if op == ">" else (_to_num(r.get(vcol2)) < thr))]
                    return (f"[필터] {vcol2} {op} {thr}: 전체 {total}행 중 {len(bad)}행 해당.\n"
                            + (_fmt_rows(cols, bad) if bad else "(해당 없음)"))

            # (C) 추상 OOS/OOC (한계 컬럼 명시 없음) → spec/control 컬럼 자동
            if any(w in ql for w in _SPEC + _OOC):
                spec_cols = [c for c in cols if any(k in cn[c] for k in ["spec", "usl", "lsl"])]
                ctrl_cols = [c for c in cols if any(k in cn[c] for k in ["ucl", "lcl", "control"])]
                want_oos, want_ooc = any(w in ql for w in _OOS), any(w in ql for w in _OOC)
                if want_ooc and not want_oos:
                    pool, label = ctrl_cols, "관리한계(OOC)"
                elif want_oos and not want_ooc:
                    pool, label = spec_cols, "규격(OOS)"
                elif spec_cols and ctrl_cols:
                    return ("[확인] 규격 기준(OOS)으로 볼까요, 관리한계 기준(OOC)으로 볼까요?\n"
                            f"{_colhint}\n"
                            "‘OOS’/‘OOC’ 또는 비교할 컬럼을 알려주세요.")
                else:
                    pool, label = (spec_cols or ctrl_cols), ("규격(OOS)" if spec_cols else "관리한계(OOC)")
                hi = next((c for c in pool if any(k in cn[c] for k in ["usl", "ucl", "high", "upper", "max"])), None)
                lo = next((c for c in pool if any(k in cn[c] for k in ["lsl", "lcl", "low", "lower", "min"])), None)
                vc = vcol or next((c for c in cols if "value" in cn[c]), None) \
                    or _resolve_col(cols, q, rows=rows, want_numeric=True, exclude=set(pool))
                if vc and (hi or lo):
                    bad = []
                    for r in rows:
                        v = _to_num(r.get(vc))
                        if v is None:
                            continue
                        h, l = (_to_num(r.get(hi)) if hi else None), (_to_num(r.get(lo)) if lo else None)
                        if (h is not None and v > h) or (l is not None and v < l):
                            bad.append(r)
                    parts = ([f"{vc} > {hi}"] if hi else []) + ([f"{vc} < {lo}"] if lo else [])
                    return (f"[필터] {label} 위반({' 또는 '.join(parts)}): 전체 {total}행 중 {len(bad)}행 해당.\n"
                            + (_fmt_rows(cols, bad) if bad else "(해당 없음)"))
                return _clarify(_colhint, f"{label} 위반 — 비교할 값·한계 컬럼")

            # 필터 의도인데 컬럼을 못 잡음 → 되묻기
            return _clarify(_colhint, "필터 — 어느 컬럼을 무엇과 비교할지")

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
            return _clarify(_colhint, "고유값(종류) — 어느 컬럼")

        # ── 6) 최빈 / 최소빈도 (범주형 빈도) ─────────────────────
        if any(w in ql for w in _MODE) or any(w in ql for w in _MODE_MIN):
            col = _resolve_col(cols, q, rows=rows)
            if col is None:
                # 여러 테이블이면 유일컬럼 자동추측 금지(엉뚱한 테이블 선택 방지 → 되묻기)
                cats = [c for c in cols if c not in _numeric_cols(cols, rows)]
                col = cats[0] if (len(cats) == 1 and len(alltabs) == 1) else None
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
            return _clarify(_colhint, "가장 많은/적은 값(빈도) — 어느 컬럼")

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
            return _clarify(_colhint, "최대/최소 — 어느 (숫자) 컬럼")

        # ── 8) 평균 / 합계 ───────────────────────────────────────
        if any(w in ql for w in _MEAN) or any(w in ql for w in _SUM):
            col = _resolve_col(cols, q, rows=rows, want_numeric=True)
            if col:
                nums = [_to_num(r.get(col)) for r in rows if _to_num(r.get(col)) is not None]
                if nums:
                    if any(w in ql for w in _SUM):
                        return f"[집계] {col} 합계 = {round(sum(nums), 4)} (유효 {len(nums)}/{total}행)"
                    return f"[집계] {col} 평균 = {round(sum(nums) / len(nums), 4)} (유효 {len(nums)}/{total}행)"
            return _clarify(_colhint, "평균/합계 — 어느 (숫자) 컬럼")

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
