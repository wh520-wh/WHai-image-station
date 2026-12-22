# WHai Image Station

<img src="src/ui/assets/logo.png" width="96" height="96" alt="WHai Image Station Logo">

**简体中文** | [English](README_EN.md)

本地优先的 AI 图像生成与处理统一工作站：**QML / Qt Quick 桌面端** + **`whai` 命令行工具** + **原生零依赖 MCP 服务**。三端共享同一份 SQLite 数据库、加密密钥与本地作品库，既适合个人批量创作，也能一键接入常用 AI Agent 成为统一出图后端。支持 Windows 10/11（CLI 与 MCP 兼容跨平台 Python 3.10+）。

## 核心特性

- **桌面端 / CLI / MCP 三端互通**：通过命令行或 AI Agent 生成与处理的图片自动同步进入桌面作品库，带来源标记（桌面 / CLI / MCP）与用量统计，桌面端自动感知外部新增记录。
- **多协议与中转站深度适配**：内置 OpenAI、Google Gemini、Black Forest Labs (FLUX.2)、MiniMax 官方预置，完整支持 **New-API / One-API** 三类接口（`/v1/images/*`、`/v1/chat/completions` 对话生图、Gemini `:generateContent` 反代）及异步 `GET /v1/tasks/{task_id}` 轮询。
- **灵活参考图传输与图床上传**：按模型自定义参考图开关、额外请求体 (`extra_body`) 与四种传输方式（`multipart` / `data_uri` / `base64_json` / `url_only`），支持服务商文件接口或自定义 HTTP 上传。
- **本地 ComfyUI 工作流**：内置默认文生图与图生图模板，支持自定义 ComfyUI API Workflow JSON 及 `{{prompt}}` / `{{seed}}` 等占位符替换，无密钥直连本机或局域网服务。
- **结构化 Node Profile 与自动发现**：支持 `whai-node-profile/v1` JSON 与单行 `whai://node/v1/...` 脱敏分享码导入导出；只读拉取远端模型列表并推断图像能力，不产生付费生图调用。
- **多 Agent 一键接入 MCP 与配套 Skill**：一键配置 11 款主流 AI Agent 的 stdio MCP 与主动触发配套技能 `whai-image-station`，修改前自动备份原配置，提供 `whai mcp doctor` 真实握手自检。
- **完整桌面工作台与离线工具**：队列创作、数据库检索作品库、提示词模板、多步骤顺序流程、零费用离线图片处理（转换 / 缩放 / 压缩 / 交互裁切 / 旋转）、存储回收与 `.imbackup` 备份迁移。

## 快速开始

### 1. 安装依赖

Windows 可直接双击 `start.bat`，或手动在虚拟环境中安装：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

Linux / macOS：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

### 2. 启动桌面端或命令行

```powershell
# 启动 QML / Qt Quick 桌面工作台
.\.venv\Scripts\python.exe -m src.main

# 使用 whai 命令行（安装包后可直接运行 whai，或通过模块调用）
.\.venv\Scripts\python.exe -m src.cli.main --help
```

> 首次启动自带无密钥官方预置，打开软件与保存配置不会触发付费生图。生图费用由对应的 API 服务商收取；本地 ComfyUI 与离线图片处理不产生 API 费用。

## 支持的协议与预置节点

| 预置标识 (`preset`) | 协议类型 | 默认端点 / 形态 | 说明 |
| --- | --- | --- | --- |
| `openai` | `openai_images` | `https://api.openai.com/v1` | GPT Image 2.5 Flare / Sunburst、GPT Image 2、GPT Image 1 Mini |
| `gemini` | `gemini` | `https://generativelanguage.googleapis.com/v1beta` | Nano Banana 2.1 / Pro / 2 Lite（Lite 仅 1K） |
| `bfl` | `bfl` | `https://api.bfl.ai/v1` | FLUX.2 Pro / Max / Klein 4B，自动轮询异步结果 |
| `minimax` | `minimax` | `https://api.minimax.io/v1` | MiniMax Image-01，支持人物参考图 |
| `new_api_images` | `openai_images` | `https://your-relay.example.com/v1` | New-API / One-API 图像接口（支持编辑、四类传图与异步任务轮询） |
| `new_api_chat` | `openai_chat_image` | `https://your-relay.example.com/v1` | New-API / One-API `/v1/chat/completions` 对话生图 |
| `new_api_gemini` | `gemini_generate_content` | `https://your-relay.example.com/v1beta` | New-API / One-API Gemini `:generateContent` 反代 |
| `comfyui` | `comfyui` | `http://127.0.0.1:8188` | 本地或局域网 ComfyUI 工作流（无需 API Key） |
| 自定义来源 | `custom` | 任意完整 URL | 按 OpenAI 图像请求格式直连自定义端点 |

