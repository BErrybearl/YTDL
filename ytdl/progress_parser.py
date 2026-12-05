"""将 yt-dlp 的单行输出转换为进度、阶段或中文错误提示。"""

import json
import re

from .contracts import TaskPhase

PROGRESS_PREFIX = "__YTDL_PROG__:"
PROGRESS_TEMPLATE = (
    "download:" + PROGRESS_PREFIX
    + "%(progress.status)s|%(progress._percent_str)s|%(progress._speed_str)s|"
    "%(progress._eta_str)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
    "%(progress.total_bytes_estimate)s"
)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_DOWNLOAD = re.compile(
    r"\[download\]\s+(\d+(?:\.\d+)?)%\s+of\s+~?\s*(\d+(?:\.\d+)?)\s*([KMGTPE]i?B|B)"
    r"(?:\s+at\s+(\S+))?(?:\s+ETA\s+(\S+))?", re.I
)
_PATHS = (
    (r"\[Merger\] Merging formats into (.+)", TaskPhase.MERGING),
    (r"\[ExtractAudio\] Destination: (.+)", TaskPhase.POSTPROCESSING),
    (r"\[download\] Destination: (.+)", TaskPhase.DOWNLOADING),
    (r"\[download\] (.+) has already been downloaded", TaskPhase.DOWNLOADING),
)


def _bytes(value: str) -> int:
    try:
        return max(0, int(value))
    except ValueError:
        return 0


def _progress(status, percent, speed, eta, downloaded, total):
    return {
        "kind": "progress", "status": status,
        "progress": max(0.0, min(percent, 100.0)),
        "speed_text": "" if speed in (None, "NA", "Unknown") else speed,
        "eta_text": "" if eta in (None, "NA", "Unknown") else eta,
        "downloaded_bytes": downloaded, "total_bytes": total,
        "phase": TaskPhase.DOWNLOADING.value,
    }


def parse_line(line: str) -> dict | None:
    line = _ANSI.sub("", line).strip()
    if line.startswith(PROGRESS_PREFIX):
        raw_body = line[len(PROGRESS_PREFIX):].strip()
        if not raw_body:
            return None
        if raw_body.startswith("{"):
            try:
                data = json.loads(raw_body)
            except ValueError:
                return None
            if not isinstance(data, dict):
                return None
            status = str(data.get("status") or "downloading")
            count = _bytes(str(data.get("downloaded_bytes") or 0))
            total = _bytes(str(data.get("total_bytes") or data.get("total_bytes_estimate") or 0))
            if "progress" in data:
                try:
                    value = float(data["progress"])
                except (TypeError, ValueError):
                    value = 0.0
            else:
                value = 100.0 if status == "finished" else (100.0 * count / total if total else 0.0)
            speed_raw = data.get("speed_text") or data.get("speed")
            eta_raw = data.get("eta_text") or data.get("eta")
            speed_str = "" if speed_raw in (None, "NA", "Unknown") else str(speed_raw)
            eta_str = "" if eta_raw in (None, "NA", "Unknown") else str(eta_raw)
            res = _progress(status, value, speed_str, eta_str, count, total)
            if data.get("filename"):
                res["output_path"] = str(data["filename"])
            return res
        fields = raw_body.split("|")
        if len(fields) != 7:
            return None
        status, percent, speed, eta, downloaded, exact, estimate = map(str.strip, fields)
        total = _bytes(exact) or _bytes(estimate)
        count = _bytes(downloaded)
        try:
            value = float(percent.removesuffix("%"))
        except ValueError:
            # 未知长度的流可能只有字节计数，结束时才知道已下载完毕。
            value = 100.0 if status == "finished" else (100 * count / total if total else 0.0)
        return _progress(status, value, speed, eta, count, total)

    match = _DOWNLOAD.match(line)
    if match:
        percent, size, unit, speed, eta = match.groups()
        unit = unit.upper()
        power = "BKMGTPE".index(unit[0])
        total = round(float(size) * (1024 if "I" in unit else 1000) ** power)
        value = float(percent)
        return _progress("downloading", value, speed, eta, round(total * min(value, 100) / 100), total)

    for pattern, phase in _PATHS:
        match = re.fullmatch(pattern, line)
        if match:
            path = match[1]
            if path.startswith('"') and path.endswith('"'):
                path = path[1:-1]
            return {"kind": "phase", "phase": phase.value, "output_path": path}
    if line.startswith(("[info] Writing video subtitles", "[EmbedSubtitle]")):
        return {"kind": "phase", "phase": TaskPhase.SUBTITLES.value}
    if line.startswith(("[Metadata]", "[ThumbnailsConvertor]", "[EmbedThumbnail]")):
        return {"kind": "phase", "phase": TaskPhase.POSTPROCESSING.value}
    return None


_ERRORS = (
    (r"no space left|disk (?:is )?full|not enough space|winerror 112|磁盘空间不足",
     "磁盘空间不足", "请清理下载目录和临时目录所在磁盘，或更换下载目录后重试。"),
    (r"private video|video is private|age[- ]restrict|confirm your age|age verification",
     "视频有访问限制", "请先用有权限的账号在浏览器打开视频，再在设置中选择该浏览器的 Cookie。"),
    (r"not available in your (?:country|region)|geo[- ]restrict|blocked in your country",
     "视频受地区限制", "请确认视频在当前网络出口所在地区可播放，并核对代理设置。"),
    (r"\b403\b|not a bot|confirm you.?re human",
     "网站拒绝访问", "请在浏览器中登录并确认视频可以播放，再在设置中配置该浏览器的 Cookie，或尝试切换代理节点 / YouTube 客户端模式。"),
    (r"timed? ?out|timeout|unable to connect to proxy|proxyerror|proxy connection",
     "网络或代理连接失败", "请检查网络连接、代理地址和端口，确认浏览器可通过同一网络访问视频。"),
    (r"(?:ffmpeg|ffprobe).*?(?:not found|not installed|missing|unavailable)|unable to find (?:ffmpeg|ffprobe)",
     "缺少 FFmpeg 工具", "请安装 FFmpeg，将含 ffmpeg 和 ffprobe 的目录加入 PATH，重启应用后检查环境。"),
    (r"no .*?(?:javascript|js) runtime|(?:javascript|js) runtime.*?(?:missing|not found|unavailable)",
     "缺少 JavaScript 运行时", "请安装 Deno 并加入 PATH，重启应用后检查环境。"),
    (r"video (?:is )?(?:unavailable|not available)|(?:video|content).*?(?:removed|deleted)",
     "视频不可用", "请在浏览器核对视频链接和发布状态；若视频已删除，请更换链接。"),
)


def diagnose_error(lines: list[str], exit_code: int) -> tuple[str, str]:
    # 优先采用明确的错误行，避免把此前可恢复的警告当作失败原因。
    logs = [_ANSI.sub("", line).lower() for line in lines]
    for group in ([line for line in logs if "error:" in line], logs):
        for line in reversed(group):
            for pattern, title, hint in _ERRORS:
                if re.search(pattern, line):
                    return title, hint
    return "下载失败", f"请查看任务日志末尾的错误信息，并核对链接和下载参数（退出码 {exit_code}）。"
