# WHai Image Station

<img src="src/ui/assets/logo.png" width="96" height="96" alt="WHai Image Station Logo">

[简体中文](README.md) | **English**

A local-first unified AI image generation and processing hub combining a **QML / Qt Quick desktop studio**, the **`whai` CLI**, and a **zero-dependency native stdio MCP server**. All three share one SQLite WAL database, encrypted credentials, and local gallery — built both for visual batch creation and as a one-click image backend for AI coding agents. Supports Windows 10/11 (CLI & MCP run cross-platform on Python 3.10+).

## Key Features

- **Unified Desktop, CLI & MCP**: Images generated or processed via the CLI or any AI agent flow automatically into the desktop gallery with origin tracking (`desktop` / `cli` / `mcp`) and usage statistics.
- **Multi-Protocol & Relay Compatibility**: Ships with official presets for OpenAI, Google Gemini, Black Forest Labs (FLUX.2), and MiniMax, plus full **New-API / One-API** support across `/v1/images/*`, `/v1/chat/completions` image generation, Gemini `:generateContent` relays, and automatic async `GET /v1/tasks/{task_id}` polling.
- **Flexible Reference Image & Upload Pipeline**: Configure per-model reference image support, `extra_body` pass-through, and four reference transports (`multipart` / `data_uri` / `base64_json` / `url_only`), including provider file uploads and custom HTTP upload endpoints.
- **Local ComfyUI Workflows**: Built-in default txt2img and img2img workflows plus custom ComfyUI API Workflow JSON support with `{{prompt}}` / `{{seed}}` template placeholders — zero API key required for local or LAN ComfyUI instances.
- **Structured Node Profiles & Read-Only Auto-Discovery**: Import and export sanitized `whai-node-profile/v1` JSON files or single-line `whai://node/v1/...` share codes; discover remote models and infer capabilities via read-only endpoints without triggering paid generation calls.
- **One-Click Multi-Agent MCP & Companion Skill Installer**: Automatically detects and configures 11 mainstream AI agents with stdio MCP and the proactive `whai-image-station` skill, with atomic writes, automatic config backups, and live `whai mcp doctor` verification.
- **Full Desktop Workbench & Offline Tools**: Queue-driven creation, database-backed gallery search, prompt templates, sequential task chains, zero-cost offline Pillow editing (convert, resize, compress, interactive crop, rotate), undoable storage cleanup, and `.imbackup` migration.

## Quick Start

### 1. Install

On Windows, double-click `start.bat`, or set up a virtual environment manually:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

On Linux / macOS:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

### 2. Launch Desktop Studio or CLI

```powershell
# Launch the QML / Qt Quick desktop studio
.\.venv\Scripts\python.exe -m src.main

# Run the whai CLI (or run `whai` directly after installing the package)
.\.venv\Scripts\python.exe -m src.cli.main --help
```

> First launch populates keyless official presets. Opening the app and saving settings never trigger paid API requests; generation costs are billed by your chosen API provider. Local ComfyUI and offline image editing incur zero API cost.

## Supported Protocols & Presets

| Preset Key | Protocol Type | Default Endpoint | Notes |
| --- | --- | --- | --- |
| `openai` | `openai_images` | `https://api.openai.com/v1` | GPT Image 2.5 Flare / Sunburst, GPT Image 2, GPT Image 1 Mini |
| `gemini` | `gemini` | `https://generativelanguage.googleapis.com/v1beta` | Nano Banana 2.1 / Pro / 2 Lite (Lite supports 1K only) |
| `bfl` | `bfl` | `https://api.bfl.ai/v1` | FLUX.2 Pro / Max / Klein 4B with automatic async polling |
| `minimax` | `minimax` | `https://api.minimax.io/v1` | MiniMax Image-01 with character reference support |
| `new_api_images` | `openai_images` | `https://your-relay.example.com/v1` | New-API / One-API images API (edits, 4 reference transports, async task polling) |
| `new_api_chat` | `openai_chat_image` | `https://your-relay.example.com/v1` | New-API / One-API `/v1/chat/completions` image generation |
| `new_api_gemini` | `gemini_generate_content` | `https://your-relay.example.com/v1beta` | New-API / One-API Gemini `:generateContent` relay |
| `comfyui` | `comfyui` | `http://127.0.0.1:8188` | Local or LAN ComfyUI workflows (no API key required) |
| Custom | `custom` | Any full endpoint URL | Direct OpenAI-compatible image request to a custom URL |

