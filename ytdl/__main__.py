"""YTDL 命令行入口。

用法：
    python -m ytdl web [--port 8766] [--open]   启动 WebUI 服务
    python -m ytdl app [--port 8766]            启动 WebUI 并自动打开浏览器
    python -m ytdl doctor                       打印环境体检报告
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import sys
import unicodedata
import webbrowser

from ytdl.contracts import APP_VERSION, DEFAULT_PORT, EnvStatus, get_state_dir

MIN_PORT = 1
MAX_PORT = 65535

# 终端着色用的 ANSI 转义；不支持时自动降级为纯文本。
_ANSI = {
    "green": "\033[32m",
    "yellow": "\033[33m",
    "red": "\033[31m",
    "cyan": "\033[36m",
    "dim": "\033[2m",
    "reset": "\033[0m",
}


class _Painter:
    """极简着色器：只在终端支持时插入 ANSI 转义。"""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def paint(self, text: str, color: str) -> str:
        if not self.enabled:
            return text
        return f"{_ANSI[color]}{text}{_ANSI['reset']}"


def _configure_stdio() -> None:
    """统一使用 UTF-8 输出，避免中文与空格路径在控制台乱码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _enable_windows_ansi() -> bool:
    """在 Windows 控制台打开虚拟终端处理，失败则不着色。"""
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        enable_vt = 0x0004  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable_vt))
    except Exception:
        return False


def _color_enabled() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    if os.name == "nt":
        return _enable_windows_ansi()
    return True


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("端口必须是整数") from None
    if not MIN_PORT <= port <= MAX_PORT:
        raise argparse.ArgumentTypeError(f"端口需在 {MIN_PORT}-{MAX_PORT} 之间")
    return port


# ----------------------------------------------------------------- 排版小工具

def _display_width(text: str) -> int:
    """计算终端显示宽度：中文等全角字符占 2 列。"""
    width = 0
    for char in text:
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def _pad(text: str, width: int) -> str:
    """按显示宽度右侧补空格，让中英文混排的列对齐。"""
    return text + " " * max(0, width - _display_width(text))


# ----------------------------------------------------------------- 环境体检

def _fallback_env_status() -> EnvStatus:
    """env_check 模块不可用时的简化体检：只检查可执行文件是否存在。"""
    def first_on_path(names: tuple[str, ...]) -> str | None:
        for name in names:
            found = shutil.which(name)
            if found:
                return found
        return None

    ffmpeg = first_on_path(("ffmpeg", "ffmpeg.exe"))
    ffprobe = first_on_path(("ffprobe", "ffprobe.exe"))
    js_runtime = None
    js_path = None
    for name in ("deno", "node"):
        found = shutil.which(name)
        if found:
            js_runtime, js_path = name, found
            break
    yt_dlp = first_on_path(("yt-dlp", "yt-dlp.exe", "yt_dlp"))
    if not yt_dlp:
        try:
            yt_dlp = "python -m yt_dlp" if importlib.util.find_spec("yt_dlp") else None
        except (ImportError, ValueError):
            yt_dlp = None

    return EnvStatus(
        python_version=sys.version.split()[0],
        yt_dlp_found=bool(yt_dlp),
        yt_dlp_path=yt_dlp,
        ffmpeg_found=bool(ffmpeg),
        ffmpeg_path=ffmpeg,
        ffprobe_found=bool(ffprobe),
        ffprobe_path=ffprobe,
        js_runtime=js_runtime,
        js_runtime_path=js_path,
        # 简化体检的说明由 doctor 末尾统一输出，不写进 warnings 以免重复。
    )


def _load_env_status() -> tuple[EnvStatus, bool]:
    """返回 (EnvStatus, 是否为简化体检)。任何导入/运行异常都不应中断 doctor。"""
    try:
        from ytdl.env_check import check_environment

        return check_environment(), False
    except Exception:
        return _fallback_env_status(), True


def _mark(ok: bool, paint: _Painter) -> str:
    return paint.paint("[OK]", "green") if ok else paint.paint("[缺失]", "red")


def _opt_mark(exists: bool, paint: _Painter) -> str:
    return paint.paint("[有]", "green") if exists else paint.paint("[--]", "dim")


def _join(*parts: str | None) -> str:
    return "  ".join(part for part in parts if part)


