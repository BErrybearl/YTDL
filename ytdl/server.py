"""本地 HTTP 服务及运行期资源。"""
from __future__ import annotations

import contextlib
import errno
import http.client
import json
import os
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import traceback
import webbrowser

from . import config, env_check
from .api_handlers import ApiHandler
from .contracts import DEFAULT_PORT, get_state_dir, utc_now_iso
from .db import Database
from .queue_manager import QueueManager

# Windows 的 WSAEADDRINUSE 可能以 10048 出现在 errno 上
_ADDR_IN_USE = {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", 10048)}


def _root(state_dir):
    return Path(state_dir).expanduser().resolve() if state_dir is not None else get_state_dir()


class AppContext:
    def __init__(self, state_dir, server, runner_factory=None):
        self.state_dir = state_dir
        self.server = server
        self.host, self.port = server.server_address[:2]
        self.stopping = threading.Event()
        self.runner_factory = runner_factory
        self._env = None
        self._env_lock = threading.Lock()
        self.db = Database(state_dir / "ytdl.db")
        try:
            self.db.init_schema()
            self.queue_manager = QueueManager(
                self.db,
                self.get_config,
                self.get_env,
                runner_factory=runner_factory,
                state_dir=self.state_dir,
            )
        except BaseException:
            self.db.close()
            raise

    def get_config(self):
        return config.load_config(self.state_dir)

    def get_env(self, refresh=False):
        with self._env_lock:
            if refresh or self._env is None:
                self._env = env_check.check_environment()
            return self._env

    def allowed_file_roots(self):
        return [Path(self.get_config().download_dir).expanduser().resolve()]


def find_running_instance(state_dir=None) -> dict | None:
    root = _root(state_dir)
    conn = None
    try:
        info = json.loads((root / "server.lock.json").read_text(encoding="utf-8"))
        port = info["port"]
        if type(port) is not int or not 1 <= port <= 65535:
            return None
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        if response.status == 200:
            health = json.loads(response.read(1 << 20))
            if (health.get("ok") is True and health.get("port") == port
                    and Path(health["state_dir"]).resolve() == root):
                return info
    except (OSError, ValueError, TypeError, KeyError, AttributeError, http.client.HTTPException):
        pass
    finally:
        if conn:
            conn.close()
    return None


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    ctx = None
    lock_contents = None

    def server_close(self):
        super().server_close()
        ctx, self.ctx = self.ctx, None
        if ctx is None:
            return
        ctx.stopping.set()
        notify_shutdown = getattr(ctx.queue_manager, "notify_shutdown", None)
        if notify_shutdown is not None:
            try:
                notify_shutdown()
            except Exception:
                traceback.print_exc(file=sys.stderr)
        try:
            ctx.queue_manager.stop()
        except Exception:
            traceback.print_exc(file=sys.stderr)
        finally:
            with contextlib.suppress(Exception):
                ctx.db.close()
            lock = Path(ctx.state_dir) / "server.lock.json"
            try:
                # 只清理仍属于本进程的锁文件，避免误删新实例的锁
                if (self.lock_contents and lock.is_file()
                        and lock.read_text(encoding="utf-8") == self.lock_contents):
                    lock.unlink(missing_ok=True)
            except OSError:
                pass


def create_server(host="127.0.0.1", port=DEFAULT_PORT, state_dir=None,
                  runner_factory=None) -> tuple[ThreadingHTTPServer, AppContext]:
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("端口必须是 0–65535 之间的整数")
    root = _root(state_dir)
    root.mkdir(parents=True, exist_ok=True)
    upper = min(port + 20, 65535)
    for candidate in range(port, upper + 1):
        try:
            server = LocalServer((host, candidate), ApiHandler)
            break
        except OSError as exc:
            if exc.errno not in _ADDR_IN_USE or candidate == upper:
                raise
    else:  # 理论上 range 为空时才会走到这里（port > 65535 已被拦截）
        raise ValueError("端口超出范围")
    try:
        ctx = AppContext(root, server, runner_factory)
        server.ctx = ctx
        ctx.queue_manager.start()
        info = dict(pid=os.getpid(), port=ctx.port, started_at=utc_now_iso())
        server.lock_contents = json.dumps(info)
        (root / "server.lock.json").write_text(server.lock_contents, encoding="utf-8")
        return server, ctx
    except BaseException:
        server.server_close()
        raise


def run_web_server(port=DEFAULT_PORT, open_browser=False, state_dir=None) -> int:
    existing = find_running_instance(state_dir)
    if existing:
        if open_browser:
            webbrowser.open(f"http://127.0.0.1:{existing['port']}/")
        return 0
    server, ctx = create_server(port=port, state_dir=state_dir)
    with server:
        try:
            if open_browser:
                webbrowser.open(f"http://127.0.0.1:{ctx.port}/")
            server.serve_forever()
        except KeyboardInterrupt:
            ctx.queue_manager.pause_all()
    return 0
