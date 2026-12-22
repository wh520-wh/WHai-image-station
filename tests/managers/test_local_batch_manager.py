import json
from pathlib import Path

import pytest
from PIL import Image

from src.config import constants
from src.config.database import Database
from src.managers import image_assets
from src.managers.local_batch_manager import LocalBatchManager

OPTIONS = {"operation": "resize", "output_format": "WEBP", "edge": 160, "quality": 79}


@pytest.fixture
async def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "images"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumbs"))
    db = Database(str(tmp_path / "batch.db"))
    await db.connect()
    manager = LocalBatchManager(db)
    paths = []
    for index in range(3):
        path = tmp_path / f"source-{index}.png"
        Image.new("RGBA", (320, 200), (40, 93, 69, 120)).save(path)
        paths.append(str(path))
    await manager.inspect(manager.add(paths))
    yield manager, db, paths
    await db.close()


async def test_stop_restart_resume_keeps_original_parameters_and_skips_completed(batch, monkeypatch):
    manager, db, paths = batch
    process = image_assets.process_image
    calls = []

    def stop_after_first(path, **options):
        calls.append(path)
        manager.stop_requested = True
        return process(path, **options)

    monkeypatch.setattr(image_assets, "process_image", stop_after_first)
    await manager.execute(manager.prepare([0, 1, 2], OPTIONS))
    assert [item["status"] for item in manager.items] == ["completed", "cancelled", "cancelled"]
    first_output = manager.items[0]["result"]["path"]
    await db.close()
    await db.connect()
    restarted = LocalBatchManager(db)
    assert await restarted.restore() == 3
    assert calls == paths[:1]  # Restoring never starts work.
    monkeypatch.setattr(image_assets, "process_image", process)
    await restarted.execute(restarted.prepare([1, 2], dict(OPTIONS, quality=10), resume=True))
    assert all(item["result"]["width"] == 160 and item["options"]["quality"] == 79 for item in restarted.items)
    assert restarted.items[0]["result"]["path"] == first_output
    assert (await db.fetchone("SELECT COUNT(*) FROM generation_history"))[0] == 3


@pytest.mark.parametrize("history_committed", [False, True])
async def test_crash_after_file_publication_or_history_commit_recovers_without_duplicates(batch, monkeypatch, history_committed):
    manager, db, paths = batch
    work = manager.prepare([0], OPTIONS)
    await manager.persist_all()
    item = manager.items[0]
    result = image_assets.process_image(paths[0], **OPTIONS, output_path=item["outputPath"])
    if history_committed:
        from src.managers.history_manager import HistoryManager

        await HistoryManager(db).save_local_edit(item["input"], result, OPTIONS, item["historyTaskId"])
    manager.patch(0, status="running")
    await manager.persist(0)
    if not history_committed:
        Path(paths[0]).unlink()  # Persisted source metadata is sufficient to save an already published result.
    restarted = LocalBatchManager(db)
    await restarted.restore()

    def no_encoding(*args, **kwargs):
        raise AssertionError("Published output must be reused")

    monkeypatch.setattr(image_assets, "process_image", no_encoding)
    await restarted.execute(restarted.prepare([0], {}, resume=True))
    assert restarted.items[0]["status"] == "completed"
    assert restarted.items[0]["result"]["path"] == result["path"]
    assert (await db.fetchone("SELECT COUNT(*) FROM generation_history"))[0] == 1
    assert len(list(Path(result["path"]).parent.iterdir())) == 1
    assert work[0][1] == OPTIONS


async def test_missing_inputs_and_results_are_actionable_after_restart(batch):
    manager, db, paths = batch
    await manager.execute(manager.prepare([0], OPTIONS))
    Path(paths[0]).unlink()  # Completed output is still usable without the original.
    Path(paths[1]).unlink()
    restarted = LocalBatchManager(db)
    await restarted.restore()
    assert restarted.items[0]["status"] == "completed"
    assert restarted.items[1]["status"] == "failed"
    assert "原图" in restarted.items[1]["error"]
    Path(restarted.items[0]["result"]["path"]).unlink()
    await restarted.restore()
    assert restarted.items[0]["status"] == "failed"
    assert "处理结果" in restarted.items[0]["error"]


async def test_batch_list_deletion_and_schema_v3_upgrade_are_durable(batch, tmp_path):
    manager, db, _ = batch
    manager.remove(1)
    await manager.persist_all()
    manager.clear()
    await manager.persist_all()
    assert await LocalBatchManager(db).restore() == 0
    await db.execute("PRAGMA user_version = 3")
    await db.execute("DROP TABLE local_tool_items")
    await db.set_pref("existing", "keep")
    await db.close()
    await db.connect()
    assert (await db.fetchone("PRAGMA user_version"))[0] >= 4
    assert await db.get_pref("existing") == "keep"
    assert await db.fetchall("SELECT * FROM local_tool_items") == []


async def test_cannot_validate_partial_work_and_change_earlier_items(batch):
    manager, _, _ = batch
    manager.items[1]["options"] = dict(OPTIONS, edge=0)
    before = json.dumps(manager.items)
    with pytest.raises(ValueError):
        manager.prepare([0, 1], OPTIONS, retry=True)
    assert json.dumps(manager.items) == before


async def test_repaired_input_metadata_is_durable_before_encoding(batch, monkeypatch):
    manager, db, paths = batch
    manager.patch(0, input={}, status="failed")
    await manager.persist(0)
    process = image_assets.process_image

    class InterruptedProcess(BaseException):
        pass

    def publish_then_interrupt(path, **options):
        process(path, **options)
        raise InterruptedProcess()

    monkeypatch.setattr(image_assets, "process_image", publish_then_interrupt)
    with pytest.raises(InterruptedProcess):
        await manager.execute(manager.prepare([0], OPTIONS, retry=True))
    Path(paths[0]).unlink()
    restarted = LocalBatchManager(db)
    await restarted.restore()
    await restarted.execute(restarted.prepare([0], {}, resume=True))
    assert restarted.items[0]["status"] == "completed"
    assert restarted.items[0]["input"]["bytes"] > 0
    assert (await db.fetchone("SELECT COUNT(*) FROM generation_history"))[0] == 1
