"""任务队列、自定义预设和下载历史的 SQLite 持久化。"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from .contracts import (
    DownloadOptions, HistoryRecord, Preset, TaskRecord, TaskStatus, utc_now_iso,
)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL,
    status TEXT NOT NULL, phase TEXT NOT NULL, progress REAL NOT NULL,
    speed_text TEXT NOT NULL, eta_text TEXT NOT NULL, downloaded_bytes INTEGER NOT NULL,
    total_bytes INTEGER NOT NULL, extractor TEXT NOT NULL, video_id TEXT NOT NULL,
    media_key TEXT NOT NULL, thumbnail TEXT NOT NULL, duration INTEGER,
    options_json TEXT NOT NULL, output_path TEXT NOT NULL, error_message TEXT NOT NULL,
    error_hint TEXT NOT NULL, retries INTEGER NOT NULL, created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS presets (
    id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL,
    builtin INTEGER NOT NULL, options_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    id TEXT PRIMARY KEY NOT NULL, task_id TEXT NOT NULL, url TEXT NOT NULL,
    title TEXT NOT NULL, extractor TEXT NOT NULL, video_id TEXT NOT NULL,
    media_key TEXT NOT NULL, media_type TEXT NOT NULL, container TEXT NOT NULL,
    file_path TEXT NOT NULL, file_size INTEGER NOT NULL, duration INTEGER,
    thumbnail TEXT NOT NULL, completed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_duplicate ON history (extractor, video_id, media_key);
CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL);
"""


def _encode_options(data: dict) -> dict:
    options = data.pop("options")
    if isinstance(options, DownloadOptions):
        options = options.to_dict()
    data["options_json"] = json.dumps(options, ensure_ascii=False)
    return data


def _decode_options(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["options"] = json.loads(data.pop("options_json"))
    return data


class Database:
    def __init__(self, db_path: Path):
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA journal_mode=WAL").fetchone()
        except sqlite3.Error:
            self._conn.close()
            raise

    def init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript("BEGIN;\n" + _SCHEMA)

    def _insert(self, table: str, data: dict) -> None:
        # 表名和列名只取自模块常量和契约对象，字段值单独绑定。
        columns = ", ".join(data)
        placeholders = ", ".join("?" for _ in data)
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
                tuple(data.values()),
            )

    def create_task(self, task: TaskRecord) -> TaskRecord:
        self._insert("tasks", _encode_options(task.to_dict()))
        return task

    def get_task(self, task_id: str) -> TaskRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return TaskRecord.from_dict(_decode_options(row)) if row else None

    def list_tasks(self, status=None, limit=200) -> list[TaskRecord]:
        where = " WHERE status=?" if status else ""
        params = (status, limit) if status else (limit,)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM tasks{where} ORDER BY created_at DESC, rowid DESC LIMIT ?",
                params,
            ).fetchall()
        return [TaskRecord.from_dict(_decode_options(row)) for row in rows]

    def update_task(self, task_id: str, **fields) -> TaskRecord | None:
        invalid = fields.keys() - (TaskRecord.__dataclass_fields__.keys() - {"id"})
        if invalid:
            raise ValueError(f"不可更新的任务字段：{', '.join(sorted(invalid))}")
        if not fields:
            return self.get_task(task_id)
        if "options" in fields:
            _encode_options(fields)
        fields.setdefault("updated_at", utc_now_iso())
        assignments = ", ".join(f"{key}=?" for key in fields)
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE tasks SET {assignments} WHERE id=?", (*fields.values(), task_id)
            )
            return self.get_task(task_id)

    def _delete(self, table: str, record_id: str) -> bool:
        with self._lock, self._conn:
            return self._conn.execute(
                f"DELETE FROM {table} WHERE id=?", (record_id,)
            ).rowcount > 0

    def delete_task(self, task_id: str) -> bool:
        return self._delete("tasks", task_id)

    def clear_finished_tasks(self) -> int:
        with self._lock, self._conn:
            return self._conn.execute(
                "DELETE FROM tasks WHERE status IN (?, ?)",
                (TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value),
            ).rowcount

    def upsert_preset(self, preset: Preset) -> Preset:
        if preset.builtin:
            raise ValueError("数据库只保存自定义预设")
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO presets (id, name, description, builtin, options_json)
                   VALUES (:id, :name, :description, :builtin, :options_json)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                   description=excluded.description, options_json=excluded.options_json""",
                _encode_options(preset.to_dict()),
            )
        return preset

    def list_presets(self) -> list[Preset]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM presets ORDER BY name, id").fetchall()
        return [Preset.from_dict(_decode_options(row)) for row in rows]

    def delete_preset(self, preset_id: str) -> bool:
        return self._delete("presets", preset_id)

    def add_history(self, rec: HistoryRecord) -> HistoryRecord:
        self._insert("history", rec.to_dict())
        return rec

    def list_history(self, query="", media_type="", limit=200, offset=0) -> tuple[list[HistoryRecord], int]:
        conditions = []
        params = []
        if query:
            pattern = "%" + query.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
            conditions.append(
                "(title LIKE ? ESCAPE '!' OR url LIKE ? ESCAPE '!' OR video_id LIKE ? ESCAPE '!')"
            )
            params.extend([pattern] * 3)
        if media_type:
            conditions.append("media_type=?")
            params.append(media_type)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        # 同一读事务保证分页结果与总数使用同一快照。
        with self._lock, self._conn:
            self._conn.execute("BEGIN")
            total = self._conn.execute("SELECT COUNT(*) FROM history" + where, params).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT * FROM history{where} ORDER BY completed_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [HistoryRecord.from_dict(dict(row)) for row in rows], total

    def find_duplicate(self, extractor: str, video_id: str, media_key: str) -> HistoryRecord | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT * FROM history WHERE extractor=? AND video_id=? AND media_key=?
                   ORDER BY completed_at DESC, rowid DESC LIMIT 1""",
                (extractor, video_id, media_key),
            ).fetchone()
        return HistoryRecord.from_dict(dict(row)) if row else None

    def get_history(self, history_id: str) -> HistoryRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM history WHERE id=?", (history_id,)).fetchone()
        return HistoryRecord.from_dict(dict(row)) if row else None

    def delete_history(self, history_id: str) -> bool:
        return self._delete("history", history_id)

    def get_meta(self, key: str, default=None):
        with self._lock:
            row = self._conn.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO app_meta (key, value) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                (key, value),
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()
