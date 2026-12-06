"""YTDL REST / SSE 请求处理。

路由、响应结构与事件格式严格遵循 DESIGN.md 第 3、4 节。
本模块只负责 HTTP 协议层：参数校验、调用核心模块、序列化结果。
"""

from __future__ import annotations

import inspect
import json
import mimetypes
import queue
import re
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import config, env_check, file_ops, parser, presets
from .cmd_builder import build_media_key
from .contracts import (
    APP_VERSION,
    MAX_CONCURRENCY,
    MIN_CONCURRENCY,
    AppConfig,
    CookieMode,
    DownloadOptions,
    TaskStatus,
    utc_now_iso,
)

if TYPE_CHECKING:  # 仅用于类型标注，避免与 server 模块循环导入
    from .server import AppContext

# 前端零构建资源目录（可能与前端分片并行开发，缺失时返回 404）
STATIC_DIR = Path(__file__).resolve().parent / "static"

MAX_BODY_BYTES = 4 * 1024 * 1024  # JSON 请求体上限
STREAM_CHUNK = 64 * 1024          # 预览流分块大小
SSE_HEARTBEAT_SECONDS = 15
SSE_STOP_CHECK_SECONDS = 0.25

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

_TASK_ACTION_RE = re.compile(r"^/api/tasks/([^/]+)/(pause|resume|cancel|retry)$")
_TASK_ID_RE = re.compile(r"^/api/tasks/([^/]+)$")
_TASK_LOGS_RE = re.compile(r"^/api/tasks/([^/]+)/logs$")
_PRESET_ID_RE = re.compile(r"^/api/presets/([^/]+)$")
_HISTORY_ID_RE = re.compile(r"^/api/history/([^/]+)$")
_FILE_OPEN_RE = re.compile(r"^/api/files/([^/]+)/open$")
_FILE_PREVIEW_RE = re.compile(r"^/api/files/([^/]+)/preview$")

_VALID_TASK_STATUS = {item.value for item in TaskStatus}
_VALID_COOKIE_MODES = {item.value for item in CookieMode}
_VALID_THEMES = {"system", "light", "dark"}


