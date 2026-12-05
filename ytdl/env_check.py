"""检测本地下载工具，并通过当前 Python 升级 yt-dlp。"""

import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from .contracts import EnvStatus, get_state_dir


def _in_directory(directory: Path, name: str) -> str | None:
    for filename in (name + ".exe", name):
        path = directory / filename
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def find_yt_dlp() -> str | None:
    python_dir = Path(sys.executable).parent
    for directory in (python_dir / "Scripts", python_dir, get_state_dir() / "venv" / "Scripts"):
        path = _in_directory(directory, "yt-dlp")
        if path:
            return path
    return shutil.which("yt-dlp")


def _extra_bin_dirs() -> list[Path]:
    dirs = [get_state_dir() / "bin"]
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        dirs.append(Path(local_app_data) / "Microsoft" / "WinGet" / "Links")
    return dirs


def find_ffmpeg() -> str | None:
    path = shutil.which("ffmpeg")
    if path:
        return path
    for directory in _extra_bin_dirs():
        path = _in_directory(directory, "ffmpeg")
        if path:
            return path
    try:
        import imageio_ffmpeg

        return shutil.which(imageio_ffmpeg.get_ffmpeg_exe())
    except (ImportError, OSError, RuntimeError):
        return None


def find_ffprobe() -> str | None:
    path = shutil.which("ffprobe")
    if path:
        return path
    for directory in _extra_bin_dirs():
        path = _in_directory(directory, "ffprobe")
        if path:
            return path
    return None


def find_js_runtime() -> tuple[str | None, str | None]:
    for name in ("deno", "node"):
        path = shutil.which(name)
        if path:
            return name, path
    return None, None


def _run(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, capture_output=True, text=True, errors="replace", timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _version(name, path, flag, warnings):
    if not path:
        warnings.append(f"未找到 {name}。")
        return None
    try:
        result = _run([path, flag], 5)
        lines = (result.stdout.strip() or result.stderr.strip()).splitlines()
        if result.returncode == 0 and lines:
            return lines[0]
    except (OSError, subprocess.SubprocessError):
        pass
    warnings.append(f"无法读取 {name} 版本，请检查程序能否运行。")
    return None


def check_environment(yt_dlp_bin=None, ffmpeg_bin=None) -> EnvStatus:
    yt = shutil.which(yt_dlp_bin) if yt_dlp_bin else find_yt_dlp()
    ffmpeg = shutil.which(ffmpeg_bin) if ffmpeg_bin else find_ffmpeg()
    ffprobe = find_ffprobe()
    js, js_path = find_js_runtime()
    warnings = []
    yt_version = _version("yt-dlp", yt, "--version", warnings)
    # EnvStatus 只提供这两个工具的存在性与路径，版本探测失败记入提示。
    _version("ffmpeg", ffmpeg, "-version", warnings)
    _version("ffprobe", ffprobe, "-version", warnings)
    js_version = _version(js or "JavaScript 运行时（Deno 或 Node.js）", js_path, "--version", warnings)
    return EnvStatus(
        python_version=platform.python_version(), yt_dlp_found=bool(yt),
        yt_dlp_path=yt, yt_dlp_version=yt_version,
        ffmpeg_found=bool(ffmpeg), ffmpeg_path=ffmpeg,
        ffprobe_found=bool(ffprobe), ffprobe_path=ffprobe,
        js_runtime=js, js_runtime_path=js_path, js_runtime_version=js_version,
        warnings=warnings,
    )


def upgrade_yt_dlp() -> dict:
    ok = False
    try:
        result = _run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"], 300)
        ok = result.returncode == 0
        message = "yt-dlp 升级完成。" if ok else f"yt-dlp 升级失败，pip 退出码为 {result.returncode}。"
    except subprocess.TimeoutExpired:
        message = "升级 yt-dlp 超时，请检查网络后重试。"
    except (OSError, subprocess.SubprocessError) as exc:
        message = f"运行 pip 升级 yt-dlp 失败：{exc}"
    return {"ok": ok, "message": message, "env": check_environment().to_dict()}
