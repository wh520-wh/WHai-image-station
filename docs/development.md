# 开发与验证指南

## 环境搭建

- Python 3.10+（推荐 3.12），Windows 10/11（桌面端主目标）；CLI 与 MCP 兼容 macOS / Linux。
- Qt 运行依赖固定为 `PySide6==6.11.1`，CLI 交互终端依赖 `prompt_toolkit>=3.0.48,<4`。

```powershell
git clone https://github.com/wh520-wh/WHai-image-station.git
cd WHai-image-station
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,build]"
```

## 常用运行与检查

```powershell
# 启动桌面端 / 交互式 CLI / 旧 Widgets 对照界面
.\.venv\Scripts\python.exe -m src.main
.\.venv\Scripts\python.exe -m src.cli.main
.\.venv\Scripts\python.exe -m src.main --widgets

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

`.github/workflows/checks.yml` 在 Windows Python 3.12 上依次执行：
1. `ruff check src build.py tools` 与 `pyright --pythonpath <python> src`
2. 离屏全量 `pytest -q`
3. `python build.py` 构建便携目录
4. 打包冒烟检查：`WHai-image-station.exe --smoke-test=<临时目录>`（验证 7 个页面、图标、离线批处理/裁切/旋转/存储扫描、0 QML 警告及二次启动批次恢复）与 `whai.exe --help`、`whai.exe --json mcp doctor`。

离线性能基线脚本为 `python tools/benchmark.py --output .imageMaker/performance.json`，口径与记录见 [performance-baseline.md](performance-baseline.md)。

## 扩展指南

- **新增协议适配器**：在 `src/adapters/` 继承 `BaseAdapter` → 在 `src/adapters/__init__.py` 注册 → 在 `src/config/providers.py` 补充预置与能力声明 → 在 `tests/` 补充离线 MockTransport 测试。
- **新增 MCP 工具**：在 `src/mcp/server.py` 的 `TOOLS_SPEC` 与 `_handle_tools_call` 中添加，并同步更新 `src/mcp/skill_template.py` 与 `tests/test_cli_mcp_and_installer.py`。
- **更新品牌图标**：替换 `src/ui/assets/logo.png` 后运行 `python tools/prepare_icon.py` 同步 Windows 多尺寸 `.ico`。

## 提交规范

使用 Conventional Commits：`<type>(<scope>): <subject>`（`feat` / `fix` / `refactor` / `test` / `docs` / `ci` / `chore`）。模块职责细节见 [architecture.md](architecture.md)。
