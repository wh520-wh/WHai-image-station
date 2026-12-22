"""Tests for headless generation service, whai CLI, native stdio MCP server, live doctor, and multi-agent installer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import tomllib
from PIL import Image

from src.adapters import get_adapter, init_adapters
from src.adapters.base import GenerationResult
from src.cli.main import main as cli_main
from src.config import constants, encryption
from src.config.database import Database
from src.managers.generation_service import generate_image
from src.mcp.installer import (
    SERVER_NAME,
    detect_agents,
    doctor_mcp,
    install_companion_skill,
    install_mcp_for_agents,
    uninstall_mcp_for_agents,
)
from src.mcp.server import McpStdioServer
from src.mcp.skill_template import SKILL_NAME, render_companion_skill


async def _seed_ready_source(db: Database, *, allow_agent_call: int = 1) -> tuple[str, str]:
    await db.save_source(
        {
            "id": "src_ready",
            "name": "Test Relay",
            "interface_type": "openai_images",
            "auth_preset": "openai",
            "api_base_url": "https://relay.test/v1",
            "api_key_encrypted": encryption.encrypt("sk-test-secret-999"),
            "allow_agent_call": allow_agent_call,
        }
    )
    await db.save_source_model(
        {
            "id": "mdl_ready",
            "source_id": "src_ready",
            "display_name": "GPT Image 2",
            "model_id": "gpt-image-2",
            "default_size": "1024x1024",
            "default_quality": "high",
            "reference_image_enabled": True,
        }
    )
    return "src_ready", "mdl_ready"


def _make_png(path: Path, color: str = "blue"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path, format="PNG")


@pytest.mark.asyncio
async def test_mcp_server_protocol_tools_preview_stats_and_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))
    db_path = str(tmp_path / "studio.db")
    db = Database(db_path)
    await db.connect()
    await _seed_ready_source(db)
    await db.close()

    init_adapters()
    adapter = get_adapter("openai")
    assert adapter is not None

    async def fake_generate(task, config):
        n = int(task.params.get("n", 1))
        paths = []
        for idx in range(n):
            p = tmp_path / "gen" / f"{task.id}_{idx + 1}.png"
            _make_png(p, "green")
            paths.append(str(p))
        return GenerationResult(success=True, image_paths=paths)

    monkeypatch.setattr(adapter, "generate", fake_generate)

    progress_events = []

    async def capture_notification(msg):
        progress_events.append(msg)

    server = McpStdioServer(db_path=db_path, send_notification=capture_notification)

    init_resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "Antigravity"}},
        }
    )
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "whai-image-station"
    assert server.origin_tag == "mcp:antigravity"

    tools_resp = await server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert tools_resp is not None
    tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
    assert set(tool_names) == {
        "list_image_models",
        "generate_image",
        "edit_local_image",
        "search_gallery",
        "list_prompt_templates",
        "get_generation_stats",
    }

    # Exceeding default max_per_call=3 should be blocked clearly.
    over_limit = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "generate_image", "arguments": {"prompt": "cat", "n": 4}},
        }
    )
    assert over_limit is not None and over_limit["result"]["isError"] is True
    assert "3" in over_limit["result"]["content"][0]["text"]

    # Generating 2 images with output_path should succeed, copy files, attach thumbnails, and track origin/stats.
    out_file = tmp_path / "project" / "hero.png"
    gen_resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "generate_image",
                "arguments": {"prompt": "minimalist logo", "n": 2, "output_path": str(out_file)},
                "_meta": {"progressToken": "tok-1"},
            },
        }
    )
    assert gen_resp is not None and gen_resp["result"]["isError"] is False
    blocks = gen_resp["result"]["content"]
    meta = json.loads(blocks[0]["text"])
    assert meta["success"] is True
    assert meta["count"] == 2
    assert meta["origin"] == "mcp:antigravity"
    assert meta["stats_snapshot"]["mcp_total_images"] == 2
    assert len(blocks) == 3  # 1 text + 2 preview image thumbnails
    assert blocks[1]["type"] == "image" and blocks[1]["mimeType"] == "image/jpeg"
    assert Path(meta["output_paths"][0]).is_file()
    assert Path(meta["output_paths"][1]).is_file()
    assert len(progress_events) >= 2

    # Offline local edit tool
    edit_out = tmp_path / "project" / "hero_small.webp"
    edit_resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "edit_local_image",
                "arguments": {
                    "input_path": meta["output_paths"][0],
                    "operation": "resize",
                    "output_format": "WEBP",
                    "edge": 64,
                    "output_path": str(edit_out),
                },
            },
        }
    )
    assert edit_resp is not None and edit_resp["result"]["isError"] is False
    assert edit_out.is_file()

    # Stats & gallery search reflect shared history
    stats_resp = await server.handle_message(
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "get_generation_stats", "arguments": {}}}
    )
    assert stats_resp is not None
    stats_data = json.loads(stats_resp["result"]["content"][0]["text"])["stats"]
    assert stats_data["total_tasks"] == 2  # 1 gen task + 1 edit task
    assert stats_data["by_origin"]["mcp"]["images"] == 3  # 2 generated + 1 edited


@pytest.mark.asyncio
async def test_allow_agent_call_blocks_restricted_source(tmp_path):
    db = Database(str(tmp_path / "restricted.db"))
    await db.connect()
    try:
        await _seed_ready_source(db, allow_agent_call=0)
        with pytest.raises(ValueError, match="没有可用的激活来源|不允许 AI"):
            await generate_image(db, prompt="test", source="Test Relay", agent_only=True, origin="mcp")
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_live_mcp_subprocess_doctor_handshake(tmp_path):
    report = await doctor_mcp(db_path=str(tmp_path / "doctor.db"))
    assert report["ok"] is True, report
    assert "generate_image" in report["tools"]
    assert "list_image_models" in report["tools"]
    assert len(report["tools"]) == 6


def test_whai_cli_node_models_edit_stats_and_skill(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))
    db_path = str(tmp_path / "cli.db")

    assert cli_main(["--db", db_path, "--json", "node", "add-preset", "comfyui", "--name", "My Comfy"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["success"] is True and out["name"] == "My Comfy"

    assert cli_main(["--db", db_path, "--json", "models", "--configured-only"]) == 0
    models = json.loads(capsys.readouterr().out)
    assert any(m["source_name"] == "My Comfy" and m["interface_type"] == "comfyui" for m in models)

    assert cli_main(["--db", db_path, "--json", "node", "export", "--nodes", "My Comfy", "--share-code"]) == 0
    share_code = json.loads(capsys.readouterr().out)["share_code"]
    assert share_code.startswith("whai://node/v1/")

    assert cli_main(["--db", db_path, "--json", "node", "import", share_code, "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["summary"]["node_count"] == 1

    sample = tmp_path / "sample.png"
    _make_png(sample, "purple")
    edited = tmp_path / "edited.webp"
    assert cli_main(["--db", db_path, "--json", "edit", str(sample), "--op", "convert", "--format", "WEBP", "-o", str(edited)]) == 0
    edit_res = json.loads(capsys.readouterr().out)
    assert edit_res["success"] is True and edited.is_file()

    assert cli_main(["--db", db_path, "--json", "stats"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["by_origin"]["cli"]["images"] == 1

    assert cli_main(["skill", "show"]) == 0
    skill_md = capsys.readouterr().out
    assert "whai-image-station" in skill_md


def test_multi_agent_mcp_and_skill_installer_isolated(tmp_path):
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    # Simulate installed agent directories & pre-existing user configs that MUST be preserved.
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".gemini" / "config" / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"other-server": {"command": "other"}}}), encoding="utf-8"
    )
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text(
        'model = "gpt-5"\n\n[mcp_servers.existing]\ncommand = "keep-me"\n', encoding="utf-8"
    )
    (home / ".cursor").mkdir(parents=True)
    (home / ".claude").mkdir(parents=True)
    (home / ".kiro" / "settings").mkdir(parents=True)
    (home / ".kimi").mkdir(parents=True)
    (home / ".qoder").mkdir(parents=True)
    (home / ".codeium" / "windsurf").mkdir(parents=True)
    (appdata / "Claude").mkdir(parents=True)
    (appdata / "Code" / "User").mkdir(parents=True)
    (home / ".agents" / "skills").mkdir(parents=True)

    before = detect_agents(home_dir=home, appdata_dir=appdata)
    assert all(not a["mcp_installed"] for a in before)
    assert sum(1 for a in before if a["detected"]) >= 10

    installed = install_mcp_for_agents(all_detected=True, include_skill=True, home_dir=home, appdata_dir=appdata)
    assert all(r["success"] for r in installed["results"])
    assert Path(installed["shim_path"]).is_file()

    # Verify Antigravity preserved existing server & created backup under ~/.imageMaker/backups/agent-configs
    agy_cfg = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert "other-server" in agy_cfg["mcpServers"]
    assert SERVER_NAME in agy_cfg["mcpServers"]
    assert list((home / ".imageMaker" / "backups" / "agent-configs").glob("antigravity_mcp_config.json.*.bak"))

    # Verify Codex TOML parses cleanly and preserved existing keys & sections
    codex_toml = tomllib.loads((home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert codex_toml["model"] == "gpt-5"
    assert codex_toml["mcp_servers"]["existing"]["command"] == "keep-me"
    assert SERVER_NAME in codex_toml["mcp_servers"]

    # Verify VS Code uses `servers` + `type: stdio`
    vscode_cfg = json.loads((appdata / "Code" / "User" / "mcp.json").read_text(encoding="utf-8"))
    assert vscode_cfg["servers"][SERVER_NAME]["type"] == "stdio"

    # Verify companion proactive Skill was installed to universal and agent skill roots
    universal_skill = home / ".agents" / "skills" / SKILL_NAME / "SKILL.md"
    assert universal_skill.is_file()
    skill_text = universal_skill.read_text(encoding="utf-8")
    assert "使用前明确说明" in skill_text
    assert "用完后明确汇报" in skill_text
    assert "多少张" in skill_text
    assert "主动优先使用" in skill_text
    assert (home / ".gemini" / "config" / "skills" / SKILL_NAME / "SKILL.md").is_file()
    assert (home / ".claude" / "skills" / SKILL_NAME / "SKILL.md").is_file()
    assert (home / ".codex" / "skills" / SKILL_NAME / "SKILL.md").is_file()
    assert render_companion_skill() == skill_text

    # Verify uninstall removes only our entry and keeps existing configs intact
    uninstalled = uninstall_mcp_for_agents(home_dir=home, appdata_dir=appdata)
    assert all(r["success"] for r in uninstalled["results"])
    agy_after = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert "other-server" in agy_after["mcpServers"]
    assert SERVER_NAME not in agy_after["mcpServers"]
    codex_after = tomllib.loads((home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert "existing" in codex_after["mcp_servers"]
    assert SERVER_NAME not in codex_after["mcp_servers"]

    # Verify standalone skill installer works too
    sk = install_companion_skill(targets=["agents_universal"], home_dir=home)
    assert sk["results"][0]["success"] is True
