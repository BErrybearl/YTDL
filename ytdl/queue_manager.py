"""任务队列调度、子进程管理与 SSE 事件总线。

本模块只负责内存调度、下载子进程控制与落库，不涉及 HTTP 层。
事件格式遵循 DESIGN.md 第 4 节：``{"type": ..., "payload": ..., "ts": ...}``。

事件类型：
- ``task_updated``：payload 为 ``TaskRecord.to_dict()``
- ``task_log``：payload 为 ``{"task_id": str, "lines": [str]}``（每条日志一帧）
- ``queue_summary``：payload 为 ``get_summary()`` 的返回值
- ``history_added``：payload 为 ``HistoryRecord.to_dict()``
- ``shutdown``：唤醒等待事件的 SSE 订阅者，payload 为空字典
"""

from __future__ import annotations

import inspect
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable

from ytdl.cmd_builder import build_media_key, build_ytdlp_command
from ytdl.contracts import (
    DEFAULT_CONCURRENCY,
    MAX_CONCURRENCY,
    MIN_CONCURRENCY,
    DownloadOptions,
    HistoryRecord,
    SSEEvent,
    TaskPhase,
    TaskRecord,
    TaskStatus,
    get_state_dir,
    utc_now_iso,
)
from ytdl.progress_parser import PROGRESS_PREFIX, diagnose_error, parse_line

# 单个任务的环形日志缓冲上限
MAX_LOG_LINES = 500
# get_logs 默认返回行数
DEFAULT_LOG_LIMIT = 300
# 进度落库与推送的最小间隔（秒），避免 SQLite 与 SSE 被高频写爆
PROGRESS_MIN_INTERVAL = 0.3
# 每个订阅者的事件队列长度，满时丢最旧事件
BUS_QUEUE_SIZE = 256

STATUS_KEYS = ("queued", "running", "paused", "completed", "failed", "cancelled")

# 阶段先后顺序，避免后续日志把阶段改回去
PHASE_ORDER = {
    TaskPhase.PENDING.value: 0,
    TaskPhase.FETCHING.value: 1,
    TaskPhase.DOWNLOADING.value: 2,
    TaskPhase.SUBTITLES.value: 3,
    TaskPhase.MERGING.value: 4,
    TaskPhase.POSTPROCESSING.value: 5,
    TaskPhase.DONE.value: 6,
    TaskPhase.ERROR.value: 6,
}

# 从 yt-dlp 日志中提取最终输出路径的几种常见写法
PATH_PATTERNS = (
    re.compile(r"^\[[^\]]+\]\s+Destination:\s+(.+?)\s*$"),
    re.compile(r'^\[Merger\]\s+Merging formats into\s+"(.+?)"\s*$'),
    re.compile(r"^\[download\]\s+(.+?)\s+has already been downloaded\s*$"),
    re.compile(r'^\[MoveFiles\]\s+Moving file\s+"(.+?)"'),
)

POSTPROCESS_TAGS = (
    "[ExtractAudio]",
    "[VideoConvertor]",
    "[VideoRemuxer]",
    "[Metadata]",
    "[EmbedThumbnail]",
    "[FixupM4a]",
    "[FixupM3u8]",
    "[MoveFiles]",
)


def _clamp_concurrency(value: Any) -> int:
    """把并发数限制在 1..8。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = DEFAULT_CONCURRENCY
    return max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, number))


def _to_float(value: Any) -> float | None:
    """宽松地把进度/速度值转成 float，失败返回 None。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    """宽松地把字节数转成 int，失败返回 None。"""
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _format_speed(bytes_per_second: float) -> str:
    """把字节/秒格式化为便于阅读的速度文本。"""
    units = ("B/s", "KiB/s", "MiB/s", "GiB/s")
    value = float(bytes_per_second)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f}{unit}" if unit != units[0] else f"{int(value)}B/s"
        value /= 1024
    return ""


def _format_eta(seconds: float) -> str:
    """把秒数格式化为 mm:ss / hh:mm:ss。"""
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _is_partial_file(path: Path) -> bool:
    """判断是否是下载中的中间文件。"""
    name = path.name
    return name.endswith((".part", ".ytdl", ".temp")) or ".part-Frag" in name


def _extract_path(line: str) -> str:
    """从单行日志里提取输出文件路径。"""
    for pattern in PATH_PATTERNS:
        match = pattern.match(line)
        if match:
            return match.group(1).strip().strip('"')
    return ""


def _detect_phase(line: str) -> str:
    """根据日志前缀推断任务阶段，识别不出返回空串。"""
    if line.startswith("[download]"):
        return TaskPhase.DOWNLOADING.value
    if line.startswith(("[youtube]", "[info]", "[generic]")):
        return TaskPhase.FETCHING.value
    if line.startswith("[Merger]"):
        return TaskPhase.MERGING.value
    if line.startswith(POSTPROCESS_TAGS):
        return TaskPhase.POSTPROCESSING.value
    if line.startswith(("[SubtitlesConvertor]", "[WriteSubtitle]")):
        return TaskPhase.SUBTITLES.value
    return ""


def _advance_phase(record: TaskRecord, phase: str) -> bool:
    """只在阶段向前推进时修改任务，返回是否发生变化。"""
    current = PHASE_ORDER.get(record.phase, 0)
    target = PHASE_ORDER.get(phase, 0)
    if target > current:
        record.phase = phase
        return True
    return False


