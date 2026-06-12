import os
import json
import pandas as pd
from datetime import datetime
from typing import List, Dict, Optional

CSV_HISTORY_DIR = "qai_csv_history"


class CSVHistoryManager:
    """
    스레드별 CSV/Excel 파일 경로를 관리
    thread_id 별로 별도 파일 생성
    """

    def __init__(self, history_dir: str = CSV_HISTORY_DIR):
        self.history_dir = history_dir
        os.makedirs(history_dir, exist_ok=True)

    def _get_history_file(self, thread_id: str) -> str:
        safe_thread_id = "".join(c for c in thread_id if c.isalnum() or c in '-_')
        return os.path.join(self.history_dir, f"thread_{safe_thread_id}.json")

    def _ensure_history_file(self, thread_id: str):
        history_file = self._get_history_file(thread_id)
        if not os.path.exists(history_file):
            with open(history_file, 'w', encoding='utf-8') as f:
                json.dump([], f, ensure_ascii=False)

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

    def trim_history(self, thread_id: str = "default", max_count: int = 5):
        history = self._load_history(thread_id)
        if len(history) > max_count:
            trimmed = history[-max_count:]
            self._save_history(trimmed, thread_id)
            print(f"[csv_history] 히스토리 정리: {len(history)}개 → {len(trimmed)}개")

    def select_relevant(self, question: str, top_n: int = 3, llm=None, thread_id: str = "default") -> List[str]:
        history = self._load_history(thread_id)

        if not history:
            return []

        if llm is None:
            raise ValueError("LLM 인자가 필요합니다")

        recent_history = history[-5:] if len(history) > 5 else history

        history_text = "\n".join([
            f"[{i+1}] 경로: {item['path']}\n    테이블: {item.get('table_name', 'N/A')}\n    SQL: {item.get('sql', 'N/A')[:200]}..."
            for i, item in enumerate(recent_history)
        ])

        prompt = f"""
사용자 질문: {question}

이전 쿼리 결과 히스토리 (최근 5 개):
{history_text}

위 히스토리 중 사용자 질문에 가장 관련 있는 파일 경로를 최대 {top_n}개 선택하세요.
없으면 빈 배열 반환.
JSON 배열 형식으로 경로만 반환 (예: ["/path/a.xlsx", "/path/b.xlsx"])
"""

        result = llm.invoke(prompt)
        selected = json.loads(result.content)
        return selected if isinstance(selected, list) else []

    def search_by_table(self, table_name: str, thread_id: str = "default") -> List[Dict]:
        history = self._load_history(thread_id)
        return [
            item for item in history
            if table_name.lower() in item.get("table_name", "").lower()
        ]

    def _load_history(self, thread_id: str = "default") -> List[Dict]:
        history_file = self._get_history_file(thread_id)
        try:
            with open(history_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f"Warning: Could not load history for thread {thread_id}: {e}")
            return []

    def _save_history(self, history: List[Dict], thread_id: str = "default"):
        history_file = self._get_history_file(thread_id)
        with open(history_file, 'w', encoding='utf-8') as f:
            json.dump(history, f, ensure_ascii=False, indent=2)

    def clear_history(self, thread_id: str = "default"):
        self._save_history([], thread_id)

    def get_history_count(self, thread_id: str = "default") -> int:
        return len(self._load_history(thread_id))

    def load_context_for_prompt(self, file_paths: List[str], max_rows: int = 10) -> str:
        """파일 경로 목록을 읽어 LLM 프롬프트용 텍스트로 반환. json/xlsx/csv 지원."""
        sections = []
        for path in file_paths:
            if not os.path.exists(path):
                continue
            try:
                if path.endswith(".json"):
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    for tab in data.get("tabs", []):
                        title = tab.get("title", "결과")
                        cols  = [c["field"] for c in tab.get("columns", [])]
                        rows  = tab.get("rows", [])[:max_rows]
                        df    = pd.DataFrame(rows, columns=cols) if rows else pd.DataFrame(columns=cols)
                        sections.append(f"### {title}\n{df.to_string(index=False)}")
                elif path.endswith(".csv"):
                    df = pd.read_csv(path)
                    sections.append(f"### {path}\n{df.head(max_rows).to_string(index=False)}")
                else:
                    df = pd.read_excel(path)
                    sections.append(f"### {path}\n{df.head(max_rows).to_string(index=False)}")
            except Exception as e:
                print(f"[csv_history] 파일 로드 실패 {path}: {e}")
        return "\n\n".join(sections)


csv_manager = CSVHistoryManager()