## CLI Reference (`whai`)

Every command supports global flags `--json` (strict JSON output for scripts and agents) and `--db <path>` (defaults to `~/.imageMaker/data.db`, shared with the desktop app).

### Node Management, Auto-Discovery & Node Profiles

```powershell
# List sources and ready models
whai node list
whai models --configured-only

# Add a relay or local ComfyUI preset and encrypt its API key locally
whai node add-preset new_api_images --name "MyRelay" --base-url "https://your-relay.example.com/v1"
whai node set-key "MyRelay" "your-api-key-here"

# Read-only model discovery & capability inference (no paid generation calls)
whai node discover "MyRelay" --apply

# Export / import sanitized Node Profiles (JSON file or single-line whai://node/v1/... share code)
whai node export --nodes "MyRelay" --share-code
whai node import ./profile.json --dry-run
whai node import ./profile.json --conflict rename
```

> Security note: Exports always strip API keys and sensitive headers. Imports block reading `api_key_env` environment variables by default unless `--allow-env-keys` is explicitly passed.

### Generation, Reference Editing & Offline Processing

```powershell
# Text-to-image (auto-synced to desktop gallery; optional -o copies output to your project)
whai gen "Minimalist Nordic ceramic coffee cup product photo, soft morning light" -s "MyRelay" -m "gpt-image-1" --size 1024x1024 -o ./hero.png

# Reference image editing (accepts local image path or HTTP/HTTPS URL)
whai gen "Place the cup on a sunlit alpine wooden terrace, keep the subject unchanged" -s "MyRelay" -r ./hero.png -o ./hero_edit.png

# Zero-cost offline local image editing (convert / resize / compress / crop / rotate)
whai edit ./hero.png --op resize --format WEBP --edge 1280 --quality 85 -o ./hero_web.webp
whai edit ./hero.png --op crop --crop 0.1,0.1,0.9,0.9 -o ./hero_crop.png

# Search shared gallery and inspect usage stats
whai gallery -q "coffee cup" --origin cli --limit 10
whai stats
```

## MCP Server & One-Click AI Agent Integration

WHai Image Station includes a native async JSON-RPC 2.0 `stdio` MCP server (`2025-03-26` / `2024-11-05`) with zero heavy MCP SDK dependencies. Manage it from the desktop **AI Integration** page or via CLI:

```powershell
# Detect installed AI agents and current MCP / Skill status
whai mcp status

# One-click install MCP + companion Skill into all detected agents
whai mcp install --all

# Spawn a real MCP subprocess and verify initialize + tools/list handshake
whai mcp doctor

# Manage the companion Skill or uninstall MCP entries
whai skill status
whai skill install
whai mcp uninstall
```

### Supported AI Agents (11)

`Antigravity`, `Claude Code`, `Claude Desktop`, `Codex CLI`, `Cursor`, `Windsurf`, `VS Code (Copilot)`, `Gemini CLI`, `Kiro`, `Kimi CLI`, and `Qoder` (plus companion Skill sync to per-agent skill folders and `~/.agents/skills/`).

- Config files are updated atomically with automatic timestamped backups under `~/.imageMaker/backups/agent-configs/`.
- On Windows, a UTF-8 terminal CLI shim is generated at `~/.imageMaker/bin/whai.cmd`, while MCP configs always point directly to a native executable (`whai.exe` in packaged builds or `.venv` Python in source installs) for clean `stdio` compatibility.

### Exposed MCP Tools (6)

| Tool | Description |
| --- | --- |
| `list_image_models` | List agent-enabled sources, models, protocols, and capabilities (reference editing, transparency, negative prompt, seed) |
| `generate_image` | Generate or edit images, save into the shared gallery, optionally copy to `output_path`, and return compact 512px JPEG preview thumbnails |
| `edit_local_image` | Run offline Pillow image processing (`convert`, `resize`, `compress`, `crop`, `rotate`) at zero API cost |
| `search_gallery` | Search shared history by keyword, status, or origin (`desktop` / `cli` / `mcp`) |
| `list_prompt_templates` | Retrieve saved prompt and style templates for consistent visual output |
| `get_generation_stats` | Inspect total/today generation counts by origin and source, or fetch a single task by `task_id` |

### Guardrails & Proactive Companion Skill

