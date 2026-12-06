# YTDL 设计与接口契约（DESIGN.md）

本文档是 `YTDL` 全部前后端模块与测试的唯一接口契约。所有并行分片必须严格遵循本文档及 `ytdl/contracts.py` 中的字段命名与函数签名。

---

## 1. 状态目录与数据隔离

- 状态根目录：`get_state_dir()` 优先读取环境变量 `YTDL_HOME`，未设置时默认为 `~/.ytdl/`。
- 目录内容：
  - `config.toml`：用户配置（下载目录、并发数、代理、Cookie 方式、YouTube 客户端模式、默认预设、默认命名模板等）。
  - `ytdl.db`：SQLite（WAL 模式）状态库，保存任务队列、自定义预设、下载历史与运行态元数据。
  - `cookies.txt`：用户通过 WebUI 上传的 Netscape 格式 Cookie 文件（若选用文件模式）。
  - `server.lock.json`：单实例锁文件（记录 `pid`、`port`、`started_at`）。
- 默认下载目录：`~/Downloads/YTDL`（可在设置页修改；测试中始终指向临时目录）。

---

## 2. 模块清单与导出契约

| 模块 | 必须导出的核心符号 |
|---|---|
| `ytdl/contracts.py` | `TaskStatus`, `TaskPhase`, `CookieMode`, `DownloadOptions`, `TaskRecord`, `Preset`, `HistoryRecord`, `ParsedMedia`, `FormatOption`, `EnvStatus`, `AppConfig`, `SSEEvent`, `DEFAULT_PORT = 8767`（错开 BunkrDL 占用的 `8766`）, `get_state_dir()`, `utc_now_iso()` |
| `ytdl/env_check.py` | `check_environment(yt_dlp_bin=None, ffmpeg_bin=None) -> EnvStatus`, `find_yt_dlp() -> str | None`, `find_ffmpeg() -> str | None`, `find_js_runtime() -> tuple[str | None, str | None]`, `upgrade_yt_dlp() -> dict` |
| `ytdl/config.py` | `load_config(state_dir=None) -> AppConfig`, `save_config(cfg: AppConfig, state_dir=None) -> AppConfig`, `update_config(patch: dict, state_dir=None) -> AppConfig`, `validate_proxy_url(url: str) -> str` |
| `ytdl/db.py` | `Database(db_path: Path)`: `init_schema()`, `create_task(task: TaskRecord) -> TaskRecord`, `get_task(task_id: str) -> TaskRecord | None`, `list_tasks(status=None, limit=200) -> list[TaskRecord]`, `update_task(task_id: str, **fields) -> TaskRecord | None`, `delete_task(task_id: str) -> bool`, `clear_finished_tasks() -> int`, `upsert_preset(preset: Preset) -> Preset`, `list_presets() -> list[Preset]`, `delete_preset(preset_id: str) -> bool`, `add_history(rec: HistoryRecord) -> HistoryRecord`, `list_history(query="", media_type="", limit=200, offset=0) -> tuple[list[HistoryRecord], int]`, `find_duplicate(extractor: str, video_id: str, media_key: str) -> HistoryRecord | None`, `get_history(history_id: str) -> HistoryRecord | None`, `delete_history(history_id: str) -> bool`, `get_meta(key: str, default=None)`, `set_meta(key: str, value: str)`, `close()` |
| `ytdl/presets.py` | `BUILTIN_PRESETS: list[Preset]`, `get_all_presets(db: Database) -> list[Preset]`, `get_preset_by_id(db: Database, preset_id: str) -> Preset | None`, `save_custom_preset(db: Database, payload: dict) -> Preset`, `remove_custom_preset(db: Database, preset_id: str) -> bool`, `validate_output_template(template: str) -> tuple[bool, str]`, `preview_filename(template: str, sample: dict | None = None) -> str` |
| `ytdl/parser.py` | `normalize_url(raw: str) -> str`, `split_batch_urls(text: str) -> list[str]`, `parse_url(url: str, config: AppConfig, env: EnvStatus | None = None, runner=None) -> ParsedMedia`, `build_format_matrix(raw_formats: list[dict]) -> dict` |
| `ytdl/cmd_builder.py` | `FORBIDDEN_FLAGS: set[str]`, `parse_extra_args(raw: str) -> list[str]`, `build_media_key(options: DownloadOptions) -> str`, `build_ytdlp_command(url: str, options: DownloadOptions, config: AppConfig, env: EnvStatus, output_dir: str | None = None) -> list[str]` |
| `ytdl/progress_parser.py` | `PROGRESS_PREFIX = "__YTDL_PROG__:"`, `PROGRESS_TEMPLATE: str`, `parse_line(line: str) -> dict | None`, `diagnose_error(lines: list[str], exit_code: int) -> tuple[str, str]` |
| `ytdl/queue_manager.py` | `EventBus`: `subscribe() -> queue.Queue`, `unsubscribe(q)`, `publish(event: SSEEvent)`；`QueueManager(db: Database, config_loader, env_checker, runner_factory=None)`: `start()`, `stop()`, `enqueue(items: list[dict]) -> dict[str, list]`（返回 `{"created": [TaskRecord], "duplicates": [{"url": str, "existing": HistoryRecord}]}`）, `pause_task(task_id: str) -> bool`, `resume_task(task_id: str) -> bool`, `cancel_task(task_id: str) -> bool`, `retry_task(task_id: str) -> bool`, `pause_all() -> None`, `resume_all() -> None`, `set_concurrency(n: int) -> int`, `get_logs(task_id: str, limit: int = 300) -> list[str]`, `get_summary() -> dict`, `subscribe_events()`, `unsubscribe_events(q)` |
| `ytdl/file_ops.py` | `is_path_allowed(file_path: Path, allowed_roots: list[Path]) -> bool`, `open_in_explorer(file_path: Path) -> tuple[bool, str]`, `delete_local_file(file_path: Path, allowed_roots: list[Path]) -> tuple[bool, str]`, `inspect_file(file_path: Path) -> dict`, `parse_range_header(range_header: str | None, file_size: int) -> tuple[int, int] | None` |
| `ytdl/server.py` & `ytdl/api_handlers.py` | `AppContext`, `create_server(host="127.0.0.1", port=DEFAULT_PORT, state_dir=None, runner_factory=None) -> tuple[ThreadingHTTPServer, AppContext]`, `run_web_server(port=DEFAULT_PORT, open_browser=False, state_dir=None) -> int`, `find_running_instance(state_dir=None) -> dict | None` |

