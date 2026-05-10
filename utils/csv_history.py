"""CSV/Excel 쿼리 결과 히스토리 관리 (테스트용 in-memory 구현)"""
from __future__ import annotations
import os
import time


class CSVManager:
    """thread_id별로 쿼리 결과 파일 경로를 관리하는 히스토리 매니저"""

    def __init__(self):
        self._store: dict[str, list[dict]] = {}

    def save(self, path: str, thread_id: str = "default", table_name: str = "", sql: str = "") -> None:
        """쿼리 결과 파일 경로를 히스토리에 저장"""
        if thread_id not in self._store:
            self._store[thread_id] = []
        self._store[thread_id].append({
            "path":       path,
            "table_name": table_name,
            "sql":        sql,
            "saved_at":   time.strftime("%Y-%m-%d %H:%M:%S"),
        })

    def get_all_paths(self, thread_id: str = "default") -> list[dict]:
        """저장된 쿼리 결과 파일 목록 반환 (path, table_name, sql, saved_at)"""
        entries = self._store.get(thread_id, [])
        return [e for e in entries if os.path.exists(e["path"])]

    def clear(self, thread_id: str = "default") -> None:
        self._store.pop(thread_id, None)


csv_manager = CSVManager()
