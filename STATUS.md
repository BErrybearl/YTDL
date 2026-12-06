# YTDL 状态

## 当前

- 核心后端（解析、配置、SQLite 状态库、预设、命令构建、进度解析、队列调度、HTTP REST/SSE 服务）与零构建前端已全部合入，默认端口为 `8767`（与 BunkrDL 的 `8766` 错开）。
- 2026-12-07 审查加固轮已完成：
  - WebUI 增加 `Host` / `Origin` / `Sec-Fetch-Site` / `Content-Type` 校验，创建任务校验 `output_template`、`output_dir` 与 `extra_args`；
  - `DELETE /api/tasks/{id}` 与 `POST /api/queue/clear-finished` 统一经 `QueueManager` 同步清理 DB 与内存缓存并广播摘要；
  - 进度更新落库按 `0.3s` 节流（阶段/状态变化即时落库），`Range` 越界统一返回 `416`，关服广播 `shutdown` 哨兵唤醒 SSE；
  - `parser.py` 增加 60s 超时与 Windows `CREATE_NO_WINDOW`，`parser` 与 `cmd_builder` 统一透传 `state_dir` 与 `--js-runtimes <name>:<path>`；
  - 补齐 `test_file_ops.py`、`test_parser.py`、`test_env_check.py` 离线单测，全量离线测试 **183 项通过**，`scripts/check.ps1` 4/4 通过。

## 决定与约束

- 不引入前端构建链：`ytdl/static/` 零构建，原生 HTML / CSS / JS。
- 运行期数据只写 `get_state_dir()`（优先 `YTDL_HOME`，默认 `~/.ytdl/`）；仓库不放下载内容、状态库与日志。
- 服务只监听 `127.0.0.1:8767`，单实例通过 `server.lock.json` 协调，重复启动复用已有实例。
- Python 侧依赖仅标准库 + `yt-dlp` + `imageio-ffmpeg`；测试一律指向临时 `YTDL_HOME`，禁止联网与读写真实状态目录。

## 待办

- 真实环境端到端验证 2026 YouTube + EJS（`deno`）链路，以及 Cookie、代理与流式预览场景（需本机网络与登录态，跑通 `python -m ytdl doctor` 与一次完整下载即完成）。
