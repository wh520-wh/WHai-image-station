# 开发与验证指南

## 环境搭建

- Python 3.10+（推荐 3.12），Windows 10/11（桌面端主目标）；CLI 与 MCP 零 Qt 依赖，兼容 macOS / Linux / WSL。
- 桌面端依赖 `PySide6==6.11.1` 作为 optional extra（`[desktop]`）；CLI 与 MCP 核心仅依赖 `httpx`、`Pillow`、`cryptography`、`aiosqlite`、`prompt_toolkit`。

```powershell
git clone https://github.com/wh520-wh/WHai-image-station.git
cd WHai-image-station
python -m venv .venv
# 完整开发环境（桌面端 + 测试 + 打包）
.\.venv\Scripts\python.exe -m pip install -e ".[desktop,dev,build]"
# 若仅开发/使用轻量 CLI 与 MCP（无 Qt）：
.\.venv\Scripts\python.exe -m pip install -e .
```

## 常用运行与检查

```powershell
# 启动 QML 桌面端 / 交互式 CLI
.\.venv\Scripts\python.exe -m src.main
.\.venv\Scripts\python.exe -m src.cli.main

# 静态检查与离线全量测试（不触发真实付费 API）
$env:QT_QPA_PLATFORM = "offscreen"
$env:QT_QUICK_BACKEND = "software"
.\.venv\Scripts\python.exe -m ruff check src build.py tools
.\.venv\Scripts\python.exe -m pyright --pythonpath .\.venv\Scripts\python.exe src
.\.venv\Scripts\python.exe -m pytest -q

# UI 9 视图离线截图检查（0 QML 警告）与 MCP 握手自检
.\.venv\Scripts\python.exe tools/preview_ui.py --output .imageMaker/preview
.\.venv\Scripts\python.exe -m src.cli.main mcp doctor
```

## 打包与 CI 验证

Windows 打包采用单 spec 双入口（`WHai-image-station.exe` GUI + `whai.exe` Console 共用 `_internal` 目录，并排除外部工具的同名 ICU DLL）：

```powershell
.\.venv\Scripts\python.exe build.py
```

`.github/workflows/checks.yml` 在每次 Push / PR 上执行三个任务：
1. **Windows 完整检查（`offline`）**：`ruff`、`pyright`、离屏全量 `pytest -q`、`python build.py` 构建便携目录，以及 7 页打包冒烟与 `whai.exe mcp doctor`。
2. **macOS 实验性检查（`macos-experimental`）**：在 `macos-latest`（Apple Silicon）上运行跨平台/macOS 测试、`python build.py` 构建 `WHai-image-station.app`，并执行离屏打包冒烟与 `whai mcp doctor`。
3. **Linux 无 Qt 检查（`cli-linux`）**：仅执行 `pip install .`（确认未安装 `PySide6`），验证 `whai --help`、`whai mcp doctor` 与无头核心测试全部通过。

`.github/workflows/release.yml` 在推送 `v*` Tag（或手动 `workflow_dispatch`）时并行构建 Windows 与 macOS（实验性）便携包，冒烟通过后自动上传 ZIP + SHA256 至 GitHub Releases。

离线性能基线脚本为 `python tools/benchmark.py --output .imageMaker/performance.json`，口径与记录见 [performance-baseline.md](performance-baseline.md)。

## 扩展指南

- **新增协议适配器**：在 `src/adapters/` 继承 `BaseAdapter` → 在 `src/adapters/__init__.py` 注册 → 在 `src/config/providers.py` 补充预置与能力声明 → 在 `tests/` 补充离线 MockTransport 测试。
- **新增 MCP 工具**：在 `src/mcp/server.py` 的 `TOOLS_SPEC` 与 `_handle_tools_call` 中添加，并同步更新 `src/mcp/skill_template.py` 与 `tests/test_cli_mcp_and_installer.py`。
- **更新品牌图标**：替换 `src/ui/assets/logo.png` 后运行 `python tools/prepare_icon.py` 同步 Windows 多尺寸 `.ico`。

## 提交规范

使用 Conventional Commits：`<type>(<scope>): <subject>`（`feat` / `fix` / `refactor` / `test` / `docs` / `ci` / `chore`）。模块职责细节见 [architecture.md](architecture.md)。
