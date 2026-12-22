"""The primary frontend runs without keys or external network access."""

import asyncio
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QFontDatabase
from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
from PySide6.QtQuick import QQuickItem

from src.config import constants
from src.config.database import Database
from src.config.event_loop import get_app_loop
from src.desktop import StudioBridge
from src.models.task import GenerationTask


def test_local_image_tools_use_real_qml_controls_and_keep_original(quick_studio, qtbot, tmp_path):
    import os

    from PIL import Image, ImageDraw
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest

    bridge, root, _, warnings = quick_studio
    original = tmp_path / "forest.png"
    image = Image.new("RGB", (720, 480), "#dce8dc")
    drawing = ImageDraw.Draw(image)
    drawing.ellipse((430, 60, 550, 180), fill="#ebc893")
    drawing.polygon([(0, 380), (200, 170), (380, 380), (520, 230), (720, 360), (720, 480), (0, 480)], fill="#729e85")
    drawing.polygon([(0, 430), (260, 320), (420, 460), (630, 330), (720, 390), (720, 480), (0, 480)], fill="#285d45")
    image.save(original)
    original_data = original.read_bytes()
    root.setProperty("currentPage", "tools")
    bridge.loadToolImage(QUrl.fromLocalFile(str(original)).toString())
    qtbot.waitUntil(lambda: bool(bridge.state["toolInput"]) and not bridge.state["toolLoading"])
    qtbot.wait(100)
    page = root.property("activePageLoader").property("item")

    def control(name):
        pending = [page]
        while pending:
            item = pending.pop()
            if item.objectName() == name:
                return item
            pending.extend(item.childItems())
        return None

    def click(name):
        button = control(name)
        assert button and button.property("enabled")
        point = button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint()
        QTest.mouseClick(root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)

    click("tool_resize")
    edge = control("toolEdge")
    edge.setProperty("text", "360")
    click("runImageTool")
    qtbot.waitUntil(lambda: bool(bridge.state["toolResult"]) and not bridge.state["toolBusy"])
    result = bridge.state["toolResult"]
    assert (result["width"], result["height"]) == (360, 240)
    assert result["recordSaved"]
    assert bridge.state["galleryTotal"] == 1
    assert original.read_bytes() == original_data
    assert bridge.gallery.records[0]["image_path"] == result["path"]
    artifacts = os.environ.get("WHAI_UI_ARTIFACTS")
    if artifacts:
        output = Path(artifacts)
        output.mkdir(parents=True, exist_ok=True)
        qtbot.wait(200)
        root.grabWindow().save(str(output / "tools-result.png"))
        bridge.update(dark=True)
        qtbot.wait(150)
        root.grabWindow().save(str(output / "tools-dark.png"))
        bridge.update(dark=False)
        root.setWidth(1000)
        root.setHeight(680)
        qtbot.wait(150)
        root.grabWindow().save(str(output / "tools-compact.png"))
    click("workflowTab")
    assert page.property("toolTab") == 1
    click("imageToolsTab")
    assert page.property("toolTab") == 0
    assert not warnings


def test_local_tool_history_failure_keeps_processed_file_available(quick_studio, qtbot, tmp_path, monkeypatch):
    from PIL import Image

    bridge, _, _, warnings = quick_studio
    original = tmp_path / "local.png"
    Image.new("RGB", (32, 24), "green").save(original)
    bridge.loadToolImage(str(original))
    qtbot.waitUntil(lambda: bool(bridge.state["toolInput"]) and not bridge.state["toolLoading"])

    async def fail_save(record):
        raise RuntimeError("offline database unavailable")

    monkeypatch.setattr(bridge.db, "save_generation_history", fail_save)
    bridge.runImageTool("convert", "JPEG", 1024, 85)
    qtbot.waitUntil(lambda: bool(bridge.state["toolResult"]) and not bridge.state["toolBusy"])
    assert Path(bridge.state["toolResult"]["path"]).is_file()
    assert not bridge.state["toolResult"]["recordSaved"]
    assert "database unavailable" in bridge.state["toolError"]
    assert original.is_file()
    assert not warnings


def test_tool_preview_respects_photo_orientation(quick_studio, qtbot, tmp_path):
    from PIL import Image

    bridge, root, _, warnings = quick_studio
    original = tmp_path / "portrait.jpg"
    photo = Image.new("RGB", (256, 128), "green")
    exif = photo.getexif()
    exif[274] = 6
    photo.save(original, exif=exif)
    bridge.editImage(str(original))
    qtbot.waitUntil(lambda: bool(bridge.state["toolInput"]) and not bridge.state["toolLoading"])
    page = root.property("activePageLoader").property("item")
    preview = page.findChild(QQuickItem, "toolImagePreview")
    qtbot.waitUntil(lambda: preview.property("paintedHeight") > preview.property("paintedWidth") > 0)
    assert not warnings


def test_reusing_local_edit_opens_tools_without_changing_generation_draft(quick_studio, qtbot, tmp_path):
    from PIL import Image

    from src.managers.history_manager import LOCAL_EDIT_PLATFORM

    bridge, root, _, warnings = quick_studio
    original = tmp_path / "edited.png"
    Image.new("RGB", (64, 32), "green").save(original)
    draft = dict(bridge.state["draft"])
    record = bridge._present_record({"platform_id": LOCAL_EDIT_PLATFORM, "image_path": str(original), "params": {"quality": 85}})
    assert record["isLocalEdit"]
    bridge.reuseRecord(record)
    qtbot.waitUntil(lambda: bool(bridge.state["toolInput"]) and not bridge.state["toolLoading"])
    assert root.property("currentPage") == "tools"
    assert bridge.state["draft"] == draft
    assert not bridge.state["tasks"]
    assert not warnings


def tool_images(tmp_path, count=3):
    from PIL import Image

    paths = []
    for index in range(count):
        path = tmp_path / f"batch-{index}.png"
        Image.new("RGBA", (320, 200), (40 + index * 20, 93, 69, 120)).save(path)
        paths.append(str(path))
    return paths


