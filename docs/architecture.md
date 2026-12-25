# 架构说明

WHai Image Station 采用 **共享核心 + 三端入口** 的本地优先架构：Python 负责数据库、协议适配、文件处理、CLI 与原生 MCP 服务，QML / Qt Quick 负责桌面端交互。三端共用同一份 SQLite WAL 数据库（`~/.imageMaker/data.db`）与本地图片目录（`~/Pictures/imageMaker/`）。

## 模块划分

| 层级 | 模块 | 职责 |
| --- | --- | --- |
| 入口层 | `src/main.py` / `src/app.py` | QML 桌面端入口、数据库初始化、旧参考图一次性迁移 |
| 入口层 | `src/cli/` / `src/cli_main.py` | 零 Qt 依赖的 `whai` CLI、轻量交互式 TUI/REPL、实时阶段 Spinner、多图 `@` / `@mask:` 解析、关键词时间戳本地落盘 |
| 入口层 | `src/mcp/` | 原生零依赖异步 JSON-RPC 2.0 `stdio` MCP 服务（6 工具，支持 `notifications/progress` 阶段心跳与 `notifications/cancelled` 取消）、11 款 AI Agent 一键安装器、主动触发 Skill 模板 |
| 展示桥接 | `src/desktop.py`、`src/ui/` | Qt 属性/信号/槽（`StudioBridge`）、7 个 QML 页面、内置交互式蒙版画笔（`MaskEditorDialog.qml`）与共用组件 |
| 核心业务 | `src/managers/generation_service.py` | CLI 与 MCP 共用的无头生图/多图融合/蒙版重绘门面、严格密钥预检、阶段回调与取消持久化、模型健康排序 |
| 队列与流程 | `src/managers/queue_manager.py`、`task_chain_executor.py` | 桌面端后台并发队列（事件唤醒）、顺序流程执行（暂停/继续/停止） |
| 节点生态 | `src/managers/discovery_manager.py`、`node_profile_manager.py`、`upload_manager.py` | 只读模型自动发现与连通性探活、脱敏 `whai-node-profile/v1` 导入导出、四类参考图传输与自定义上传 |
| 协议适配 | `src/adapters/` | OpenAI/New-API 图像、OpenAI 对话生图、Gemini（Interactions & `:generateContent`）、BFL FLUX.2、MiniMax、本地 ComfyUI |
| 资产与存储 | `src/managers/image_assets.py`、`local_batch_manager.py`、`storage_manager.py`、`migration_manager.py` | 离线 Pillow 处理与批次恢复、托管参考图副本、存储扫描与可撤销回收区、`.imbackup` v3 备份迁移 |
| 持久化 | `src/config/database.py`、`encryption.py`、`providers.py` | SQLite WAL（schema v6）、AES-GCM 密钥加密、协议预置与三层能力合并 |

## 核心数据流

- **桌面端**：`QML 页面 → StudioBridge → QueueManager / LocalBatchManager → Adapter / image_assets → SQLite WAL`
- **CLI / MCP**：`whai CLI / MCP Server → generation_service → Adapter / image_assets → SQLite WAL`
- **跨进程同步**：桌面端通过 `Database.get_sync_fingerprint()` 定时轻量感知 CLI/MCP 新增记录与节点变动，自动刷新作品库与来源列表。

## 数据库与健康状态（Schema v6）

- `sources`：来源协议、URL、AES-GCM 密文 Key、`upload_config_json`、`extra_config_json`、`allow_agent_call`，以及健康状态字段 `health_status`（`healthy` / `unverified` / `auth_failed` / `endpoint_error`）、`last_checked_at`、`last_error`。修改连接配置保存时自动重置为 `unverified`。
- `source_models`：模型 ID、默认参数、`reference_image_enabled`、`capabilities_json`。
- `generation_history`：任务状态、多图路径、结构化诊断卡与来源标记 `origin`（`desktop` / `cli` / `mcp:<client>`）。
- `local_tool_items`：本机离线批处理队列与崩溃恢复状态（不随 `.imbackup` 跨机迁移）。

## 资产与安全约束

- **参考图与清理**：参考图按内容哈希保存在 `references/`，删除原作品不破坏历史/模板引用；存储清理保护所有持久化与活动引用、保留 24 小时内新文件、跳过符号链接与目录联接，支持跨重启撤销。
- **备份边界**：`.imbackup` v3 未压缩总量上限 2 GiB，默认剔除密钥与敏感请求头，支持 8 位以上密码加密携带密钥。
- **扩展约定**：新增协议在 `src/adapters/` 继承 `BaseAdapter` 并在 `src/adapters/__init__.py` 与 `src/config/providers.py` 注册；新增离线处理在 `image_assets.process_image()` 统一校验；新增 QML 模块需同步更新 `tools/pyinstaller_hooks/hook-PySide6.QtQml.py`。
