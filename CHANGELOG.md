# Changelog

格式基于 [Keep a Changelog](https://keepachangelog.com/)。

## [2.1.0] - 2026-12-25

### 新增
- **多图参考融合（Multi-Ref）与局部重绘（Mask）**：全栈支持最多 8 张参考图融合与透明蒙版局部重绘，涵盖 OpenAI `/v1/images/edits`（`image[]` + `mask` RGBA PNG）、JSON 传图数组、New-API 对话生图多图消息、Gemini 多图 `inlineData`、MiniMax 多主体参考与 ComfyUI 多图/蒙版工作流占位符（`{{reference_image_1..N}}` / `{{mask_image}}`）。
- **桌面端 UX 升级与内置交互式蒙版画笔**：
  - 创作页支持多参考图缩略图条、拖放文件、一键粘贴剪贴板截图、设为首图底图，以及内置 **涂抹局部重绘蒙版编辑器**（画笔/橡皮/笔刷大小/撤销/清空，按原图精确像素导出标准透明蒙版 PNG）。
  - 顶部栏新增当前活动模型与健康灯胶囊（点击直达来源页），支持 `Ctrl+1`~`Ctrl+7` 快捷键切页；创作页与来源页展示直观的密钥/地址异常提醒与一键连通性测试；作品库卡片新增悬停快捷操作栏（复用参数 / 加入参考图）。
- **MCP `notifications/progress` 阶段心跳与 `notifications/cancelled` 取消支持**：原生 stdio MCP 服务在生图长任务期间推送真实阶段进度与定时心跳，防止客户端超时；支持并发调度下即时响应 `notifications/cancelled` 中止进行中请求、不回传响应并将历史记录记为 `CANCELLED`。
- **CLI 实时阶段 Spinner 与耗时显示**：交互式 REPL 与命令行生图新增终端动态进度指示（预检 → 准备/上传参考图 → 调用/轮询 → 下载保存）与实时耗时计数，支持 `Ctrl+C` 干净中止而不退出 REPL；新增多图 `/ref` 管理、`/mask` 指令以及行内 `@图1.png @图2.png @mask:蒙版.png` 解析。
- **轻量 CLI 跨平台分发与 GitHub Actions 自动发版**：将 `PySide6` 拆入 optional dependency（`pip install "whai-image-station[desktop]"`），默认核心包零 Qt 依赖即可在 Windows / macOS / Linux 安装 `whai` CLI + MCP；CI 新增 Linux 无 Qt 验证与 macOS（实验性）构建冒烟任务，`.github/workflows/release.yml` 自动打包 Windows + macOS 产物并上传 Release + SHA256。
- **macOS 实验性适配（未经过实机验证，可能不稳定）**：新增 `app.icns` 图标生成与 PyInstaller `.app` Bundle 打包（内置共享框架的 `WHai-image-station` GUI 与 `whai` CLI）、`start.sh` 启动脚本、`PingFang SC` 字体与 `⌘ + Enter` 快捷键提示、系统“减少动态效果”读取、`open -a` 唤起桌面端，以及 `whai install-cli` 自动幂等写入 `~/.zshrc` / `~/.bash_profile` PATH。

### 移除与瘦身
- 彻底移除遗留旧版 QWidgets 双轨代码（`src/widgets/`、`--widgets` 分支及对应旧测试），全面聚焦 QML / Qt Quick 桌面端与零 Qt CLI/MCP 架构。
- 优化 `WHai-image-station.spec` 排除未使用的重型 Qt/标准库模块与多余翻译文件，显著缩减便携版体积。

## [2.0.0] - 2026-12-22

### 新增
- **交互式 `whai` CLI 与首次配置引导**：零 Qt 依赖命令行工具，支持任意目录直接输入 `whai` 进入带实时状态栏、历史上下键、`/` 斜杠补全与 `@` 图片补全的轻 TUI/REPL，以及首次运行配置引导（`whai setup`）、免 `gen` 一句话快捷生图（`whai "提示词"`）、当前目录关键词+时间戳防覆盖落盘、全局 PATH 一键注册（`whai install-cli`）与后台唤起桌面端（`whai ui`）。
- **原生零依赖 stdio MCP 服务与多 Agent 一键接入**：内置异步 JSON-RPC 2.0 MCP 服务器（`2025-03-26` / `2024-11-05`，暴露 6 个工具，支持缩略图预览回传与来源用量统计）；支持 11 款主流 AI Agent 一键配置（原子写入 + 自动备份）、配套主动触发 Skill（`whai-image-station`）同步及 `whai mcp doctor` 真实子进程握手自检。
- **多协议中转站、本地 ComfyUI 与结构化 Node Profile**：完整适配 New-API / One-API（`/v1/images/*`、`/v1/chat/completions` 对话生图、Gemini `:generateContent` 反代、异步 `GET /v1/tasks/{task_id}` 轮询）、4 种参考图传输方式与自定义图床上传、本地 ComfyUI 工作流模板、只读模型自动发现，以及脱敏 `whai-node-profile/v1` JSON / 单行 `whai://node/v1/...` 分享码。
- **节点健康状态与严格前置校验（Schema v6）**：新增 `whai node test` 与桌面端免费只读连通性检测、生图成功/401/404 被动自学习、真解密凭证与占位 URL 预检，以及 MCP `list_image_models` 智能健康排序与 `recommended` 推荐位。
- **桌面端 UX 升级与本地工具增强**：新增「AI 接入」页面，全面重整「来源」「作品库」「创作」交互与紧凑窗口适配，新增作品库来源筛选（桌面 / CLI / MCP）与跨进程自动刷新；离线工具新增批量多选/拖入、交互裁切、顺时针旋转、崩溃后重启恢复及存储回收区清理。

### 修复
- 修复流程停止后立即编辑或删除时的后台线程写回竞争。
- 统一 `.imbackup` 导出与导入的 2 GiB 未压缩总量上限，超限取消并保留旧备份。
- 限制 Nano Banana 2 Lite 仅允许 1K 分辨率；补齐官方 GPT Image 1 退役迁移与拦截。
- 修复 `gpt-image-*` 默认质量未显式设置时沿用旧 `"standard"` 导致的参数校验报错。
- 打包 spec 升级为双可执行文件（`WHai-image-station.exe` + `whai.exe`）并纳入 CI 7 页冒烟与 `whai.exe mcp doctor` 检查。

## [1.1.0] - 2026-10-13

- 默认前端迁移至 QML / Qt Quick，新增统一品牌 Logo、深色外观、减少动态效果与独立工具页。
- 新增 OpenAI GPT Image、Gemini、FLUX.2、MiniMax 官方预置及能力自适应参数。
- 作品库改为数据库搜索与分页、按视口创建控件；备份升级为 v3，支持跨机器密码加密迁移。
- 改为目录分发打包，包含 QML 资源，免去每次启动解压。

## [1.0.0] - 2026-04-XX

- 初始桌面端版本：多平台生图、中转代理、队列、提示词库、画廊浏览与 AES-256 密钥加密存储。