def _terminate_process(proc: Any) -> None:
    """安全终止子进程：Windows 清理整棵进程树，其他平台 terminate/kill。"""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return
    if os.name == "nt":
        # yt-dlp 可能派生子进程（ffmpeg），必须按进程树清理
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                creationflags=creationflags,
            )
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class EventBus:
    """线程安全的事件总线：每个订阅者一个独立队列，队列满时丢弃最旧事件。"""

    def __init__(self, max_queue_size: int = BUS_QUEUE_SIZE) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue] = []
        self._max_queue_size = max(1, int(max_queue_size))

    def subscribe(self) -> queue.Queue:
        """注册订阅者，返回只属于它的队列。"""
        subscriber: queue.Queue = queue.Queue(maxsize=self._max_queue_size)
        with self._lock:
            self._subscribers.append(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue) -> None:
        """移除订阅者；重复移除不报错。"""
        with self._lock:
            if subscriber in self._subscribers:
                self._subscribers.remove(subscriber)

    def subscriber_count(self) -> int:
        """当前订阅者数量。"""
        with self._lock:
            return len(self._subscribers)

    def publish(self, event: SSEEvent | dict) -> None:
        """广播事件。队列满时丢最旧的一条，保证发布方永不阻塞。"""
        data = event.to_dict() if isinstance(event, SSEEvent) else dict(event)
        with self._lock:
            subscribers = list(self._subscribers)
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(data)
                continue
            except queue.Full:
                pass
            # 队列满：丢掉最旧的一条再重试
            try:
                subscriber.get_nowait()
            except queue.Empty:
                pass
            try:
                subscriber.put_nowait(data)
            except queue.Full:
                pass


