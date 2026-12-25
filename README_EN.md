# WHai Image Station

<img src="src/ui/assets/logo.png" width="96" height="96" alt="WHai Image Station Logo">

[简体中文](README.md) | **English**

A local-first unified AI image generation and processing hub combining a **QML / Qt Quick desktop studio**, the **`whai` CLI**, and a **zero-dependency native stdio MCP server**. All three share one SQLite WAL database, encrypted credentials, and local gallery — built both for visual batch creation and as a one-click image backend for AI coding agents. Primarily tested on Windows 10/11, with **experimental macOS support (Apple Silicon `.app` + CLI/MCP)** and zero-Qt Linux CLI/MCP.

> **Experimental macOS Support Notice**: The author does not have access to a physical Mac or macOS VM for interactive testing. macOS support (`.app` bundling, PingFang SC font, `⌘+Enter` hints, `~/Library/Application Support` agent paths, `~/.zshrc` PATH registration, and `open -a` launching) is verified via GitHub Actions `macos-latest` builds and offscreen smoke tests, **but may still be unstable on real macOS machines**. Issues and PRs from macOS users are welcome.

## Key Features

- **Unified Desktop, CLI & MCP**: Images generated or processed via the CLI or any AI agent flow automatically into the desktop gallery with origin tracking (`desktop` / `cli` / `mcp`) and usage statistics.
- **Multi-Protocol & Relay Compatibility**: Ships with official presets for OpenAI, Google Gemini, Black Forest Labs (FLUX.2), and MiniMax, plus full **New-API / One-API** support across `/v1/images/*`, `/v1/chat/completions` image generation, Gemini `:generateContent` relays, and automatic async `GET /v1/tasks/{task_id}` polling.
- **Multi-Image Reference Fusion & Mask Inpainting**: End-to-end support for up to 8 reference images and RGBA transparent-hole inpainting masks across OpenAI `/v1/images/edits` (`image[]` + `mask`), New-API chat/JSON relays, Gemini, MiniMax, and ComfyUI (`{{reference_image_1..N}}` / `{{mask_image}}`), complete with a built-in desktop mask brush editor, drag-and-drop, and clipboard paste.
- **Local ComfyUI Workflows**: Built-in default txt2img and img2img workflows plus custom ComfyUI API Workflow JSON support with `{{prompt}}` / `{{reference_image_1}}` / `{{mask_image}}` / `{{seed}}` template placeholders — zero API key required for local or LAN ComfyUI instances.
- **Structured Node Profiles & Read-Only Auto-Discovery**: Import and export sanitized `whai-node-profile/v1` JSON files or single-line `whai://node/v1/...` share codes; discover remote models and infer capabilities via read-only endpoints without triggering paid generation calls.
- **One-Click Multi-Agent MCP & Companion Skill Installer**: Automatically detects and configures 11 mainstream AI agents with stdio MCP (supporting `notifications/progress` stage heartbeats and immediate `notifications/cancelled` handling) and the proactive `whai-image-station` skill, with atomic writes, automatic config backups, and live `whai mcp doctor` verification.
- **Full Desktop Workbench & Offline Tools**: Queue-driven creation, database-backed gallery search, prompt templates, sequential task chains, zero-cost offline Pillow editing (convert, resize, compress, interactive crop, rotate), undoable storage cleanup, and `.imbackup` migration.

## Quick Start

### 1. Install

- **Lightweight CLI + MCP only (zero Qt dependency — Windows / macOS / Linux / WSL)**:

```bash
pip install git+https://github.com/wh520-wh/WHai-image-station.git
# or from a local checkout
pip install -e .
```

