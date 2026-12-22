"""Tests for DB v6 node health tracking, strict credential pre-flight, read-only probing, passive learning, and MCP ranking."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from src.adapters import get_adapter, init_adapters
from src.adapters.base import GenerationResult
from src.config import constants, encryption
from src.config.database import Database
from src.managers.discovery_manager import classify_generation_error_health, probe_source_health
from src.managers.generation_service import (
    generate_image,
    is_source_configured,
    list_available_models,
    pick_recommended_model,
    resolve_target,
)
from src.mcp.server import McpStdioServer


def _make_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), "green").save(path, format="PNG")


def test_strict_is_source_configured_rejects_placeholders_corrupt_keys_and_non_auth_headers():
    # Placeholder URL is never considered configured even with a key
    assert not is_source_configured(
        {
            "api_base_url": "https://your-relay.example.com/v1",
            "auth_preset": "openai",
            "api_key_encrypted": encryption.encrypt("real-key"),
        }
    )

    # Non-auth custom header (e.g. User-Agent) must NOT pass as configured
    assert not is_source_configured(
        {
            "api_base_url": "https://relay.test/v1",
            "auth_preset": "openai",
            "api_key_encrypted": None,
            "custom_headers": json.dumps({"User-Agent": "WHai"}),
        }
    )

    # Real auth custom header DOES pass
    assert is_source_configured(
        {
            "api_base_url": "https://relay.test/v1",
            "auth_preset": "openai",
            "api_key_encrypted": None,
            "custom_headers": json.dumps({"X-API-Key": "valid-token"}),
        }
    )

    # Corrupted ciphertext that fails decryption must NOT pass
    assert not is_source_configured(
        {
            "api_base_url": "https://relay.test/v1",
            "auth_preset": "openai",
            "api_key_encrypted": "not-valid-base64-ciphertext!!!",
        }
    )

    # Encrypted whitespace-only key must NOT pass
    assert not is_source_configured(
        {
            "api_base_url": "https://relay.test/v1",
            "auth_preset": "openai",
            "api_key_encrypted": encryption.encrypt("   "),
        }
    )

    # Keyless local ComfyUI passes
    assert is_source_configured(
        {
            "api_base_url": "http://127.0.0.1:8188",
            "auth_preset": "none",
            "api_key_encrypted": None,
        }
    )


def test_classify_generation_error_health():
    assert classify_generation_error_health("HTTP 401 Unauthorized: Invalid API key")[0] == "auth_failed"  # type: ignore[index]
    assert classify_generation_error_health("HTTP 403 Forbidden")[0] == "auth_failed"  # type: ignore[index]
    assert classify_generation_error_health("HTTP 404 Not Found")[0] == "endpoint_error"  # type: ignore[index]
    assert classify_generation_error_health("ConnectError: connection refused")[0] == "endpoint_error"  # type: ignore[index]
    # Transient rate limit or content safety should not poison source health
    assert classify_generation_error_health("HTTP 429 Too Many Requests") is None
    assert classify_generation_error_health("safety policy rejected prompt") is None


@pytest.mark.asyncio
async def test_probe_source_health_modes():
    def make_client(status_code: int, body: dict | str):
        def handler(request: httpx.Request) -> httpx.Response:
            if isinstance(body, dict):
                return httpx.Response(status_code, json=body)
            return httpx.Response(status_code, text=body)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    relay_src = {
        "api_base_url": "https://relay.test/v1",
        "interface_type": "openai_images",
        "auth_preset": "openai",
    }

    async with make_client(200, {"data": [{"id": "gpt-image-2.6"}, {"id": "flux-pro"}]}) as client:
        ok = await probe_source_health(relay_src, api_key="secret-token-xyz", client=client)
        assert ok["ok"] is True
        assert ok["health_status"] == "healthy"
        assert ok["model_count"] == 2

    async with make_client(401, "Invalid secret-token-xyz") as client:
        bad = await probe_source_health(relay_src, api_key="secret-token-xyz", client=client)
        assert bad["ok"] is False
        assert bad["health_status"] == "auth_failed"
        assert "secret-token-xyz" not in bad["message"]

    # Relay hiding /models (404) stays unverified instead of falsely marked broken
    async with make_client(404, "not found") as client:
        hidden = await probe_source_health(relay_src, api_key="secret-token-xyz", client=client)
        assert hidden["ok"] is True
        assert hidden["health_status"] == "unverified"

    # ComfyUI 404 IS endpoint_error
    comfy_src = {"api_base_url": "http://127.0.0.1:8188", "interface_type": "comfyui", "auth_preset": "none"}
    async with make_client(404, "not found") as client:
        bad_comfy = await probe_source_health(comfy_src, client=client)
        assert bad_comfy["ok"] is False
        assert bad_comfy["health_status"] == "endpoint_error"


@pytest.mark.asyncio
async def test_db_health_auto_reset_passive_learning_and_mcp_ranking(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))

    db_path = str(tmp_path / "health.db")
    db = Database(db_path)
    await db.connect()
    try:
        await db.save_source(
            {
                "id": "src_bad",
                "name": "Alpha Broken",
                "interface_type": "openai_images",
                "auth_preset": "openai",
                "api_base_url": "https://bad.test/v1",
                "api_key_encrypted": encryption.encrypt("bad-key"),
            }
        )
        await db.save_source_model(
            {"id": "mdl_bad", "source_id": "src_bad", "display_name": "BadModel", "model_id": "gpt-image-2"}
        )

        await db.save_source(
            {
                "id": "src_good",
                "name": "Zeta Healthy",
                "interface_type": "openai_images",
                "auth_preset": "openai",
                "api_base_url": "https://good.test/v1",
                "api_key_encrypted": encryption.encrypt("good-key"),
            }
        )
        await db.save_source_model(
            {"id": "mdl_good", "source_id": "src_good", "display_name": "GoodModel", "model_id": "gpt-image-2.6"}
        )

        # Simulate passive 401 failure on src_bad and success on src_good
        init_adapters()
        adapter = get_adapter("openai")
        assert adapter is not None

        async def fake_generate(task, config):
            if config.source_id == "src_bad":
                return GenerationResult(success=False, error="HTTP 401 Unauthorized: invalid api key")
            p = tmp_path / "gen" / f"{task.id}_1.png"
            _make_png(p)
            return GenerationResult(success=True, image_paths=[str(p)])

        monkeypatch.setattr(adapter, "generate", fake_generate)

        r_bad = await generate_image(db, prompt="test", source="src_bad", model="mdl_bad", origin="cli")
        assert r_bad["success"] is False
        s_bad = await db.get_source("src_bad")
        assert s_bad is not None and s_bad["health_status"] == "auth_failed"

        r_good = await generate_image(db, prompt="test", source="src_good", model="mdl_good", origin="cli")
        assert r_good["success"] is True
        s_good = await db.get_source("src_good")
        assert s_good is not None and s_good["health_status"] == "healthy"

        # Ranking must put healthy Zeta ABOVE auth_failed Alpha!
        models = await list_available_models(db, configured_only=True)
        assert models[0]["source_id"] == "src_good"
        assert models[0]["health_status"] == "healthy"
        assert models[1]["source_id"] == "src_bad"
        assert models[1]["health_status"] == "auth_failed"
        assert pick_recommended_model(models)["source_id"] == "src_good"  # type: ignore[index]

        # resolve_target with no source/model must skip auth_failed and pick src_good
        chosen_s, chosen_m, _ = await resolve_target(db)
        assert chosen_s["id"] == "src_good"
        assert chosen_m["id"] == "mdl_good"

        # Updating src_bad's API key must automatically reset health_status back to unverified
        s_bad["api_key_encrypted"] = encryption.encrypt("fixed-new-key")
        await db.save_source(s_bad)
        s_bad_after = await db.get_source("src_bad")
        assert s_bad_after is not None and s_bad_after["health_status"] == "unverified"
        assert s_bad_after["last_error"] == ""

        # MCP list_image_models returns `recommended` and warning when all fail
        await db.update_source_health("src_bad", "auth_failed", "401")
        server = McpStdioServer(db_path=db_path)
        resp = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_image_models", "arguments": {"configured_only": True}},
            }
        )
        assert resp is not None
        body = json.loads(resp["result"]["content"][0]["text"])
        assert body["recommended"]["source_id"] == "src_good"
        assert "warning" not in body

        await db.update_source_health("src_good", "auth_failed", "401")
        resp2 = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "list_image_models", "arguments": {"configured_only": True}},
            }
        )
        assert resp2 is not None
        body2 = json.loads(resp2["result"]["content"][0]["text"])
        assert body2["recommended"] is None
        assert "warning" in body2
    finally:
        await db.close()