class QueueManager:
    """下载任务队列调度器。

    构造参数：
    - ``db``：``ytdl.db.Database``，任务与历史的持久化层。
    - ``config_loader``：无参可调用对象，返回 ``AppConfig``。
    - ``env_checker``：无参可调用对象，返回 ``EnvStatus``。
    - ``runner_factory``：可选，签名 ``(cmd, on_line, cancel_event) -> int``，
      返回退出码；不传时使用内置的 subprocess 实现，便于单测注入假 runner。
    - ``state_dir``：可选，状态目录；默认采用 ``get_state_dir()``。

    线程模型：一个调度线程按并发上限派发任务，每个任务一个工作线程；
    所有共享状态由 ``self._cond``（可重入锁）保护，数据库调用统一走
    ``self._db_lock`` 串行化，加锁顺序固定为 先 ``_cond`` 后 ``_db_lock``。
    """

    def __init__(
        self,
        db: Any,
        config_loader: Callable[[], Any],
        env_checker: Callable[[], Any],
        runner_factory: (
            Callable[[list[str], Callable[[str], None], threading.Event], int] | None
        ) = None,
        *,
        state_dir: Path | None = None,
    ) -> None:
        self._db = db
        self._state_dir = state_dir if state_dir is not None else get_state_dir()
        self._config_loader = config_loader
        self._env_checker = env_checker
        self._runner_factory = runner_factory or self._default_runner
        self._bus = EventBus()

        self._cond = threading.Condition(threading.RLock())
        self._db_lock = threading.RLock()
        self._thread_local = threading.local()

        self._tasks: dict[str, TaskRecord] = {}
        self._logs: dict[str, deque[str]] = {}
        self._procs: dict[str, tuple[int, Any]] = {}  # task_id -> (代次, 子进程)
        self._cancel_events: dict[str, threading.Event] = {}
        self._workers: dict[str, threading.Thread] = {}
        self._last_emit: dict[str, float] = {}
        self._last_progress_status: dict[str, str] = {}
        # 每次派发递增的代次，避免「暂停后立即恢复」时旧线程覆盖新运行的状态
        self._attempt_seq = 0
        self._attempts: dict[str, int] = {}

        self._concurrency = DEFAULT_CONCURRENCY
        self._paused_all = False
        self._running = False
        self._stopping = False
        self._stop_event = threading.Event()
        self._scheduler: threading.Thread | None = None

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        """启动后台调度线程。

        若上次退出时仍有 ``running``/``queued`` 任务，先统一改为 ``paused``
        并置 ``paused_all=True``（记录在库的 meta 里），避免重启后自动猛下。
        """
        with self._cond:
            if self._running:
                return
            self._running = True
            self._stopping = False
            self._stop_event.clear()

        recovered = self._recover_interrupted()
        if recovered:
            self._paused_all = True
            self._set_meta("paused_all", "1")
        else:
            self._paused_all = str(self._get_meta("paused_all", "0")) in ("1", "true", "True")

        try:
            config = self._config_loader()
            self._concurrency = _clamp_concurrency(
                getattr(config, "concurrency", DEFAULT_CONCURRENCY)
            )
        except Exception:
            self._concurrency = DEFAULT_CONCURRENCY

        with self._cond:
            self._load_tasks_locked()
        self._publish_summary()

        scheduler = threading.Thread(
            target=self._scheduler_loop, name="ytdl-queue-scheduler", daemon=True
        )
        self._scheduler = scheduler
        scheduler.start()

    def stop(self) -> None:
        """停止调度并安全终止所有运行中的子进程，可重复调用。"""
        with self._cond:
            self._running = False
            self._stopping = True
            self._stop_event.set()
            running_ids = [
                record.id
                for record in self._tasks.values()
                if record.status == TaskStatus.RUNNING.value
            ]
            self._cond.notify_all()
        self.notify_shutdown()

        for task_id in running_ids:
            self._kill_running(task_id)

        scheduler = self._scheduler
        if scheduler is not None and scheduler.is_alive():
            scheduler.join(timeout=5.0)

        with self._cond:
            workers = list(self._workers.values())
        deadline = time.monotonic() + 5.0
        for worker in workers:
            worker.join(timeout=max(0.1, deadline - time.monotonic()))

        # 被终止的任务统一落为 paused，便于下次启动时按用户操作恢复
        for task_id in running_ids:
            with self._cond:
                record = self._tasks.get(task_id)
                still_running = record is not None and record.status == TaskStatus.RUNNING.value
            if still_running:
                self._save(task_id, status=TaskStatus.PAUSED.value, speed_text="", eta_text="")

        with self._cond:
            self._scheduler = None
            self._workers.clear()
            self._cancel_events.clear()
            self._procs.clear()
        self._publish_summary()

    # ------------------------------------------------------------------ 入队
    def enqueue(self, items: list[dict]) -> dict[str, list]:
        """批量入队，返回 ``{"created": list[TaskRecord], "duplicates": list[dict]}``。

        每个 item 字段：``url, title, thumbnail, extractor, video_id, duration,
        options, allow_duplicate``。``options`` 可为 dict 或 ``DownloadOptions``。

        ``duplicates`` 每项为 ``{"url": str, "existing": HistoryRecord}``；API 层
        输出 JSON 时对 ``existing`` 调 ``to_dict()``。

        当 ``config.auto_dedup`` 为真、任务带 ``video_id`` 且未显式传
        ``allow_duplicate=True`` 时，用 ``db.find_duplicate`` 查历史，命中则跳过入队。
        """
        try:
            config = self._config_loader()
        except Exception:
            config = None
        auto_dedup = bool(getattr(config, "auto_dedup", True))

        created: list[TaskRecord] = []
        duplicates: list[dict] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            record = self._build_task(item)
            if record is None:
                continue
            allow_duplicate = bool(item.get("allow_duplicate"))
            existing = None
            if auto_dedup and not allow_duplicate and record.video_id:
                existing = self._find_duplicate(record.extractor, record.video_id, record.media_key)
            if existing is not None:
                duplicates.append({"url": record.url, "existing": existing})
                continue

            with self._cond:
                with self._db_lock:
                    saved = self._db.create_task(record)
                self._tasks[saved.id] = saved
                self._logs.setdefault(saved.id, deque(maxlen=MAX_LOG_LINES))
                self._cond.notify_all()
                self._publish_task(saved)
            created.append(saved)

        if created:
            self._publish_summary()
        return {"created": created, "duplicates": duplicates}

    def _build_task(self, item: dict) -> TaskRecord | None:
        """把入队参数转换成待持久化的 TaskRecord，url 为空则跳过。"""
        url = str(item.get("url") or "").strip()
        if not url:
            return None
        raw_options = item.get("options")
        if isinstance(raw_options, DownloadOptions):
            options = raw_options
        else:
            raw = raw_options if isinstance(raw_options, dict) else {}
            options = DownloadOptions.from_dict(raw)
        video_id = str(item.get("video_id") or "")
        title = str(item.get("title") or "").strip() or url
        duration = item.get("duration")
        try:
            duration_value = int(duration) if duration is not None else None
        except (TypeError, ValueError):
            duration_value = None
        return TaskRecord(
            id=uuid.uuid4().hex,
            url=url,
            title=title,
            status=TaskStatus.QUEUED.value,
            phase=TaskPhase.PENDING.value,
            extractor=str(item.get("extractor") or "youtube"),
            video_id=video_id,
            media_key=build_media_key(options),
            thumbnail=str(item.get("thumbnail") or ""),
            duration=duration_value,
            options=options,
        )

    # ------------------------------------------------------------------ 单任务控制
    def pause_task(self, task_id: str) -> bool:
        """暂停单个任务；运行中的任务会终止其子进程。"""
        with self._cond:
            record = self._tasks.get(task_id)
            if record is None or record.status not in (
                TaskStatus.QUEUED.value,
                TaskStatus.RUNNING.value,
            ):
                return False
            was_running = record.status == TaskStatus.RUNNING.value
        # 先落状态再杀进程：即使工作线程恰好刚起步，也会看到 paused 而直接退出
        self._save(task_id, status=TaskStatus.PAUSED.value, speed_text="", eta_text="")
        self._kill_running(task_id)
        self._append_log(task_id, "[queue] 任务已暂停")
        if was_running:
            self._publish_summary()
        return True

    def resume_task(self, task_id: str) -> bool:
        """恢复已暂停任务，重新回到排队。"""
        with self._cond:
            record = self._tasks.get(task_id)
            if record is None or record.status != TaskStatus.PAUSED.value:
                return False
        self._save(task_id, status=TaskStatus.QUEUED.value, phase=TaskPhase.PENDING.value)
        with self._cond:
            self._cond.notify_all()
        self._append_log(task_id, "[queue] 任务已恢复")
        self._publish_summary()
        return True

    def cancel_task(self, task_id: str) -> bool:
        """取消任务；运行中的任务会终止其子进程。"""
        with self._cond:
            record = self._tasks.get(task_id)
            if record is None or record.status not in (
                TaskStatus.QUEUED.value,
                TaskStatus.RUNNING.value,
                TaskStatus.PAUSED.value,
            ):
                return False
        # 同 pause_task：先落 cancelled，再终止子进程
        self._save(
            task_id,
            status=TaskStatus.CANCELLED.value,
            phase=TaskPhase.PENDING.value,
            speed_text="",
            eta_text="",
        )
        self._kill_running(task_id)
        self._append_log(task_id, "[queue] 任务已取消")
        self._publish_summary()
        return True

    def retry_task(self, task_id: str) -> bool:
        """重试失败或已取消的任务，复位进度后重新排队。"""
        with self._cond:
            record = self._tasks.get(task_id)
            if record is None or record.status not in (
                TaskStatus.FAILED.value,
                TaskStatus.CANCELLED.value,
            ):
                return False
            retries = int(record.retries or 0) + 1
            self._cond.notify_all()
        self._save(
            task_id,
            status=TaskStatus.QUEUED.value,
            phase=TaskPhase.PENDING.value,
            progress=0.0,
            speed_text="",
            eta_text="",
            downloaded_bytes=0,
            total_bytes=0,
            error_message="",
            error_hint="",
            retries=retries,
        )
        self._append_log(task_id, f"[queue] 第 {retries} 次重试")
        self._publish_summary()
        return True

    def delete_task(self, task_id: str) -> bool:
        """删除非运行任务；任务不存在时返回 False。"""
        with self._cond, self._db_lock:
            record = self._tasks.get(task_id) or self._db.get_task(task_id)
            if record is None:
                return False
            if record.status == TaskStatus.RUNNING.value:
                raise ValueError("任务正在运行，无法删除")
            removed = self._db.delete_task(task_id)
            proc = self._forget_task_locked(task_id)
            self._publish_summary()
        _terminate_process(proc)
        return removed

    # ------------------------------------------------------------------ 队列级控制
    def clear_finished_tasks(self) -> int:
        """清理已完成、失败和已取消的任务，返回删除的记录数。"""
        finished_statuses = (
            TaskStatus.COMPLETED.value, TaskStatus.FAILED.value, TaskStatus.CANCELLED.value,
        )
        procs = []
        try:
            with self._cond, self._db_lock:
                cleared = self._db.clear_finished_tasks()
                for record in list(self._tasks.values()):
                    if record.status in finished_statuses and self._db.get_task(record.id) is None:
                        procs.append(self._forget_task_locked(record.id))

                # 现有数据库批量接口仅覆盖 completed 和 cancelled。
                for record in self._db.list_tasks(status=TaskStatus.FAILED.value, limit=-1):
                    if self._db.delete_task(record.id):
                        cleared += 1
                        procs.append(self._forget_task_locked(record.id))
        finally:
            for proc in procs:
                _terminate_process(proc)
            self._publish_summary()
        return cleared

    def pause_all(self) -> None:
        """暂停全部排队/运行中的任务，并置全局暂停标志。"""
        with self._cond:
            self._paused_all = True
            queued_ids = [
                record.id
                for record in self._tasks.values()
                if record.status == TaskStatus.QUEUED.value
            ]
            running_ids = [
                record.id
                for record in self._tasks.values()
                if record.status == TaskStatus.RUNNING.value
            ]
        self._set_meta("paused_all", "1")
        for task_id in queued_ids + running_ids:
            self._save(task_id, status=TaskStatus.PAUSED.value, speed_text="", eta_text="")
            self._kill_running(task_id)
        if queued_ids or running_ids:
            self._append_log_batch(queued_ids + running_ids, "[queue] 全部任务已暂停")
        self._publish_summary()

    def resume_all(self) -> None:
        """取消全局暂停，把所有 paused 任务放回排队。"""
        with self._cond:
            self._paused_all = False
            paused_ids = [
                record.id
                for record in self._tasks.values()
                if record.status == TaskStatus.PAUSED.value
            ]
            self._cond.notify_all()
        self._set_meta("paused_all", "0")
        for task_id in paused_ids:
            self._save(task_id, status=TaskStatus.QUEUED.value, phase=TaskPhase.PENDING.value)
        if paused_ids:
            self._append_log_batch(paused_ids, "[queue] 全部任务已恢复")
        self._publish_summary()

    def set_concurrency(self, n: int) -> int:
        """动态调整并发数，限制在 1..8，返回实际生效值。"""
        value = _clamp_concurrency(n)
        with self._cond:
            self._concurrency = value
            self._cond.notify_all()
        self._publish_summary()
        return value

    # ------------------------------------------------------------------ 查询与订阅
    def get_logs(self, task_id: str, limit: int = DEFAULT_LOG_LIMIT) -> list[str]:
        """读取任务最近的日志行（最多 500 行缓冲）。"""
        try:
            count = max(0, int(limit))
        except (TypeError, ValueError):
            count = DEFAULT_LOG_LIMIT
        with self._cond:
            buffer = self._logs.get(task_id)
            if not buffer:
                return []
            if count <= 0:
                return list(buffer)
            return list(buffer)[-count:]

    def get_summary(self) -> dict:
        """返回队列概况，供 /api/health 与 queue_summary 事件使用。"""
        with self._cond:
            if not self._tasks:
                self._load_tasks_locked()
            return self._summary_locked()

    def subscribe_events(self) -> queue.Queue:
        """订阅 SSE 事件流，返回专属队列。"""
        return self._bus.subscribe()

    def unsubscribe_events(self, subscriber: queue.Queue) -> None:
        """取消订阅。"""
        self._bus.unsubscribe(subscriber)

    def notify_shutdown(self) -> None:
        """广播关闭哨兵，唤醒阻塞于事件队列的 SSE 线程。"""
        self._bus.publish(SSEEvent("shutdown", {}))

    # ------------------------------------------------------------------ 调度线程
    def _scheduler_loop(self) -> None:
        """按并发上限派发 queued 任务，直到 stop() 或 start() 状态被清除。"""
        while True:
            with self._cond:
                if self._stop_event.is_set() or not self._running:
                    return
                picked = self._pick_tasks_locked()
                for record in picked:
                    self._publish_task(record)
                self._workers = {k: v for k, v in self._workers.items() if v.is_alive()}
            for record in picked:
                self._start_worker(record.id)
            if picked:
                self._publish_summary()
            with self._cond:
                if self._stop_event.is_set() or not self._running:
                    return
                self._cond.wait(timeout=0.3)

    def _pick_tasks_locked(self) -> list[TaskRecord]:
        """在锁内挑出可立即运行的任务并置为 running。"""
        if self._paused_all:
            return []
        running = sum(
            1 for record in self._tasks.values() if record.status == TaskStatus.RUNNING.value
        )
        slots = self._concurrency - running
        if slots <= 0:
            return []
        candidates = sorted(
            (record for record in self._tasks.values() if record.status == TaskStatus.QUEUED.value),
            key=lambda record: (record.created_at, record.id),
        )
        picked = candidates[:slots]
        for record in picked:
            record.status = TaskStatus.RUNNING.value
            record.phase = TaskPhase.PENDING.value
            record.updated_at = utc_now_iso()
            self._try_db_update(
                record.id,
                status=record.status,
                phase=record.phase,
                updated_at=record.updated_at,
            )
        return picked

    def _start_worker(self, task_id: str) -> None:
        """为任务启动工作线程，并分配一个唯一代次。"""
        cancel_event = threading.Event()
        with self._cond:
            record = self._tasks.get(task_id)
            if (
                record is None
                or record.status != TaskStatus.RUNNING.value
                or self._stopping
                or not self._running
                or self._stop_event.is_set()
            ):
                return
            self._attempt_seq += 1
            attempt = self._attempt_seq
            self._attempts[task_id] = attempt
            self._cancel_events[task_id] = cancel_event
            worker = threading.Thread(
                target=self._run_task,
                args=(task_id, cancel_event, attempt),
                name=f"ytdl-task-{task_id[:8]}",
                daemon=True,
            )
            self._workers[task_id] = worker
        worker.start()

    def _run_task(self, task_id: str, cancel_event: threading.Event, attempt: int) -> None:
        """工作线程入口：构建命令、执行 runner，并在 finally 中收尾落库。"""
        with self._cond:
            record = self._tasks.get(task_id)
            if (
                record is None
                or record.status != TaskStatus.RUNNING.value
                or self._stopping
                or self._attempts.get(task_id) != attempt
            ):
                self._cleanup_worker(task_id, attempt)
                return
            url = record.url
            options = record.options
        # 默认 runner 通过线程本地变量找到当前任务与代次，用于登记子进程
        self._thread_local.task_id = task_id
        self._thread_local.attempt = attempt

        output_dir = ""
        started_at = time.time()
        exit_code = -1
        try:
            config = self._config_loader()
            env = self._env_checker()
            output_dir = options.output_dir or getattr(config, "download_dir", "") or ""
            kwargs: dict[str, Any] = {"output_dir": output_dir or None}
            if "state_dir" in inspect.signature(build_ytdlp_command).parameters:
                kwargs["state_dir"] = self._state_dir
            command = build_ytdlp_command(url, options, config, env, **kwargs)
            self._append_log(task_id, f"[cmd] {' '.join(command)}")
            self._advance_task_phase(task_id, TaskPhase.FETCHING.value)
            runner = self._runner_factory(
                command,
                lambda line: self._handle_output(task_id, line, attempt),
                cancel_event,
            )
            result = runner
            exit_code = 0 if result is None else int(result)
        except Exception as exc:  # 命令构建或 runner 抛异常都按任务失败处理
            self._append_log(task_id, f"[error] 任务执行异常：{exc}")
            exit_code = -1
        finally:
            self._finish_task(task_id, attempt, exit_code, cancel_event, output_dir, started_at)

    def _handle_output(self, task_id: str, raw_line: str, attempt: int) -> None:
        """处理子进程输出：进度行更新进度，其余行入日志缓冲。"""
        line = (raw_line or "").rstrip("\r\n")
        if not line.strip():
            return
        with self._cond:
            if self._attempts.get(task_id) != attempt:
                return  # 旧代次的输出直接丢弃
        if line.startswith(PROGRESS_PREFIX):
            try:
                data = parse_line(line)
            except Exception:
                data = None
            if data:
                self._apply_progress(task_id, data)
            return
        self._append_log(task_id, line)
        self._inspect_line(task_id, line)

    def _inspect_line(self, task_id: str, line: str) -> None:
        """从普通日志行中提取输出路径与阶段变化。"""
        path = _extract_path(line)
        phase = _detect_phase(line)
        if not path and not phase:
            return
        with self._cond:
            record = self._tasks.get(task_id)
            if record is None:
                return
            fields: dict[str, Any] = {}
            if path and path != record.output_path:
                record.output_path = path
                fields["output_path"] = path
            if phase and _advance_phase(record, phase):
                fields["phase"] = record.phase
            if not fields:
                return
            self._save(task_id, **fields)

    def _apply_progress(self, task_id: str, data: dict) -> None:
        """应用 yt-dlp 结构化进度；按 PROGRESS_MIN_INTERVAL 节流落库与推送。"""
        if not isinstance(data, dict):
            return
        with self._cond:
            record = self._tasks.get(task_id)
            if record is None or record.status != TaskStatus.RUNNING.value:
                return

            progress = _to_float(data.get("progress", data.get("percent")))
            if progress is not None:
                record.progress = round(max(0.0, min(100.0, progress)), 2)

            downloaded = _to_int(data.get("downloaded_bytes", data.get("downloaded")))
            if downloaded is not None:
                record.downloaded_bytes = max(0, downloaded)

            total = _to_int(data.get("total_bytes", data.get("total")))
            if total is not None:
                record.total_bytes = max(0, total)

            speed = data.get("speed_text", data.get("speed"))
            if isinstance(speed, (int, float)):
                record.speed_text = _format_speed(float(speed))
            elif speed:
                record.speed_text = str(speed)

            eta = data.get("eta_text", data.get("eta"))
            if isinstance(eta, (int, float)):
                record.eta_text = _format_eta(float(eta))
            elif eta:
                record.eta_text = str(eta)

            phase = data.get("phase")
            phase_changed = isinstance(phase, str) and _advance_phase(record, phase)
            # yt-dlp 的 downloading/finished 状态独立于队列任务的 running 状态。
            status = data.get("status")
            status_changed = (
                isinstance(status, str) and status != self._last_progress_status.get(task_id)
            )
            if status_changed:
                self._last_progress_status[task_id] = status

            if not (phase_changed or status_changed or any(
                value is not None for value in (progress, downloaded, total, speed, eta)
            )):
                return
            now = time.monotonic()
            record.updated_at = utc_now_iso()
            last_emit = self._last_emit.get(task_id)
            publish = (
                phase_changed or status_changed or last_emit is None
                or now - last_emit >= PROGRESS_MIN_INTERVAL
            )
            if publish:
                self._last_emit[task_id] = now
                self._try_db_update(
                    task_id,
                    progress=record.progress,
                    downloaded_bytes=record.downloaded_bytes,
                    total_bytes=record.total_bytes,
                    speed_text=record.speed_text,
                    eta_text=record.eta_text,
                    phase=record.phase,
                    updated_at=record.updated_at,
                )
                self._publish_task(record)

    # ------------------------------------------------------------------ 收尾
    def _finish_task(
        self,
        task_id: str,
        attempt: int,
        exit_code: int,
        cancel_event: threading.Event,
        output_dir: str,
        started_at: float,
    ) -> None:
        """任务收尾：成功则核验文件并写历史，失败则诊断错误。

        只有当前代次的线程才能改写任务状态；用户暂停/恢复后残留的旧线程
        仅做清理，不再影响任务。
        """
        try:
            with self._cond:
                record = self._tasks.get(task_id)
                if record is None or self._attempts.get(task_id) != attempt:
                    return
                snapshot = {
                    "id": record.id,
                    "url": record.url,
                    "title": record.title,
                    "extractor": record.extractor,
                    "video_id": record.video_id,
                    "media_key": record.media_key,
                    "duration": record.duration,
                    "thumbnail": record.thumbnail,
                    "output_path": record.output_path,
                    "mode": record.options.mode,
                    "container": record.options.container,
                    "audio_format": record.options.audio_format,
                    "status": record.status,
                }
                stopping = self._stopping or cancel_event.is_set()

            if snapshot["status"] in (TaskStatus.PAUSED.value, TaskStatus.CANCELLED.value):
                # 用户主动暂停/取消，保留原状态，不覆盖为失败
                self._append_log(task_id, "[queue] 任务已停止，等待用户操作")
            elif stopping:
                self._save(task_id, status=TaskStatus.PAUSED.value, speed_text="", eta_text="")
                self._append_log(task_id, "[queue] 服务停止，任务已暂停")
            elif exit_code == 0:
                self._complete_task(task_id, snapshot, output_dir, started_at)
            else:
                self._fail_task(task_id, exit_code)
        finally:
            self._cleanup_worker(task_id, attempt)
            self._publish_summary()

    def _complete_task(
        self, task_id: str, snapshot: dict, output_dir: str, started_at: float
    ) -> None:
        """成功收尾：定位输出文件、核验大小、写入下载历史。"""
        if not output_dir:
            try:
                output_dir = str(getattr(self._config_loader(), "download_dir", "") or "")
            except Exception:
                output_dir = ""

        resolved = self._resolve_output_path(
            snapshot["output_path"], snapshot["video_id"], output_dir, started_at
        )
        file_path = ""
        file_size = 0
        if resolved is not None:
            file_path = str(resolved)
            try:
                file_size = int(resolved.stat().st_size)
            except OSError:
                file_size = 0
            self._append_log(task_id, f"[queue] 下载完成：{file_path}（{file_size} 字节）")
        else:
            self._append_log(task_id, "[queue] 下载完成，但未找到输出文件")

        history = HistoryRecord(
            id=uuid.uuid4().hex,
            task_id=task_id,
            url=snapshot["url"],
            title=snapshot["title"],
            extractor=snapshot["extractor"],
            video_id=snapshot["video_id"],
            media_key=snapshot["media_key"],
            media_type="audio" if snapshot["mode"] == "audio" else "video",
            container=snapshot["container"] or ("mp3" if snapshot["mode"] == "audio" else "mp4"),
            file_path=file_path,
            file_size=file_size,
            duration=snapshot["duration"],
            thumbnail=snapshot["thumbnail"],
        )
        if snapshot["mode"] == "audio" and snapshot["audio_format"]:
            history.container = snapshot["audio_format"]

        saved = history
        try:
            with self._db_lock:
                result = self._db.add_history(history)
            if isinstance(result, HistoryRecord):
                saved = result
        except Exception as exc:
            self._append_log(task_id, f"[error] 写入下载历史失败：{exc}")

        self._save(
            task_id,
            status=TaskStatus.COMPLETED.value,
            phase=TaskPhase.DONE.value,
            progress=100.0,
            output_path=file_path,
            speed_text="",
            eta_text="",
            error_message="",
            error_hint="",
        )
        self._bus.publish(SSEEvent("history_added", saved.to_dict()))

    def _fail_task(self, task_id: str, exit_code: int) -> None:
        """失败收尾：根据日志尾部给出中文诊断与提示。"""
        lines = self.get_logs(task_id, limit=200)
        try:
            message, hint = diagnose_error(lines, exit_code)
        except Exception:
            message, hint = f"yt-dlp 退出码 {exit_code}", ""
        if not message:
            message = f"下载失败（退出码 {exit_code}）"
        self._save(
            task_id,
            status=TaskStatus.FAILED.value,
            phase=TaskPhase.ERROR.value,
            error_message=message,
            error_hint=hint,
            speed_text="",
            eta_text="",
        )
        self._append_log(task_id, f"[error] {message}")

    def _resolve_output_path(
        self, recorded_path: str, video_id: str, output_dir: str, started_at: float
    ) -> Path | None:
        """依次用记录路径、video_id 匹配、最新文件三种方式定位输出文件。"""
        if recorded_path:
            candidate = Path(recorded_path)
            if candidate.is_file():
                return candidate
        if not output_dir:
            return None
        root = Path(output_dir)
        if not root.is_dir():
            return None

        newest: Path | None = None
        newest_mtime = 0.0
        since = started_at - 5
        try:
            entries = list(root.iterdir())
        except OSError:
            return None
        for entry in entries:
            try:
                if not entry.is_file() or _is_partial_file(entry):
                    continue
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            if video_id and f"[{video_id}]" in entry.name:
                return entry
            if mtime >= since and mtime > newest_mtime:
                newest = entry
                newest_mtime = mtime
        return newest

    def _cleanup_worker(self, task_id: str, attempt: int) -> None:
        """清理工作线程登记信息；旧代次线程不碰新运行的登记。"""
        with self._cond:
            if self._attempts.get(task_id) == attempt:
                self._workers.pop(task_id, None)
                self._cancel_events.pop(task_id, None)
                self._last_emit.pop(task_id, None)
                self._last_progress_status.pop(task_id, None)
        self._unregister_proc(task_id, attempt)

    # ------------------------------------------------------------------ 默认 runner
    def _default_runner(
        self,
        cmd: list[str],
        on_line: Callable[[str], None],
        cancel_event: threading.Event,
    ) -> int:
        """内置 runner：起 yt-dlp 子进程、逐行回调，返回退出码。"""
        task_id = getattr(self._thread_local, "task_id", "")
        attempt = getattr(self._thread_local, "attempt", 0)
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
        self._register_proc(task_id, attempt, proc)
        try:
            if cancel_event.is_set():
                # 启动前已被暂停/取消：立即收尾，不读输出
                _terminate_process(proc)
                return int(proc.wait())
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    if cancel_event.is_set():
                        break
                    on_line(raw_line)
            if cancel_event.is_set() and proc.poll() is None:
                _terminate_process(proc)
            return int(proc.wait())
        finally:
            if proc.poll() is None:
                _terminate_process(proc)
            self._unregister_proc(task_id, attempt)

    # ------------------------------------------------------------------ 内部工具
    def _recover_interrupted(self) -> int:
        """把上次遗留的 running/queued 任务改为 paused，返回处理数量。"""
        recovered = 0
        for status in (TaskStatus.RUNNING.value, TaskStatus.QUEUED.value):
            for record in self._db_list(status):
                try:
                    with self._db_lock:
                        self._db.update_task(
                            record.id,
                            status=TaskStatus.PAUSED.value,
                            phase=TaskPhase.PENDING.value,
                            speed_text="",
                            eta_text="",
                            updated_at=utc_now_iso(),
                        )
                except Exception:
                    continue
                recovered += 1
        return recovered

    def _load_tasks_locked(self) -> None:
        """首次访问时把库里的任务载入内存（已有内存记录则不重复加载）。"""
        if self._tasks:
            return
        for record in self._db_list(None):
            self._tasks[record.id] = record
            self._logs.setdefault(record.id, deque(maxlen=MAX_LOG_LINES))

    def _forget_task_locked(self, task_id: str) -> Any:
        """移除已删除任务的缓存；返回可能仍需终止的子进程。"""
        self._tasks.pop(task_id, None)
        self._logs.pop(task_id, None)
        self._last_emit.pop(task_id, None)
        self._last_progress_status.pop(task_id, None)
        self._attempts.pop(task_id, None)
        self._workers.pop(task_id, None)
        cancel_event = self._cancel_events.pop(task_id, None)
        if cancel_event is not None:
            cancel_event.set()
        entry = self._procs.pop(task_id, None)
        return entry[1] if entry is not None else None

    def _summary_locked(self) -> dict:
        """在锁内统计队列概况。"""
        counts = {key: 0 for key in STATUS_KEYS}
        for record in self._tasks.values():
            if record.status in counts:
                counts[record.status] += 1
        summary = {
            "total": len(self._tasks),
            "concurrency": self._concurrency,
            "paused_all": self._paused_all,
            "active": counts["queued"] + counts["running"],
        }
        summary.update(counts)
        return summary

    def _save(self, task_id: str, **fields: Any) -> None:
        """更新内存记录与数据库，并推送 task_updated 事件。"""
        with self._cond:
            record = self._tasks.get(task_id)
            if record is None:
                return
            fields["updated_at"] = utc_now_iso()
            with self._db_lock:
                self._db.update_task(task_id, **fields)
            for key, value in fields.items():
                setattr(record, key, value)
            self._publish_task(record)

    def _advance_task_phase(self, task_id: str, phase: str) -> None:
        """按阶段顺序推进任务阶段。"""
        with self._cond:
            record = self._tasks.get(task_id)
            if record is None or not _advance_phase(record, phase):
                return
            self._save(task_id, phase=phase)

    def _append_log(self, task_id: str, line: str) -> None:
        """写入任务环形日志缓冲并推送 task_log 事件。"""
        with self._cond:
            if task_id not in self._tasks:
                return
            buffer = self._logs.setdefault(task_id, deque(maxlen=MAX_LOG_LINES))
            buffer.append(line)
            self._bus.publish(SSEEvent("task_log", {"task_id": task_id, "lines": [line]}))

    def _append_log_batch(self, task_ids: list[str], line: str) -> None:
        """给一批任务写同一条提示日志。"""
        for task_id in task_ids:
            self._append_log(task_id, line)

    def _publish_task(self, record: TaskRecord) -> None:
        """推送任务快照。"""
        self._bus.publish(SSEEvent("task_updated", record.to_dict()))

    def _publish_summary(self) -> None:
        """推送队列概况。"""
        with self._cond:
            self._bus.publish(SSEEvent("queue_summary", self.get_summary()))

    def _kill_running(self, task_id: str) -> None:
        """请求取消并终止任务的子进程。"""
        with self._cond:
            cancel_event = self._cancel_events.get(task_id)
            entry = self._procs.get(task_id)
        proc = entry[1] if entry is not None else None
        if cancel_event is not None:
            cancel_event.set()
        _terminate_process(proc)

    def _register_proc(self, task_id: str, attempt: int, proc: Any) -> None:
        """登记运行中的子进程（带代次，避免旧进程覆盖新进程）。"""
        if not task_id:
            return
        with self._cond:
            if self._attempts.get(task_id) == attempt:
                self._procs[task_id] = (attempt, proc)

    def _unregister_proc(self, task_id: str, attempt: int) -> None:
        """注销子进程登记（仅当前代次）。"""
        if not task_id:
            return
        with self._cond:
            entry = self._procs.get(task_id)
            if entry is not None and entry[0] == attempt:
                self._procs.pop(task_id, None)

    def _db_list(self, status: str | None) -> list[TaskRecord]:
        """串行读取任务列表（默认最多 1000 条）。"""
        with self._db_lock:
            return list(self._db.list_tasks(status=status, limit=1000))

    def _find_duplicate(self, extractor: str, video_id: str, media_key: str) -> Any:
        """查下载历史里的重复记录。"""
        with self._db_lock:
            return self._db.find_duplicate(extractor, video_id, media_key)

    def _try_db_update(self, task_id: str, **fields: Any) -> None:
        """进度类写入：失败只跳过，不打断下载流程。"""
        try:
            with self._db_lock:
                self._db.update_task(task_id, **fields)
        except Exception:
            pass

    def _get_meta(self, key: str, default: Any = None) -> Any:
        """读取运行态元数据。"""
        try:
            with self._db_lock:
                return self._db.get_meta(key, default)
        except Exception:
            return default

    def _set_meta(self, key: str, value: str) -> None:
        """写入运行态元数据。"""
        try:
            with self._db_lock:
                self._db.set_meta(key, str(value))
        except Exception:
            pass
