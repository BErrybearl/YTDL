"""YTDL Windows 双击启动器（无黑窗）。

优先使用 ~/.ytdl/venv/Scripts/pythonw.exe，其次 PATH 中的 pythonw，
拉起 `python -m ytdl web --open`；失败时用 tkinter 弹窗说明中文原因。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CREATE_NO_WINDOW = 0x08000000  # Windows：不弹控制台窗口
STARTUP_GRACE_SECONDS = 15     # 服务在此时长内未退出即视为启动成功
LOG_LIMIT_BYTES = 512 * 1024   # 日志超过该大小则重建，避免无限增长


def state_dir() -> Path:
    """状态目录统一走 ytdl.contracts.get_state_dir()，导入失败时按同样规则兜底。"""
    try:
        from ytdl.contracts import get_state_dir

        return get_state_dir()
    except Exception:
        raw = os.environ.get("YTDL_HOME", "").strip()
        base = Path(raw).expanduser() if raw else Path.home() / ".ytdl"
        return base.resolve()


def find_pythonw() -> str:
    """按优先级挑选无控制台的解释器。"""
    candidates: list[Path] = []
    if os.name == "nt":
        candidates.append(state_dir() / "venv" / "Scripts" / "pythonw.exe")
        found = shutil.which("pythonw.exe") or shutil.which("pythonw")
        sibling = Path(sys.executable).with_name("pythonw.exe")
    else:
        candidates.append(state_dir() / "venv" / "bin" / "python")
        found = shutil.which("python3") or shutil.which("python")
        sibling = Path(sys.executable)
    if found:
        candidates.append(Path(found))
    # 兜底：当前解释器同目录下的 pythonw.exe，避免弹出黑窗。
    candidates.append(sibling)
    candidates.append(Path(sys.executable))

    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return sys.executable


def log_path() -> Path:
    return state_dir() / "launcher.log"


def _append_log(message: str) -> None:
    """启动器自身日志写入状态目录，不污染仓库。"""
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def _rotate_log(path: Path) -> None:
    try:
        if path.is_file() and path.stat().st_size > LOG_LIMIT_BYTES:
            path.unlink()
    except OSError:
        pass


def _log_tail(path: Path, limit: int = 20) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-limit:])


def running_port() -> int | None:
    """读取运行锁并探测健康接口，已有实例时返回其端口。"""
    lock = state_dir() / "server.lock.json"
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
        port = int(data.get("port"))
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if not 1 <= port <= 65535:
        return None
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            if response.status == 200:
                return port
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return None


def open_url(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass


def show_error(title: str, message: str) -> None:
    """无控制台环境下用弹窗提示；tkinter 不可用时至少留下日志。"""
    _append_log(f"{title}：{message}")
    try:
        import tkinter as tk
        from tkinter import messagebox
    except Exception:
        return
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, message)
        root.destroy()
    except Exception:
        pass


def launch() -> int:
    port = running_port()
    if port:
        url = f"http://127.0.0.1:{port}/"
        open_url(url)
        _append_log(f"检测到已运行实例，直接打开 {url}")
        return 0

    if not (REPO_ROOT / "ytdl" / "__main__.py").is_file():
        show_error(
            "YTDL 启动失败",
            f"找不到程序主体：{REPO_ROOT / 'ytdl' / '__main__.py'}\n\n"
            "请把 ytdl-app.pyw 留在仓库根目录再双击运行。",
        )
        return 1

    pythonw = find_pythonw()
    log = log_path()
    _rotate_log(log)

    env = dict(os.environ)
    # 保证子进程能 import 到仓库内的 ytdl 包（不依赖 pip 安装）。
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + existing if existing else "")
    env.setdefault("PYTHONIOENCODING", "utf-8")

    command = [pythonw, "-m", "ytdl", "web", "--open"]
    flags = CREATE_NO_WINDOW if os.name == "nt" else 0

    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        handle = log.open("a", encoding="utf-8")
        handle.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} 启动：{' '.join(command)}\n")
        handle.flush()
        process = subprocess.Popen(
            command,
            cwd=str(REPO_ROOT),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
    except OSError as exc:
        show_error(
            "YTDL 启动失败",
            f"无法启动 Python 进程：{exc}\n\n"
            "请先运行 scripts/setup_env.ps1 配置环境，"
            f"或检查 {pythonw} 是否存在。\n日志：{log}",
        )
        return 1

    try:
        code = process.wait(timeout=STARTUP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        _append_log("服务已启动，启动器退出。")
        return 0
    finally:
        try:
            handle.close()
        except Exception:
            pass

    if code == 0:
        return 0

    tail = _log_tail(log)
    message = f"YTDL 服务异常退出（代码 {code}）。"
    if tail:
        message += f"\n\n最近日志：\n{tail}"
    message += f"\n\n完整日志：{log}"
    show_error("YTDL 启动失败", message)
    return 1


def main() -> int:
    try:
        return launch()
    except Exception as exc:  # 兜底：任何异常都要给出中文提示，不留黑窗静默失败
        show_error("YTDL 启动失败", f"未预期的错误：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
