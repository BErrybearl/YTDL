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

    def start(self, runner) -> None:
        """用假 runner 启动队列，并在用例结束时停止。"""
        self.manager = QueueManager(
            self.db, lambda: self.config, lambda: self.env, runner_factory=runner
        )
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
        lock = threading.Lock()
        state = {"active": 0, "peak": 0}

        def runner(cmd, on_line, cancel_event):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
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