- **Full Install (QML Desktop Studio + CLI + MCP)**:

  - **Windows**: Download `WHai-image-station-*-win-x64.zip` from [GitHub Releases](https://github.com/wh520-wh/WHai-image-station/releases) (`WHai-image-station.exe` + `whai.exe`), or install from source:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[desktop]"
```

  - **macOS (Experimental — untested on real Mac hardware, may be unstable)**:
    - Download `WHai-image-station-*-macos-arm64.zip` from [GitHub Releases](https://github.com/wh520-wh/WHai-image-station/releases) to extract `WHai-image-station.app`. Because the bundle is not notarized with an Apple Developer certificate, run `xattr -cr /path/to/WHai-image-station.app` before first launch if Gatekeeper blocks it. The bundled CLI lives at `WHai-image-station.app/Contents/MacOS/whai` (run `install-cli` once to register it in `~/.zshrc`).
    - Or run from source (`chmod +x start.sh && ./start.sh`):

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[desktop]"
.venv/bin/python -m src.main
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

## Interactive CLI Workbench (`whai`)

Once registered on `PATH`, you can open CMD, PowerShell, or Git Bash in **any folder** and type `whai` to launch a lightweight interactive studio (similar to `claude`). Generated and edited images are saved directly into your **current working directory** using collision-free keyword + timestamp filenames (`whai_<keyword>_<timestamp>.png`) while automatically archiving into the shared desktop gallery.

### 1. Register Global `whai` on `PATH` (One-Time)

```powershell
# From source (or run `.\whai.exe install-cli` inside the portable Windows bundle)
.\.venv\Scripts\python.exe -m src.cli.main install-cli

# Check current registration status
whai install-cli --status
```

> Desktop users can also click **AI Integration → Tools → Register global `whai` on PATH**. Open a new terminal window afterward and run `whai` from any folder.

### 2. Run `whai` in Any Folder (First-Run Wizard + Lightweight TUI/REPL)

```powershell
cd D:\my-project\assets
whai
```

- **First-Run Setup Wizard**: If no active image source is configured yet, `whai` walks you through adding a New-API/One-API relay (with read-only model discovery), importing a `whai://node/v1/...` Node Profile, configuring an official provider, or connecting local ComfyUI — plus optional one-click AI Agent MCP & `PATH` setup. Re-run anytime with `whai setup` or `/setup`.
- **Interactive TUI/REPL**: Features a live bottom status bar, animated stage spinner with elapsed time (`Ctrl+C` cancels the active request without exiting the REPL), persistent up/down prompt history, `/` slash-command completion, and `@` / `@mask:` local image completion:
  - **Type any prompt and press Enter** to generate directly into the current folder (e.g. `./whai_minimalist_coffee_20261222_173509.png`).
  - **Multi-ref & local mask inpainting**: Type `@./subject.png @./scene.jpg blend into a cinematic poster` or `@./base.png @mask:./mask.png replace the masked region with neon signage`.

Common Slash Commands:

| Command | Action |
| --- | --- |
| `/model [index or id]` | List or switch the active default source & model |
| `/size 16:9` · `/quality 2K` · `/n 2` | Set size/aspect ratio, quality/resolution, and image count |
| `/format webp` · `/transparent on` | Switch output format and transparent background |
| `/ref ./a.png` · `/ref remove 1` · `/ref clear` | Attach/manage up to 8 reference images or clear all |
| `/mask ./m.png` · `/mask clear` | Attach or clear a local inpainting mask image |
| `/edit ./a.png resize 1280 webp` | Zero-cost offline editing (`resize` / `convert` / `compress` / `rotate` / `crop`) |
| `/out ./img` · `/local off` | Change output subfolder for this session, or archive to gallery only |
| `/open` · `/ui` | Open the last generated image / launch the desktop GUI in background |
| `/nodes` · `/mcp` · `/stats` · `/history` | Inspect sources, manage agent MCP, view usage stats and history |
| `/setup` · `/help` · `/exit` | Re-run setup wizard / show help / exit (`Ctrl+D` also exits) |

### 3. One-Shot Shortcuts & Scriptable Subcommands

You can also generate images directly in one command without typing `gen` (every command supports global `--json` for strict JSON output and `--db <path>`):

```powershell
# One-shot generation (saves whai_<keyword>_<timestamp>.png to CWD + archives to gallery)
whai "Minimalist Nordic ceramic coffee cup product photo, soft morning light"
whai --size 16:9 -n 2 "Sunrise over an alpine wooden cabin"

# Multi-image fusion & local mask inpainting (inline @files, repeatable -r, or --mask)
whai "@./person.png @./street.jpg Blend the subject naturally into the cyberpunk street"
whai -r ./person.png -r ./street.jpg -o ./fusion.png "Cinematic poster fusion"
whai -r ./hero.png --mask ./mask.png -o ./inpaint.png "Replace masked region with red neon sign"

# Archive to desktop gallery only without writing a copy into CWD
whai --no-local "Test prompt"

# Zero-cost offline local image editing (also writes directly into CWD by default)
whai edit ./hero.png --op resize --format WEBP --edge 1280 --quality 85
whai edit ./hero.png --op crop --crop 0.1,0.1,0.9,0.9 -o ./hero_crop.png

# Node management, read-only health check, auto-discovery & sanitized Node Profiles
whai node list
whai node test
whai models --configured-only
whai node add-preset new_api_images --name "MyRelay" --base-url "https://your-relay.example.com/v1"
whai node set-key "MyRelay" "your-api-key-here"
whai node discover "MyRelay" --apply
whai node export --nodes "MyRelay" --share-code
whai node import ./profile.json --dry-run
whai node import ./profile.json --conflict rename

# Search shared gallery, inspect stats, or launch desktop studio
whai gallery -q "coffee cup" --origin cli --limit 10
whai stats
whai ui
```

> Security note: Exports always strip API keys and sensitive headers. Imports block reading `api_key_env` environment variables by default unless `--allow-env-keys` is explicitly passed. Non-TTY pipes (e.g. `echo "a cat" | whai --json`) and scripted calls never block on interactive prompts.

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
| `generate_image` | Text-to-image, multi-image reference fusion (`reference_images`), and mask inpainting (`mask_image`) with progress heartbeats, cancellation, `output_path` copy, and 512px preview thumbnails |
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
│   ├── cli/             # Zero-Qt `whai` CLI, lightweight interactive TUI/REPL, and setup wizard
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
