"""解析媒体链接与 yt-dlp 返回的元数据。"""

import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from .contracts import (
    AppConfig, CookieMode, EnvStatus, FormatOption, ParsedMedia, PlaylistEntry,
    get_state_dir,
)
from .progress_parser import diagnose_error


class ParseError(RuntimeError):
    """解析媒体链接时发生的运行错误。"""


def normalize_url(raw: str) -> str:
    url = raw.strip()
    while len(url) >= 2 and url[0] in {"'", '"'} and url[-1] == url[0]:
        url = url[1:-1].strip()
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or any(
        char.isspace() for char in url
    ):
        raise ValueError("请输入完整的 HTTP 或 HTTPS 链接")
    return url


def split_batch_urls(text: str) -> list[str]:
    lines = (line.strip() for line in text.splitlines())
    return list(dict.fromkeys(normalize_url(line) for line in lines
                              if line and not line.startswith("#")))


def build_format_matrix(raw_formats: list[dict]) -> dict:
    matrix = {"video_formats": [], "audio_formats": [], "combined_formats": []}
    for row in raw_formats:
        if not row or not row.get("format_id"):
            continue
        vcodec = row.get("vcodec") or ""
        acodec = row.get("acodec") or ""
        video = vcodec not in {"", "none"}
        audio = acodec not in {"", "none"}
        if not (video or audio):
            continue  # 分镜图等辅助格式没有音视频流
        kind = "combined" if video and audio else ("video" if video else "audio")
        option = FormatOption(
            format_id=str(row["format_id"]), ext=row.get("ext") or "", kind=kind,
            resolution=row.get("resolution") or "", height=row.get("height"),
            fps=row.get("fps"), vcodec=vcodec, acodec=acodec, tbr=row.get("tbr"),
            abr=row.get("abr"), filesize=row.get("filesize"),
            filesize_approx=row.get("filesize_approx"),
            format_note=row.get("format_note") or "", dynamic_range=row.get("dynamic_range") or "",
        )
        matrix[kind + "_formats"].append(option)
    matrix["video_formats"].sort(key=lambda f: (f.height or 0, f.fps or 0, f.tbr or 0), reverse=True)
    matrix["audio_formats"].sort(key=lambda f: (f.abr or 0, f.tbr or 0), reverse=True)
    matrix["combined_formats"].sort(key=lambda f: (f.height or 0, f.tbr or 0), reverse=True)
    return matrix


def _run(argv):
    try:
        result = subprocess.run(
            argv, capture_output=True, encoding="utf-8", errors="replace", timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise ParseError("yt-dlp 解析超时（60 秒）") from exc
    return result.returncode, result.stdout, result.stderr


def _thumbnail(item):
    if item.get("thumbnail"):
        return item["thumbnail"]
    return next((t["url"] for t in reversed(item.get("thumbnails") or [])
                 if t and t.get("url")), "")


def _duration(item):
    value = item.get("duration")
    return int(value) if value is not None else None


def parse_url(url: str, config: AppConfig, env: EnvStatus | None = None, runner=None,
              state_dir: Path | None = None) -> ParsedMedia:
    url = normalize_url(url)
    binary = (env.yt_dlp_path if env else None) or "yt-dlp"
    argv = [binary, "--ignore-config", "--dump-single-json", "--no-warnings", "--flat-playlist",
            "--encoding", "utf-8"]
    if config.proxy:
        argv.extend(["--proxy", config.proxy])
    if getattr(config, "youtube_client", "default") not in ("", "default"):
        argv.extend(["--extractor-args", f"youtube:player_client={config.youtube_client}"])
    if config.cookie_mode == CookieMode.FILE:
        argv.extend(["--cookies", str((state_dir or get_state_dir()) / "cookies.txt")])
    elif config.cookie_mode == CookieMode.BROWSER:
        argv.extend(["--cookies-from-browser", config.cookie_browser])
    runtime = env.js_runtime if env else next((r for r in ("deno", "node") if shutil.which(r)), None)
    if runtime:
        if env and env.js_runtime_path:
            runtime = f"{runtime}:{env.js_runtime_path}"
        argv.extend(["--js-runtimes", runtime])
    argv.extend(["--", url])
    try:
        code, stdout, stderr = (runner or _run)(argv)
    except OSError as exc:
        raise RuntimeError(f"无法启动 yt-dlp：{exc}") from exc
    if code:
        lines = [ln for ln in (stderr or "").splitlines() if ln.strip()]
        title, hint = diagnose_error(lines, code)
        detail = lines[-1] if lines else f"退出码 {code}"
        raise RuntimeError(f"{title}：{hint}（原始信息：{detail}）")
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("yt-dlp 返回的内容不是有效 JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("yt-dlp 未返回媒体对象")

    playlist = data.get("_type") in {"playlist", "multi_video"} or isinstance(data.get("entries"), list)
    media = ParsedMedia(
        url=url, kind="playlist" if playlist else "video", extractor=data.get("extractor") or
        data.get("extractor_key") or "", video_id=data.get("id") or "", title=data.get("title") or "",
        uploader=data.get("uploader") or data.get("channel") or "", duration=_duration(data),
        thumbnail=_thumbnail(data), webpage_url=data.get("webpage_url") or url,
        subtitles=list(data.get("subtitles") or {}), auto_subtitles=list(data.get("automatic_captions") or {}),
        chapters=data.get("chapters") or [], **build_format_matrix(data.get("formats") or []),
    )
    for index, item in enumerate(data.get("entries") or [], 1):
        if not item:
            continue
        media.entries.append(PlaylistEntry(
            index=item.get("playlist_index") or index, video_id=item.get("id") or "",
            url=item.get("webpage_url") or item.get("url") or "", title=item.get("title") or "",
            duration=_duration(item), uploader=item.get("uploader") or item.get("channel") or "",
            thumbnail=_thumbnail(item),
        ))
    media.entry_count = len(media.entries)
    return media
