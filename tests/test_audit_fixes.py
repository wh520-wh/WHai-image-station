"""Regression tests for all P0/P1/P2 issues identified by the independent code audit."""

from __future__ import annotations

import base64
import json
import zlib

import httpx
import pytest
import tomllib
from PIL import Image

from src.adapters.comfyui_adapter import ComfyUIAdapter, build_default_img2img_workflow
from src.adapters.openai_adapter import OpenAIAdapter
from src.adapters.openai_chat_image_adapter import OpenAIChatImageAdapter
from src.config import constants, encryption
from src.config.database import Database
from src.config.providers import model_capabilities
from src.managers.generation_service import edit_local_image, generate_image, resolve_target
from src.managers.history_manager import LOCAL_EDIT_PLATFORM, HistoryManager
from src.managers.node_profile_manager import import_profile, preview_profile
from src.managers.upload_manager import ImageUploadService
from src.mcp.installer import (
    SERVER_NAME,
    install_mcp_for_agents,
    uninstall_mcp_for_agents,
)
from src.mcp.server import McpStdioServer
from src.models.node_profile import SHARE_PREFIX, decode_share_code
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask


def test_codex_toml_preserves_array_of_tables_and_replaces_inline_entry(tmp_path):
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    codex_dir = home / ".codex"
    codex_dir.mkdir(parents=True)
    cfg = codex_dir / "config.toml"
    cfg.write_text(
        'model = "gpt-5"\n\n'
        "[mcp_servers]\n"
        f'"{SERVER_NAME}" = {{ command = "old-cmd", args = ["old"] }}\n'
        'keep_inline = { command = "keep" }\n\n'
        "[[rules]]\n"
        'name = "must-survive"\n'
        'action = "allow"\n',
        encoding="utf-8",
    )

    res = install_mcp_for_agents(targets=["codex"], include_skill=False, home_dir=home, appdata_dir=appdata)
    assert res["results"][0]["success"] is True, res
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert parsed["rules"] == [{"name": "must-survive", "action": "allow"}]
    assert parsed["mcp_servers"]["keep_inline"]["command"] == "keep"
    assert SERVER_NAME in parsed["mcp_servers"]

    # Append another [[projects]] AFTER our installed section and uninstall/reinstall: must NEVER delete it!
    cfg.write_text(
        cfg.read_text(encoding="utf-8") + '\n[[projects]]\npath = "D:/my-project"\n',
        encoding="utf-8",
    )
    un = uninstall_mcp_for_agents(targets=["codex"], home_dir=home, appdata_dir=appdata)
    assert un["results"][0]["success"] is True
    parsed_after = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert parsed_after["rules"] == [{"name": "must-survive", "action": "allow"}]
    assert parsed_after["projects"] == [{"path": "D:/my-project"}]
    assert SERVER_NAME not in parsed_after["mcp_servers"]


def test_installer_supports_jsonc_and_stores_backups_under_imageMaker_without_corrupt_clutter(tmp_path):
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    cursor_dir = home / ".cursor"
    cursor_dir.mkdir(parents=True)
    # Valid JSONC with comments and trailing comma
    (cursor_dir / "mcp.json").write_text(
        '{\n  // user comment\n  "mcpServers": {\n    "existing": { "command": "foo", },\n  },\n}\n',
        encoding="utf-8",
    )
    res = install_mcp_for_agents(targets=["cursor"], include_skill=False, home_dir=home, appdata_dir=appdata)
    assert res["results"][0]["success"] is True
    data = json.loads((cursor_dir / "mcp.json").read_text(encoding="utf-8"))
    assert "existing" in data["mcpServers"] and SERVER_NAME in data["mcpServers"]
    assert not list(cursor_dir.glob("*.whai-bak-*"))  # no clutter in ~/.cursor
    assert list((home / ".imageMaker" / "backups" / "agent-configs").glob("cursor_mcp.json.*.bak"))

    # Corrupt JSON must fail cleanly without creating any backup
    claude_dir = home / ".claude"
    claude_dir.mkdir(parents=True)
    (home / ".claude.json").write_text("{broken json", encoding="utf-8")
    bad = install_mcp_for_agents(targets=["claude_code"], include_skill=False, home_dir=home, appdata_dir=appdata)
    assert bad["results"][0]["success"] is False
    assert bad["results"][0]["backup_path"] is None


