"""按下载配置生成 yt-dlp 参数列表，供调用方直接启动子进程。"""

import hashlib
import json
import shlex
from pathlib import Path

from . import presets
from .contracts import AppConfig, CookieMode, DownloadOptions, EnvStatus, get_state_dir


FORBIDDEN_FLAGS: set[str] = {
    "--exec", "--exec-before-download", "--exec-cmd", "--config-locations",
    "--batch-file", "-a", "--update", "-U", "--update-to", "--load-info-json",
    "--alias", "--use-postprocessor", "--postprocessor-args", "--ppa",
    "--external-downloader", "--downloader", "--downloader-args",
    "--external-downloader-args", "--plugin-dirs",
}

# 仅接收完整选项，避免 CLI 缩写、短选项组合或额外 URL 绕开检查。
_SWITCHES = {
    "--no-playlist", "--yes-playlist", "--restrict-filenames", "--windows-filenames",
    "--no-overwrites", "--continue", "--no-continue", "--no-part",
    "--ignore-errors", "--abort-on-error", "--no-warnings", "--verbose", "-v",
    "--write-thumbnail", "--write-info-json", "--no-mtime",
}
_VALUE_FLAGS = {
    "--limit-rate", "-r", "--throttled-rate", "--retries", "-R",
    "--fragment-retries", "--concurrent-fragments", "-N", "--socket-timeout",
    "--sleep-interval", "--max-sleep-interval", "--sleep-requests",
    "--buffer-size", "--http-chunk-size", "--playlist-items", "-I",
    "--match-filter", "--format-sort", "-S",
}


def parse_extra_args(raw: str) -> list[str]:
    try:
        tokens = shlex.split(raw)
    except ValueError as exc:
        raise ValueError("附加参数的引号或转义不完整") from exc
    index = 0
    while index < len(tokens):
        flag, sep, value = tokens[index].partition("=")
        index += 1
        if flag in FORBIDDEN_FLAGS:
            raise ValueError(f"禁止使用危险参数 {flag}")
        if flag in _SWITCHES and not sep:
            continue
        if flag not in _VALUE_FLAGS:
            raise ValueError(f"不支持的附加参数 {flag}")
        if not sep:
            if index >= len(tokens) or tokens[index].startswith("-"):
                raise ValueError(f"附加参数 {flag} 缺少值")
            index += 1
        elif not value or not flag.startswith("--"):
            raise ValueError(f"附加参数 {flag} 的值格式无效")
    return tokens


def _format_selector(opts: DownloadOptions) -> str:
    if opts.format_expr:
        return opts.format_expr
    streams = [s for s in (opts.video_format_id, opts.audio_format_id) if s]
    if streams:
        return "+".join(streams)
    if opts.mode == "audio":
        return "bestaudio/best"
    height = f"[height<={opts.max_height}]" if opts.max_height is not None else ""
    best = f"bestvideo{height}+bestaudio/best{height}"
    audio_ext = {"mp4": "m4a", "webm": "webm"}.get(opts.container)
    if audio_ext:
        video = f"bestvideo{height}[ext={opts.container}]"
        return f"{video}+bestaudio[ext={audio_ext}]/best{height}[ext={opts.container}]/{best}"
    return best


def _media_args(opts: DownloadOptions) -> list[str]:
    args = ["-f", _format_selector(opts)]
    if opts.mode == "audio":
        args += ["-x", "--audio-format", opts.audio_format, "--audio-quality", opts.audio_quality]
    else:
        args += ["--merge-output-format", opts.container, "--remux-video", opts.container]
    if opts.subtitles or opts.embed_subtitles:
        args.append("--write-subs")
        if opts.auto_subtitles:
            args.append("--write-auto-subs")
        if opts.subtitle_langs:
            args += ["--sub-langs", ",".join(opts.subtitle_langs)]
        if opts.embed_subtitles:
            args.append("--embed-subs")
    for enabled, flag in (
        (opts.embed_thumbnail, "--embed-thumbnail"),
        (opts.embed_metadata, "--embed-metadata"),
        (opts.embed_chapters, "--embed-chapters"),
    ):
        if enabled:
            args.append(flag)
    if opts.clip_start or opts.clip_end:
        section = f"*{opts.clip_start or '0'}-{opts.clip_end or 'inf'}"
        args += ["--download-sections", section, "--force-keyframes-at-cuts"]
    if opts.sponsorblock_mode in ("remove", "mark") and opts.sponsorblock_categories:
        args += [f"--sponsorblock-{opts.sponsorblock_mode}", ",".join(opts.sponsorblock_categories)]
    return args


def build_media_key(options: DownloadOptions) -> str:
    args = _media_args(options) + parse_extra_args(options.extra_args)
    return hashlib.sha256(json.dumps(args, ensure_ascii=False).encode("utf-8")).hexdigest()


def build_ytdlp_command(url: str, options: DownloadOptions, config: AppConfig,
                        env: EnvStatus, output_dir: str | None = None,
                        state_dir: Path | None = None) -> list[str]:
    from .progress_parser import PROGRESS_TEMPLATE

    template = options.output_template
    if template is not None:
        valid, message = presets.validate_output_template(template)
        if not valid:
            raise ValueError(message)

    args = [env.yt_dlp_path or "yt-dlp", "--ignore-config", "--newline", "--no-colors",
            "--progress", "--progress-template", PROGRESS_TEMPLATE]
    if env.js_runtime:
        runtime = env.js_runtime
        if env.js_runtime_path:
            runtime = f"{runtime}:{env.js_runtime_path}"
        args += ["--js-runtimes", runtime]
    if env.ffmpeg_path:
        args += ["--ffmpeg-location", env.ffmpeg_path]
    if config.cookie_mode == CookieMode.BROWSER:
        args += ["--cookies-from-browser", config.cookie_browser]
    elif config.cookie_mode == CookieMode.FILE:
        args += ["--cookies", str((state_dir or get_state_dir()) / "cookies.txt")]
    if config.proxy:
        args += ["--proxy", config.proxy]
    if getattr(config, "youtube_client", "default") not in ("", "default"):
        args += ["--extractor-args", f"youtube:player_client={config.youtube_client}"]
    args += _media_args(options)
    args += ["-P", output_dir or options.output_dir or config.download_dir,
             "-o", template if template is not None else config.output_template]
    return (args + parse_extra_args(config.default_extra_args)
            + parse_extra_args(options.extra_args) + ["--", url])
