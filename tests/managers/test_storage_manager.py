import asyncio
import json
import os
import threading
import time
from pathlib import Path

import pytest

from src.config import constants
from src.config.database import Database
from src.managers import storage_manager
from src.managers.storage_manager import KEEP_SECONDS, StorageManager, collect_paths, path_key


@pytest.fixture
async def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "images"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumbs"))
    db = Database(str(tmp_path / "data.db"))
    await db.connect()
    manager = StorageManager(db)
    yield manager, db
    await db.close()


def old_file(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"test managed data")
    old = time.time() - KEEP_SECONDS - 100
    os.utime(path, (old, old))
    return path


def test_collect_paths_handles_nested_duplicates_and_non_paths(tmp_path):
    first, second = str(tmp_path / "first.png"), str(tmp_path / "second.png")
    values = {"path": first, "nested": [{"path": second}, (first, None, 42, {}, [])],
              "relative": "images/relative.png", "url": "https://example.com/image.png"}
    assert collect_paths(values) == {path_key(first), path_key(second)}


async def test_reference_collection_allows_event_loop_progress(storage, monkeypatch):
    manager, _ = storage
    loop = asyncio.get_running_loop()
    progressed = threading.Event()
    original = storage_manager.collect_paths

    def collect(value):
        loop.call_soon_threadsafe(progressed.set)
        assert progressed.wait(timeout=2), "Reference parsing blocked the event loop"
        return original(value)

    monkeypatch.setattr(storage_manager, "collect_paths", collect)
    path = str(manager.roots["参考副本"] / "retained.png")
    assert path_key(path) in await manager.references({"path": path})


async def test_scan_protects_history_templates_chains_batch_live_paths_and_recent_files(storage):
    manager, db = storage
    root = manager.roots["参考副本"]
    files = [old_file(root, f"{index}.png") for index in range(7)]
    await db.save_generation_history({"task_id": "h", "params": {"reference_image_path": str(files[0])}})
    await db.save_prompt_template({"name": "p", "prompt": "p", "params": {"reference_image_path": str(files[1])}})
    await db.execute("INSERT INTO task_chains (id, name, created_at, tasks_json) VALUES (?, ?, ?, ?)",
                     ("c", "c", "now", json.dumps([{"reference_image_path": str(files[2])}])))
    await db.execute("INSERT INTO local_tool_items VALUES (?, ?, ?)", ("b", 0, json.dumps({"path": str(files[3])})))
    recent = root / "recent.png"
    recent.write_bytes(b"keep new files")
    report = await manager.scan({"reference": str(files[4])})
    assert {Path(item["path"]).name for item in report["candidates"]} == {"5.png", "6.png"}
    assert report["totalBytes"] == sum(path.stat().st_size for path in [*files, recent])


async def test_recheck_references_changes_and_scope_before_quarantine(storage, tmp_path):
    manager, db = storage
    root = manager.roots["参考副本"]
    referenced = old_file(root, "referenced.png")
    changed = old_file(root, "changed.png")
    orphan = old_file(root, "orphan.png")
    outside = old_file(tmp_path, "outside.png")
    await manager.scan()
    changed.write_bytes(b"changed after preview")
    await db.save_prompt_template({"name": "new", "prompt": "new", "params": {"reference_image_path": str(referenced)}})
    result = await manager.quarantine([str(path) for path in [referenced, changed, orphan, outside]])
    assert result["count"] == 1 and not orphan.exists()
    assert all(path.exists() for path in [referenced, changed, outside])
    manager = StorageManager(db)  # Undo survives restarting the app.
    assert (await manager.scan())["restoreCount"] == 1
    assert (await manager.restore_latest())["count"] == 1
    assert orphan.read_bytes() == b"test managed data"


async def test_restore_never_overwrites_and_empty_trash_releases_files(storage):
    manager, _ = storage
    orphan = old_file(manager.roots["处理结果"], "orphan.png")
    await manager.scan()
    await manager.quarantine([str(orphan)])
    orphan.write_bytes(b"new replacement")
    undo = await manager.restore_latest()
    assert undo["count"] == 0 and undo["errors"]
    assert orphan.read_bytes() == b"new replacement"
    assert (await manager.empty_trash())["count"] == 1
    assert (await manager.scan())["trashBytes"] == 0
    assert orphan.read_bytes() == b"new replacement"


async def test_invalid_reference_json_aborts_instead_of_treating_assets_as_orphans(storage):
    manager, db = storage
    orphan = old_file(manager.roots["参考副本"], "asset.png")
    await db.execute("INSERT INTO task_chains (id, name, created_at, tasks_json) VALUES ('bad', 'bad', 'now', 'broken')")
    with pytest.raises(ValueError):
        await manager.scan()
    assert orphan.is_file()


async def test_restore_read_failure_leaves_no_empty_original(storage, monkeypatch):
    manager, _ = storage
    orphan = old_file(manager.roots["参考副本"], "restore.png")
    await manager.scan()
    await manager.quarantine([str(orphan)])
    stored = Path(manager._manifests()[0][1][0]["stored"])
    original_open = Path.open

    def fail_read(path, mode="r", *args, **kwargs):
        if path == stored and mode == "rb":
            raise PermissionError("read temporarily unavailable")
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_read)
    result = await manager.restore_latest()
    assert result["count"] == 0 and result["errors"]
    assert not orphan.exists()
    assert stored.is_file()


async def test_links_are_not_scanned_or_cleaned(storage, tmp_path):
    manager, _ = storage
    outside = old_file(tmp_path / "outside", "keep.png")
    root = manager.roots["参考副本"]
    root.mkdir(parents=True)
    try:
        (root / "linked").symlink_to(outside.parent, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symbolic links is not permitted on this host")
    assert not (await manager.scan())["candidates"]
    assert outside.is_file()