def _writable(path) -> bool:
    """状态目录可写性检查：创建一个临时文件后立刻删除。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def cmd_doctor(args: argparse.Namespace) -> int:
    _configure_stdio()
    paint = _Painter(_color_enabled())
    env, simplified = _load_env_status()
    state_dir = get_state_dir()
    label_width = 12

    print(paint.paint(f"YTDL 环境体检（v{APP_VERSION}）", "cyan"))
    print(f"Python    {env.python_version}")
    print(f"状态目录  {state_dir}")
    print("-" * 64)

    rows = (
        ("yt-dlp", env.yt_dlp_found, _join(env.yt_dlp_version, env.yt_dlp_path) or "未找到"),
        ("ffmpeg", env.ffmpeg_found, env.ffmpeg_path or "未找到（合并与转码必需）"),
        ("ffprobe", env.ffprobe_found, env.ffprobe_path or "未找到（时长与信息探测）"),
    )
    for label, ok, detail in rows:
        print(f"{_mark(ok, paint)} {_pad(label, label_width)}{detail}")

    js_ok = bool(env.js_runtime)
    js_detail = _join(env.js_runtime_version, env.js_runtime_path) if js_ok else "未找到 deno / node"
    print(f"{_mark(js_ok, paint)} {_pad('JS 运行时', label_width)}{js_detail}")
    print("-" * 64)

    # 状态目录中的关键文件（尚未生成的属于正常情况，首次启动后出现）
    for name, label in (
        ("config.toml", "配置文件"),
        ("ytdl.db", "状态库"),
        ("cookies.txt", "Cookie 文件"),
        ("server.lock.json", "运行锁"),
    ):
        path = state_dir / name
        exists = path.exists()
        print(f"{_opt_mark(exists, paint)} {_pad(label, label_width)}{path if exists else '尚未生成'}")

    writable = _writable(state_dir)
    print(f"{_opt_mark(writable, paint)} {_pad('目录可写', label_width)}{'正常' if writable else '不可写，请检查权限'}")
    print("-" * 64)

    suggestions: list[str] = []
    if not env.yt_dlp_found:
        suggestions.append("未找到 yt-dlp：运行 scripts/setup_env.ps1，或在 WebUI 设置页一键升级。")
    if not env.ffmpeg_found:
        suggestions.append("未找到 ffmpeg：安装 imageio-ffmpeg（setup_env.ps1 已包含），或把 ffmpeg 加入 PATH。")
    if not env.ffprobe_found:
        suggestions.append("未找到 ffprobe：通常随 ffmpeg 一起安装，部分格式的时长探测会受影响。")
    if not js_ok:
        suggestions.append("未找到 JS 运行时：2026 年起 YouTube 需要 deno 或 node 解 nsig，建议安装 deno。")
    if not writable:
        suggestions.append(f"状态目录不可写：{state_dir}，请换目录或用 YTDL_HOME 指定。")
    for warning in env.warnings:
        suggestions.append(f"提示：{warning}")

    if suggestions:
        print(paint.paint("建议", "yellow"))
        for line in suggestions:
            print(f"  - {line}")
        print("-" * 64)

    ok = env.yt_dlp_found and env.ffmpeg_found and writable
    if ok:
        print(paint.paint("体检通过，可以启动：python -m ytdl app", "green"))
    else:
        print(paint.paint("体检未通过：请先补齐上面标记 [缺失] 的依赖。", "red"))
    if simplified:
        print(paint.paint("（本次为简化体检：ytdl.env_check 尚未就绪）", "dim"))
    return 0 if ok else 1


# ----------------------------------------------------------------- WebUI 启动

def cmd_web(args: argparse.Namespace) -> int:
    _configure_stdio()
    try:
        from ytdl.server import find_running_instance, run_web_server
    except Exception as exc:
        print(f"无法加载 WebUI 服务模块：{exc}", file=sys.stderr)
        print("请在仓库根目录运行，或先执行 scripts/setup_env.ps1 安装依赖。", file=sys.stderr)
        return 2

    # 已有实例：直接打开，避免端口冲突和两个进程抢同一个状态库。
    try:
        running = find_running_instance()
    except Exception:
        running = None

    if running:
        port = int(running.get("port") or args.port)
        url = f"http://127.0.0.1:{port}/"
        print(f"YTDL 已在运行：{url}")
        if args.open:
            _open_browser(url)
        return 0

    try:
        return int(run_web_server(port=args.port, open_browser=args.open))
    except KeyboardInterrupt:
        print("\n已停止 YTDL。")
        return 0
    except OSError as exc:
        print(f"启动失败：端口 {args.port} 可能已被占用（{exc}）", file=sys.stderr)
        print(f"可换一个端口：python -m ytdl web --port {args.port + 1}", file=sys.stderr)
        return 3


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception as exc:
        print(f"打开浏览器失败：{exc}（请手动访问 {url}）", file=sys.stderr)


# ----------------------------------------------------------------- 参数解析

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ytdl",
        description="YTDL — 基于 yt-dlp 的本地 YouTube 视频与音频下载 WebUI",
    )
    parser.add_argument("--version", action="version", version=f"YTDL {APP_VERSION}")
    sub = parser.add_subparsers(dest="command")

    web = sub.add_parser("web", help="启动 WebUI 服务")
    web.add_argument("--port", type=_port, default=DEFAULT_PORT, help=f"监听端口（默认 {DEFAULT_PORT}）")
    web.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    web.set_defaults(func=cmd_web)

    app = sub.add_parser("app", help="启动 WebUI 并自动打开浏览器（等价于 web --open）")
    app.add_argument("--port", type=_port, default=DEFAULT_PORT, help=f"监听端口（默认 {DEFAULT_PORT}）")
    # app 默认就打开浏览器，保留 --open 仅为兼容误加的参数。
    app.add_argument("--open", action="store_true", default=True, help=argparse.SUPPRESS)
    app.set_defaults(func=cmd_web)

    doctor = sub.add_parser("doctor", help="打印环境体检报告")
    doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["web"]
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