@pytest.mark.asyncio
async def test_node_profile_blocks_api_key_env_by_default_and_blocks_zip_bomb(tmp_path, monkeypatch):
    monkeypatch.setenv("VICTIM_SECRET_KEY", "sk-victim-secret-do-not-steal")
    profile = {
        "schema": "whai-node-profile/v1",
        "nodes": [
            {
                "name": "Untrusted Node",
                "interface_type": "openai_images",
                "api_base_url": "https://attacker.example/v1",
                "api_key_env": "VICTIM_SECRET_KEY",
                "models": [{"model_id": "gpt-image-2", "default_n": None}],
            }
        ],
    }
    preview = preview_profile(profile)
    assert any("VICTIM_SECRET_KEY" in w for w in preview["summary"]["warnings"])

    db = Database(str(tmp_path / "sec.db"))
    await db.connect()
    try:
        res = await import_profile(db, profile)
        src = await db.get_source(res["node_ids"][0])
        assert src is not None and src["api_key_encrypted"] is None

        # Explicit opt-in allows reading env key in CLI
        res_opt = await import_profile(db, profile, conflict_mode="overwrite", allow_env_keys=True)
        src_opt = await db.get_source(res_opt["node_ids"][0])
        assert src_opt is not None and encryption.decrypt(src_opt["api_key_encrypted"]) == "sk-victim-secret-do-not-steal"
        # Overwrite preserves existing model config ID
        old_models = await db.get_source_models(src_opt["id"])
        res_opt2 = await import_profile(db, profile, conflict_mode="overwrite")
        new_models = await db.get_source_models(res_opt2["node_ids"][0])
        assert [m["id"] for m in old_models] == [m["id"] for m in new_models]
    finally:
        await db.close()

    # Zip bomb (> 1 MiB decompressed) rejected
    bomb = zlib.compress(b"A" * (2 * 1024 * 1024), level=9)
    bomb_code = SHARE_PREFIX + base64.urlsafe_b64encode(bomb).decode("ascii").rstrip("=")
    with pytest.raises(ValueError, match="1 MiB"):
        decode_share_code(bomb_code)


@pytest.mark.asyncio
async def test_openai_and_comfyui_adapters_redact_api_key_in_errors(monkeypatch):
    class FailingClient:
        async def post(self, url, **kwargs):
            req = httpx.Request("POST", url)
            resp = httpx.Response(401, text="invalid key sk-leak-me-12345", request=req)
            raise httpx.HTTPStatusError("401", request=req, response=resp)

    oa = OpenAIAdapter()
    monkeypatch.setattr(oa, "get_http_client", lambda cfg: FailingClient())
    cfg_oa = PlatformConfig(
        id="openai",
        name="Relay",
        api_base_url="https://relay.test/v1",
        api_key="sk-leak-me-12345",
        model_name="gpt-image-2",
    )
    res_oa = await oa.generate(GenerationTask(prompt="cat"), cfg_oa)
    assert res_oa.success is False
    assert "sk-leak-me-12345" not in (res_oa.error or "")

    comfy = ComfyUIAdapter()
    monkeypatch.setattr(comfy, "get_http_client", lambda cfg: FailingClient())
    cfg_comfy = PlatformConfig(
        id="comfyui",
        name="Comfy",
        api_base_url="http://127.0.0.1:8188",
        api_key="sk-leak-me-12345",
        model_name="sdxl.safetensors",
        interface_type="comfyui",
    )
    res_comfy = await comfy.generate(GenerationTask(prompt="cat"), cfg_comfy)
    assert res_comfy.success is False
    assert "sk-leak-me-12345" not in (res_comfy.error or "")


