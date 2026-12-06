"""队列调度集成测试：并发、进度推送、任务控制、去重与重启恢复。

测试一律注入假 runner，不启动 yt-dlp 子进程、不联网；
状态目录与下载目录都落在临时 YTDL_HOME 下。
"""

import os
import queue
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ytdl.cmd_builder import build_media_key
from ytdl.contracts import (
    AppConfig,
    DownloadOptions,
    EnvStatus,
    HistoryRecord,
    TaskRecord,
    get_state_dir,
)
from ytdl.db import Database
from ytdl.progress_parser import PROGRESS_PREFIX
from ytdl.queue_manager import QueueManager


# 工作线程收尾日志：暂停/取消后可能落到“用户操作”或“服务停止”分支。
STOP_LOG_TEXTS = ("任务已停止，等待用户操作", "服务停止，任务已暂停")


def progress_line(percent: float, downloaded: int = 0, total: int = 0) -> str:
    """按 PROGRESS_TEMPLATE 的字段顺序拼一条结构化进度行。"""
    return (
        f"{PROGRESS_PREFIX}downloading|{percent}%|1.0MiB/s|00:10|"
        f"{downloaded}|{total}|NA"
    )


class QueueManagerTests(unittest.TestCase):
    def setUp(self):
        # 临时目录名带中文与空格，验证路径兼容性。
        tmp = self.enterContext(TemporaryDirectory(prefix="YTDL 队列 测试 "))
        self.enterContext(patch.dict(os.environ, {"YTDL_HOME": tmp}))
        self.state_dir = get_state_dir()
        self.download_dir = self.state_dir / "下载 目录"
        self.download_dir.mkdir(parents=True)
        self.db = Database(self.state_dir / "ytdl.db")
        self.db.init_schema()
        self.addCleanup(self.db.close)
        self.config = AppConfig(download_dir=str(self.download_dir), concurrency=2)
        self.env = EnvStatus(
            python_version="3.12.0",
            yt_dlp_found=True,
            yt_dlp_path="yt-dlp",
            ffmpeg_found=True,
            ffmpeg_path="ffmpeg",
        )
        self.manager: QueueManager | None = None

    # ------------------------------------------------------------ 测试工具

    def make_manager(self, runner=None, *, state_dir=None) -> QueueManager:
        return QueueManager(
            self.db, lambda: self.config, lambda: self.env, runner_factory=runner,
            state_dir=state_dir,
        )

    def start(self, runner, *, state_dir=None) -> None:
        """用假 runner 启动队列，并在用例结束时停止。"""
        self.manager = self.make_manager(runner, state_dir=state_dir)
        self.manager.start()
        self.addCleanup(self.stop_manager)

    def stop_manager(self) -> None:
        if self.manager is not None:
            self.manager.stop()
            self.manager = None

    def wait_until(self, predicate, message: str, timeout: float = 10.0):
        """轮询等待条件成立，超时即判失败。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.02)
        self.fail(f"等待超时：{message}")

    def wait_status(self, task_id: str, status: str) -> TaskRecord:
        return self.wait_until(
            lambda: (task := self.db.get_task(task_id)) and task.status == status and task,
            f"任务 {task_id} 状态应为 {status}",
        )

    def wait_log(self, task_id: str, text) -> None:
        """等待日志出现指定文本；text 可以是字符串或候选文本元组。"""
        texts = (text,) if isinstance(text, str) else tuple(text)
        self.wait_until(
            lambda: any(
                any(candidate in line for candidate in texts)
                for line in self.manager.get_logs(task_id)
            ),
            f"日志应包含：{text}",
        )

    def wait_stopped(self, task_id: str) -> None:
        """等暂停/取消后的工作线程真正收尾，避免与恢复、重试竞争。"""
        self.wait_log(task_id, STOP_LOG_TEXTS)

    def write_output(self, on_line, name: str, content: bytes = b"x" * 16) -> Path:
        """模拟 yt-dlp 写出文件，并回传 Destination 与完成进度行。"""
        path = self.download_dir / name
        path.write_bytes(content)
        on_line(f"[download] Destination: {path}")
        on_line(progress_line(100.0, len(content), len(content)))
        return path

    def enqueue_one(self, url: str = "https://example.invalid/v1", **extra) -> TaskRecord:
        item = {"url": url, "title": f"任务 {url.rsplit('/', 1)[-1]}", **extra}
        self.manager.enqueue([item])
        return self.wait_until(
            lambda: next((t for t in self.db.list_tasks() if t.url == url), None),
            f"任务应入队：{url}",
        )

    # ------------------------------------------------------------ 用例

    def test_concurrent_scheduling_respects_limit(self):
        gate = threading.Event()
        both_started = threading.Event()
        lock = threading.Lock()
        state = {"active": 0, "peak": 0}

        def runner(cmd, on_line, cancel_event):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                if state["active"] == 2:
                    both_started.set()
            try:
                gate.wait(10)
                self.write_output(on_line, cmd[-1].rsplit("/", 1)[-1] + ".mp4")
                return 0
            finally:
                with lock:
                    state["active"] -= 1

        self.start(runner)
        items = [
            {"url": f"https://example.invalid/v{index}", "title": f"并发 任务 {index}"}
            for index in range(3)
        ]
        self.manager.enqueue(items)

        self.wait_until(
            lambda: self.manager.get_summary()["running"] == 2, "两个任务应同时运行"
        )
        summary = self.manager.get_summary()
        self.assertEqual((summary["total"], summary["queued"]), (3, 1))
        self.assertTrue(both_started.wait(5), "两个下载器应已实际进入 runner")

        gate.set()
        self.wait_until(
            lambda: self.manager.get_summary()["completed"] == 3, "三个任务应全部完成"
        )
        # 并发上限为 2，第三个任务必须等空出槽位。
        self.assertEqual(state["peak"], 2)

        rows, total = self.db.list_history()
        self.assertEqual(total, 3)
        for row in rows:
            self.assertTrue(row.file_path)
            self.assertTrue(Path(row.file_path).is_file())
            self.assertTrue(row.file_path.startswith(str(self.download_dir)))
        self.assertEqual({t.status for t in self.db.list_tasks()}, {"completed"})

    def test_progress_and_logs_are_pushed(self):
        def runner(cmd, on_line, cancel_event):
            on_line("准备 下载")
            on_line(progress_line(40.0, 400, 1000))
            time.sleep(0.35)  # 越过进度落库/推送节流间隔
            on_line("下载 收尾")
            self.write_output(on_line, "进度 测试.mp4", b"x" * 8)
            return 0

        self.start(runner)
        events = self.manager.subscribe_events()
        self.addCleanup(self.manager.unsubscribe_events, events)

        task = self.enqueue_one()
        self.wait_status(task.id, "completed")

        collected = []
        while True:
            try:
                collected.append(events.get_nowait())
            except queue.Empty:
                break
        types = {event["type"] for event in collected}
        self.assertIn("task_updated", types)
        self.assertIn("task_log", types)
        self.assertIn("queue_summary", types)

        log_lines = [
            line
            for event in collected
            if event["type"] == "task_log"
            for line in event["payload"]["lines"]
        ]
        self.assertIn("准备 下载", log_lines)
        self.assertIn("下载 收尾", log_lines)

        progresses = [
            event["payload"]["progress"]
            for event in collected
            if event["type"] == "task_updated"
        ]
        self.assertIn(40.0, progresses)
        self.assertIn(100.0, progresses)

        # 日志缓冲里能看到命令、用户日志与完成提示。
        logs = self.manager.get_logs(task.id)
        self.assertTrue(any(line.startswith("[cmd]") for line in logs))
        self.assertIn("准备 下载", logs)
        self.assertTrue(any("下载完成" in line for line in logs))

    def test_progress_throttles_db_writes_but_persists_phase_and_status_changes(self):
        self.db.create_task(TaskRecord(
            id="progress", url="https://example.invalid/progress", title="进度",
            status="running", phase="fetching",
        ))
        manager = self.make_manager()
        manager.get_summary()
        events = manager.subscribe_events()
        with (
            patch("ytdl.queue_manager.time.monotonic", return_value=10.0) as clock,
            patch.object(self.db, "update_task", wraps=self.db.update_task) as update,
        ):
            manager._apply_progress("progress", {"status": "downloading", "progress": 10})
            for percent in (20, 30, 40):
                manager._apply_progress("progress", {"status": "downloading", "progress": percent})
            self.assertEqual(update.call_count, 1)
            self.assertEqual(self.db.get_task("progress").progress, 10)
            self.assertEqual(manager._tasks["progress"].progress, 40)
            self.assertEqual(events.get_nowait()["payload"]["progress"], 10)
            self.assertTrue(events.empty())

            manager._apply_progress("progress", {"phase": "downloading"})
            self.assertEqual(update.call_count, 2)
            task = self.db.get_task("progress")
            self.assertEqual((task.phase, task.progress), ("downloading", 40))

            manager._apply_progress("progress", {"status": "finished", "progress": 100})
            self.assertEqual(update.call_count, 3)
            task = self.db.get_task("progress")
            self.assertEqual((task.status, task.progress), ("running", 100))

            clock.return_value = 11.0
            manager._apply_progress("progress", {"status": "finished", "total_bytes": 1000})
            self.assertEqual(update.call_count, 4)
            self.assertEqual(self.db.get_task("progress").total_bytes, 1000)

    def test_delete_task_removes_persisted_and_cached_state(self):
        manager = self.make_manager()
        task, = manager.enqueue([{"url": "https://example.invalid/delete"}])["created"]
        manager._append_log(task.id, "待删除日志")
        manager._last_emit[task.id] = 1.0
        manager._last_progress_status[task.id] = "downloading"
        self.assertEqual(manager.get_summary()["total"], 1)
        events = manager.subscribe_events()

        self.assertTrue(manager.delete_task(task.id))
        self.assertIsNone(self.db.get_task(task.id))
        self.assertNotIn(task.id, manager._tasks)
        self.assertNotIn(task.id, manager._logs)
        self.assertNotIn(task.id, manager._last_emit)
        self.assertNotIn(task.id, manager._last_progress_status)
        manager._append_log(task.id, "延迟日志")
        self.assertNotIn(task.id, manager._logs)
        self.assertEqual(manager.get_summary()["total"], 0)
        event = events.get_nowait()
        self.assertEqual((event["type"], event["payload"]["total"]), ("queue_summary", 0))
        self.assertFalse(manager.delete_task(task.id))

    def test_delete_task_rejects_running_task(self):
        def runner(cmd, on_line, cancel_event):
            cancel_event.wait(10)
            return 1

        self.start(runner)
        task = self.enqueue_one("https://example.invalid/running")
        self.wait_status(task.id, "running")

        with self.assertRaisesRegex(ValueError, "任务正在运行，无法删除"):
            self.manager.delete_task(task.id)
        self.assertEqual(self.db.get_task(task.id).status, "running")
        self.assertIn(task.id, self.manager._tasks)
        self.assertEqual(self.manager.get_summary()["running"], 1)

    def test_clear_finished_tasks_removes_terminal_state_and_preserves_active_tasks(self):
        terminal = {"completed", "failed", "cancelled"}
        active = {"queued", "running", "paused"}
        for status in terminal | active:
            self.db.create_task(TaskRecord(
                id=status, url=f"https://example.invalid/{status}", title=status, status=status,
            ))
        manager = self.make_manager()
        self.assertEqual(manager.get_summary()["total"], 6)
        for status in terminal | active:
            manager._append_log(status, f"{status} 日志")
            manager._last_emit[status] = 1.0
        events = manager.subscribe_events()

        self.assertEqual(manager.clear_finished_tasks(), 3)
        self.assertEqual({task.id for task in self.db.list_tasks()}, active)
        self.assertEqual(set(manager._tasks), active)
        self.assertEqual(set(manager._logs), active)
        self.assertEqual(set(manager._last_emit), active)
        summary = manager.get_summary()
        self.assertEqual(summary["total"], 3)
        for status in terminal:
            self.assertEqual(summary[status], 0)
        event = events.get_nowait()
        self.assertEqual((event["type"], event["payload"]), ("queue_summary", summary))
        self.assertEqual(manager.clear_finished_tasks(), 0)

    def test_notify_shutdown_pushes_sentinel_to_all_subscribers(self):
        manager = self.make_manager()
        subscribers = [manager.subscribe_events(), manager.subscribe_events()]

        manager.notify_shutdown()

        for subscriber in subscribers:
            event = subscriber.get_nowait()
            self.assertEqual((event["type"], event["payload"]), ("shutdown", {}))

    def test_command_builder_receives_state_dir_when_supported(self):
        calls = []
        custom_state = self.state_dir / "独立 状态"

        def build_command(url, options, config, env, output_dir=None, *, state_dir=None):
            calls.append((output_dir, state_dir))
            return ["yt-dlp", url]

        def runner(cmd, on_line, cancel_event):
            self.write_output(on_line, "状态目录.mp4")
            return 0

        with patch("ytdl.queue_manager.build_ytdlp_command", build_command):
            self.start(runner, state_dir=custom_state)
            task = self.enqueue_one("https://example.invalid/state-dir")
            self.wait_status(task.id, "completed")

        self.assertEqual(calls, [(str(self.download_dir), custom_state)])

    def test_pause_and_resume_task(self):
        release = threading.Event()

        def runner(cmd, on_line, cancel_event):
            on_line("开始 阻塞")
            while not cancel_event.is_set() and not release.wait(0.05):
                pass
            if cancel_event.is_set():
                return 1
            self.write_output(on_line, "暂停 测试.mp4", b"x" * 4)
            return 0

        self.start(runner)
        task = self.enqueue_one("https://example.invalid/pause")
        self.wait_status(task.id, "running")
        # 确认 runner 已进入阻塞，再暂停，收尾日志才确定会出现。
        self.wait_log(task.id, "开始 阻塞")

        self.assertTrue(self.manager.pause_task(task.id))
        self.wait_status(task.id, "paused")
        # 等旧工作线程真正收尾，避免与恢复动作竞争。
        self.wait_stopped(task.id)
        self.assertFalse(self.manager.pause_task(task.id))
        self.assertEqual(self.manager.get_summary()["running"], 0)

        self.assertTrue(self.manager.resume_task(task.id))
        self.wait_status(task.id, "running")
        release.set()
        self.wait_status(task.id, "completed")

        rows, total = self.db.list_history()
        self.assertEqual((total, rows[0].task_id), (1, task.id))

    def test_cancel_and_retry_task(self):
        release = threading.Event()

        def runner(cmd, on_line, cancel_event):
            on_line("开始 阻塞")
            while not cancel_event.is_set() and not release.wait(0.05):
                pass
            if cancel_event.is_set():
                return 1
            self.write_output(on_line, "取消 测试.mp4", b"x" * 4)
            return 0

        self.start(runner)
        task = self.enqueue_one("https://example.invalid/cancel")
        self.wait_status(task.id, "running")
        self.wait_log(task.id, "开始 阻塞")

        self.assertTrue(self.manager.cancel_task(task.id))
        self.wait_status(task.id, "cancelled")
        self.wait_stopped(task.id)
        _, history_total = self.db.list_history()
        self.assertEqual(history_total, 0)
        # 已取消的任务不能再次取消，但可以重试。
        self.assertFalse(self.manager.cancel_task(task.id))

        self.assertTrue(self.manager.retry_task(task.id))
        self.wait_until(
            lambda: self.db.get_task(task.id).retries == 1, "重试次数应累加"
        )
        self.wait_status(task.id, "running")
        release.set()
        self.wait_status(task.id, "completed")
        _, history_total = self.db.list_history()
        self.assertEqual(history_total, 1)

    def test_duplicate_detection_and_force_duplicate(self):
        def runner(cmd, on_line, cancel_event):
            self.write_output(on_line, cmd[-1].rsplit("/", 1)[-1] + ".mp4", b"x" * 4)
            return 0

        options = DownloadOptions()
        self.db.add_history(HistoryRecord(
            id="h1",
            task_id="old-task",
            url="https://example.invalid/dup",
            title="已有 历史",
            extractor="youtube",
            video_id="vid1",
            media_key=build_media_key(options),
            media_type="video",
        ))
        self.start(runner)
        item = {
            "url": "https://example.invalid/dup",
            "title": "重复 任务",
            "video_id": "vid1",
            "options": options.to_dict(),
        }

        # 命中 (extractor, video_id, media_key) 时拦截入队。
        self.manager.enqueue([dict(item)])
        self.assertEqual(self.db.list_tasks(), [])

        # 显式允许重复则正常入队并完成。
        self.manager.enqueue([{**item, "allow_duplicate": True}])
        self.wait_until(lambda: len(self.db.list_tasks()) == 1, "强制重复应入队")
        self.wait_status(self.db.list_tasks()[0].id, "completed")

        # 不同 media_key（音频）不算重复。
        audio = DownloadOptions(mode="audio", audio_format="mp3")
        self.manager.enqueue([{**item, "options": audio.to_dict()}])
        self.wait_until(lambda: len(self.db.list_tasks()) == 2, "不同格式应入队")

        # 关闭自动去重后不再拦截。
        self.config.auto_dedup = False
        self.manager.enqueue([dict(item)])
        self.wait_until(lambda: len(self.db.list_tasks()) == 3, "关闭去重后应入队")

    def test_completion_writes_history_and_publishes_event(self):
        def runner(cmd, on_line, cancel_event):
            self.write_output(on_line, "完成 文件 [vid9].mp4", b"0123456789")
            return 0

        self.start(runner)
        events = self.manager.subscribe_events()
        self.addCleanup(self.manager.unsubscribe_events, events)

        task = self.enqueue_one(
            "https://example.invalid/done",
            video_id="vid9",
            duration=120,
            thumbnail="https://example.invalid/t.jpg",
        )
        self.wait_status(task.id, "completed")

        rows, total = self.db.list_history()
        self.assertEqual(total, 1)
        record = rows[0]
        self.assertEqual(record.task_id, task.id)
        self.assertEqual(record.video_id, "vid9")
        self.assertEqual(record.media_type, "video")
        self.assertEqual(record.container, "mp4")
        self.assertEqual(record.duration, 120)
        self.assertEqual(record.file_size, 10)
        self.assertEqual(Path(record.file_path).name, "完成 文件 [vid9].mp4")

        done = self.db.get_task(task.id)
        self.assertEqual((done.progress, done.phase), (100.0, "done"))

        collected = []
        while True:
            try:
                collected.append(events.get_nowait())
            except queue.Empty:
                break
        added = [e for e in collected if e["type"] == "history_added"]
        self.assertEqual([e["payload"]["id"] for e in added], [record.id])

    def test_restart_recovers_tasks_as_paused(self):
        self.db.create_task(TaskRecord(
            id="r1", url="https://example.invalid/1", title="运行 中",
            status="running", phase="downloading",
        ))
        self.db.create_task(TaskRecord(
            id="q1", url="https://example.invalid/2", title="排队 中", status="queued",
        ))
        self.db.create_task(TaskRecord(
            id="c1", url="https://example.invalid/3", title="已完成", status="completed",
        ))
        calls = []

        def runner(cmd, on_line, cancel_event):
            calls.append(list(cmd))
            return 0

        self.start(runner)
        summary = self.manager.get_summary()
        self.assertTrue(summary["paused_all"])
        self.assertEqual(summary["paused"], 2)
        self.assertEqual(self.db.get_meta("paused_all"), "1")
        self.assertEqual(self.db.get_task("r1").status, "paused")
        self.assertEqual(self.db.get_task("q1").status, "paused")
        self.assertEqual(self.db.get_task("c1").status, "completed")
        # 恢复为 paused_all 后不会自动开始下载。
        self.assertEqual(calls, [])

        self.manager.resume_all()
        self.assertFalse(self.manager.get_summary()["paused_all"])
        self.assertEqual(self.db.get_meta("paused_all"), "0")
        self.wait_until(
            lambda: all(self.db.get_task(tid).status != "paused" for tid in ("r1", "q1")),
            "恢复全部后任务应离开暂停状态",
        )

    def test_set_concurrency_is_clamped(self):
        self.start(lambda cmd, on_line, cancel_event: 0)
        self.assertEqual(self.manager.set_concurrency(0), 1)
        self.assertEqual(self.manager.set_concurrency(99), 8)
        self.assertEqual(self.manager.set_concurrency(3), 3)
        self.assertEqual(self.manager.get_summary()["concurrency"], 3)


if __name__ == "__main__":
    unittest.main()
