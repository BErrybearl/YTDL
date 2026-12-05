"""SQLite 持久化层测试：任务、自定义预设、下载历史与运行态元数据。

所有用例都在临时 YTDL_HOME 下运行，不触碰真实状态目录，也不联网。
"""

import os
import sqlite3
import unittest
from dataclasses import replace
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ytdl.contracts import DownloadOptions, HistoryRecord, Preset, TaskRecord, get_state_dir
from ytdl.db import Database


def make_task(task_id: str = "t1", **overrides) -> TaskRecord:
    """构造测试任务，url/title 带中文与空格以便验证编码。"""
    base = TaskRecord(
        id=task_id,
        url=f"https://example.invalid/watch?v={task_id}",
        title=f"示例 任务 {task_id}",
    )
    return replace(base, **overrides)


def make_history(history_id: str = "h1", **overrides) -> HistoryRecord:
    """构造测试历史记录。"""
    base = HistoryRecord(
        id=history_id,
        task_id=f"task-{history_id}",
        url="https://example.invalid/watch?v=abc",
        title="示例 讲座",
        extractor="youtube",
        video_id="abc",
        media_key="mp4",
    )
    return replace(base, **overrides)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        # 临时目录名带中文与空格，验证路径兼容性。
        tmp = self.enterContext(TemporaryDirectory(prefix="YTDL 数据库 测试 "))
        self.enterContext(patch.dict(os.environ, {"YTDL_HOME": tmp}))
        self.state_dir = get_state_dir()
        self.db_path = self.state_dir / "ytdl.db"
        self.db = self.open_db()
        self.addCleanup(self.close_db)

    def open_db(self) -> Database:
        db = Database(self.db_path)
        db.init_schema()
        return db

    def close_db(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    def reopen_db(self) -> None:
        self.close_db()
        self.db = self.open_db()

    def test_init_schema_is_idempotent_and_wal(self):
        # 重复初始化不应报错，重开同一路径也应正常（WAL 模式下可读写）。
        self.db.init_schema()
        self.db.create_task(make_task())
        self.reopen_db()
        self.assertEqual(self.db.get_task("t1").id, "t1")
        # 用另一个连接确认 WAL 模式确实写入了数据库文件。
        conn = sqlite3.connect(self.db_path)
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(mode.lower(), "wal")

    def test_task_crud_and_status_updates(self):
        task = make_task(options=DownloadOptions(container="mkv", subtitles=True,
                                                 subtitle_langs=["zh-Hans", "en"]))
        self.db.create_task(task)
        self.assertEqual(self.db.get_task("t1"), task)

        changed = self.db.update_task(
            "t1", status="running", phase="downloading", progress=42.5,
            speed_text="1.2MiB/s", downloaded_bytes=1024, total_bytes=2048,
        )
        self.assertEqual(changed.status, "running")
        self.assertEqual(changed.phase, "downloading")
        self.assertEqual(changed.progress, 42.5)
        self.assertEqual((changed.downloaded_bytes, changed.total_bytes), (1024, 2048))
        # 未指定的字段保持原值。
        self.assertEqual(changed.title, task.title)
        self.assertEqual(changed.options.container, "mkv")
        self.assertEqual(self.db.get_task("t1").progress, 42.5)

        # 非法字段名直接拒绝，避免静默写错列。
        with self.assertRaises(ValueError):
            self.db.update_task("t1", unknown_field="x")
        # 不存在的任务返回 None。
        self.assertIsNone(self.db.update_task("missing", progress=1.0))

        self.assertTrue(self.db.delete_task("t1"))
        self.assertIsNone(self.db.get_task("t1"))
        self.assertFalse(self.db.delete_task("t1"))

    def test_list_tasks_filter_and_limit(self):
        for index, status in enumerate(["queued", "running", "completed", "failed"]):
            self.db.create_task(make_task(
                f"t{index}", status=status, created_at=f"2026-01-0{index + 1}T00:00:00Z"))
        self.assertEqual([t.id for t in self.db.list_tasks(status="queued")], ["t0"])
        self.assertEqual([t.id for t in self.db.list_tasks(status="running")], ["t1"])
        # 默认按创建时间倒序，最新的在前。
        self.assertEqual([t.id for t in self.db.list_tasks()], ["t3", "t2", "t1", "t0"])
        self.assertEqual(len(self.db.list_tasks(limit=2)), 2)
        self.assertEqual(self.db.list_tasks(status="cancelled"), [])

    def test_clear_finished_tasks(self):
        for status in ["completed", "cancelled", "paused", "failed", "queued", "running"]:
            self.db.create_task(make_task(status, status=status))
        self.assertEqual(self.db.clear_finished_tasks(), 2)
        self.assertEqual({t.status for t in self.db.list_tasks()},
                         {"paused", "failed", "queued", "running"})
        # 再清一次没有可删项。
        self.assertEqual(self.db.clear_finished_tasks(), 0)

    def test_preset_crud_and_persistence(self):
        preset = Preset("custom_demo", "我的 预设", "自定义说明", False,
                        DownloadOptions(max_height=720, audio_format="m4a"))
        self.db.upsert_preset(preset)
        self.assertIn(preset, self.db.list_presets())

        updated = replace(preset, name="改后 预设", description="新说明",
                          options=DownloadOptions(mode="audio", audio_format="flac"))
        self.db.upsert_preset(updated)
        self.assertEqual([p for p in self.db.list_presets() if p.id == preset.id], [updated])

        # 内置预设不入库。
        with self.assertRaises(ValueError):
            self.db.upsert_preset(Preset("builtin", "内置", "", True, DownloadOptions()))

        # 重开数据库后自定义预设仍在。
        self.reopen_db()
        self.assertEqual([p for p in self.db.list_presets() if p.id == preset.id], [updated])
        self.assertTrue(self.db.delete_preset(preset.id))
        self.assertNotIn(preset.id, [p.id for p in self.db.list_presets()])
        self.assertFalse(self.db.delete_preset(preset.id))

    def test_history_search_pagination_and_escape(self):
        rows = [
            ("讲座 一", "video", "2026-01-01T00:00:00Z"),
            ("讲座 二", "video", "2026-01-02T00:00:00Z"),
            ("讲座 音频", "audio", "2026-01-03T00:00:00Z"),
            ("100% 其他", "video", "2026-01-04T00:00:00Z"),
        ]
        for index, (title, media_type, completed_at) in enumerate(rows):
            self.db.add_history(make_history(
                str(index), task_id=f"task-{index}", video_id=f"v{index}",
                title=title, media_type=media_type, completed_at=completed_at))

        # 按标题搜索并只取视频类型，分页总数为 2。
        collected = []
        for offset in (0, 1, 2):
            page, total = self.db.list_history(query="讲座", media_type="video",
                                               limit=1, offset=offset)
            self.assertEqual(total, 2)
            self.assertEqual(len(page), int(offset < 2))
            collected.extend(row.id for row in page)
        self.assertCountEqual(collected, ["0", "1"])

        # 全量查询按完成时间倒序。
        page, total = self.db.list_history()
        self.assertEqual(total, 4)
        self.assertEqual([row.id for row in page], ["3", "2", "1", "0"])

        # LIKE 通配符被转义，"%" 只匹配字面量。
        page, total = self.db.list_history(query="%")
        self.assertEqual((total, [row.id for row in page]), (1, ["3"]))
        page, total = self.db.list_history(query="100%", media_type="audio")
        self.assertEqual((total, page), (0, []))

    def test_find_duplicate_by_media_key(self):
        self.db.add_history(make_history("video", media_key="mp4"))
        self.db.add_history(make_history("audio", media_key="mp3", media_type="audio"))

        found = self.db.find_duplicate("youtube", "abc", "mp4")
        self.assertEqual(found.id, "video")
        self.assertEqual(found, self.db.get_history("video"))
        self.assertEqual(self.db.find_duplicate("youtube", "abc", "mp3").id, "audio")

        for key in [("vimeo", "abc", "mp4"), ("youtube", "missing", "mp4"),
                    ("youtube", "abc", "mkv")]:
            with self.subTest(key=key):
                self.assertIsNone(self.db.find_duplicate(*key))

        self.assertTrue(self.db.delete_history("video"))
        self.assertIsNone(self.db.get_history("video"))
        self.assertIsNone(self.db.find_duplicate("youtube", "abc", "mp4"))
        self.assertFalse(self.db.delete_history("video"))

    def test_app_meta(self):
        self.assertEqual(self.db.get_meta("last_cleanup", "默认 值"), "默认 值")
        self.db.set_meta("last_cleanup", "2026-01-01")
        self.db.set_meta("last_cleanup", "2026-02-02T03:04:05Z")
        self.assertEqual(self.db.get_meta("last_cleanup"), "2026-02-02T03:04:05Z")
        self.reopen_db()
        self.assertEqual(self.db.get_meta("last_cleanup"), "2026-02-02T03:04:05Z")


if __name__ == "__main__":
    unittest.main()
