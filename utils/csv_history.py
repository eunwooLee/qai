from __future__ import annotations
import json
import os
from datetime import datetime
from typing import List, Dict, Optional
from pathlib import Path
from typing import Dict, List, Optional
import pandas as pd
from utils.json_encoder import SafeEncoder as _SafeEncoder


_BASE_DIR = Path(__file__).resolve().parent.parent
CSV_HISTORY_DIR = str(_BASE_DIR / "qai_csv_history")


class CSVHistoryManager:
    """thread_id 별로 qai_result JSON 파일 이력을 관리"""

    def __init__(self, history_dir: str = CSV_HISTORY_DIR):
        self.history_dir = Path(history_dir)
        self.history_dir.mkdir(parents=True, exist_ok=True)

    # ── 내부 헬퍼 ────────────────────────────────────────────────────────────
    def _get_history_file(self, thread_id: str) -> Path:
        safe = "".join(c for c in thread_id if c.isalnum() or c in "-_")
        return self.history_dir / f"thread_{safe}.json"

    def _load_history(self, thread_id: str) -> List[Dict]:
        path = self._get_history_file(thread_id)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _save_history(self, history: List[Dict], thread_id: str):
        path = self._get_history_file(thread_id)
        path.write_text(json.dumps(history, ensure_ascii=False, cls=_SafeEncoder, indent=2), encoding="utf-8")

    def remove_records_by_path(self, path: str, thread_id: str = "default"):
        history = self._load_history(thread_id)
        filtered = [r for r in history if r.get("path") != path]
        if len(filtered) != len(history):
            self._save_history(filtered, thread_id)

    def _ensure_history_file(self, thread_id: str):
        history_file = self._get_history_file(thread_id)
        if not os.path.exists(history_file):
            with open(history_file, 'w', encoding='utf-8') as f:
                json.dump([], f, ensure_ascii=False, cls=_SafeEncoder)

    # ── 공개 API ─────────────────────────────────────────────────────────────

    def add_record(self, file_path: str, sql: str = "", description: str = "",
                   table_name: str = "", thread_id: str = "default",
                   question: str = "", answer: str = "",
                   tabs_summary: list | None = None) -> str:
        self._ensure_history_file(thread_id)

        record = {
            "path":        file_path,
            "sql":         sql,
            "description": description,
            "table_name":  table_name,
            "timestamp":   datetime.now().isoformat(),
            "question":    question,
            "answer":      answer,
        }

        if tabs_summary is not None:
            # tool agent: [{title, row_count, columns}, ...]
            record["tabs_summary"] = tabs_summary
        else:
            # sql agent: 단일 테이블 → 파일에서 읽어 채움
            record["row_count"] = None
            record["columns"]   = []
            if os.path.exists(file_path):
                try:
                    if file_path.endswith('.csv'):
                        df = pd.read_csv(file_path)
                    else:
                        df = pd.read_excel(file_path)
                    record["row_count"] = len(df)
                    record["columns"]   = list(df.columns)
                except Exception as e:
                    print(f"Warning: Could not read file {file_path}: {e}")

        history = self._load_history(thread_id)
        history.append(record)
        self._save_history(history, thread_id)
        return file_path


    def _format_record(self, item: dict) -> dict:
        base = {
            "path":        item["path"],
            "sql":         item.get("sql", ""),
            "description": item.get("description", ""),
            "table_name":  item.get("table_name", ""),
            "timestamp":   item.get("timestamp", ""),
            "question":    item.get("question", ""),
            "answer":      item.get("answer", ""),
        }
        if "tabs_summary" in item:
            base["tabs_summary"] = item["tabs_summary"]
        else:
            base["row_count"] = item.get("row_count")
            base["columns"]   = item.get("columns", [])
        return base

    def _format_record(self, item: dict) -> dict:
        base = {
            "path":        item["path"],
            "sql":         item.get("sql", ""),
            "description": item.get("description", ""),
            "table_name":  item.get("table_name", ""),
            "timestamp":   item.get("timestamp", ""),
            "question":    item.get("question", ""),
            "answer":      item.get("answer", ""),
        }
        if "tabs_summary" in item:
            base["tabs_summary"] = item["tabs_summary"]
        else:
            base["row_count"] = item.get("row_count")
            base["columns"]   = item.get("columns", [])
        return base

    def get_all_paths(self, thread_id: str = "default") -> List[Dict]:
        return [self._format_record(item) for item in self._load_history(thread_id)]

    def get_recent_paths(self, thread_id: str = "default", limit: int = 3) -> List[Dict]:
        history = self._load_history(thread_id)
        recent = history[-limit:] if len(history) > limit else history
        return [self._format_record(item) for item in recent]

    def get_latest_path(self, thread_id: str = "default") -> Optional[Dict]:
        history = self._load_history(thread_id)
        if not history:
            return None
        return self._format_record(history[-1])

    def trim_history(self, thread_id: str = "default", max_count: int = 10):
        history = self._load_history(thread_id)
        if len(history) > max_count:
            trimmed = history[-max_count:]
            self._save_history(trimmed, thread_id)
            print(f"[csv_history] 정리: {len(history)}개 → {len(trimmed)}개")

    def _build_history_text(self, recent: List[Dict]) -> str:
        lines = []
        for i, item in enumerate(recent):
            lines.append(
                f"[{i+1}] 경로: {item['path']}\n"
                f"    테이블: {item.get('table_name', 'N/A')}\n"
                f"    질문: {item.get('question', 'N/A')[:150]}\n"
                f"    해석: {item.get('answer', 'N/A')[:200]}\n"
                f"    SQL: {item.get('sql', '')[:200]}"
            )
        return "\n\n".join(lines)

    async def select_relevant_async(
        self, question: str, top_n: int = 3, llm=None, thread_id: str = "default"
    ) -> List[str]:
        """async LLM(ainvoke)으로 관련 파일 경로 선택"""
        history = self._load_history(thread_id)

        if not history or llm is None:
            return []

        recent = history[-5:]
        history_text = self._build_history_text(recent)
        valid_paths = {rec.get("path") for rec in recent}

        prompt = (
            f"현재 사용자 질문: {question}\n\n"
            f"이전 쿼리 히스토리 (최근 {len(recent)}개):\n{history_text}\n\n"
            f"위 히스토리 중 현재 질문에 가장 관련 있는 항목의 '경로'를 최대 {top_n}개 선택하세요. {top_n}개 이상 금지\n"
            f"꼭 필요해 보이는 테이블만 선택하세요. (반드시 {top_n}개를 채워야 하는것은 아니다. 중요한 데이터만 뽑을수록 좋다.) \n"
            f"관련 없으면 빈 배열 반환.\n"
            f"맥락이 구체화 되면서 마지막 결과만 다음 쿼리에 관련된 경우 마지막 데이터가 존재하는 경로 반환.\n"
            f"JSON 배열 형식으로 경로만 반환 (예: [\"/path/a.json\"]). 다른 텍스트 없이 JSON만 출력:"
        )
        try:
            result = await llm.ainvoke(prompt)
            raw = result.content.strip()
            # [CSV_SELECT] 진단 로그: 이전 결과 선택이 조용히 실패하는지 추적
            print(f"[CSV_SELECT] 후보 {len(recent)}개, LLM raw 반환: {raw[:300]}")
            selected = json.loads(raw)
            if not isinstance(selected, list):
                print("[CSV_SELECT][WARN] JSON 배열 아님 → 무시")
                return []
            for p in selected:
                in_hist = p in valid_paths
                exists = os.path.exists(p) if isinstance(p, str) else False
                print(f"[CSV_SELECT] 반환경로={p} | 히스토리매칭={in_hist} | 파일존재={exists}")
                if not in_hist or not exists:
                    print("[CSV_SELECT][WARN] 경로 불일치/파일없음 → 이전 결과 주입이 조용히 실패합니다")
            return selected
        except Exception as e:
            print(f"[CSV_SELECT][ERROR] select_relevant_async 오류: {e}")
            return []

    def select_relevant(
        self, question: str, top_n: int = 3, llm=None, thread_id: str = "default"
    ) -> List[str]:
        """동기 LLM(invoke)으로 관련 파일 경로 선택"""
        history = self._load_history(thread_id)
        if not history or llm is None:
            return []

        recent = history[-5:]
        history_text = self._build_history_text(recent)

        prompt = (
            f"현재 사용자 질문: {question}\n\n"
            f"이전 쿼리 히스토리 (최근 {len(recent)}개):\n{history_text}\n\n"
            f"위 히스토리 중 현재 질문에 가장 관련 있는 항목의 '경로'를 최대 {top_n}개 선택하세요.\n"
            f"관련 없으면 빈 배열 반환.\n"
            f"맥락이 구체화 되면서 마지막 결과만 다음 쿼리에 관련된 경우 마지막 데이터가 존재하는 경로 반환.\n"
            f"JSON 배열 형식으로 경로만 반환 (예: [\"/path/a.json\"]). 다른 텍스트 없이 JSON만 출력:"
        )


        try:
            result = llm.invoke(prompt)
            selected = json.loads(result.content.strip())
            return selected if isinstance(selected, list) else []

        except Exception as e:
            print(f"[csv_history] select_relevant 오류: {e}")
            return []

    def load_context_for_prompt(self, paths: List[str], max_rows: int = 10) -> str:
        """
        선택된 파일 경로들에서 질문/답변/데이터 샘플을 읽어
        SQL Agent에 주입할 컨텍스트 문자열로 반환
        """
        sections = []
        history_map = {}

        # 모든 thread 파일에서 경로 → 기록 매핑 구축
        for hfile in self.history_dir.glob("thread_*.json"):
            try:
                records = json.loads(hfile.read_text(encoding="utf-8"))
                for rec in records:
                    history_map[rec["path"]] = rec
            except Exception:
                pass

        for idx, path in enumerate(paths):
            p = Path(path)
            if not p.exists():
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                tabs = data.get("tabs", [])
                meta = history_map.get(str(p.resolve()), {})

                section_lines = [f"### 이전 결과 {idx+1}"]
                if meta.get("question"):
                    section_lines.append(f"**질문:** {meta['question']}")
                if meta.get("answer"):
                    section_lines.append(f"**해석:** {meta['answer'][:300]}")
                if meta.get("sql"):
                    section_lines.append(f"**SQL:**\n```sql\n{meta['sql'][:500]}\n```")

                for tab in tabs:
                    rows = tab.get("rows", [])
                    cols = [c.get("field", c) if isinstance(c, dict) else c for c in tab.get("columns", [])]
                    sample = rows[:max_rows]
                    if sample:
                        header = " | ".join(str(c) for c in cols)
                        divider = " | ".join(["---"] * len(cols))
                        body = "\n".join(
                            " | ".join(str(r.get(c, "")) for c in cols)
                            for r in sample
                        )
                        section_lines.append(
                            f"**데이터 샘플 ({len(rows)}행 중 {len(sample)}행):**\n"
                            f"| {header} |\n| {divider} |\n"
                            + "\n".join(f"| {' | '.join(str(r.get(c,'')) for c in cols)} |" for r in sample)
                        )
                sections.append("\n".join(section_lines))
            except Exception as e:
                print(f"[csv_history] load_context_for_prompt 오류 ({path}): {e}")

        return "\n\n---\n\n".join(sections)

    # ── 정확참조(precise reference) ──────────────────────────────────────────
    # 이전 결과에서 사용자가 가리키는 "정확한 행"을 LLM 추측이 아니라 코드로 뽑는다.
    # load_context_for_prompt는 10행 샘플, unique_values는 set-정렬이라 위치·중복이 소실됨.
    # 여기서는 결과 JSON 전체를 읽어 위치/중복/최대·최소 참조를 정확히 추출해
    # 전체 컬럼값이 붙은 실제 행으로 반환한다. (어느 컬럼을 조건화할지는 LLM 몫)

    # 위치 서수 표현 → 0-based 인덱스
    _ORDINALS = {
        "첫번째": 0, "첫 번째": 0, "첫째": 0, "1번째": 0, "첫": 0, "처음": 0, "맨 위": 0, "맨위": 0, "상단": 0,
        "둘째": 1, "두번째": 1, "두 번째": 1, "2번째": 1,
        "셋째": 2, "세번째": 2, "세 번째": 2, "3번째": 2,
        "넷째": 3, "네번째": 3, "네 번째": 3, "4번째": 3,
        "다섯째": 4, "다섯번째": 4, "5번째": 4,
    }
    _LAST_WORDS = ["마지막", "맨 아래", "맨아래", "맨 밑", "맨밑", "최하단", "끝줄", "제일 아래", "제일 밑"]
    _DUP_WORDS = ["중복", "겹치", "duplicate"]
    _MAX_WORDS = ["가장 큰", "제일 큰", "가장 높", "제일 높", "최댓값", "최고값"]
    _MIN_WORDS = ["가장 작은", "제일 작은", "가장 낮", "제일 낮", "최솟값", "최저값"]
    # 최빈값(mode) — "가장 많이 나온/제일 많은"은 값 크기(최대)가 아니라 빈도다.
    _MODE_WORDS = ["가장 많이 나온", "제일 많이 나온", "가장 많은", "제일 많은", "가장 자주", "제일 자주", "최다", "가장 흔한"]

    @staticmethod
    def _pick_column(cols: List, q: str):
        """질문 텍스트에 컬럼명이 언급됐으면 그 컬럼을 반환.
        대소문자·구분자(_ 공백)를 무시해 'PROC_ID' ↔ 'proc id'/'procid'를 매칭한다.
        (단, 'process id'처럼 약어가 다르면 매칭 안 됨 — 그 경우 안전하게 스킵)."""
        import re
        def norm(s: str) -> str:
            return re.sub(r"[^a-z0-9]", "", str(s).casefold())
        qn = norm(q or "")
        for c in cols:
            cn = norm(c)
            if cn and cn in qn:
                return c
        # 직접 매칭 실패 시 도메인 용어집의 컬럼 별칭(process id → PROC_ID)으로 재시도
        try:
            from utils.domain_context import column_alias_map
            ql = (q or "").casefold()
            col_by_norm = {norm(c): c for c in cols}
            for alias, target in column_alias_map().items():
                if alias in ql and norm(target) in col_by_norm:
                    return col_by_norm[norm(target)]
        except Exception:
            pass
        return None

    @staticmethod
    def _row_to_pairs(cols: List, row: Dict) -> str:
        return "{" + ", ".join(f"{c}: {row.get(c, '')!r}" for c in cols) + "}"

    def load_precise_reference(self, paths: List[str], question: str, row_cap: int = 20) -> str:
        """질문이 위치/중복/최대·최소를 가리키면 결과 JSON 전체에서 정확한 행을 코드로 추출.
        해당 참조가 없으면 빈 문자열(기존 샘플 컨텍스트로 충분)."""
        import re
        q = question or ""

        # 데이터 탭 수집 (첫 데이터 탭 기준 — 대개 단일 결과)
        cols: List = []
        rows: List[Dict] = []
        for path in paths:
            tabs = self.load_result_data(path)
            if not tabs:
                continue
            for tab in tabs:
                trows = tab.get("rows", [])
                if trows:
                    cols = [c.get("field", c) if isinstance(c, dict) else c for c in tab.get("columns", [])]
                    rows = trows
                    break
            if rows:
                break
        if not rows:
            return ""
        if not cols:
            cols = list(rows[0].keys())

        picked: List[tuple] = []  # (라벨, row)

        try:
            # ① 중복 행 — 전체 컬럼 기준 완전 중복
            if any(w in q for w in self._DUP_WORDS):
                seen: Dict[str, int] = {}
                for r in rows:
                    key = json.dumps({c: r.get(c) for c in cols}, ensure_ascii=False, sort_keys=True, cls=_SafeEncoder)
                    seen[key] = seen.get(key, 0) + 1
                added = 0
                for r in rows:
                    key = json.dumps({c: r.get(c) for c in cols}, ensure_ascii=False, sort_keys=True, cls=_SafeEncoder)
                    if seen.get(key, 0) > 1:
                        picked.append((f"중복행(x{seen[key]})", r))
                        added += 1
                        if added >= row_cap:
                            break

            # ②' 최빈값(mode) — "가장 많이 나온 process id" 류. 빈도 1위 값을 코드로 확정.
            if not picked and any(w in q for w in self._MODE_WORDS):
                target_col = self._pick_column(cols, q)
                if target_col is None:
                    # 언급 컬럼이 없으면 계측값이 아닌 식별/범주형 후보(문자열 위주) 중 유일한 것
                    cat_cols = [c for c in cols
                                if not all(isinstance(r.get(c), (int, float)) for r in rows if r.get(c) is not None)]
                    if len(cat_cols) == 1:
                        target_col = cat_cols[0]
                if target_col is not None:
                    counts: Dict = {}
                    for r in rows:
                        v = r.get(target_col)
                        if v is not None:
                            counts[v] = counts.get(v, 0) + 1
                    if counts:
                        top_val, top_cnt = max(counts.items(), key=lambda t: t[1])
                        picked.append((f"{target_col} 최빈값(빈도 {top_cnt}회)",
                                       {target_col: top_val}))

            # ② 최대/최소 — 질문에 언급된 컬럼(없으면 유일 숫자 컬럼) 기준
            if not picked and (any(w in q for w in self._MAX_WORDS) or any(w in q for w in self._MIN_WORDS)):
                target_col = self._pick_column(cols, q)
                if target_col is None:
                    numeric_cols = [c for c in cols
                                    if all(isinstance(r.get(c), (int, float)) for r in rows if r.get(c) is not None)]
                    if len(numeric_cols) == 1:
                        target_col = numeric_cols[0]
                if target_col is not None:
                    vals = [(i, r.get(target_col)) for i, r in enumerate(rows) if isinstance(r.get(target_col), (int, float))]
                    if vals:
                        want_max = any(w in q for w in self._MAX_WORDS)
                        idx = (max if want_max else min)(vals, key=lambda t: t[1])[0]
                        picked.append((f"{target_col} {'최대' if want_max else '최소'}", rows[idx]))

            # ③ 위치 참조 — 상위 N개 / 서수 / 마지막
            if not picked:
                m = re.search(r"(?:처음|상위|위|맨\s*위|첫)\s*(\d+)\s*(?:개|줄|행|건)", q)
                if m:
                    n = min(int(m.group(1)), row_cap)
                    for i in range(min(n, len(rows))):
                        picked.append((f"{i+1}행", rows[i]))
                else:
                    for word in self._LAST_WORDS:
                        if word in q:
                            picked.append((f"{len(rows)}행(마지막)", rows[-1]))
                            break
                    if not picked:
                        # 서수(첫/둘째/세번째 …) — 등장하는 것 모두
                        hit = sorted(
                            {idx for w, idx in self._ORDINALS.items() if w in q and idx < len(rows)}
                        )
                        for idx in hit[:row_cap]:
                            picked.append((f"{idx+1}행", rows[idx]))
        except Exception as e:
            print(f"[csv_history] load_precise_reference 오류: {e}")
            return ""

        if not picked:
            return ""

        lines = [
            "[정확참조] 아래는 이전 결과 파일에서 코드로 정확히 추출한 실제 행이다.",
            "샘플/추측이 아니라 실제 값이므로 그대로 사용하라. 어떤 컬럼을 조건으로 쓸지는 질문 의도에 맞게 판단하라.",
        ]
        for label, r in picked:
            lines.append(f"- {label}: {self._row_to_pairs(cols, r)}")
        return "\n".join(lines)

    def search_by_table(self, table_name: str, thread_id: str = "default") -> List[Dict]:
        history = self._load_history(thread_id)
        return [item for item in history if table_name.lower() in item.get("table_name", "").lower()]

    def clear_history(self, thread_id: str = "default"):
        self._save_history([], thread_id)

    def get_history_count(self, thread_id: str = "default") -> int:
        return len(self._load_history(thread_id))

    def load_result_data(self, file_path: str) -> Optional[List[Dict]]:
        """
        주어진 파일 경로에서 langgraph 결과 데이터를 읽어옵니다.

        Args:
            file_path: qai_result 폴더 내의 JSON 파일 경로

        Returns:
            tabs 데이터 리스트, 파일이 없거나 읽기 실패 시 None
        """
        path = Path(file_path)
        if not path.exists():
            print(f"[csv_history] 파일이 존재하지 않습니다: {file_path}")
            return None

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            tabs = data.get("tabs", [])
            return tabs
        except Exception as e:
            print(f"[csv_history] 파일 읽기 오류 ({file_path}): {e}")
            return None

    def load_result_data_with_unique_values(self, file_path: str) -> Optional[Dict[str, List]]:
        """
        주어진 파일 경로에서 langgraph 결과 데이터를 읽어와 각 컬럼별 unique 값을 추출합니다.
        테이블명은 제외하고 컬럼명만 키로 사용하며, 중복된 컬럼명은 unique 값을 병합합니다.

        Args:
            file_path: qai_result 폴더 내의 JSON 파일 경로

        Returns:
            {
                "column1": [unique_values],
                "column2": [unique_values],
                "column3": [unique_values]
            }
            파일이 없거나 읽기 실패 시 None
        """
        path = Path(file_path)
        if not path.exists():
            print(f"[csv_history] 파일이 존재하지 않습니다: {file_path}")
            return None

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            tabs = data.get("tabs", [])

            result = {}
            exclude_keywords = ['time', 'value', 'wafer', 'chip', 'index', 'count', 'cnt', 'qty',
                                 'usl','lsl', 'ucl', 'lcl', 'spec_', 'range', 'target']
            for tab in tabs:
                columns = tab.get("columns", [])
                rows = tab.get("rows", [])

                # 각 컬럼의 unique 값 추출
                for col in columns:
                    field_name = col.get("field")
                    if field_name:
                        col_lower = field_name.lower()
                        # Skip columns with excluded keywords
                        if any(keyword in col_lower for keyword in exclude_keywords):
                            continue
                        # 해당 컬럼의 모든 값 추출
                        values = [row.get(field_name) for row in rows if field_name in row]
                        # None 값 제거하고 unique 값 추출
                        unique_values = list(set(v for v in values if v is not None))

                        # 중복 컬럼명인 경우 기존 값에 병합
                        if field_name in result:
                            existing_values = set(result[field_name])
                            new_values = set(unique_values)
                            merged_values = list(existing_values.union(new_values))
                            # 정렬
                            try:
                                merged_values.sort()
                            except TypeError:
                                pass
                            result[field_name] = merged_values
                        else:
                            # 정렬
                            try:
                                unique_values.sort()
                            except TypeError:
                                pass
                            result[field_name] = unique_values

            return result
        except Exception as e:
            print(f"[csv_history] 파일 읽기 오류 ({file_path}): {e}")
            return None


csv_manager = CSVHistoryManager()
