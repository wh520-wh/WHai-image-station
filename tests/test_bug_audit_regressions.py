"""Regression coverage for the four confirmed October 25 audit findings."""

import asyncio
import base64
import io
import zipfile

import httpx
import pytest
from PIL import Image

from src.adapters.native_adapters import GeminiAdapter
from src.adapters.openai_adapter import OpenAIAdapter
from src.config import constants
from src.config.database import Database
from src.config.generation import generation_options
from src.config.providers import RETIRED_MODELS, make_preset, model_capabilities
from src.desktop import StudioBridge
from src.managers import migration_manager
from src.managers.history_manager import HistoryManager
from src.managers.migration_manager import ExportOptions, ImportOptions, MigrationManager
from src.managers.prompt_manager import PromptManager
from src.managers.queue_manager import QueueManager
from src.managers.task_chain_manager import TaskChainManager
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask


@pytest.fixture
async def audit_db(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "images"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumbs"))
    db = Database(str(tmp_path / "audit.db"))
    await db.connect()
    try:
        yield db
    finally:
        await db.close()


@pytest.mark.parametrize("mutation", ["delete", "edit"])
async def test_stopped_workflow_cannot_write_back_after_mutation(audit_db, mutation):
    queue = QueueManager()  # No worker is started: all generation stays offline.
    manager = TaskChainManager(audit_db, queue)
    chain_id = await manager.create_chain({"name": "old settings", "tasks": [{"prompt": "offline"}]})
    manager.start_chain_background(chain_id)
    thread = manager._background_threads[chain_id]
    try:
        async def wait_until_enqueued():
            while not queue.get_queue_info()["waiting"]:
                await asyncio.sleep(0.001)

        await asyncio.wait_for(wait_until_enqueued(), 3)
        await manager.stop_chain(chain_id)
        if mutation == "delete":
            assert await manager.delete_chain_async(chain_id)
        else:
            await manager.create_chain({"id": chain_id, "name": "new settings", "tasks": [{"prompt": "new prompt"}]})
        await asyncio.to_thread(thread.join, 3)
        assert not thread.is_alive()
        restored = TaskChainManager(audit_db, queue)
        await restored.load_chains()
        record = restored.get_chain(chain_id)
        if mutation == "delete":
            assert record is None
        else:
            assert record["name"] == "new settings"
            assert record["tasks"][0]["prompt"] == "new prompt"
    finally:
        await manager.shutdown()
        await asyncio.to_thread(thread.join, 3)


@pytest.mark.parametrize("over_limit", [False, True])
async def test_backup_export_and_import_share_the_same_size_boundary(audit_db, tmp_path, monkeypatch, over_limit):
    original = tmp_path / "original.png"
    Image.new("RGB", (16, 16), "green").save(original)
    await audit_db.save_generation_history({"task_id": "backup", "image_path": str(original), "status": "COMPLETED"})
    manager = MigrationManager(audit_db, HistoryManager(audit_db), PromptManager(audit_db))
    backup = tmp_path / "baseline.imbackup"
    await manager.export(str(backup), ExportOptions())
    with zipfile.ZipFile(backup) as archive:
        member_bytes = sum(info.file_size for info in archive.infolist())
    # Use small real archives to cover the exact boundary and metadata overhead.
    monkeypatch.setattr(migration_manager, "MAX_BACKUP_BYTES", member_bytes - int(over_limit), raising=False)
    target = tmp_path / "export.imbackup"
    target.write_bytes(b"previous backup")
    destination = Database(str(tmp_path / "destination.db"))
    await destination.connect()
    try:
        importer = MigrationManager(destination, HistoryManager(destination), PromptManager(destination))
        if over_limit:
            with pytest.raises(ValueError, match="2 GiB"):
                await manager.export(str(target), ExportOptions())
            assert target.read_bytes() == b"previous backup"
            with pytest.raises(ValueError, match="2 GiB"):
                await importer.import_data(str(backup), ImportOptions())
            assert not await destination.get_generation_history()
        else:
            await manager.export(str(target), ExportOptions())
            result = await importer.import_data(str(target), ImportOptions())
            assert result.imported_history == 1
        assert set(tmp_path.glob("*.imbackup")) == {backup, target}
    finally:
        await destination.close()


async def test_editing_a_loaded_workflow_preserves_its_saved_status(audit_db):
    manager = TaskChainManager(audit_db, None)
    chain_id = await manager.create_chain({"name": "saved", "status": "completed", "tasks": []})
    await manager.create_chain({"id": chain_id, "name": "edited", "tasks": []})
    restored = TaskChainManager(audit_db, None)
    await restored.load_chains()
    assert restored.get_chain(chain_id)["status"] == "completed"


@pytest.mark.parametrize("quality", ["2K", "4K"])
def test_gemini_lite_rejects_unsupported_resolution_before_submission(quality):
    with pytest.raises(ValueError, match="分辨率"):
        generation_options("gemini", "gemini-3.1-flash-lite-image", {"quality": quality})


def test_gemini_resolution_choices_distinguish_lite_from_pro():
    assert model_capabilities("gemini", "gemini-3.1-flash-lite-image")["qualities"] == ["1K"]
    assert "4K" in model_capabilities("gemini", "gemini-3-pro-image")["qualities"]


@pytest.mark.parametrize("model,quality,accepted", [
    ("gemini-3.1-flash-lite-image", "4K", False),
    ("gemini-3.1-flash-lite-image", "1K", True),
    ("gemini-3-pro-image", "4K", True),
])
async def test_gemini_adapter_checks_resolution_before_http(audit_db, model, quality, accepted):
    payloads = []
    stream = io.BytesIO()
    Image.new("RGB", (16, 16)).save(stream, "PNG")

    def handle(request):
        import json

        payloads.append(json.loads(request.content))
        return httpx.Response(200, json={"steps": [{"type": "model_output", "content": [
            {"type": "image", "data": base64.b64encode(stream.getvalue()).decode()},
        ]}]})

    adapter = GeminiAdapter()
    adapter._http_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        result = await adapter.generate(
            GenerationTask(prompt="offline", params={"quality": quality}),
            PlatformConfig(id="gemini", name="offline", api_base_url="https://offline.test/v1beta", model_name=model),
        )
        assert result.success == accepted
        if accepted:
            assert payloads[0]["response_format"]["image_size"] == quality
        else:
            assert not payloads
            assert "分辨率" in result.error
    finally:
        await adapter.close()


@pytest.mark.parametrize("keep_active_model", [False, True])
async def test_startup_retires_official_gpt_image_1_and_preserves_relays(audit_db, qapp, keep_active_model):
    for source_id, api_base in [("official", "https://api.openai.com/v1"), ("relay", "https://relay.test/v1")]:
        source, models = make_preset("openai", source_id)
        source["api_base_url"] = api_base
        await audit_db.save_source(source)
        await audit_db.save_source_model(dict(models[0], id=source_id + "_old", model_id="gpt-image-1"))
        if source_id == "official" and keep_active_model:
            await audit_db.save_source_model(dict(models[1], id="official_current", model_id="gpt-image-2"))
    await audit_db.set_pref("last_source", "official")
    await audit_db.set_pref("last_model", "official_old")
    bridge = StudioBridge()
    try:
        await bridge.initialize(audit_db)
        assert not (await audit_db.get_source_model("official_old"))["is_active"]
        assert (await audit_db.get_source_model("relay_old"))["is_active"]
        active = await audit_db.get_source_models("official", active_only=True)
        assert active
        assert all(model["model_id"] not in RETIRED_MODELS for model in active)
        if keep_active_model:
            assert [model["id"] for model in active] == ["official_current"]
        task = bridge.task_from_draft(prompt="offline", require_key=False)
        assert task.model_config_id != "official_old"
    finally:
        await bridge.shutdown()


@pytest.mark.parametrize("official", [False, True])
async def test_retired_official_model_is_blocked_before_http_but_relays_still_work(audit_db, official):
    requests = []
    stream = io.BytesIO()
    Image.new("RGB", (16, 16)).save(stream, "PNG")

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(stream.getvalue()).decode()}]})

    adapter = OpenAIAdapter()
    adapter._http_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        config = PlatformConfig(
            id="openai", name="offline", interface_type="openai_images", model_name="gpt-image-1",
            api_base_url="https://api.openai.com/v1" if official else "https://relay.test/v1",
        )
        result = await adapter.generate(GenerationTask(prompt="offline"), config)
        assert result.success == (not official)
        assert bool(requests) == (not official)
        if official:
            assert "退役" in result.error
    finally:
        await adapter.close()


async def test_legacy_missing_model_name_uses_a_live_default(audit_db):
    await audit_db.execute("""
        CREATE TABLE platform_configs (
            id TEXT PRIMARY KEY, name TEXT, api_base_url TEXT, api_key_encrypted BLOB,
            custom_headers TEXT, model_name TEXT, proxy TEXT, is_active INTEGER
        )
    """)
    await audit_db.execute(
        "INSERT INTO platform_configs (id, name, api_base_url, model_name, is_active) VALUES (?, ?, ?, ?, ?)",
        ("openai", "legacy", "https://api.openai.com/v1", "", 1),
    )
    await audit_db.migrate_legacy_openai_config()
    models = await audit_db.get_source_models("legacy_openai")
    _, current = make_preset("openai", "comparison")
    assert models[0]["model_id"] == current[0]["model_id"]