## 命令行交互工作台 (`whai`)

注册全局命令后，你可以在**任意文件夹**打开 CMD / PowerShell / Git Bash，像使用 `claude` 一样直接输入 `whai` 进入交互式生图工作台，生成的图片会自动保存到**当前文件夹**（带关键词与时间戳命名，绝不覆盖已有文件），同时自动归档进桌面作品库。

### 1. 注册全局 `whai` 命令（一次性）

```powershell
# 源码运行（或便携版目录内运行 .\whai.exe install-cli）
.\.venv\Scripts\python.exe -m src.cli.main install-cli

# 查看注册状态
whai install-cli --status
```

> 也可在桌面端 **「AI 接入 → 工具 → 注册全局 whai 命令到 PATH」** 一键完成。注册后**新开一个终端窗口**，即可在任意目录直接输入 `whai`。

### 2. 任意目录直接运行 `whai`（引导 + 轻 TUI 交互模式）

```powershell
cd D:\my-project\assets
whai
```

- **初次打开引导**：若本机还没有已配置的生图节点，会自动进入配置引导（支持一键接入 New-API / One-API 中转站并自动发现模型、导入 `whai://node/v1/...` 分享码、官方源或本地 ComfyUI，并可顺手一键接入本机 AI Agent）。随时可用 `whai setup` 或 `/setup` 重新运行。
- **交互式生图工作台**：带实时底部状态栏、上下键历史记录、`/` 斜杠指令补全与 `@` 本地图片补全：
  - **直接输入描述回车**即生图，文件自动落在当前目录（例如 `./whai_极简北欧风咖啡杯_20261222_173509.png`）
  - **行内参考图**：输入 `@./sketch.png 把背景换成清晨雪山`，单次自动带上参考图编辑

常用斜杠指令：

| 指令 | 作用 |
| --- | --- |
| `/model [编号或ID]` | 查看或切换当前默认来源与模型 |
| `/size 16:9` · `/quality 2K` · `/n 2` | 调整尺寸、质量/分辨率与单次生成张数 |
| `/format webp` · `/transparent on` | 切换输出格式与透明背景 |
| `/ref ./a.png` · `/ref clear` | 挂载或清除持续生效的参考图（支持本地路径或 URL） |
| `/edit ./a.png resize 1280 webp` | 离线零费用修图（`resize` / `convert` / `compress` / `rotate` / `crop`） |
| `/out ./img` · `/local off` | 切换当前会话输出子目录，或关闭本地落盘仅存作品库 |
| `/open` · `/ui` | 用系统看图器打开刚生成的图 / 后台呼起桌面端界面 |
| `/nodes` · `/mcp` · `/stats` · `/history` | 查看节点、管理 Agent MCP 接入、查看统计与历史 |
| `/setup` · `/help` · `/exit` | 重新配置引导 / 查看帮助 / 退出（`Ctrl+D` 也可退出） |

### 3. 一句话快捷生图与自动化子命令

不用进交互模式，也可以在任意目录直接用一句话出图（无需输入 `gen` 子命令；所有子命令均支持全局 `--json` 严格 JSON 输出与 `--db <path>`）：