- Single-call cap defaults to `3` images (`mcp_max_per_call`). Hourly and daily caps default to `0` (unlimited) and can be enabled anytime. Each source has an independent `Allow AI Agent Call` toggle.
- The companion `whai-image-station` skill guides AI agents to proactively use WHai Image Station for image tasks, state the chosen source/model beforehand, and report exact generated counts and local paths afterward.

## Desktop Workbench Overview

- **Create**: Source/model switcher, capability-aware controls, reference images, transparency, templates, `Ctrl + Enter` queueing, and live queue preview.
- **Gallery**: Paginated SQLite search, origin filter (`All` / `Desktop` / `CLI` / `MCP`), zoom/rotate viewer, parameter reuse, and batch export/tag/category/delete.
- **Prompts**: Save and reload reusable prompts, parameters, and model bindings.
- **Tools**: Batch offline image processor (drag-and-drop, convert, resize, compress, interactive crop, rotate) and sequential multi-prompt workflows with pause/resume/stop.
- **Sources**: Manage official presets, New-API / One-API relays, and local ComfyUI with structured reference upload forms, model auto-discovery, and Node Profile import/export.
- **AI Integration**: One-click agent onboarding, live MCP diagnostics, rate/batch guardrails, usage stats by origin, and companion Skill management.
- **Settings**: Light/dark theme, reduced motion, concurrency limits, undoable storage cleanup (`trash`), and `.imbackup` backup/migration.

## Data, Security & Backups

- **Default Paths**: Database at `~/.imageMaker/data.db` (SQLite WAL), generated images at `~/Pictures/imageMaker/generations`, offline edits in sibling `edits/`, managed reference copies in `references/`.
- **Credential Storage**: API keys are encrypted locally with AES-GCM using a machine-derived key to avoid plaintext storage. For cross-machine migration, use password-encrypted `.imbackup` exports.
- **Backup & Migration**: `.imbackup` v3 bundles images, history, templates, sources, models, workflows, settings, and reference copies (2 GiB uncompressed archive limit). Secrets and sensitive headers are excluded by default unless encrypted with an 8+ character password.

## Directory Structure

```text
WHai-image-station/
├── src/
│   ├── adapters/        # Official, New-API/One-API (Images/Chat/Gemini), and ComfyUI adapters
│   ├── cli/             # Zero-Qt `whai` CLI implementation
│   ├── config/          # SQLite schema migrations, presets, capabilities, and encryption
│   ├── managers/        # Queue, headless generation service, discovery, upload, profiles, backups, storage
│   ├── mcp/             # Native async stdio MCP server, multi-agent installer, and skill template
│   ├── models/          # Source, Node Profile, task, and capability models
│   ├── ui/              # QML / Qt Quick desktop pages, shared components, and assets
│   ├── desktop.py       # Python-to-QML StudioBridge layer
│   ├── main.py          # Desktop studio entry point
│   └── cli_main.py      # Packaged `whai.exe` CLI entry point
├── tests/               # Offline unit, MCP/CLI, QML integration, and regression tests
├── tools/               # UI preview capture, offline benchmark, and icon generation scripts
├── docs/                # Architecture notes, developer guide, and performance baseline
├── build.py             # Dual-executable PyInstaller build script
└── WHai-image-station.spec
```

## Development, Verification & Packaging

```powershell
# Install dev tools and run the offline test suite + static checks
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
$env:QT_QPA_PLATFORM="offscreen"
$env:QT_QUICK_BACKEND="software"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check src
.\.venv\Scripts\python.exe -m pyright --pythonpath .\.venv\Scripts\python.exe src

# Capture offline UI previews and run live MCP handshake check
.\.venv\Scripts\python.exe tools/preview_ui.py --output .imageMaker/preview
.\.venv\Scripts\python.exe -m src.cli.main mcp doctor
```

Build the standalone Windows bundle (produces both `WHai-image-station.exe` GUI and `whai.exe` CLI/MCP sharing `_internal`, no Python installation required on the target machine):

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[build]"
.\.venv\Scripts\python.exe build.py
```

Output directory: `dist/WHai-image-station/` (distribute the entire folder). The legacy Widgets UI remains available via `python -m src.main --widgets`. See [docs/performance-baseline.md](docs/performance-baseline.md) for offline benchmark methodology and results.

## License

MIT — see [LICENSE](LICENSE).