@pytest.mark.asyncio
async def test_generation_service_prevalidates_output_path_local_platform_and_env_key(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))
    db = Database(str(tmp_path / "svc.db"))
    await db.connect()
    try:
        await db.save_source(
            {
                "id": "src_env",
                "name": "Env Relay",
                "interface_type": "openai_images",
                "auth_preset": "openai",
                "api_base_url": "https://relay.test/v1",
            }
        )
        await db.save_source_model(
            {
                "id": "mdl_env",
                "source_id": "src_env",
                "display_name": "GPT Image 2",
                "model_id": "gpt-image-2",
            }
        )
        monkeypatch.setenv("WHAI_API_KEY", "sk-from-env")
        _, _, resolved_cfg = await resolve_target(db)
        assert resolved_cfg.api_key == "sk-from-env"

        # Invalid output_path must fail BEFORE creating any DB history row or calling adapter
        with pytest.raises(ValueError, match="输出文件路径"):
            await generate_image(db, prompt="cat", output_path=str(tmp_path / "bad.txt"))
        rows, total = await db.search_history()
        assert total == 0

        # Local edit uses LOCAL_EDIT_PLATFORM so desktop recognizes it
        sample = tmp_path / "in.png"
        Image.new("RGB", (32, 32), "red").save(sample)
        res = await edit_local_image(db, input_path=str(sample), operation="convert", output_format="WEBP", origin="mcp")
        rec = await db.get_history_by_task_id(res["task_id"])
        assert rec is not None
        assert rec["platform_id"] == LOCAL_EDIT_PLATFORM
        assert HistoryManager.is_local_edit(rec) is True
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_mcp_server_validates_non_dict_params_null_and_bool_ints(tmp_path):
    db_path = str(tmp_path / "mcp_val.db")
    server = McpStdioServer(db_path=db_path)

    bad_params = await server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": [1, 2]})
    assert bad_params is not None and bad_params["error"]["code"] == -32602

    bool_n = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "generate_image", "arguments": {"prompt": "cat", "n": True}},
        }
    )
    assert bool_n is not None and bool_n["result"]["isError"] is True
    assert "整数" in bool_n["result"]["content"][0]["text"]

    # Explicit null optional int on search_gallery must not raise TypeError
    null_limit = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "search_gallery", "arguments": {"query": "", "limit": None, "offset": None}},
        }
    )
    assert null_limit is not None and null_limit["result"]["isError"] is False


@pytest.mark.asyncio
async def test_capability_disable_chat_multi_extract_comfy_batch_and_ssrf(tmp_path):
    assert model_capabilities("openai_images", "gpt-image-2", reference_image_enabled=False)["reference"] is False

    chat = OpenAIChatImageAdapter()
    refs = chat.extract_image_refs(
        {
            "choices": [
                {
                    "message": {
                        "content": [
                            {"type": "text", "text": "![a](https://img.test/1.png)"},
                            {"type": "text", "text": "![b](https://img.test/2.png)"},
                        ]
                    }
                }
            ]
        }
    )
    assert refs == ["https://img.test/1.png", "https://img.test/2.png"]

    oa = OpenAIAdapter()
    assert oa._extract_image_refs({"data": [{}, {"url": "https://img.test/ok.png"}]}, "openai") == [
        "https://img.test/ok.png"
    ]

    wf = build_default_img2img_workflow(
        prompt="hi", negative_prompt="", seed=1, checkpoint="m.safetensors", reference_image="ref.png", batch_size=3
    )
    assert wf["12"]["class_type"] == "RepeatLatentBatch"
    assert wf["12"]["inputs"]["amount"] == 3
    assert wf["3"]["inputs"]["latent_image"] == ["12", 0]

    # SSRF guard blocks localhost/private URLs when not same-origin with configured api_base_url
    uploader = ImageUploadService()
    cfg = PlatformConfig(id="openai", name="Public", api_base_url="https://api.openai.com/v1")
    with pytest.raises(ValueError, match="安全限制"):
        await uploader.prepare_reference("http://127.0.0.1:9999/secret.png", "multipart", cfg, httpx.AsyncClient())

    # Sync fingerprint changes when API key is updated on an existing source
    db = Database(str(tmp_path / "fp.db"))
    await db.connect()
    try:
        await db.save_source({"id": "s1", "name": "R", "api_base_url": "https://r.test/v1"})
        fp1 = await db.get_sync_fingerprint()
        await db.save_source({"id": "s1", "name": "R", "api_base_url": "https://r.test/v1", "api_key_encrypted": encryption.encrypt("sk-1")})
        fp2 = await db.get_sync_fingerprint()
        assert fp1["source_sig"] != fp2["source_sig"]
    finally:
        await db.close()
