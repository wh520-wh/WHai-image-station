"""Tests for ComfyUI adapter, model discovery + capability inference, Node Profile, and DB v5 migration."""

from __future__ import annotations

import io
import json

import pytest
from PIL import Image

from src.adapters.comfyui_adapter import ComfyUIAdapter, render_workflow_template
from src.config import constants, encryption
from src.config.database import Database
from src.managers.discovery_manager import discover_models, infer_model_capabilities
from src.managers.history_manager import HistoryManager
from src.managers.migration_manager import ExportOptions, ImportOptions, MigrationManager
from src.managers.node_profile_manager import export_profile, export_share_code, import_profile, preview_profile
from src.managers.prompt_manager import PromptManager
from src.models.node_profile import SHARE_PREFIX
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask


def _png_bytes(color: str = "navy") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, format="PNG")
    return buf.getvalue()


class FakeResp:
    def __init__(self, status_code=200, json_data=None, content=b""):
        self.status_code = status_code
        self._json = json_data
        self.content = content
        self.text = str(json_data)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._json


def test_render_workflow_template_preserves_numeric_types():
    tpl = {
        "3": {"inputs": {"seed": "{{seed}}", "denoise": "{{denoise}}", "text": "prefix {{prompt}}"}},
        "5": {"inputs": {"width": "{{width}}", "height": "{{height}}"}},
    }
    rendered = render_workflow_template(tpl, {"seed": 42, "denoise": 0.65, "prompt": "cat", "width": 1024, "height": 768})
    assert rendered["3"]["inputs"]["seed"] == 42
    assert rendered["3"]["inputs"]["denoise"] == 0.65
    assert rendered["3"]["inputs"]["text"] == "prefix cat"
    assert rendered["5"]["inputs"] == {"width": 1024, "height": 768}


@pytest.mark.asyncio
async def test_comfyui_adapter_img2img_upload_poll_and_view(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))
    ref = tmp_path / "input.png"
    ref.write_bytes(_png_bytes("red"))

    calls = []
    out_bytes = _png_bytes("green")

    class Client:
        async def post(self, url, json=None, data=None, files=None, headers=None, **kwargs):
            calls.append(("POST", url, json))
            if url.endswith("/upload/image"):
                return FakeResp(200, {"name": "uploaded_ref.png", "subfolder": ""})
            if url.endswith("/prompt"):
                return FakeResp(200, {"prompt_id": "pid-999"})
            raise AssertionError(url)

        async def get(self, url, headers=None, **kwargs):
            calls.append(("GET", url, None))
            if "/history/pid-999" in url:
                return FakeResp(
                    200,
                    {
                        "pid-999": {
                            "status": {"completed": True, "status_str": "success"},
                            "outputs": {
                                "9": {"images": [{"filename": "WHai_0001.png", "subfolder": "", "type": "output"}]}
                            },
                        }
                    },
                )
            if "/view?" in url:
                return FakeResp(200, content=out_bytes)
            raise AssertionError(url)

    adapter = ComfyUIAdapter()
    monkeypatch.setattr(adapter, "get_http_client", lambda cfg: Client())
    config = PlatformConfig(
        id="comfyui",
        name="Local ComfyUI",
        api_base_url="http://127.0.0.1:8188",
        auth_preset="none",
        model_name="sdxl_base.safetensors",
        interface_type="comfyui",
        extra_config={"poll_interval": 0.05},
    )
    task = GenerationTask(prompt="cyberpunk alley", negative_prompt="blurry", reference_image_path=str(ref), params={"size": "1024x1024", "seed": 7, "n": 1})

    result = await adapter.generate(task, config)
    assert result.success is True
    assert result.image_paths and len(result.image_paths) == 1
    assert calls[0][1] == "http://127.0.0.1:8188/upload/image"
    prompt_workflow = calls[1][2]["prompt"]
    assert prompt_workflow["10"]["inputs"]["image"] == "uploaded_ref.png"
    assert prompt_workflow["4"]["inputs"]["ckpt_name"] == "sdxl_base.safetensors"