---

## 2.1 `AppConfig` 字段（与 `ytdl/contracts.py` 一致）

| 字段 | 默认值 | 说明 |
|---|---|---|
| `download_dir` | `~/Downloads/YTDL` | 下载根目录；为空时由 `__post_init__` 补齐 |
| `concurrency` | `3` | 同时下载数，运行时限制在 1–8 |
| `proxy` | `""` | HTTP/SOCKS 代理地址，空串为直连 |
| `cookie_mode` | `"none"` | `none` / `browser` / `file`（`CookieMode`） |
| `cookie_browser` | `"edge"` | 浏览器 Cookie 模式读取的浏览器名 |
| `youtube_client` | `"default"` | YouTube 客户端模式：`default` / `android_vr` / `tv` / `ios` / `mweb` / `web_safari` / `web_embedded`；非 `default` 时解析与下载都追加 `--extractor-args youtube:player_client=<值>` |
| `default_preset_id` | `"video_1080p_mp4"` | 解析结果默认选中的预设 |
| `output_template` | `"%(title)s [%(id)s].%(ext)s"` | yt-dlp 输出文件名模板 |
| `default_extra_args` | `""` | 新建任务时预填的额外参数；入队与下载前按 `FORBIDDEN_FLAGS` 与参数白名单校验，非法参数直接报错 |
| `auto_dedup` | `true` | 入队时按 `extractor + video_id + media_key` 查历史去重 |
| `theme` | `"system"` | `system` / `light` / `dark` |

`youtube_client` 用于绕开 YouTube 的人机校验：先试 `default`，遇到「Sign in to confirm you're not a bot」时依次改试 `android_vr`、`tv` 等模式，并配合 Cookie 与代理。

---

## 3. REST API 与 SSE 契约

所有 JSON 响应统一 UTF-8；错误响应格式：`{"error": "中文错误提示", "code": "ERROR_CODE"}`。

