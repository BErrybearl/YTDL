"""YTDL 核心数据契约与公共常量。

所有后端模块均从本文件导入数据结构与常量，确保并行开发零字段漂移。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import os
from pathlib import Path
from typing import Any

APP_VERSION = "0.1.0"
DEFAULT_PORT = 8767
MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 8
DEFAULT_CONCURRENCY = 3
DEFAULT_OUTPUT_TEMPLATE = "%(title)s [%(id)s].%(ext)s"


def get_state_dir() -> Path:
    """返回本地状态目录，优先取 YTDL_HOME（测试与隔离场景使用）。"""
    override = os.environ.get("YTDL_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".ytdl").resolve()


def get_default_download_dir() -> Path:
    """返回默认下载目录（~/Downloads/YTDL）。"""
    return (Path.home() / "Downloads" / "YTDL").resolve()


def utc_now_iso() -> str:
    """返回当前 UTC ISO-8601 字符串。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TaskStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskPhase(str, Enum):
    PENDING = "pending"
    FETCHING = "fetching"
    DOWNLOADING = "downloading"
    MERGING = "merging"
    POSTPROCESSING = "postprocessing"
    SUBTITLES = "subtitles"
    DONE = "done"
    ERROR = "error"


class CookieMode(str, Enum):
    NONE = "none"
    BROWSER = "browser"
    FILE = "file"


@dataclass
class EnvStatus:
    python_version: str
    yt_dlp_found: bool
    yt_dlp_path: str | None = None
    yt_dlp_version: str | None = None
    ffmpeg_found: bool = False
    ffmpeg_path: str | None = None
    ffprobe_found: bool = False
    ffprobe_path: str | None = None
    js_runtime: str | None = None  # "deno" | "node" | None
    js_runtime_path: str | None = None
    js_runtime_version: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AppConfig:
    download_dir: str = ""
    concurrency: int = DEFAULT_CONCURRENCY
    proxy: str = ""
    cookie_mode: str = CookieMode.NONE.value
    cookie_browser: str = "edge"
    youtube_client: str = "default"  # "default" | "android_vr" | "tv" | "ios" | "mweb" | "web_safari" | "web_embedded"
    default_preset_id: str = "video_1080p_mp4"
    output_template: str = DEFAULT_OUTPUT_TEMPLATE
    default_extra_args: str = ""
    auto_dedup: bool = True
    theme: str = "system"  # "system" | "light" | "dark"

    def __post_init__(self) -> None:
        if not self.download_dir:
            self.download_dir = str(get_default_download_dir())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class DownloadOptions:
    mode: str = "video"  # "video" | "audio" | "custom"
    preset_id: str | None = None
    container: str = "mp4"  # mp4 | mkv | webm
    max_height: int | None = 1080  # 2160 | 1440 | 1080 | 720 | 480 | None(best)
    audio_format: str = "mp3"  # mp3 | m4a | flac | opus | wav
    audio_quality: str = "0"  # "0"(best) | "128K" | "192K" | "320K"
    video_format_id: str | None = None  # 精确选择的视频流 ID
    audio_format_id: str | None = None  # 精确选择的音频流 ID
    format_expr: str | None = None  # 直接指定 -f 表达式
    output_dir: str | None = None
    output_template: str | None = None
    subtitles: bool = False
    subtitle_langs: list[str] = field(default_factory=lambda: ["zh-Hans", "zh-Hant", "en"])
    auto_subtitles: bool = True
    embed_subtitles: bool = False
    embed_thumbnail: bool = True
    embed_metadata: bool = True
    embed_chapters: bool = True
    clip_start: str = ""  # 例如 "00:01:20" 或 "80"
    clip_end: str = ""    # 例如 "00:03:45" 或 "225"
    sponsorblock_mode: str = "off"  # "off" | "remove" | "mark"
    sponsorblock_categories: list[str] = field(
        default_factory=lambda: ["sponsor", "selfpromo", "interaction"]
    )
    extra_args: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "DownloadOptions":
        if not data:
            return cls()
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class Preset:
    id: str
    name: str
    description: str
    builtin: bool
    options: DownloadOptions

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "builtin": self.builtin,
            "options": self.options.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Preset":
        opts = data.get("options")
        if isinstance(opts, DownloadOptions):
            parsed_opts = opts
        else:
            parsed_opts = DownloadOptions.from_dict(opts if isinstance(opts, dict) else {})
        return cls(
            id=str(data["id"]),
            name=str(data["name"]),
            description=str(data.get("description", "")),
            builtin=bool(data.get("builtin", False)),
            options=parsed_opts,
        )


@dataclass
class FormatOption:
    format_id: str
    ext: str
    kind: str  # "video" | "audio" | "combined"
    resolution: str = ""
    height: int | None = None
    fps: float | None = None
    vcodec: str = ""
    acodec: str = ""
    tbr: float | None = None
    abr: float | None = None
    filesize: int | None = None
    filesize_approx: int | None = None
    format_note: str = ""
    dynamic_range: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PlaylistEntry:
    index: int
    video_id: str
    url: str
    title: str
    duration: int | None = None
    uploader: str = ""
    thumbnail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ParsedMedia:
    url: str
    kind: str  # "video" | "playlist"
    extractor: str = "youtube"
    video_id: str = ""
    title: str = ""
    uploader: str = ""
    duration: int | None = None
    thumbnail: str = ""
    webpage_url: str = ""
    video_formats: list[FormatOption] = field(default_factory=list)
    audio_formats: list[FormatOption] = field(default_factory=list)
    combined_formats: list[FormatOption] = field(default_factory=list)
    subtitles: list[str] = field(default_factory=list)
    auto_subtitles: list[str] = field(default_factory=list)
    chapters: list[dict[str, Any]] = field(default_factory=list)
    entries: list[PlaylistEntry] = field(default_factory=list)
    entry_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskRecord:
    id: str
    url: str
    title: str
    status: str = TaskStatus.QUEUED.value
    phase: str = TaskPhase.PENDING.value
    progress: float = 0.0
    speed_text: str = ""
    eta_text: str = ""
    downloaded_bytes: int = 0
    total_bytes: int = 0
    extractor: str = "youtube"
    video_id: str = ""
    media_key: str = ""
    thumbnail: str = ""
    duration: int | None = None
    options: DownloadOptions = field(default_factory=DownloadOptions)
    output_path: str = ""
    error_message: str = ""
    error_hint: str = ""
    retries: int = 0
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["options"] = self.options.to_dict()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskRecord":
        copied = dict(data)
        opts = copied.get("options")
        if not isinstance(opts, DownloadOptions):
            copied["options"] = DownloadOptions.from_dict(opts if isinstance(opts, dict) else {})
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in copied.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class HistoryRecord:
    id: str
    task_id: str
    url: str
    title: str
    extractor: str = "youtube"
    video_id: str = ""
    media_key: str = ""
    media_type: str = "video"  # "video" | "audio"
    container: str = "mp4"
    file_path: str = ""
    file_size: int = 0
    duration: int | None = None
    thumbnail: str = ""
    completed_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HistoryRecord":
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class SSEEvent:
    type: str
    payload: dict[str, Any]
    ts: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "payload": self.payload, "ts": self.ts}
