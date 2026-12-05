# YTDL 状态

## 当前

- 接口契约已冻结：`DESIGN.md` 与 `ytdl/contracts.py`（数据结构、REST / SSE 约定）。
- 入口链路就绪：`python -m ytdl web|app|doctor`、`ytdl-app.pyw` 双击启动、`创建桌面快捷方式.ps1`、`scripts/setup_env.ps1` 一键环境。
- 文档就绪：`README.md` 使用说明、`DESIGN.md` 接口契约。
- 后端模块（解析、配置、状态库、队列、下载、HTTP API）与前端页面按分片并行开发，尚未合入。

## 决定与约束

- 不引入前端构建链：`ytdl/static/` 零构建，原生 HTML / CSS / JS。
- 运行期数据只写 `get_state_dir()`（优先 `YTDL_HOME`，默认 `~/.ytdl/`）；仓库不放下载内容、状态库与日志。
- 服务只监听 `127.0.0.1`，单实例通过 `server.lock.json` 协调，重复启动复用已有实例。
- Python 侧依赖仅标准库 + `yt-dlp` + `imageio-ffmpeg`；WebUI 不额外起服务。
- 测试一律指向临时 `YTDL_HOME`，禁止联网、禁止读写真实状态目录。

## 待办

- 合入 `ytdl/env_check.py`、`config.py`、`db.py`、`presets.py`、`parser.py`、`cmd_builder.py`、`progress_parser.py`、`file_ops.py`。
- 合入 `queue_manager.py` 与 `server.py` / `api_handlers.py`，打通 REST 与 SSE。
- 合入 `ytdl/static/` 前端页面与样式。
- 补齐测试，跑通 `python -m unittest discover -s tests -v` 与 `pwsh -NoProfile -File scripts/check.ps1`。
- 真实环境验证 2026 YouTube + EJS（deno）链路，以及 Cookie、代理场景。