```powershell
# 一句话直接生图（默认保存到当前目录 whai_<关键词>_<时间戳>.png，同时归档桌面作品库）
whai "极简北欧风咖啡杯产品摄影，柔和自然光"
whai --size 16:9 -n 2 "清晨高山木屋日出"

# 一句话参考图编辑（支持 @./图片 行内引用或 -r 参数）
whai "@./hero.png 将背景替换为清晨雪山露台，保留主体"
whai -r ./hero.png -o ./hero_edit.png "换成极简白底影棚光"

# 仅归档到作品库、不在当前目录生成副本
whai --no-local "测试提示词"

# 离线本地图片处理（零 API 费用，同样默认输出到当前目录）
whai edit ./hero.png --op resize --format WEBP --edge 1280 --quality 85
whai edit ./hero.png --op crop --crop 0.1,0.1,0.9,0.9 -o ./hero_crop.png

# 节点管理、连通性测试、自动发现与 Node Profile（支持 JSON 文件或单行 whai://node/v1/... 分享码）
whai node list
whai node test
whai models --configured-only
whai node add-preset new_api_images --name "MyRelay" --base-url "https://your-relay.example.com/v1"
whai node set-key "MyRelay" "your-api-key-here"
whai node discover "MyRelay" --apply
whai node export --nodes "MyRelay" --share-code
whai node import ./profile.json --dry-run
whai node import ./profile.json --conflict rename

# 作品库检索、统计与快捷启动桌面端
whai gallery -q "咖啡杯" --origin cli --limit 10
whai stats
whai ui
```

> 安全提示：导出默认剔除全部 API Key 与敏感请求头；导入默认禁止自动读取 Profile 中声明的 `api_key_env` 环境变量，仅在显式传入 `--allow-env-keys` 时才允许。非交互管道（如 `echo "一只猫" | whai --json`）与 AI 调用不会触发交互引导。

## MCP 服务与 AI Agent 一键接入

内置原生异步 JSON-RPC 2.0 `stdio` MCP 服务器（协议版本 `2025-03-26` / `2024-11-05`），无需额外安装重型 MCP SDK。可在桌面端 **「AI 接入」** 页面一键管理，或在命令行执行：

```powershell
# 扫描本机已安装的 AI Agent 与接入状态
whai mcp status

# 一键为所有已检测到的 AI Agent 接入 MCP 与配套 Skill
whai mcp install --all

# 拉起真实 MCP 子进程执行 initialize + tools/list 握手自检
whai mcp doctor

# 单独管理配套 Skill，或从 Agent 移除 MCP 配置
whai skill status
whai skill install
whai mcp uninstall
```

### 支持一键接入的 11 款 AI Agent

`Antigravity`、`Claude Code`、`Claude Desktop`、`Codex CLI`、`Cursor`、`Windsurf`、`VS Code (Copilot)`、`Gemini CLI`、`Kiro`、`Kimi CLI`、`Qoder`（同时支持同步配套 Skill 到各客户端目录及通用 `~/.agents/skills/`）。

- 修改任意 Agent 配置文件前均采用原子写入并自动备份到 `~/.imageMaker/backups/agent-configs/`。
- Windows 下为终端 CLI 生成 UTF-8 启动 shim（`~/.imageMaker/bin/whai.cmd`），MCP 配置直接指向真实可执行程序（打包版 `whai.exe` 或源码版 `.venv` Python），避免 `.cmd` 兼容性问题。

### 暴露的 6 个 MCP 工具

| 工具名 | 能力说明 |
| --- | --- |
| `list_image_models` | 查询允许 AI 调用的来源、模型、协议及能力声明（参考图、透明背景、负向提示词、Seed 等） |
| `generate_image` | 文生图 / 参考图编辑，自动入库并支持 `output_path` 复制与 512px 缩略图预览回传 |
| `edit_local_image` | 离线本地图片处理（格式转换 / 缩放 / 压缩 / 裁切 / 旋转，零费用） |
| `search_gallery` | 按关键词、状态、来源（`desktop` / `cli` / `mcp`）检索共享作品库 |
| `list_prompt_templates` | 读取已保存的提示词与风格模板 |
| `get_generation_stats` | 查询生图与编辑统计（总计、今日、分来源统计）或按 `task_id` 查看单条记录 |

### 安全策略与主动触发 Skill

- 单次 MCP 调用默认上限 `3` 张（`mcp_max_per_call`）；每小时 / 每日限额默认不限制（`0`，可随时在「AI 接入」页开启）；每个来源节点支持独立开关 `允许 AI 调用`。
- 配套主动技能 `whai-image-station` 会引导 AI 在遇到生图/改图任务时优先调用本地统一枢纽，并在调用前说明所用来源与模型、完成后回报准确张数与本地路径。

## 桌面工作台概览

