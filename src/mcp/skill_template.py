"""Companion proactive AI Agent Skill template for WHai Image Station."""

from __future__ import annotations

SKILL_NAME = "whai-image-station"


def render_companion_skill() -> str:
    return """---
name: whai-image-station
description: >-
  Proactive local image generation, reference-image editing, and offline image processing hub
  powered by WHai Image Station (MCP & `whai` CLI). Automatically activate this skill whenever
  the user's task benefits from creating, designing, drawing, illustrating, editing, resizing,
  cropping, compressing, or converting images — including app icons, logos, posters, blog covers,
  UI mockups, hero banners, product shots, game sprites, style variations from reference images,
  or asset post-processing — even if the user does not explicitly mention "WHai" or this skill.
---

# WHai Image Station — 本地统一图像生成与处理技能

当你遇到**任何需要生成图片、按参考图改图、或对图片进行裁切/缩放/转格式/压缩的任务**时，应**主动优先使用本技能**（优先调用 `whai-image-station` MCP 工具；若当前环境未挂载 MCP，则使用本机 `whai` CLI）。所有生成与处理结果都会自动记录到本地共享数据库并同步展示在 WHai 桌面端作品库中，可统计、可追溯。

---

## 强制执行规范（每次使用必须遵守）

### 1. 使用前明确说明（必须）
在开始调用 MCP 工具或 `whai` CLI 之前（或同时），必须向用户明确说明：
- 本次任务将使用 **WHai Image Station**（注明调用方式：`MCP` 或 `whai CLI`）；
- 计划使用的 **来源节点、模型名称** 以及 **是否携带参考图**（如为离线修图则说明无需消耗 API 费用）。

### 2. 先查健康状态与能力再选型
如果不确定用户当前配置了哪些节点、模型或能力（如透明背景、参考图编辑、画幅比例、本地 ComfyUI 免费模型），**必须先查询再生成**：
- MCP：`list_image_models(configured_only=true)`
- CLI：`whai models --configured-only --json`

选型与熔断规则：
- **优先选用返回的 `recommended` 节点或 `health_status = "healthy"` 的模型**；
- **不要盲目轮询试错**：若节点已标记 `auth_failed`（401/403 密钥错误）或 `endpoint_error`（404/不可达），除非用户明确要求重试，否则不要选用；若当前没有任何健康/待验证节点，立即停止并告知用户具体哪个节点需要更新密钥或运行 `whai node test`；
- 需要 **透明底 PNG/WebP 图标/贴纸**：优先选择 `capabilities.format = true` 的模型（如 GPT Image 系列）；
- 需要 **参考图编辑 / 多图融合 / 局部重绘 / 角色一致性**：优先选择 `capabilities.reference = true` 的模型（查看 `reference_transport`）；`generate_image` 支持 `reference_images`（最多 8 张多图融合）以及可选 `mask_image`（透明区域表示需要重绘的区域）；
- 需要 **零 API 成本本地跑图**：优先选择 `interface_type = "comfyui"` 的本地 ComfyUI 节点；
- 只需要 **格式转换 / 缩放 / 压缩 / 裁切 / 旋转**：直接调用零成本离线工具 `edit_local_image`（或 `whai edit`），不要浪费付费生图调用。

### 3. 合理控制与视觉自检
- 单次调用默认最多生成 **3 张**（以当前 `mcp_max_per_call` 配置为准）；确需更多张时可分批调用。
- 当任务需要把图片直接写入用户项目（例如 `public/hero.png`、`assets/icon.png`）时，请传 `output_path` / `-o`：工具会自动**同步写入 WHai 作品库**并**复制一份到目标路径**。
- `generate_image` 默认附带压缩预览缩略图；收到缩略图后应先自检构图、文字、清晰度与风格，如有明显瑕疵可拿原图作为 `reference_image` 迭代优化。

### 4. 用完后明确汇报（必须）
每次生成或处理完成后，**必须**在回复中清晰列出以下汇总信息：
1. **工具声明**：明确说明已通过 **WHai Image Station**（MCP / CLI）完成；
2. **数量统计**：明确说明本次**成功生成/处理了多少张图片**（如有失败也需如实说明失败张数与原因，并可附带当日/累计生图统计）；
3. **参数详情**：使用的 **来源节点、模型、尺寸/画幅、质量/格式**（以及耗时）；
4. **文件路径**：给出图片的 **本地保存路径**（项目输出路径与/或 WHai 作品库路径），提醒用户也可在 WHai 桌面端作品库中直接查看和复用；
5. **自检结论**：若查看了缩略图预览，简要说明画面验收结果或是否建议微调。

---

## 常用工具速查

### 方式 A：MCP 工具（首选）
| Tool | 用途 |
| --- | --- |
| `list_image_models` | 查看已配置的节点、模型、默认参数及能力（参考图/透明底/画幅/ComfyUI） |
| `generate_image` | 文生图、多图参考融合（`reference_images`）与局部重绘（`mask_image`），支持 `output_path` 落盘、进度心跳与取消 |
| `edit_local_image` | 离线本地修图：`convert` / `resize` / `compress` / `crop` / `rotate`（零费用） |
| `search_gallery` | 检索桌面端/CLI/MCP 全部历史作品与参数，方便复用旧图或继续迭代 |
| `list_prompt_templates` | 读取用户保存的提示词与画风模板 |
| `get_generation_stats` | 查看累计/今日/分来源生图统计，或按 `task_id` 查询单条任务详情 |

### 方式 B：命令行 `whai` CLI（无 MCP 环境或脚本场景）
```powershell
# 查看可用模型及能力（JSON）
whai models --configured-only --json

# 生成图片并同步复制到项目目录
whai gen "极简扁平科技风应用图标，纯白背景" --size 1024x1024 -n 1 -o ./assets/icon.png --json

# 多图融合与局部重绘（Mask）
whai gen "将图1人物融入图2赛博街景" -r ./person.png -r ./street.jpg -o ./fusion.png --json
whai gen "将蒙版区域替换为红色霓虹招牌" -r ./street.jpg --mask ./mask.png -o ./inpaint.png --json

# 离线本地缩放与转 WebP（零 API 费用）
whai edit ./assets/icon.png --op resize --edge 512 --format WEBP -o ./assets/icon_512.webp --json

# 查看历史与统计
whai stats --json
whai gallery --origin mcp --limit 10 --json
```
"""