| 方法与路径 | 说明 | 请求 / 响应要点 |
|---|---|---|
| `GET /` & `GET /static/*` | 静态 WebUI 资源 | 从 `ytdl/static/` 提供，含正确 MIME |
| `GET /api/health` | 服务健康与环境体检 | 返回 `{ok, version, port, state_dir, env: EnvStatus, queue: summary}` |
| `POST /api/env/upgrade` | 一键升级 `yt-dlp` | 返回 `{ok, message, env}` |
| `POST /api/parse` | 解析单个或批量 URL | Body: `{url}` 或 `{urls: [...]}`；返回 `{items: [ParsedMedia], errors: [{url, message}]}` |
| `GET /api/tasks` | 获取队列任务列表 | Query: `?status=...`；返回 `{tasks: [TaskRecord], summary}` |
| `POST /api/tasks` | 单个或批量入队下载 | Body: `{items: [{url, title, thumbnail, extractor, video_id, duration, options, allow_duplicate}]}`；返回 `{created: [TaskRecord], duplicates: [{url, existing: HistoryRecord}]}` |
| `POST /api/tasks/{id}/pause` | 暂停单个任务 | 返回 `{ok, task}` |
| `POST /api/tasks/{id}/resume` | 恢复单个任务 | 返回 `{ok, task}` |
| `POST /api/tasks/{id}/cancel` | 取消单个任务 | 返回 `{ok, task}` |
| `POST /api/tasks/{id}/retry` | 重试失败/取消任务 | 返回 `{ok, task}` |
| `DELETE /api/tasks/{id}` | 删除单条非运行中任务 | 返回 `{ok}` |
| `GET /api/tasks/{id}/logs` | 读取任务实时日志 | 返回 `{task_id, lines: [str]}` |
| `POST /api/queue/pause-all` | 暂停全部任务 | 返回 `{ok, summary}` |
| `POST /api/queue/resume-all` | 恢复全部任务 | 返回 `{ok, summary}` |
| `POST /api/queue/clear-finished` | 清理已完成/已取消队列项 | 返回 `{ok, removed}` |
| `POST /api/queue/concurrency` | 动态调整并发数（1–8） | Body: `{concurrency: int}`；返回 `{ok, concurrency}` |
| `GET /api/presets` | 获取全部预设（内置+自定义） | 返回 `{presets: [Preset]}` |
| `POST /api/presets` | 新建/更新自定义预设 | Body: `Preset` JSON；返回 `{preset}` |
| `DELETE /api/presets/{id}` | 删除自定义预设 | 内置预设返回 400 |
| `POST /api/templates/preview` | 预览输出文件名模板 | Body: `{template}`；返回 `{valid, message, preview}` |
| `GET /api/history` | 分页/搜索下载历史 | Query: `?q=&media_type=&limit=100&offset=0`；返回 `{items: [HistoryRecord], total}` |
| `DELETE /api/history/{id}` | 删除历史记录 | Query: `?delete_file=1` 可选删磁盘文件；返回 `{ok, file_deleted}` |
| `POST /api/files/{history_id}/open` | 在资源管理器中打开文件 | 返回 `{ok, message}` |
| `GET /api/files/{history_id}/preview` | 流式预览音视频（支持 Range） | 返回 `200`/`206` 媒体流 |
| `GET /api/settings` | 读取当前配置 | 返回 `{config: AppConfig, cookies_file_exists: bool}` |
| `PUT /api/settings` | 更新配置 | Body: partial `AppConfig`；返回 `{config: AppConfig}` |
| `POST /api/cookies/upload` | 上传 `cookies.txt` 文本 | Body: `{content: str}`；写入 `~/.ytdl/cookies.txt` |
| `DELETE /api/cookies` | 删除已上传的 `cookies.txt` | 返回 `{ok}` |
| `GET /api/events` | SSE 实时事件流 | 事件类型：`snapshot`, `task_updated`, `task_log`, `queue_summary`, `history_added`, `heartbeat` |
| `POST /api/shutdown` | 安全暂停队列并关闭服务 | 返回 `{ok}` 后异步关闭 HTTP 服务 |

---

## 4. SSE 事件格式

```text
event: task_updated
data: {"type": "task_updated", "payload": { ...TaskRecord... }, "ts": "2026-12-06T00:00:00Z"}
```

前端建立 `EventSource('/api/events')` 后，服务端首帧立即发送 `snapshot`（含 `tasks`、`summary`、`paused_all`），之后增量推送 `task_updated`、`task_log`、`queue_summary`、`history_added`，每 15 秒发送 `heartbeat`。
