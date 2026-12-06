# YTDL

基于 yt-dlp 的本地 YouTube 视频与音频下载 WebUI 工具。单机运行，只监听 `127.0.0.1`，下载文件保存在本机。

## 功能

- 单个或批量解析 YouTube 链接，按清晰度选视频、按格式选音频，也可直接指定 yt-dlp 格式
- 队列下载：并发数 1–8 可调，支持暂停、恢复、取消、重试，进度与日志实时推送
- 下载预设与文件名模板，缩略图 / 字幕 / 章节 / 元数据嵌入，片段裁剪与 SponsorBlock
- 下载历史、重复检测、打开所在文件夹、浏览器内流式预览
- Cookie 支持（读取本机浏览器或上传 `cookies.txt`）与 HTTP/SOCKS 代理
- 零构建前端：无需 Node 打包，浏览器直接访问

## 环境要求

- Windows 10/11（也可在类 Unix 环境命令行运行），Python 3.10 及以上
- `yt-dlp` 与 `imageio-ffmpeg`（一键脚本会装好）
- `deno` 或 `node`：2026 年起 YouTube 需要 JS 运行时配合解 nsig，推荐安装 [deno](https://deno.com/)

## 安装

在仓库根目录运行（PowerShell 7）：

```powershell
pwsh -NoProfile -File scripts/setup_env.ps1
```

脚本会创建状态目录下的 `venv`，安装 `yt-dlp[default]` 与 `imageio-ffmpeg`（默认源失败时自动回退清华镜像），最后运行环境体检。可用 `-IndexUrl` 指定镜像源、`-Python` 指定解释器、`-Force` 重建虚拟环境。

## 启动

| 方式 | 操作 |
|---|---|
| 双击启动器 | 双击 `ytdl-app.pyw`（无黑窗，自动打开浏览器） |
| 桌面图标 | `pwsh -NoProfile -File .\创建桌面快捷方式.ps1` 后双击桌面「YTDL 视频下载」 |
| 命令行 | `python -m ytdl app`：启动并打开浏览器 |
| 命令行 | `python -m ytdl web --port 8767 [--open]`：只启动服务，按需开浏览器 |
| 体检 | `python -m ytdl doctor`：打印依赖与状态目录报告 |

默认地址 `http://127.0.0.1:8767/`（错开 BunkrDL 占用的 `8766`）。重复启动会复用已有实例并直接打开浏览器。

## 数据目录

状态目录默认为 `~/.ytdl/`，可用环境变量 `YTDL_HOME` 覆盖（测试与多份配置隔离都靠它）。目录内包含：

- `config.toml`：用户配置
- `ytdl.db`：下载队列、预设与历史的 SQLite 状态库
- `cookies.txt`：上传的 Cookie 文件（文件模式）
- `server.lock.json`：单实例运行锁
- `venv/`：一键脚本创建的虚拟环境

默认下载目录为 `~/Downloads/YTDL`，可在设置页修改。仓库只存代码与文档，运行期数据不入库。

## Cookie 与代理

- Cookie：浏览器模式直接读取本机 Edge / Chrome / Firefox 的登录态；文件模式在设置页粘贴 Netscape 格式内容，保存为状态目录下的 `cookies.txt`。Cookie 属于敏感信息，不要提交或分享。
- 代理：设置页填写 `http://127.0.0.1:7890` 或 `socks5://127.0.0.1:1080`，留空为直连。

## 2026 YouTube 与 EJS 提示

YouTube 前端更新后，播放地址需要执行 JS 才能解出 nsig / 签名。yt-dlp 依赖 JS 运行时（推荐 `deno`）与 EJS 组件完成计算：

- `python -m ytdl doctor` 会检查 `deno` / `node` 是否存在，并给出安装建议
- 下载异常时先在设置页一键升级 `yt-dlp`，或运行 `scripts/setup_env.ps1`
- 仍失败时检查是否缺少 JS 运行时，或是否需要在设置页补充 Cookie / 代理

## 常见问题

- **端口被占用**：换端口 `python -m ytdl web --port 8768`，或关闭旧实例。
- **双击无反应**：查看状态目录下的 `launcher.log`；体检用 `python -m ytdl doctor`。
- **下载后没有声音 / 画面**：通常是 ffmpeg 缺失，重跑 `scripts/setup_env.ps1`。
- **中文与空格路径**：程序使用标准库处理路径，下载目录可直接选中文路径。

## 开发

```powershell
python -m unittest discover -s tests -v
pwsh -NoProfile -File scripts/check.ps1
```

测试必须把 `YTDL_HOME` 指向临时目录，不联网、不触碰真实状态库。目录分工：`ytdl/`（后端与零构建前端）、`tests/`（测试）、`scripts/`（检查与环境脚本）。接口与字段契约见 `DESIGN.md`，当前进度见 `STATUS.md`。