class ApiError(Exception):
    """携带 HTTP 状态码的业务错误。"""

    def __init__(self, status: int, message: str, code: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


def _guess_content_type(path: Path) -> str:
    """按扩展名推断 MIME，文本类统一补 UTF-8。"""
    ctype, _ = mimetypes.guess_type(str(path))
    if not ctype:
        ctype = "application/octet-stream"
    if ctype.startswith("text/") or ctype in (
        "application/javascript",
        "application/json",
        "image/svg+xml",
    ):
        ctype += "; charset=utf-8"
    return ctype


def _cookies_file(ctx: "AppContext") -> Path:
    """返回当前状态目录下的 cookies.txt 路径。"""
    return Path(ctx.state_dir) / "cookies.txt"


def _query_int(
    query: dict[str, list[str]],
    key: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    """读取并夹紧整数查询参数。"""
    raw = (query.get(key) or [""])[0].strip()
    if raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(400, f"查询参数 {key} 必须是整数", "BAD_REQUEST") from None
    return max(minimum, min(maximum, value))


def _query_flag(query: dict[str, list[str]], key: str) -> bool:
    """读取布尔查询参数（1/true/yes 视为真）。"""
    raw = (query.get(key) or [""])[0].strip().lower()
    return raw in {"1", "true", "yes", "on"}


class ApiHandler(BaseHTTPRequestHandler):
    """处理全部 API 请求；运行期资源从 server.ctx 获取。"""

    protocol_version = "HTTP/1.1"
    server_version = f"YTDL/{APP_VERSION}"

    # 本地服务不需要逐请求写访问日志，错误另行输出
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    # ------------------------------------------------------------ 方法入口

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        try:
            self._validate_request_headers()
        except ApiError as exc:
            # 请求体尚未读出，关闭连接以免将其当作下一条请求。
            self.close_connection = True
            self._safe_error(exc.status, exc.message, exc.code)
            return False
        return True

    def do_GET(self) -> None:
        self._dispatch(self._handle_get)

    def do_POST(self) -> None:
        self._dispatch(self._handle_post)

    def do_PUT(self) -> None:
        self._dispatch(self._handle_put)

    def do_DELETE(self) -> None:
        self._dispatch(self._handle_delete)

    def _dispatch(self, handler) -> None:
        try:
            handler()
        except ApiError as exc:
            self._safe_error(exc.status, exc.message, exc.code)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self._safe_error(500, "服务器内部错误", "INTERNAL_ERROR")

    # ------------------------------------------------------------ 通用工具

    def _validate_request_headers(self) -> None:
        authorities = {f"{host}:{self.server.server_port}" for host in _LOOPBACK_HOSTS}
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0].lower() not in _LOOPBACK_HOSTS | authorities:
            raise ApiError(403, "Host 必须指向本地服务", "HOST_NOT_ALLOWED")

        if self.command not in _WRITE_METHODS:
            return
        fetch_sites = self.headers.get_all("Sec-Fetch-Site", [])
        if any(site.strip().lower() == "cross-site" for site in fetch_sites):
            raise ApiError(403, "不允许跨站操作", "ORIGIN_NOT_ALLOWED")
        origins = self.headers.get_all("Origin", [])
        allowed_origins = {f"http://{authority}" for authority in authorities}
        if origins and (len(origins) != 1 or origins[0] not in allowed_origins):
            raise ApiError(403, "不允许跨站操作", "ORIGIN_NOT_ALLOWED")
        if "Transfer-Encoding" in self.headers:
            raise ApiError(400, "仅支持 Content-Length 请求体", "BAD_REQUEST")

    def _context(self) -> "AppContext":
        ctx = getattr(self.server, "ctx", None)
        if ctx is None:
            raise ApiError(503, "服务尚未就绪", "NOT_READY")
        return ctx

    def _route(self) -> tuple[str, dict[str, list[str]]]:
        """拆分并解码请求路径与查询参数。"""
        parsed = urlsplit(self.path)
        path = unquote(parsed.path) or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/") or "/"
        return path, parse_qs(parsed.query)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_error(self, status: int, message: str, code: str) -> None:
        self._send_json(status, {"error": message, "code": code})

    def _safe_error(self, status: int, message: str, code: str) -> None:
        """客户端断开时再报错会二次抛异常，这里吞掉。"""
        try:
            self._send_error(status, message, code)
        except OSError:
            self.close_connection = True

    def _read_json_body(self) -> dict[str, Any]:
        """读取 JSON 对象请求体；无请求体时返回空字典。"""
        raw = self._read_body(require_json=True)
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "请求体不是合法 JSON", "INVALID_JSON") from None
        if not isinstance(data, dict):
            raise ApiError(400, "请求体必须是 JSON 对象", "INVALID_JSON")
        return data

    def _read_body(self, *, require_json: bool = False) -> bytes:
        """按 Content-Length 读取原始请求体，并限制最大体积。"""
        raw_length = self.headers.get("Content-Length", "").strip()
        if raw_length == "":
            return b""
        try:
            length = int(raw_length)
        except ValueError:
            raise ApiError(400, "Content-Length 非法", "BAD_REQUEST") from None
        if length < 0:
            raise ApiError(400, "Content-Length 非法", "BAD_REQUEST")
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise ApiError(413, "请求体过大", "PAYLOAD_TOO_LARGE")
        if length and require_json:
            content_types = self.headers.get_all("Content-Type", [])
            if (len(content_types) != 1
                    or content_types[0].split(";", 1)[0].strip().lower() != "application/json"):
                self.close_connection = True
                raise ApiError(415, "请求体必须使用 application/json", "UNSUPPORTED_MEDIA_TYPE")
        return self.rfile.read(length) if length else b""

    def _drain_body(self) -> None:
        """丢弃未使用的请求体，避免污染 keep-alive 的下一个请求。"""
        try:
            self._read_body()
        except ApiError:
            self.close_connection = True

    def _stream_file(
        self,
        target: Path,
        content_type: str,
        cache_control: str | None = None,
        disposition: str | None = None,
    ) -> None:
        """输出文件内容，支持单段 Range 的 206 响应。"""
        try:
            size = target.stat().st_size
        except OSError:
            raise ApiError(404, "文件不存在", "FILE_NOT_FOUND") from None

        start, end, status = 0, size - 1, 200
        range_header = self.headers.get("Range")
        if range_header is not None:
            try:
                parsed = file_ops.parse_range_header(range_header, size)
            except ValueError:
                parsed = None
            if parsed is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.close_connection = True
                return
            start, end = parsed
            status = 206

        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()

        if length == 0:
            return
        try:
            with target.open("rb") as stream:
                stream.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = stream.read(min(STREAM_CHUNK, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            # 浏览器中断预览属于正常现象，停止写出即可
            self.close_connection = True

    # ------------------------------------------------------------ GET

    def _handle_get(self) -> None:
        path, query = self._route()
        ctx = self._context()

        if path == "/":
            self._serve_static("index.html")
        elif path == "/index.html":
            self._serve_static("index.html")
        elif path == "/favicon.ico":
            self._serve_static("favicon.ico")
        elif path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
        elif path == "/api/health":
            self._handle_health(ctx)
        elif path == "/api/tasks":
            self._handle_list_tasks(ctx, query)
        elif _TASK_LOGS_RE.match(path):
            task_id = unquote(_TASK_LOGS_RE.match(path).group(1))
            self._handle_task_logs(ctx, task_id, query)
        elif path == "/api/presets":
            self._handle_list_presets(ctx)
        elif path == "/api/history":
            self._handle_list_history(ctx, query)
        elif _FILE_PREVIEW_RE.match(path):
            history_id = unquote(_FILE_PREVIEW_RE.match(path).group(1))
            self._handle_preview(ctx, history_id)
        elif path == "/api/settings":
            self._handle_get_settings(ctx)
        elif path == "/api/events":
            self._handle_events(ctx)
        else:
            raise ApiError(404, "接口不存在", "NOT_FOUND")

    def _serve_static(self, relative: str) -> None:
        """从 ytdl/static 提供前端资源，阻止目录穿越。"""
        relative = relative.replace("\\", "/").lstrip("/")
        if relative == "":
            relative = "index.html"
        root = STATIC_DIR.resolve()
        target = (root / relative).resolve()
        if target != root and root not in target.parents:
            raise ApiError(404, "资源不存在", "NOT_FOUND")
        if target.is_dir():
            target = (target / "index.html").resolve()
            if root not in target.parents:
                raise ApiError(404, "资源不存在", "NOT_FOUND")
        if not target.is_file():
            raise ApiError(404, "资源不存在", "NOT_FOUND")
        self._stream_file(target, _guess_content_type(target), cache_control="no-cache")

    def _handle_health(self, ctx: "AppContext") -> None:
        env = ctx.get_env()
        self._send_json(200, {
            "ok": True,
            "version": APP_VERSION,
            "port": ctx.port,
            "state_dir": str(ctx.state_dir),
            "env": env.to_dict(),
            "queue": ctx.queue_manager.get_summary(),
        })

    def _handle_list_tasks(
        self, ctx: "AppContext", query: dict[str, list[str]]
    ) -> None:
        status = (query.get("status") or [""])[0].strip()
        if status in {"", "all"}:
            status_value: str | None = None
        elif status in _VALID_TASK_STATUS:
            status_value = status
        else:
            raise ApiError(400, f"未知任务状态：{status}", "BAD_REQUEST")
        limit = _query_int(query, "limit", 200, 1, 1000)
        tasks = ctx.db.list_tasks(status=status_value, limit=limit)
        self._send_json(200, {
            "tasks": [task.to_dict() for task in tasks],
            "summary": ctx.queue_manager.get_summary(),
        })

    def _handle_task_logs(
        self, ctx: "AppContext", task_id: str, query: dict[str, list[str]]
    ) -> None:
        limit = _query_int(query, "limit", 300, 1, 2000)
        lines = ctx.queue_manager.get_logs(task_id, limit=limit)
        self._send_json(200, {"task_id": task_id, "lines": list(lines)})

    def _handle_list_presets(self, ctx: "AppContext") -> None:
        items = presets.get_all_presets(ctx.db)
        self._send_json(200, {"presets": [item.to_dict() for item in items]})

    def _handle_list_history(
        self, ctx: "AppContext", query: dict[str, list[str]]
    ) -> None:
        search = (query.get("q") or [""])[0].strip()
        media_type = (query.get("media_type") or [""])[0].strip()
        if media_type not in {"", "video", "audio"}:
            raise ApiError(400, f"未知媒体类型：{media_type}", "BAD_REQUEST")
        limit = _query_int(query, "limit", 100, 1, 500)
        offset = _query_int(query, "offset", 0, 0, 10_000_000)
        items, total = ctx.db.list_history(
            query=search, media_type=media_type, limit=limit, offset=offset
        )
        self._send_json(200, {
            "items": [item.to_dict() for item in items],
            "total": total,
        })

    def _handle_preview(self, ctx: "AppContext", history_id: str) -> None:
        record = ctx.db.get_history(history_id)
        if record is None:
            raise ApiError(404, "历史记录不存在", "HISTORY_NOT_FOUND")
        if not record.file_path:
            raise ApiError(404, "文件不存在", "FILE_NOT_FOUND")
        target = Path(record.file_path).expanduser()
        try:
            target = target.resolve()
        except OSError:
            raise ApiError(404, "文件不存在", "FILE_NOT_FOUND") from None
        if not file_ops.is_path_allowed(target, ctx.allowed_file_roots()):
            raise ApiError(403, "文件不在允许的下载目录内", "FILE_NOT_ALLOWED")
        if not target.is_file():
            raise ApiError(404, "文件不存在", "FILE_NOT_FOUND")

        content_type = _guess_content_type(target)
        if content_type == "application/octet-stream":
            content_type = "audio/mpeg" if record.media_type == "audio" else "video/mp4"
        # RFC 5987 形式兼容中文文件名
        filename = quote(target.name, safe="")
        disposition = f"inline; filename*=UTF-8''{filename}"
        self._stream_file(
            target,
            content_type,
            cache_control="no-store",
            disposition=disposition,
        )

    def _handle_get_settings(self, ctx: "AppContext") -> None:
        cfg = ctx.get_config()
        self._send_json(200, {
            "config": cfg.to_dict(),
            "cookies_file_exists": _cookies_file(ctx).is_file(),
        })

    def _handle_events(self, ctx: "AppContext") -> None:
        """SSE：首帧 snapshot，之后增量事件，15 秒心跳。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        # 先订阅再取快照，避免快照与增量之间丢事件
        events = ctx.queue_manager.subscribe_events()
        try:
            if ctx.stopping.is_set():
                return
            tasks = ctx.db.list_tasks(limit=500)
            summary = ctx.queue_manager.get_summary()
            snapshot = {
                "tasks": [task.to_dict() for task in tasks],
                "summary": summary,
                "paused_all": bool(summary.get("paused_all", False)),
            }
            self._sse_write("snapshot", {
                "type": "snapshot",
                "payload": snapshot,
                "ts": utc_now_iso(),
            })
            last_sent = time.monotonic()
            while not ctx.stopping.is_set():
                try:
                    event = events.get(timeout=SSE_STOP_CHECK_SECONDS)
                except queue.Empty:
                    if ctx.stopping.is_set():
                        break
                    if time.monotonic() - last_sent >= SSE_HEARTBEAT_SECONDS:
                        self._sse_write("heartbeat", {
                            "type": "heartbeat",
                            "payload": {},
                            "ts": utc_now_iso(),
                        })
                        last_sent = time.monotonic()
                    continue
                if event == "shutdown" or ctx.stopping.is_set():
                    break
                if isinstance(event, dict):
                    event_type = str(event.get("type") or "message")
                else:
                    event_type = event.type
                if event_type == "shutdown":
                    break
                event_payload = event if isinstance(event, dict) else event.to_dict()
                self._sse_write(event_type, event_payload)
                last_sent = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True
        finally:
            ctx.queue_manager.unsubscribe_events(events)
            self.close_connection = True

    def _sse_write(self, event_type: str, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        frame = f"event: {event_type}\ndata: {body}\n\n".encode("utf-8")
        self.wfile.write(frame)
        self.wfile.flush()

    # ------------------------------------------------------------ POST

    def _handle_post(self) -> None:
        path, _query = self._route()
        ctx = self._context()
        body = self._read_json_body()

        if path == "/api/env/upgrade":
            self._handle_env_upgrade(ctx)
        elif path == "/api/parse":
            self._handle_parse(ctx, body)
        elif path == "/api/tasks":
            self._handle_create_tasks(ctx, body)
        elif _TASK_ACTION_RE.match(path):
            match = _TASK_ACTION_RE.match(path)
            self._handle_task_action(ctx, unquote(match.group(1)), match.group(2))
        elif path == "/api/queue/pause-all":
            ctx.queue_manager.pause_all()
            self._send_json(200, {
                "ok": True,
                "summary": ctx.queue_manager.get_summary(),
            })
        elif path == "/api/queue/resume-all":
            ctx.queue_manager.resume_all()
            self._send_json(200, {
                "ok": True,
                "summary": ctx.queue_manager.get_summary(),
            })
        elif path == "/api/queue/clear-finished":
            # 兼容尚未合并队列管理方法的独立分片。
            if hasattr(ctx.queue_manager, "clear_finished_tasks"):
                removed = ctx.queue_manager.clear_finished_tasks()
            else:
                removed = ctx.db.clear_finished_tasks()
            self._send_json(200, {"ok": True, "removed": int(removed)})
        elif path == "/api/queue/concurrency":
            self._handle_concurrency(ctx, body)
        elif path == "/api/presets":
            self._handle_save_preset(ctx, body)
        elif path == "/api/templates/preview":
            self._handle_template_preview(ctx, body)
        elif _FILE_OPEN_RE.match(path):
            match = _FILE_OPEN_RE.match(path)
            self._handle_open_file(ctx, unquote(match.group(1)))
        elif path == "/api/cookies/upload":
            self._handle_cookies_upload(ctx, body)
        elif path == "/api/shutdown":
            self._handle_shutdown(ctx)
        else:
            raise ApiError(404, "接口不存在", "NOT_FOUND")

    def _handle_env_upgrade(self, ctx: "AppContext") -> None:
        try:
            result = env_check.upgrade_yt_dlp()
        except Exception as exc:
            raise ApiError(500, f"升级失败：{exc}", "UPGRADE_FAILED") from None
        if not isinstance(result, dict):
            result = {"ok": bool(result), "message": str(result)}
        ok = bool(result.get("ok", False))
        message = str(result.get("message") or ("升级成功" if ok else "升级失败"))
        env = ctx.get_env(refresh=True)
        self._send_json(200, {"ok": ok, "message": message, "env": env.to_dict()})

    def _handle_parse(self, ctx: "AppContext", body: dict[str, Any]) -> None:
        raw_urls: list[str] = []
        if isinstance(body.get("urls"), list):
            for entry in body["urls"]:
                if isinstance(entry, str):
                    raw_urls.extend(parser.split_batch_urls(entry))
                else:
                    raise ApiError(400, "urls 必须是字符串数组", "BAD_REQUEST")
        elif isinstance(body.get("url"), str):
            raw_urls.extend(parser.split_batch_urls(body["url"]))
        elif isinstance(body.get("text"), str):
            raw_urls.extend(parser.split_batch_urls(body["text"]))
        else:
            raise ApiError(400, "缺少 url 或 urls 参数", "BAD_REQUEST")

        # 去重并保持用户输入顺序
        raw_urls = list(dict.fromkeys(item for item in raw_urls if item.strip()))
        if not raw_urls:
            raise ApiError(400, "没有可解析的 URL", "BAD_REQUEST")

        cfg = ctx.get_config()
        env = ctx.get_env()
        parse_options: dict[str, Any] = {"env": env}
        if "state_dir" in inspect.signature(parser.parse_url).parameters:
            parse_options["state_dir"] = ctx.state_dir
        items: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for raw in raw_urls:
            normalized = raw
            try:
                normalized = parser.normalize_url(raw)
                media = parser.parse_url(normalized, cfg, **parse_options)
                items.append(media.to_dict())
            except Exception as exc:  # 单个失败不影响批量其余项
                message = str(exc).strip() or exc.__class__.__name__
                errors.append({"url": raw, "message": message})
        self._send_json(200, {"items": items, "errors": errors})

    def _handle_create_tasks(self, ctx: "AppContext", body: dict[str, Any]) -> None:
        items = body.get("items")
        if not isinstance(items, list) or not items:
            raise ApiError(400, "items 必须是非空数组", "BAD_REQUEST")

        cfg = ctx.get_config()
        queue_items: list[dict[str, Any]] = []
        duplicates: list[dict[str, Any]] = []

        for index, raw in enumerate(items):
            if not isinstance(raw, dict):
                raise ApiError(400, f"第 {index + 1} 项格式错误", "BAD_REQUEST")
            raw_url = str(raw.get("url") or "").strip()
            if not raw_url:
                raise ApiError(400, f"第 {index + 1} 项缺少 url", "BAD_REQUEST")
            try:
                url = parser.normalize_url(raw_url)
            except ValueError as exc:
                raise ApiError(
                    400, f"第 {index + 1} 项 URL 无效：{exc}", "INVALID_URL"
                ) from None

            raw_options = raw.get("options")
            if raw_options is not None and not isinstance(raw_options, dict):
                raise ApiError(400, "options 必须是 JSON 对象", "BAD_REQUEST")
            options = DownloadOptions.from_dict(raw_options)
            if options.output_template not in (None, ""):
                valid, message = presets.validate_output_template(options.output_template)
                if not valid:
                    raise ApiError(400, message, "INVALID_OUTPUT_TEMPLATE")
            if options.output_dir not in (None, ""):
                try:
                    output_dir = Path(options.output_dir).expanduser().resolve(strict=True)
                    root = Path(cfg.download_dir).expanduser().resolve()
                    allowed = output_dir.is_dir() and (
                        output_dir == root or file_ops.is_path_allowed(output_dir, [root])
                    )
                except (OSError, RuntimeError, TypeError, ValueError):
                    allowed = False
                if not allowed:
                    raise ApiError(
                        400, "输出目录必须是下载目录或其下已存在的目录", "INVALID_OUTPUT_DIR"
                    )
                options.output_dir = str(output_dir)
            if not isinstance(options.extra_args, str):
                raise ApiError(400, "extra_args 必须是字符串", "INVALID_OPTIONS")
            try:
                media_key = build_media_key(options)
            except ValueError as exc:
                raise ApiError(400, str(exc), "INVALID_OPTIONS") from None
            extractor = str(raw.get("extractor") or "youtube")
            video_id = str(raw.get("video_id") or "")
            allow_duplicate = bool(raw.get("allow_duplicate", False))

            # 只有拿到 video_id 才能可靠判重，避免误伤不同视频
            if cfg.auto_dedup and not allow_duplicate and video_id:
                existing = ctx.db.find_duplicate(extractor, video_id, media_key)
                if existing is not None:
                    duplicates.append({
                        "url": url,
                        "existing": existing.to_dict(),
                    })
                    continue

            duration = raw.get("duration")
            if isinstance(duration, bool) or not isinstance(duration, int):
                duration = None

            queue_items.append({
                "url": url,
                "title": str(raw.get("title") or ""),
                "thumbnail": str(raw.get("thumbnail") or ""),
                "extractor": extractor,
                "video_id": video_id,
                "duration": duration,
                "options": options.to_dict(),
                "media_key": media_key,
                # 判重已在本层完成，避免队列层再次跳过
                "allow_duplicate": True,
            })

        created = []
        if queue_items:
            try:
                enqueue_res = ctx.queue_manager.enqueue(queue_items)
                if isinstance(enqueue_res, dict):
                    created = list(enqueue_res.get("created", []))
                    duplicates.extend(enqueue_res.get("duplicates", []))
                else:
                    created = list(enqueue_res)
            except ValueError as exc:
                raise ApiError(400, str(exc) or "入队失败", "ENQUEUE_FAILED") from None
        self._send_json(200, {
            "created": [task.to_dict() for task in created],
            "duplicates": duplicates,
        })

    def _handle_task_action(
        self, ctx: "AppContext", task_id: str, action: str
    ) -> None:
        task = ctx.db.get_task(task_id)
        if task is None:
            raise ApiError(404, "任务不存在", "TASK_NOT_FOUND")
        method = getattr(ctx.queue_manager, f"{action}_task")
        changed = bool(method(task_id))
        latest = ctx.db.get_task(task_id) or task
        self._send_json(200, {"ok": changed, "task": latest.to_dict()})

    def _handle_concurrency(
        self, ctx: "AppContext", body: dict[str, Any]
    ) -> None:
        try:
            value = int(body.get("concurrency"))
        except (TypeError, ValueError):
            raise ApiError(400, "concurrency 必须是整数", "BAD_REQUEST") from None
        if not MIN_CONCURRENCY <= value <= MAX_CONCURRENCY:
            raise ApiError(
                400,
                f"并发数必须在 {MIN_CONCURRENCY}–{MAX_CONCURRENCY} 之间",
                "BAD_CONCURRENCY",
            )
        actual = int(ctx.queue_manager.set_concurrency(value))
        self._send_json(200, {"ok": True, "concurrency": actual})

    def _handle_save_preset(
        self, ctx: "AppContext", body: dict[str, Any]
    ) -> None:
        payload = body.get("preset") if isinstance(body.get("preset"), dict) else body
        try:
            preset = presets.save_custom_preset(ctx.db, payload)
        except (ValueError, TypeError, KeyError) as exc:
            raise ApiError(400, str(exc) or "预设格式错误", "INVALID_PRESET") from None
        self._send_json(200, {"preset": preset.to_dict()})

    def _handle_template_preview(
        self, ctx: "AppContext", body: dict[str, Any]
    ) -> None:
        template = body.get("template")
        if not isinstance(template, str) or not template.strip():
            template = ctx.get_config().output_template
        valid, message = presets.validate_output_template(template)
        preview = presets.preview_filename(template) if valid else ""
        self._send_json(200, {
            "valid": bool(valid),
            "message": str(message),
            "preview": preview,
        })

    def _handle_open_file(self, ctx: "AppContext", history_id: str) -> None:
        record = ctx.db.get_history(history_id)
        if record is None:
            raise ApiError(404, "历史记录不存在", "HISTORY_NOT_FOUND")
        if not record.file_path:
            raise ApiError(404, "文件不存在", "FILE_NOT_FOUND")
        target = Path(record.file_path).expanduser()
        if not file_ops.is_path_allowed(target, ctx.allowed_file_roots()):
            raise ApiError(403, "文件不在允许的下载目录内", "FILE_NOT_ALLOWED")
        ok, message = file_ops.open_in_explorer(target)
        self._send_json(200, {"ok": bool(ok), "message": str(message)})

    def _handle_cookies_upload(
        self, ctx: "AppContext", body: dict[str, Any]
    ) -> None:
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ApiError(400, "cookies 内容为空", "BAD_REQUEST")
        if len(content.encode("utf-8")) > MAX_BODY_BYTES:
            raise ApiError(413, "cookies 文件过大", "PAYLOAD_TOO_LARGE")
        target = _cookies_file(ctx)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        # 先写临时文件再替换，避免中断留下半截 cookies
        temp.write_text(content, encoding="utf-8")
        temp.replace(target)
        self._send_json(200, {"ok": True})

    def _handle_shutdown(self, ctx: "AppContext") -> None:
        try:
            ctx.queue_manager.pause_all()
        except Exception:
            traceback.print_exc(file=sys.stderr)
        self._send_json(200, {"ok": True})
        ctx.stopping.set()

        def _stop_server() -> None:
            # 留一点时间把响应写完，再由独立线程停止 serve_forever
            time.sleep(0.2)
            try:
                self.server.shutdown()
            except Exception:
                pass

        threading.Thread(
            target=_stop_server, name="ytdl-shutdown", daemon=True
        ).start()

    # ------------------------------------------------------------ PUT

    def _handle_put(self) -> None:
        path, _query = self._route()
        ctx = self._context()
        body = self._read_json_body()
        if path == "/api/settings":
            self._handle_update_settings(ctx, body)
        else:
            raise ApiError(404, "接口不存在", "NOT_FOUND")

    def _handle_update_settings(
        self, ctx: "AppContext", body: dict[str, Any]
    ) -> None:
        valid_keys = {field.name for field in AppConfig.__dataclass_fields__.values()}
        patch = {key: value for key, value in body.items() if key in valid_keys}
        if not patch:
            raise ApiError(400, "没有可更新的配置项", "BAD_REQUEST")

        if "concurrency" in patch:
            try:
                patch["concurrency"] = int(patch["concurrency"])
            except (TypeError, ValueError):
                raise ApiError(400, "concurrency 必须是整数", "BAD_REQUEST") from None
            if not MIN_CONCURRENCY <= patch["concurrency"] <= MAX_CONCURRENCY:
                raise ApiError(
                    400,
                    f"并发数必须在 {MIN_CONCURRENCY}–{MAX_CONCURRENCY} 之间",
                    "BAD_CONCURRENCY",
                )
        if "proxy" in patch:
            try:
                patch["proxy"] = config.validate_proxy_url(str(patch["proxy"]))
            except ValueError as exc:
                raise ApiError(400, str(exc), "INVALID_PROXY") from None
        if "cookie_mode" in patch and patch["cookie_mode"] not in _VALID_COOKIE_MODES:
            raise ApiError(400, "cookie_mode 取值非法", "BAD_REQUEST")
        if "theme" in patch and patch["theme"] not in _VALID_THEMES:
            raise ApiError(400, "theme 取值非法", "BAD_REQUEST")

        try:
            cfg = config.update_config(patch, state_dir=ctx.state_dir)
        except (ValueError, TypeError) as exc:
            raise ApiError(400, str(exc) or "配置无效", "INVALID_CONFIG") from None

        # 并发数变更立即生效（失败也不影响配置已保存的事实）
        if "concurrency" in patch:
            try:
                ctx.queue_manager.set_concurrency(cfg.concurrency)
            except Exception:
                traceback.print_exc(file=sys.stderr)
        self._send_json(200, {"config": cfg.to_dict()})

    # ------------------------------------------------------------ DELETE

    def _handle_delete(self) -> None:
        path, query = self._route()
        ctx = self._context()
        self._drain_body()

        if _TASK_ID_RE.match(path):
            task_id = unquote(_TASK_ID_RE.match(path).group(1))
            self._handle_delete_task(ctx, task_id)
        elif _PRESET_ID_RE.match(path):
            preset_id = unquote(_PRESET_ID_RE.match(path).group(1))
            self._handle_delete_preset(ctx, preset_id)
        elif _HISTORY_ID_RE.match(path):
            history_id = unquote(_HISTORY_ID_RE.match(path).group(1))
            self._handle_delete_history(ctx, history_id, query)
        elif path == "/api/cookies":
            target = _cookies_file(ctx)
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                raise ApiError(500, f"删除 cookies 失败：{exc}", "IO_ERROR") from None
            self._send_json(200, {"ok": True})
        else:
            raise ApiError(404, "接口不存在", "NOT_FOUND")

    def _handle_delete_task(self, ctx: "AppContext", task_id: str) -> None:
        if hasattr(ctx.queue_manager, "delete_task"):
            try:
                removed = ctx.queue_manager.delete_task(task_id)
            except ValueError as exc:
                raise ApiError(409, str(exc) or "运行中的任务不能删除", "TASK_RUNNING") from None
        else:
            task = ctx.db.get_task(task_id)
            if task is not None and task.status == TaskStatus.RUNNING.value:
                raise ApiError(409, "运行中的任务不能删除", "TASK_RUNNING")
            removed = task is not None and ctx.db.delete_task(task_id)
        if not removed:
            raise ApiError(404, "任务不存在", "TASK_NOT_FOUND")
        self._send_json(200, {"ok": True})

    def _handle_delete_preset(self, ctx: "AppContext", preset_id: str) -> None:
        preset = presets.get_preset_by_id(ctx.db, preset_id)
        if preset is None:
            raise ApiError(404, "预设不存在", "PRESET_NOT_FOUND")
        if preset.builtin:
            raise ApiError(400, "内置预设不能删除", "BUILTIN_PRESET")
        removed = presets.remove_custom_preset(ctx.db, preset_id)
        if not removed:
            raise ApiError(404, "预设不存在", "PRESET_NOT_FOUND")
        self._send_json(200, {"ok": True})

    def _handle_delete_history(
        self,
        ctx: "AppContext",
        history_id: str,
        query: dict[str, list[str]],
    ) -> None:
        record = ctx.db.get_history(history_id)
        if record is None:
            raise ApiError(404, "历史记录不存在", "HISTORY_NOT_FOUND")

        file_deleted = False
        if _query_flag(query, "delete_file") and record.file_path:
            target = Path(record.file_path).expanduser()
            file_deleted, _message = file_ops.delete_local_file(
                target, ctx.allowed_file_roots()
            )
        deleted = ctx.db.delete_history(history_id)
        if not deleted:
            raise ApiError(404, "历史记录不存在", "HISTORY_NOT_FOUND")
        self._send_json(200, {"ok": True, "file_deleted": bool(file_deleted)})
