# 贡献指南

## 报告问题

在 [GitHub Issues](https://github.com/wh520-wh/WHai-image-station/issues) 提交时，请尽量附带：
- WHai Image Station 版本与操作系统版本
- 复现步骤、期望行为与实际行为
- 失败诊断卡内容或截图（注意脱敏 API Key）

## 提交 Pull Request

1. Fork 仓库并从 `master` 创建分支：`git checkout -b feat/your-feature`
2. 编写代码与离线测试（不依赖真实付费 API）
3. 提交前确保全部检查通过：
   - `python -m ruff check src build.py tools`
   - `python -m pyright --pythonpath <venv-python> src`
   - `python -m pytest -q`
4. Commit message 遵循 Conventional Commits（见 [docs/development.md](docs/development.md)）
5. 在 PR 中简述改动动机与验证方式

## 代码约定

- 公共 API 保持类型注解，遵循 `pyproject.toml` 中的 Ruff 与 Pyright 配置
- UI 面向用户文案使用简洁中文，代码标识符使用英文
- 新功能与 Bug 修复均需附带对应的离线单元或回归测试