def test_crop_drag_rotation_and_output_presets_in_real_qml(quick_studio, qtbot, tmp_path):
    import os

    from PySide6.QtCore import Q_ARG, QMetaObject, QPointF, Qt
    from PySide6.QtTest import QTest

    bridge, root, _, warnings = quick_studio
    path = tool_images(tmp_path, 1)[0]
    original = Path(path).read_bytes()
    root.setProperty("currentPage", "tools")
    bridge.loadToolImage(path)
    qtbot.waitUntil(lambda: not bridge.state["toolLoading"])
    page = root.property("activePageLoader").property("item")

    def control(name):
        pending = [page]
        while pending:
            item = pending.pop()
            if item.objectName() == name:
                return item
            pending.extend(item.childItems())
        raise AssertionError(name)

    def click(name):
        item = control(name)
        point = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
        QTest.mouseClick(root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)

    click("tool_crop")
    editor = control("toolCropEditor")
    draw = control("cropDrawArea")
    qtbot.waitUntil(lambda: draw.width() > 0)
    start = draw.mapToScene(QPointF(draw.width() * 0.2, draw.height() * 0.25)).toPoint()
    end = draw.mapToScene(QPointF(draw.width() * 0.8, draw.height() * 0.75)).toPoint()
    QTest.mousePress(root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    QTest.mouseMove(root, end, 30)
    QTest.mouseRelease(root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
    area = editor.property("crop").toVariant()
    assert area == pytest.approx([0.2, 0.25, 0.8, 0.75], abs=0.02)
    click("runImageTool")
    qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
    result = bridge.state["toolResult"]
    assert result["recordSaved"]
    assert result["width"] == round(320 * area[2]) - round(320 * area[0])
    assert result["height"] == round(200 * area[3]) - round(200 * area[1])
    click("tool_rotate")
    click("runImageTool")
    qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
    assert (bridge.state["toolResult"]["width"], bridge.state["toolResult"]["height"]) == (200, 320)
    preset = control("toolPreset")
    preset.setProperty("currentIndex", 1)
    QMetaObject.invokeMethod(preset, "activated", Q_ARG(int, 1))
    click("runImageTool")
    qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
    assert bridge.state["toolOptions"] == {"operation": "resize", "output_format": "WEBP", "edge": 1920, "quality": 82}
    assert bridge.state["toolResult"]["format"] == "WEBP"
    assert Path(path).read_bytes() == original
    artifacts = os.environ.get("WHAI_UI_ARTIFACTS")
    if artifacts:
        click("tool_crop")
        qtbot.wait(100)
        for name, dark, width, height in (("crop-light", False, 1320, 880), ("crop-dark", True, 1320, 880), ("crop-compact", False, 1000, 680)):
            root.setWidth(width)
            root.setHeight(height)
            bridge.update(dark=dark, reducedMotion=True)
            qtbot.wait(150)
            root.grabWindow().save(str(Path(artifacts) / (name + ".png")))
    assert not warnings


def test_storage_ui_scan_cleanup_and_undo_use_isolated_files(quick_studio, qtbot, tmp_path):
    import os
    import time

    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest

    bridge, root, _, warnings = quick_studio
    folder = tmp_path / "references"
    folder.mkdir()
    orphan = folder / "unused.png"
    orphan.write_bytes(b"unused old file")
    old = time.time() - 2 * 86400
    os.utime(orphan, (old, old))
    root.setProperty("currentPage", "settings")
    qtbot.wait(60)
    bridge.scanStorage()
    qtbot.waitUntil(lambda: not bridge.state["storageBusy"])
    assert len(bridge.state["storageReport"]["candidates"]) == 1
    page = root.property("activePageLoader").property("item")
    flickable = page.property("contentItem")
    qtbot.wait(100)
    flickable.setProperty("contentY", max(0, page.property("contentHeight") - flickable.property("height")))
    qtbot.wait(100)
    panel = page.findChild(QQuickItem, "storagePanel")
    pending = [panel]
    checkbox = None
    while pending:
        item = pending.pop()
        if item.objectName() == "storageCandidate_0":
            checkbox = item
            break
        pending.extend(item.childItems())
    assert checkbox
    point = checkbox.mapToScene(QPointF(15, checkbox.height() / 2)).toPoint()
    QTest.mouseClick(root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
    assert panel.property("selected").toVariant() == []
    bridge.update(reducedMotion=True)
    assert panel.property("selected").toVariant() == []  # Unrelated state updates must not reset selection.
    QTest.mouseClick(root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
    assert panel.property("selected").toVariant() == [str(orphan)]
    artifacts = os.environ.get("WHAI_UI_ARTIFACTS")
    if artifacts:
        for name, dark, width, height in (("storage-preview-light", False, 1320, 880), ("storage-preview-dark", True, 1320, 880), ("storage-preview-compact", False, 1000, 680)):
            root.setWidth(width)
            root.setHeight(height)
            bridge.update(dark=dark)
            qtbot.wait(100)
            flickable.setProperty("contentY", max(0, page.property("contentHeight") - flickable.property("height")))
            qtbot.wait(50)
            root.grabWindow().save(str(Path(artifacts) / (name + ".png")))
    bridge.quarantineStorage([str(orphan)])
    qtbot.waitUntil(lambda: not bridge.state["storageBusy"])
    assert not orphan.exists()
    assert bridge.state["storageReport"]["restoreCount"] == 1
    bridge.restoreStorage()
    qtbot.waitUntil(lambda: not bridge.state["storageBusy"])
    assert orphan.read_bytes() == b"unused old file"
    if artifacts:
        root.setWidth(1320)
        root.setHeight(880)
        qtbot.wait(50)
        flickable.setProperty("contentY", max(0, page.property("contentHeight") - flickable.property("height")))
        for name, dark in (("storage-light", False), ("storage-dark", True)):
            bridge.update(dark=dark)
            qtbot.wait(100)
            root.grabWindow().save(str(Path(artifacts) / (name + ".png")))
    assert not warnings


def test_batch_images_deduplicate_show_errors_and_retry_repaired_input(quick_studio, qtbot, tmp_path, monkeypatch):
    import os

    from PIL import Image
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest

    bridge, root, _, warnings = quick_studio
    paths = tool_images(tmp_path, 2)
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    before = [Path(path).read_bytes() for path in paths]
    root.setProperty("currentPage", "tools")
    monkeypatch.setattr("src.desktop.QFileDialog.getOpenFileNames", lambda *args: (paths + [str(broken)], ""))
    bridge.chooseToolImage()
    qtbot.waitUntil(lambda: not bridge.state["toolLoading"])
    bridge.loadToolImages([QUrl.fromLocalFile(paths[0]).toString(), str(Path(paths[1]).parent / "." / Path(paths[1]).name)])
    assert bridge.state["toolTotal"] == 3
    assert bridge.state["toolFailed"] == 1
    qtbot.wait(100)
    page = root.property("activePageLoader").property("item")
    pending = [page]
    button = None
    while pending:
        item = pending.pop()
        if item.objectName() == "runImageTool":
            button = item
            break
        pending.extend(item.childItems())
    assert button and button.property("enabled")
    point = button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint()
    QTest.mouseClick(root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
    qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
    assert bridge.state["toolCompleted"] == 2
    assert bridge.state["toolFailed"] == 1
    assert bridge.state["galleryTotal"] == 2
    assert len({item["result"]["path"] for item in bridge.tools.records if item["result"]}) == 2
    assert before == [Path(path).read_bytes() for path in paths]
    bridge.selectToolImage(2)
    assert bridge.state["toolError"]
    Image.new("RGB", (80, 60), "green").save(broken)
    bridge.retryImageTools("convert", "JPEG", 1024, 85)
    qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
    assert bridge.state["toolCompleted"] == 3
    assert bridge.state["toolFailed"] == 0
    assert bridge.state["galleryTotal"] == 3
    assert bridge.state["toolResult"]["recordSaved"]
    exported = tmp_path / "exported"
    exported.mkdir()
    monkeypatch.setattr("src.desktop.QFileDialog.getExistingDirectory", lambda *args: str(exported))
    bridge.exportImageTools()
    qtbot.waitUntil(lambda: not bridge.state["toolExporting"])
    assert len(list(exported.iterdir())) == 3
    assert (exported / "batch-0.png").read_bytes() == Path(bridge.tools.records[0]["result"]["path"]).read_bytes()
    artifacts = os.environ.get("WHAI_UI_ARTIFACTS")
    if artifacts:
        output = Path(artifacts)
        output.mkdir(parents=True, exist_ok=True)
        qtbot.wait(4100)
        bridge.selectToolImage(0)
        for name, dark, width, height in (("batch-light", False, 1320, 880), ("batch-dark", True, 1320, 880),
                                         ("batch-compact", False, 1000, 680)):
            root.setWidth(width)
            root.setHeight(height)
            bridge.update(dark=dark, reducedMotion=True)
            qtbot.wait(200)
            root.grabWindow().save(str(output / (name + ".png")))
    bridge.removeToolImage(0)
    assert bridge.state["toolTotal"] == 2 and bridge.state["toolCompleted"] == 2
    bridge.clearToolImages()
    assert bridge.tools.rowCount() == 0
    assert not bridge.state["toolInput"] and not bridge.state["toolResult"]
    assert bridge.state["galleryTotal"] == 3  # Removing inputs does not delete completed works.
    assert not warnings


def test_batch_retry_reuses_unsaved_file_and_keeps_original_settings(quick_studio, qtbot, tmp_path, monkeypatch):
    from src.managers import image_assets

    bridge, _, _, warnings = quick_studio
    paths = tool_images(tmp_path)
    bridge.loadToolImages(paths)
    qtbot.waitUntil(lambda: not bridge.state["toolLoading"])
    process = image_assets.process_image
    save = bridge.db.save_generation_history
    calls = []
    failures = {"process": True, "save": True}

    def process_with_failure(path, **options):
        calls.append((path, dict(options)))
        if path == paths[0] and failures["process"]:
            failures["process"] = False
            raise OSError("temporary encoder failure")
        return process(path, **options)

    async def save_with_failure(record):
        if record["prompt"].endswith("batch-1.png") and failures["save"]:
            failures["save"] = False
            raise RuntimeError("temporary database failure")
        await save(record)

    monkeypatch.setattr(image_assets, "process_image", process_with_failure)
    monkeypatch.setattr(bridge.db, "save_generation_history", save_with_failure)
    bridge.runImageTool("resize", "JPEG", 160, 79)
    qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
    assert [item["status"] for item in bridge.tools.records] == ["failed", "failed", "completed"]
    kept = bridge.tools.records[1]["result"]["path"]
    assert Path(kept).is_file()
    assert bridge.state["galleryTotal"] == 1
    bridge.retryImageTools("resize", "PNG", 0, 10)  # Stored per-item settings govern retries.
    qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
    assert len(calls) == 4
    assert bridge.tools.records[1]["result"]["path"] == kept
    assert all(item["result"]["format"] == "JPEG" for item in bridge.tools.records)
    assert all(item["result"]["width"] == 160 for item in bridge.tools.records)
    assert all(options["quality"] == 79 for _, options in calls)
    assert bridge.state["galleryTotal"] == bridge.state["toolCompleted"] == 3
    assert len(list((tmp_path / "edits").iterdir())) == 3
    assert not warnings


@pytest.mark.parametrize("closing", [False, True])
def test_batch_stop_and_shutdown_finish_current_file_before_stopping(quick_studio, qtbot, tmp_path, monkeypatch, closing):
    from src.config.event_loop import schedule_async
    from src.managers import image_assets

    bridge, _, _, warnings = quick_studio
    paths = tool_images(tmp_path)
    bridge.loadToolImages(paths)
    qtbot.waitUntil(lambda: not bridge.state["toolLoading"])
    entered, release = threading.Event(), threading.Event()
    process = image_assets.process_image
    calls = []

    def controlled_process(path, **options):
        calls.append(path)
        if path == paths[0]:
            entered.set()
            assert release.wait(5)
        return process(path, **options)

    monkeypatch.setattr(image_assets, "process_image", controlled_process)
    bridge.runImageTool("resize", "WebP", 160, 85)
    try:
        qtbot.waitUntil(entered.is_set)
        bridge.runImageTool("convert", "JPEG", 1024, 85)
        bridge.loadToolImage(paths[1])
        bridge.removeToolImage(0)
        bridge.clearToolImages()
        assert bridge.state["toolTotal"] == 3
        if closing:
            shutdown = schedule_async(bridge.shutdown())
            qtbot.waitUntil(lambda: bridge.state["toolStopRequested"])
            assert not shutdown.done()
        else:
            bridge.stopImageTools()
        release.set()
        qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
        if closing:
            qtbot.waitUntil(shutdown.done)
            assert not shutdown.cancelled() and shutdown.exception() is None
        assert calls == [paths[0]]
        assert [item["status"] for item in bridge.tools.records] == ["completed", "cancelled", "cancelled"]
        assert bridge.state["galleryTotal"] == 1
        assert bridge.tools.records[0]["result"]["recordSaved"]
        if not closing:
            bridge.runImageTool("resize", "WebP", 160, 85)
            qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
            assert calls == paths
            assert bridge.state["galleryTotal"] == 3
        else:
            bridge.runImageTool("resize", "WebP", 160, 85)
            assert not bridge.state["toolBusy"]
    finally:
        release.set()
    assert not warnings


def test_batch_invalid_options_do_not_start_workers(quick_studio, qtbot, tmp_path, monkeypatch):
    from src.managers import image_assets

    bridge, *_ = quick_studio
    bridge.loadToolImages(tool_images(tmp_path))
    qtbot.waitUntil(lambda: not bridge.state["toolLoading"])
    calls = []
    monkeypatch.setattr(image_assets, "process_image", lambda *args, **kwargs: calls.append(args))
    bridge.runImageTool("resize", "PNG", 0, 85)
    assert not bridge.state["toolBusy"]
    assert bridge.state["toolError"]
    assert not calls and not (tmp_path / "edits").exists()
    assert all(item["status"] == "waiting" for item in bridge.tools.records)


def test_stopped_save_retry_can_continue_without_reencoding(quick_studio, qtbot, tmp_path, monkeypatch):
    from src.managers import image_assets

    bridge, *_ = quick_studio
    bridge.loadToolImages(tool_images(tmp_path, 2))
    qtbot.waitUntil(lambda: not bridge.state["toolLoading"])
    process = image_assets.process_image
    save = bridge.db.save_generation_history
    calls = []

    def counted_process(path, **options):
        calls.append(path)
        return process(path, **options)

    async def fail_save(record):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(image_assets, "process_image", counted_process)
    monkeypatch.setattr(bridge.db, "save_generation_history", fail_save)
    bridge.runImageTool("resize", "JPEG", 160, 85)
    qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
    outputs = [item["result"]["path"] for item in bridge.tools.records]
    entered, release = threading.Event(), threading.Event()

    async def controlled_save(record):
        if not entered.is_set():
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
        await save(record)

    monkeypatch.setattr(bridge.db, "save_generation_history", controlled_save)
    bridge.retryImageTools()
    try:
        qtbot.waitUntil(entered.is_set)
        bridge.stopImageTools()
        release.set()
        qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
        assert [item["status"] for item in bridge.tools.records] == ["completed", "cancelled"]
        bridge.runImageTool("resize", "JPEG", 160, 85)
        qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
        assert len(calls) == 2
        assert [item["result"]["path"] for item in bridge.tools.records] == outputs
        assert bridge.state["galleryTotal"] == 2
    finally:
        release.set()


def test_batch_gallery_refresh_failure_does_not_resubmit_saved_results(quick_studio, qtbot, tmp_path, monkeypatch):
    bridge, *_ = quick_studio
    bridge.loadToolImages(tool_images(tmp_path, 2))
    qtbot.waitUntil(lambda: not bridge.state["toolLoading"])
    refresh = bridge.load_gallery

    async def fail_refresh():
        raise RuntimeError("refresh failed")

    monkeypatch.setattr(bridge, "load_gallery", fail_refresh)
    bridge.runImageTool("convert", "PNG", 1024, 85)
    qtbot.waitUntil(lambda: not bridge.state["toolBusy"])
    assert bridge.state["toolCompleted"] == 2
    assert bridge.state["toolFailed"] == 0
    assert "刷新失败" in bridge.state["toolError"]
    bridge.retryImageTools()
    get_app_loop().run_until_complete(refresh())
    assert bridge.state["galleryTotal"] == 2
    assert len(list((tmp_path / "edits").iterdir())) == 2


def test_application_cleanup_waits_for_local_work_before_canceling_tasks():
    from types import SimpleNamespace

    from src.app import ImageMakerApp

    async def check():
        completed = []

        async def save_current():
            await asyncio.sleep(0)
            completed.append("saved")

        pending = asyncio.create_task(save_current())

        class Bridge:
            async def shutdown(self):
                await pending

        app = SimpleNamespace(_bridge=Bridge(), _main_window=None, _db=None)
        await ImageMakerApp._cleanup(app)
        assert completed == ["saved"] and not pending.cancelled()

    asyncio.run(check())


def test_workflow_preserves_full_settings_until_explicit_replacement(quick_studio, qtbot, tmp_path):
    from PIL import Image

    bridge, *_ = quick_studio
    reference = tmp_path / "reference.png"
    Image.new("RGB", (16, 12), "green").save(reference)
    for key, value in {
        "reference": str(reference),
        "output_format": "webp",
        "transparent": True,
        "quality": "high",
    }.items():
        bridge.setDraft(key, value)
    bridge.saveChain("", "saved settings", "first\nsecond")
    qtbot.waitUntil(lambda: len(bridge.state["chains"]) == 1)
    chain = bridge.chains.get_all_chains()[0]
    chain_id = chain["id"]
    bridge.chains.get_chain_status(chain_id).failure_mode = "skip"
    original = chain["tasks"][0]
    assert Path(original["reference_image_path"]).read_bytes() == reference.read_bytes()
    assert Path(original["reference_image_path"]).parent.name == "references"
    assert original["params"]["output_format"] == "webp"
    assert original["params"]["background"] == "transparent"

    minimax = next(source for source in bridge._sources if source["interface_type"] == "minimax")
    bridge.selectSource(minimax["id"])
    bridge.setDraft("seed", "0")
    bridge.saveChain(chain_id, "edited", "changed\nsecond\nextra", False)
    qtbot.waitUntil(lambda: bridge.state["chains"][0]["name"] == "edited")
    edited = bridge.chains.get_chain(chain_id)
    assert edited["failure_mode"] == "skip"
    assert len({task["task_id"] for task in edited["tasks"]}) == 3
    for task in edited["tasks"]:
        for key in ("source_id", "model_config_id", "params", "negative_prompt", "reference_image_path"):
            assert task[key] == original[key]
    get_app_loop().run_until_complete(bridge.chains.load_chains())
    assert bridge.chains.get_chain(chain_id)["tasks"][0]["reference_image_path"] == original["reference_image_path"]

    bridge.saveChain(chain_id, "replaced", "new settings", True)
    qtbot.waitUntil(lambda: bridge.state["chains"][0]["name"] == "replaced")
    replaced = bridge.chains.get_chain(chain_id)["tasks"][0]
    assert replaced["source_id"] == minimax["id"]
    assert replaced["params"]["seed"] == 0
    assert "background" not in replaced["params"]
    assert "output_format" not in replaced["params"]


def test_template_preserves_supported_parameters_and_reference(quick_studio, qtbot, tmp_path):
    from PIL import Image

    bridge, *_ = quick_studio
    reference = tmp_path / "template-reference.png"
    Image.new("RGB", (16, 12), "green").save(reference)
    for key, value in {
        "prompt": "a template",
        "reference": str(reference),
        "transparent": True,
        "output_format": "webp",
    }.items():
        bridge.setDraft(key, value)
    bridge.savePrompt("saved", "")
    qtbot.waitUntil(lambda: len(bridge.state["prompts"]) == 1)
    bridge.setDraft("reference", "")
    bridge.setDraft("transparent", False)
    bridge.usePrompt(bridge.state["prompts"][0])
    assert Path(bridge.state["draft"]["reference"]).read_bytes() == reference.read_bytes()
    assert Path(bridge.state["draft"]["reference"]).parent.name == "references"
    assert bridge.state["draft"]["transparent"]
    assert bridge.state["draft"]["output_format"] == "webp"


def test_waiting_task_cancellation_updates_selected_preview(quick_studio):
    bridge, *_ = quick_studio
    task = GenerationTask(prompt="cancel this")
    bridge.queue.add_task(task)
    bridge.refresh_tasks()
    bridge.selectTask(str(task.id))
    bridge.cancelTask(str(task.id))
    assert bridge.state["preview"]["status"] == "CANCELLED"
    assert not bridge.state["tasks"]


def test_legacy_completed_record_does_not_invent_elapsed_time(quick_studio):
    bridge, *_ = quick_studio
    bridge._publish_preview({"task_id": "legacy", "status": "COMPLETED", "created_at": "2026-01-01T00:00:00"})
    assert bridge.state["previewElapsed"] == ""


def test_compatible_options_survive_refresh_and_reuse(quick_studio):
    bridge, *_ = quick_studio
    loop = get_app_loop()
    source = next(source for source in bridge._sources if source["id"] == bridge.state["sourceId"])
    loop.run_until_complete(
        bridge.db.save_source(dict(source, interface_type="custom", api_base_url="https://relay.test/v1"))
    )
    loop.run_until_complete(bridge.reload_sources())
    bridge.setDraft("quality", "provider-specific")
    bridge.setDraft("n", 3)
    loop.run_until_complete(bridge.reload_sources())
    assert bridge.state["draft"]["quality"] == "provider-specific"
    assert bridge.state["draft"]["n"] == 3
    bridge.usePrompt(
        {
            "source_id": source["id"],
            "model_config_id": bridge.state["modelId"],
            "prompt": "restored",
            "params": {"size": "1280x768", "quality": "provider-specific", "n": 3, "seed": 0},
        }
    )
    assert bridge.state["draft"]["quality"] == "provider-specific"
    assert bridge.state["draft"]["n"] == 3
    assert bridge.task_from_draft(require_key=False).params["seed"] == 0


def test_entire_workflow_is_validated_before_normalized_tasks_start(quick_studio, monkeypatch):
    bridge, *_ = quick_studio
    loop = get_app_loop()
    source = next(source for source in bridge._sources if source["id"] == bridge.state["sourceId"])
    bfl = next(source for source in bridge._sources if source["interface_type"] == "bfl")
    loop.run_until_complete(bridge.db.save_source(dict(source, interface_type="custom", auth_preset="none")))
    loop.run_until_complete(bridge.db.save_source(dict(bfl, auth_preset="none")))
    loop.run_until_complete(bridge.reload_sources())
    flux_model = next(model for model in bridge._models if model["source_id"] == bfl["id"])
    chain_id = loop.run_until_complete(
        bridge.chains.create_chain(
            {
                "name": "legacy options",
                "tasks": [
                    {
                        "prompt": "first",
                        "source_id": source["id"],
                        "model_config_id": bridge.state["modelId"],
                        "negative_prompt": "blur",
                        "params": {
                            "size": "1280×768",
                            "quality": "provider-specific",
                            "n": 3,
                            "seed": "0",
                            "steps": 25,
                            "guidance": 7,
                        },
                    },
                    {
                        "prompt": "second",
                        "source_id": bfl["id"],
                        "model_config_id": flux_model["id"],
                        "params": {"size": "999x768", "n": 1},
                    },
                ],
            }
        )
    )
    started = []
    monkeypatch.setattr(bridge.chains, "start_chain_background", started.append)
    bridge.chainAction(chain_id, "start")
    assert not started
    runtime = bridge.chains.get_chain_status(chain_id)
    assert runtime.tasks[0].params["size"] == "1280×768"
    assert runtime.tasks[0].params["seed"] == "0"
    runtime.tasks[1].params["size"] = "1024x1024"
    bridge.chainAction(chain_id, "start")
    assert started == [chain_id]
    assert runtime.tasks[0].params == {
        "size": "1280x768",
        "quality": "provider-specific",
        "n": 3,
        "seed": 0,
        "steps": 25,
        "guidance": 7,
    }
    assert runtime.tasks[0].negative_prompt == "blur"


def test_selected_task_and_image_survive_other_completions_and_gallery_filters(
    quick_studio, qtbot, monkeypatch, tmp_path
):
    from PIL import Image
    from PySide6.QtGui import QGuiApplication

    from src.adapters.base import BaseAdapter, GenerationResult
    from src.config import encryption
    from src.managers.queue_manager import QueueManager

    bridge, root, _, warnings = quick_studio
    paths = {}
    gates = {name: threading.Event() for name in ("A", "B")}
    for name, colors in {"A": ("#cc5544", "#58a077"), "B": ("#4466cc", "#ccaa44")}.items():
        paths[name] = []
        for index, color in enumerate(colors):
            path = tmp_path / f"{name}-{index}.png"
            Image.new("RGB", (32, 24), color).save(path)
            paths[name].append(str(path))

    class ControlledAdapter(BaseAdapter):
        async def generate(self, task, config):
            while not gates[task.prompt].is_set():
                await asyncio.sleep(0.01)
            return GenerationResult(True, paths[task.prompt])

        async def validate_config(self, config):
            return True

        def get_params_schema(self):
            return {}

    adapter = ControlledAdapter()
    monkeypatch.setattr("src.managers.queue_manager.get_adapter", lambda _: adapter)
    loop = get_app_loop()
    source = next(source for source in bridge._sources if source["interface_type"] == "openai_images")
    loop.run_until_complete(
        bridge.db.save_source(dict(source, api_key_encrypted=encryption.encrypt("offline-placeholder")))
    )
    loop.run_until_complete(bridge.reload_sources())
    bridge.selectSource(source["id"])
    bridge.queue = QueueManager()
    bridge.queue.set_event_callback(bridge.eventsAvailable.emit)
    bridge.queue.max_concurrent = 2
    loop.run_until_complete(bridge.queue.initialize(bridge.db))
    loop.run_until_complete(bridge.queue.start())
    try:
        bridge.setDraft("prompt", "A")
        bridge.generate()
        task_a = bridge.state["selectedTaskId"]
        bridge.setDraft("prompt", "B")
        bridge.generate()
        task_b = bridge.state["selectedTaskId"]
        bridge.selectTask(task_a)
        bridge.searchGallery("no matching record", "")
        gates["B"].set()
        qtbot.waitUntil(
            lambda: any(task["task_id"] == task_b and task["status"] == "COMPLETED" for task in bridge.state["tasks"]),
            timeout=5000,
        )
        assert bridge.state["selectedTaskId"] == task_a
        assert not bridge.state["preview"]["images"]

        gates["A"].set()
        qtbot.waitUntil(lambda: bridge.state["preview"].get("status") == "COMPLETED", timeout=5000)
        assert bridge.state["preview"]["result_paths"] == paths["A"]
        assert len(bridge.state["preview"]["images"]) == 2
        qtbot.waitUntil(lambda: not bridge.state["galleryLoading"])
        assert bridge.state["galleryTotal"] == 0
        bridge.selectPreviewImage(1)
        qtbot.wait(50)
        page = root.property("activePageLoader").property("item")
        expression = QQmlExpression(QQmlEngine.contextForObject(page), page, "imagePath")
        assert expression.evaluate()[0] == paths["A"][1]
        assert not expression.hasError()

        target = tmp_path / "selected-result.png"
        monkeypatch.setattr("src.desktop.QFileDialog.getSaveFileName", lambda *args: (str(target), "PNG"))
        for name in ("savePreviewButton", "copyPreviewButton", "referencePreviewButton"):
            click = QQmlExpression(QQmlEngine.contextForObject(page), page, name + ".clicked()")
            click.evaluate()
            assert not click.hasError(), click.error().toString()
            if name == "savePreviewButton":
                qtbot.waitUntil(target.exists)
                assert target.read_bytes() == Path(paths["A"][1]).read_bytes()
            elif name == "copyPreviewButton":
                qtbot.waitUntil(
                    lambda: (
                        not QGuiApplication.clipboard().image().isNull()
                        and QGuiApplication.clipboard().image().pixelColor(0, 0).name() == "#58a077"
                    )
                )
            else:
                qtbot.waitUntil(lambda: bool(bridge.state["draft"]["reference"]))
                assert Path(bridge.state["draft"]["reference"]).read_bytes() == Path(paths["A"][1]).read_bytes()
                assert Path(bridge.state["draft"]["reference"]).parent.name == "references"

        requested = []
        bridge.viewerRequested.connect(requested.append)
        bridge.viewPreview()
        assert requested[-1]["selected_image_index"] == 1
        qtbot.wait(30)
        assert root.property("modalOpen")
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        count = len(bridge.queue.get_task_snapshots(100))
        QTest.keyClick(root, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        qtbot.wait(100)
        assert len(bridge.queue.get_task_snapshots(100)) == count
        expression = QQmlExpression(QQmlEngine.contextForObject(page), page, "previewPicture.source.toString()")
        assert expression.evaluate()[0] == QUrl.fromLocalFile(paths["A"][1]).toString()
        assert not warnings, warnings
    finally:
        gates["A"].set()
        gates["B"].set()
        loop.run_until_complete(bridge.queue.stop())


@pytest.fixture
def quick_studio(qapp, qtbot, tmp_path, monkeypatch):
    from src.managers.queue_manager import QueueManager

    monkeypatch.setattr(QueueManager, "_instance", QueueManager())
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "images"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumbs"))
    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    if font_path.exists():
        QFontDatabase.addApplicationFont(str(font_path))
    bridge = StudioBridge()
    db = Database(str(tmp_path / "studio.db"))
    loop = get_app_loop()
    loop.run_until_complete(db.connect())
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda errors: warnings.extend(e.toString() for e in errors))
    engine.rootContext().setContextProperty("studio", bridge)
    engine.load(QUrl.fromLocalFile(str(Path(__file__).parents[1] / "src/ui/Main.qml")))
    if not engine.rootObjects():
        loop.run_until_complete(db.close())
    assert engine.rootObjects(), warnings
    loop.run_until_complete(bridge.initialize(db))
    qtbot.wait(250)
    root = engine.rootObjects()[0]
    yield bridge, root, engine, warnings
    root.close()
    bridge._timer.stop()
    bridge._sync_timer.stop()
    engine.deleteLater()
    qtbot.wait(20)
    loop.run_until_complete(db.close())


def test_all_pages_load_and_are_navigable(quick_studio, qtbot):
    bridge, root, engine, warnings = quick_studio
    assert len(bridge.state["sources"]) == 4
    for page in ("create", "gallery", "prompts", "sources", "tools", "ai", "settings"):
        root.setProperty("currentPage", page)
        qtbot.wait(100)
        loader = root.property("activePageLoader")
        assert isinstance(loader, QQuickItem)
        assert loader.property("item") is not None, warnings
    assert not warnings, "\n".join(warnings)


def test_empty_key_never_submits_task(quick_studio):
    bridge, *_ = quick_studio
    bridge.setDraft("prompt", "An offline test")
    before = len(bridge.queue.get_task_snapshots(100))
    errors = []
    bridge.message.connect(lambda message, error: errors.append((message, error)))
    bridge.generate()
    assert len(bridge.queue.get_task_snapshots(100)) == before
    assert errors[-1][1] and "密钥" in errors[-1][0]


def test_navigation_keeps_unsaved_source_fields(quick_studio, qtbot):
    _, root, _, warnings = quick_studio
    root.setProperty("currentPage", "sources")
    qtbot.wait(100)
    page = root.property("activePageLoader").property("item")
    context = QQmlEngine.contextForObject(page)
    setter = QQmlExpression(context, page, "keyField.text = 'offline-unsaved'")
    setter.evaluate()
    assert not setter.hasError()
    root.setProperty("currentPage", "tools")
    qtbot.wait(100)
    root.setProperty("currentPage", "sources")
    qtbot.wait(100)
    restored = root.property("activePageLoader").property("item")
    assert restored == page
    reader = QQmlExpression(QQmlEngine.contextForObject(restored), restored, "keyField.text")
    assert reader.evaluate()[0] == "offline-unsaved"
    assert not warnings


def test_refresh_keeps_draft_and_template_restores_model(quick_studio):
    bridge, *_ = quick_studio
    bridge.setDraft("prompt", "keep this")
    bridge.setDraft("size", "1536x1024")
    get_app_loop().run_until_complete(bridge.reload_sources())
    assert bridge.state["draft"]["prompt"] == "keep this"
    assert bridge.state["draft"]["size"] == "1536x1024"
    gemini = next(s for s in bridge.state["sources"] if s["interface_type"] == "gemini")
    model = next(m for m in bridge.state["models"] if m["source_id"] == gemini["id"])
    bridge.usePrompt(
        {
            "source_id": gemini["id"],
            "model_config_id": model["id"],
            "prompt": "restore",
            "params": {"size": "16:9", "quality": "2K"},
        }
    )
    assert bridge.state["draft"]["size"] == "16:9"
    assert bridge.state["draft"]["quality"] == "2K"
    assert bridge.state["modelId"] == model["id"]


def test_queue_snapshots_are_qml_serializable(quick_studio):
    bridge, *_ = quick_studio
    task = GenerationTask(prompt="offline", params={"_internal": object()})
    bridge.queue.add_task(task)
    bridge.refresh_tasks()
    assert bridge.state["tasks"][0]["params"] == {}
    bridge.cancelTask(str(task.id))


def test_source_save_preserves_key_and_user_draft(quick_studio, qtbot):
    from src.config import encryption

    bridge, *_ = quick_studio
    source = next(s for s in bridge._sources if s["interface_type"] == "openai_images")
    source["api_key_encrypted"] = encryption.encrypt("offline-secret")
    loop = get_app_loop()
    loop.run_until_complete(bridge.db.save_source(source))
    loop.run_until_complete(bridge.reload_sources())
    safe = next(s for s in bridge._state["sources"] if s["id"] == source["id"])
    models = [m for m in bridge._models if m["source_id"] == source["id"]]
    bridge.setDraft("prompt", "preserve")
    bridge.saveSource(dict(safe, name="renamed", proxy="http://localhost:7890"), models, "")
    qtbot.waitUntil(lambda: not bridge._state["busy"])
    saved = loop.run_until_complete(bridge.db.get_source(source["id"]))
    assert encryption.decrypt(saved["api_key_encrypted"]) == "offline-secret"
    assert saved["proxy"] == "http://localhost:7890"
    assert bridge._state["draft"]["prompt"] == "preserve"


def test_single_image_providers_do_not_offer_ignored_counts(quick_studio):
    bridge, *_ = quick_studio
    bridge.setDraft("n", 4)
    gemini = next(s for s in bridge._sources if s["interface_type"] == "gemini")
    bridge.selectSource(gemini["id"])
    assert bridge._state["caps"]["counts"] == [1]
    assert bridge._state["draft"]["n"] == 1


def test_custom_dimensions_survive_refresh_and_template_reuse(quick_studio):
    bridge, *_ = quick_studio
    bridge.setDraft("size", "1280x768")
    get_app_loop().run_until_complete(bridge.reload_sources())
    assert bridge._state["draft"]["size"] == "1280x768"
    bridge.usePrompt(
        {
            "source_id": bridge._state["sourceId"],
            "model_config_id": bridge._state["modelId"],
            "prompt": "reuse",
            "params": {"size": "1280x768"},
        }
    )
    assert bridge._state["draft"]["size"] == "1280x768"


def test_unconfigured_workflow_fails_before_worker_starts(quick_studio, monkeypatch):
    bridge, *_ = quick_studio
    chain_id = get_app_loop().run_until_complete(
        bridge.chains.create_chain(
            {
                "name": "offline",
                "tasks": [
                    {
                        "prompt": "offline",
                        "source_id": bridge._state["sourceId"],
                        "model_config_id": bridge._state["modelId"],
                    }
                ],
            }
        )
    )
    started = []
    monkeypatch.setattr(bridge.chains, "start_chain_background", started.append)
    messages = []
    bridge.message.connect(lambda message, error: messages.append((message, error)))
    bridge.chainAction(chain_id, "start")
    assert not started and messages[-1][1]


def test_copy_and_save_image_keep_original_pixels(quick_studio, qtbot, tmp_path, monkeypatch):
    from PIL import Image
    from PySide6.QtGui import QGuiApplication

    bridge, *_ = quick_studio
    original = tmp_path / "offline.png"
    Image.new("RGB", (16, 12), "green").save(original)
    destination = tmp_path / "saved.png"
    monkeypatch.setattr("src.desktop.QFileDialog.getSaveFileName", lambda *args: (str(destination), "PNG"))
    bridge.saveImage(str(original))
    qtbot.waitUntil(lambda: not bridge._state["busy"])
    assert destination.read_bytes() == original.read_bytes()
    bridge.copyImage(str(original))
    qtbot.waitUntil(lambda: QGuiApplication.clipboard().image().width() == 16)
    assert QGuiApplication.clipboard().image().width() == 16


@pytest.mark.asyncio
async def test_database_search_includes_old_records_and_literal_wildcards(tmp_path):
    db = Database(str(tmp_path / "search.db"))
    await db.connect()
    try:
        for i in range(75):
            await db.save_generation_history(
                {
                    "task_id": str(i),
                    "prompt": "literal 100%_" if i == 0 else "new",
                    "created_at": f"2026-01-{i:03d}",
                    "status": "COMPLETED",
                }
            )
        records, total = await db.search_history("100%_")
        assert total == 1 and records[0]["task_id"] == "0"
        records, total = await db.search_history(limit=60)
        assert len(records) == 60 and total == 75
        older, _ = await db.search_history(limit=60, offset=60)
        assert len(older) == 15
        assert not {r["task_id"] for r in records} & {r["task_id"] for r in older}
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_transaction_rollback_does_not_capture_other_ui_operations(tmp_path):
    db = Database(str(tmp_path / "transactions.db"))
    await db.connect()
    try:
        with pytest.raises(ValueError, match="rollback"):
            async with db.transaction():
                await db.save_generation_history({"task_id": "rolled-back"})
                concurrent = asyncio.create_task(db.save_generation_history({"task_id": "keep"}))
                await asyncio.sleep(0.01)
                assert not concurrent.done()
                raise ValueError("rollback")
        await concurrent
        records = await db.get_generation_history()
        assert [r["task_id"] for r in records] == ["keep"]
    finally:
        await db.close()


def test_async_io_does_not_block_qt_events(qapp, qtbot):
    from PySide6.QtCore import QTimer

    from src.config.event_loop import schedule_async

    ticks = []
    timer = QTimer()
    timer.setInterval(15)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    results = []
    schedule_async(asyncio.sleep(0.25, result="done"), on_success=results.append)
    qtbot.waitUntil(lambda: bool(results), timeout=1500)
    timer.stop()
    assert len(ticks) >= 8
    from src.config import event_loop

    assert not event_loop._pump.isActive()


def test_mocked_generation_reaches_qml_gallery(quick_studio, qtbot, monkeypatch, tmp_path):
    import base64
    import io

    from PIL import Image

    from src.adapters.base import BaseAdapter, GenerationResult
    from src.config import encryption
    from src.managers.queue_manager import QueueManager

    bridge, root, engine, warnings = quick_studio
    image = io.BytesIO()
    Image.new("RGB", (32, 24), "#285D45").save(image, "JPEG")

    class OfflineAdapter(BaseAdapter):
        async def generate(self, task, config):
            paths = await self.save_image_refs([base64.b64encode(image.getvalue()).decode()], task, config)
            return GenerationResult(True, paths)

        async def validate_config(self, config):
            return True

        def get_params_schema(self):
            return {}

    adapter = OfflineAdapter()
    monkeypatch.setattr("src.managers.queue_manager.get_adapter", lambda _: adapter)
    source = bridge._sources[0]
    loop = get_app_loop()
    loop.run_until_complete(
        bridge.db.save_source(dict(source, api_key_encrypted=encryption.encrypt("offline-placeholder")))
    )
    loop.run_until_complete(bridge.reload_sources())
    bridge.selectSource(source["id"])
    bridge.queue = QueueManager()
    bridge.queue.set_event_callback(bridge.eventsAvailable.emit)
    loop.run_until_complete(bridge.queue.initialize(bridge.db))
    loop.run_until_complete(bridge.queue.start())
    try:
        bridge.setDraft("prompt", "offline fixture")
        bridge.generate()
        qtbot.waitUntil(lambda: bridge.state["galleryTotal"] == 1, timeout=5000)
        record = bridge.gallery.records[0]
        assert record["status"] == "COMPLETED"
        assert record["image_path"].endswith(".jpg")
        assert Path(record["thumbnail_path"]).exists()
        root.setProperty("currentPage", "gallery")
        qtbot.wait(150)
        bridge.viewRecord(record)
        qtbot.wait(150)
        assert not warnings, warnings
    finally:
        loop.run_until_complete(bridge.queue.stop())