- **创作**：来源与模型切换、能力自适应参数、参考图、透明背景、模板复用、`Ctrl + Enter` 入队与队列实时进度预览。
- **作品库**：数据库搜索与分页、来源筛选（全部 / 桌面 / CLI / MCP）、缩放旋转预览、参数复用与批量导出 / 分类 / 标签 / 删除。
- **提示词**：保存常用提示词、模型绑定与参数组合，一键载入创作页。
- **工具**：包含「图片处理」（批量多选/拖入、格式转换、缩放、压缩、交互裁切、旋转，结果自动入库）与「顺序流程」（多行提示词批量串行生成，支持暂停/继续/停止）。
- **来源**：统一管理官方预置、New-API / One-API 中转站与本地 ComfyUI，支持表单化配置参考图上传、在线模型发现与 Node Profile 导入导出。
- **AI 接入**：汇总 Agent 接入状态、一键接入/自检、调用额度策略、来源调用统计与配套 Skill 管理。
- **设置**：浅/深色主题、减少动态效果、并发控制、存储扫描与可撤销回收区清理、`.imbackup` 备份迁移。

## 数据、安全与备份

- **默认目录**：数据库 `~/.imageMaker/data.db`（WAL 模式），作品目录 `~/Pictures/imageMaker/generations`，本地处理输出在同级 `edits/`，托管参考图副本在 `references/`。
- **密钥加密**：本机 API Key 使用基于机器标识派生的 AES-GCM 加密存储（减少明文落盘暴露，跨机器迁移请使用带密码的 `.imbackup` 加密备份）。
- **备份与迁移**：`.imbackup` v3 包含图片、历史、模板、来源、模型、流程、设置及参考图副本（未压缩总量上限 2 GiB）；默认不含密钥及敏感请求头，可选 8 位以上密码加密携带密钥。

## 目录结构

```text
WHai-image-station/
├── src/
│   ├── adapters/        # 官方协议、New-API/One-API（图像/对话/Gemini）与 ComfyUI 适配器
│   ├── cli/             # 零 Qt 依赖的 whai 命令行、轻 TUI 交互工作台与首次配置引导
│   ├── config/          # SQLite 数据库迁移、协议预设、能力推断与加密工具
│   ├── managers/        # 队列、无头生图服务、自动发现、上传服务、Node Profile、备份与存储管理
│   ├── mcp/             # 原生异步 stdio MCP 服务、多 Agent 一键安装器与配套 Skill 模板
│   ├── models/          # 节点配置、Node Profile、任务与能力数据模型
│   ├── ui/              # QML / Qt Quick 桌面端页面、共用组件与资源
│   ├── desktop.py       # Python 与 QML 桥接层
│   ├── main.py          # 桌面端入口
│   └── cli_main.py      # 打包版 whai.exe CLI 入口
├── tests/               # 离线单元测试、MCP/CLI 测试、UI 集成测试与回归测试
├── tools/               # UI 截图工具、离线性能基线脚本与图标生成脚本
├── docs/                # 架构文档、开发说明与性能基线记录
├── build.py             # PyInstaller 双程序打包脚本
└── WHai-image-station.spec
```

## 开发、验证与打包

```powershell
# 安装开发依赖并运行全量离线测试与静态检查
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
$env:QT_QPA_PLATFORM="offscreen"
$env:QT_QUICK_BACKEND="software"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check src
.\.venv\Scripts\python.exe -m pyright --pythonpath .\.venv\Scripts\python.exe src

# 界面多视图离线截图检查 / MCP 握手自检
.\.venv\Scripts\python.exe tools/preview_ui.py --output .imageMaker/preview
.\.venv\Scripts\python.exe -m src.cli.main mcp doctor
```

打包 Windows 独立分发目录（同时生成桌面端 `WHai-image-station.exe` 与命令行/MCP 入口 `whai.exe`，共用 `_internal` 依赖，无需目标机器安装 Python）：

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[build]"
.\.venv\Scripts\python.exe build.py
```

输出目录：`dist/WHai-image-station/`（分发时请保留整个文件夹）。旧版 Widgets 界面仍可通过 `python -m src.main --widgets` 临时启动用于对照。离线性能基线说明见 [docs/performance-baseline.md](docs/performance-baseline.md)。

## License

本项目采用 MIT 协议，详见 [LICENSE](LICENSE)。