@pytest.mark.asyncio
async def test_discover_models_filters_and_infers_capabilities():
    class Client:
        async def get(self, url, headers=None):
            if url.endswith("/object_info/CheckpointLoaderSimple"):
                return FakeResp(200, {"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["flux1-dev.safetensors", "sdxl.safetensors"]]}}}})
            return FakeResp(
                200,
                {
                    "data": [
                        {"id": "gpt-4o-mini"},
                        {"id": "text-embedding-3-large"},
                        {"id": "gpt-4o-image"},
                        {"id": "gemini-2.5-flash-image"},
                        {"id": "flux-kontext-pro"},
                    ]
                },
            )

    relay_models = await discover_models(
        {"api_base_url": "https://relay.example.com/v1", "interface_type": "openai_chat_image", "auth_preset": "openai"},
        api_key="sk-test",
        client=Client(),
    )
    image_ids = [m.model_id for m in relay_models if m.is_image_candidate]
    assert set(image_ids) == {"gpt-4o-image", "gemini-2.5-flash-image", "flux-kontext-pro"}
    chat_item = next(m for m in relay_models if m.model_id == "gpt-4o-image")
    assert chat_item.suggested_interface_type == "openai_chat_image"
    assert chat_item.capabilities["reference"] is True

    comfy_models = await discover_models(
        {"api_base_url": "http://127.0.0.1:8188", "interface_type": "comfyui", "auth_preset": "none"},
        client=Client(),
    )
    assert [m.model_id for m in comfy_models] == ["flux1-dev.safetensors", "sdxl.safetensors"]
    assert all(m.is_image_candidate and m.capabilities["reference"] for m in comfy_models)

    inferred_gemini = infer_model_capabilities("nano-banana-pro", "gemini_generate_content")
    assert inferred_gemini.is_image_candidate and inferred_gemini.capabilities["reference"] is True


@pytest.mark.asyncio
async def test_node_profile_export_share_code_import_and_sanitization(tmp_path):
    db = Database(str(tmp_path / "profile.db"))
    await db.connect()
    try:
        await db.save_source(
            {
                "id": "src_relay",
                "name": "My New-API",
                "interface_type": "openai_chat_image",
                "auth_preset": "openai",
                "api_base_url": "https://relay.example.com/v1",
                "api_key_encrypted": encryption.encrypt("sk-super-secret-value"),
                "custom_headers": json.dumps({"Authorization": "Bearer secret", "X-Region": "cn"}),
                "upload_config_json": json.dumps({"mode": "custom_http", "upload_url": "https://u.test/up", "headers": {"X-API-Key": "secret2", "X-App": "whai"}}),
                "extra_config_json": json.dumps({"note": "test"}),
                "allow_agent_call": 1,
            }
        )
        await db.save_source_model(
            {
                "id": "mdl_1",
                "source_id": "src_relay",
                "display_name": "GPT-4o Image",
                "model_id": "gpt-4o-image",
                "reference_image_enabled": True,
                "capabilities_json": json.dumps({"reference": True, "reference_transport": "data_uri", "extra_body": {"watermark": False}}),
            }
        )

        profile = await export_profile(db, source_ids=["src_relay"])
        dumped = json.dumps(profile)
        assert "sk-super-secret-value" not in dumped
        assert "secret2" not in dumped
        assert profile["nodes"][0]["custom_headers"] == {"X-Region": "cn"}
        assert profile["nodes"][0]["upload_config"]["headers"] == {"X-App": "whai"}

        code = await export_share_code(db, source_ids=["src_relay"])
        assert code.startswith(SHARE_PREFIX)
        preview = preview_profile(code)
        assert preview["summary"]["node_count"] == 1
        assert preview["summary"]["model_count"] == 1

        res_rename = await import_profile(db, code, conflict_mode="rename")
        assert res_rename["imported_nodes"] == 1
        assert res_rename["imported_models"] == 1
        sources = await db.get_sources()
        assert any(s["name"] == "My New-API (2)" for s in sources)

        res_skip = await import_profile(db, code, conflict_mode="skip")
        assert res_skip["skipped_nodes"] == 1
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_migration_backup_preserves_v5_fields_and_redacts_upload_headers(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))
    db1 = Database(str(tmp_path / "src.db"))
    await db1.connect()
    try:
        await db1.save_source(
            {
                "id": "src_a",
                "name": "Enterprise Relay",
                "interface_type": "openai_images",
                "auth_preset": "openai",
                "api_base_url": "https://biz.test/v1",
                "api_key_encrypted": encryption.encrypt("sk-123"),
                "upload_config_json": json.dumps({"mode": "custom_http", "upload_url": "https://up.test", "headers": {"Authorization": "Bearer hidden", "X-Env": "prod"}}),
                "extra_config_json": json.dumps({"custom": True}),
                "allow_agent_call": 0,
            }
        )
        await db1.save_source_model(
            {
                "id": "mdl_a",
                "source_id": "src_a",
                "display_name": "Edit Model",
                "model_id": "flux-edit",
                "capabilities_json": json.dumps({"reference": True, "reference_transport": "url_only"}),
            }
        )
        await db1.save_generation_history(
            {
                "task_id": "t-1",
                "platform_id": "openai",
                "source_id": "src_a",
                "model_config_id": "mdl_a",
                "prompt": "hello",
                "status": "COMPLETED",
                "origin": "mcp:cursor",
                "created_at": "2026-12-22T10:00:00",
            }
        )
        backup_path = str(tmp_path / "test.imbackup")
        mgr = MigrationManager(db1, HistoryManager(db1), PromptManager(db1))
        await mgr.export(backup_path, ExportOptions(include_keys=False))
    finally:
        await db1.close()

    db2 = Database(str(tmp_path / "dst.db"))
    await db2.connect()
    try:
        mgr2 = MigrationManager(db2, HistoryManager(db2), PromptManager(db2))
        await mgr2.import_data(backup_path, ImportOptions(include_keys=False))
        src = await db2.get_source("src_a")
        assert src is not None
        assert src["allow_agent_call"] == 0
        upload_cfg = json.loads(src["upload_config_json"])
        assert "Authorization" not in upload_cfg.get("headers", {})
        assert upload_cfg["headers"]["X-Env"] == "prod"
        mdl = await db2.get_source_model("mdl_a")
        assert mdl is not None and json.loads(mdl["capabilities_json"])["reference_transport"] == "url_only"
        hist = await db2.get_history_by_task_id("t-1")
        assert hist is not None and hist["origin"] == "mcp:cursor"
    finally:
        await db2.close()
