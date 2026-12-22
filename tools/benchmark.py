"""Reproducible offline startup, database, gallery and local-image benchmarks.

Each workload runs in a fresh process against temporary data. No user DB or API keys.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import io
import json
import math
import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class MemoryCounters(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint32), ("PageFaultCount", ctypes.c_uint32),
                *[(name, ctypes.c_size_t) for name in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                    "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]]


def memory_bytes():
    if os.name == "nt":
        from ctypes import wintypes

        get_process = ctypes.windll.kernel32.GetCurrentProcess
        get_process.restype = wintypes.HANDLE
        get_memory = ctypes.windll.psapi.GetProcessMemoryInfo
        get_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
        counters = MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if get_memory(get_process(), ctypes.byref(counters), counters.cb):
            return {"current": counters.WorkingSetSize, "peak": counters.PeakWorkingSetSize}
    if Path("/proc/self/status").exists():
        fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
        return {"current": int(fields["VmRSS"].split()[0]) * 1024, "peak": int(fields["VmHWM"].split()[0]) * 1024}
    return {"current": None, "peak": None}


def distribution(values):
    values = sorted(values)
    if not values:
        return {"samples": 0, "p50": None, "p95": None, "max": None}
    return {"samples": len(values), "p50": round(values[(len(values) - 1) // 2], 3),
            "p95": round(values[math.ceil(len(values) * 0.95) - 1], 3), "max": round(values[-1], 3)}


def configure(directory):
    from src.config import constants

    constants.DEFAULT_DB_PATH = str(directory / "data.db")
    constants.GENERATIONS_DIR = str(directory / "images")
    constants.THUMBNAILS_DIR = str(directory / "thumbs")


async def database_work(directory, count):
    from PIL import Image

    from src.config.database import Database
    from src.config.utils import get_thumbnail_path

    db = Database(str(directory / "data.db"))
    await db.connect()
    try:
        stream = io.BytesIO()
        Image.linear_gradient("L").resize((320, 220)).convert("RGB").save(stream, "JPEG", quality=80)
        thumbnails = stream.getvalue()
        original_stream = io.BytesIO()
        Image.linear_gradient("L").resize((640, 440)).convert("RGB").save(original_stream, "PNG")
        original = original_stream.getvalue()
        (directory / "thumbs").mkdir(exist_ok=True)
        (directory / "images").mkdir(exist_ok=True)
        records = []
        for index in range(count):
            path = str(directory / "images" / f"{index}.png")
            Path(path).write_bytes(original)
            thumb = get_thumbnail_path(path)
            Path(thumb).write_bytes(thumbnails)
            records.append((f"bench_{index}", "benchmark", f"山景 {index:05d}", "COMPLETED", path, thumb,
                            (datetime(2020, 1, 1) + timedelta(seconds=index)).isoformat()))
        async with db.transaction():
            await db.connection.executemany(
                "INSERT INTO generation_history (task_id, platform_id, prompt, status, image_path, thumbnail_path, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", records)
        results = {}
        for label, query, offset in (("first_page_ms", "", 0), ("keyword_search_ms", "山景 000", 0),
                                     ("last_page_ms", "", max(0, count - 60))):
            samples = []
            for _ in range(30):
                started = time.perf_counter()
                rows, total = await db.search_history(query, limit=60, offset=offset)
                assert total > 0 and rows
                samples.append((time.perf_counter() - started) * 1000)
            results[label] = distribution(samples)
        return {"records": count, "memoryBytes": memory_bytes(), **results}
    finally:
        await db.close()


def drive(coroutine):
    from PySide6.QtCore import QEventLoop, QTimer

    from src.config.event_loop import schedule_async

    wait = QEventLoop()
    result = {}

    def done(value):
        result["value"] = value
        wait.quit()

    def failed(error):
        result["error"] = error
        wait.quit()

    task = schedule_async(coroutine, done, failed)
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(wait.quit)
    timeout.start(300000)
    wait.exec()
    timeout.stop()
    if "error" in result:
        raise result["error"]
    if "value" not in result:
        task.cancel()
        raise TimeoutError("Benchmark workload exceeded five minutes")
    return result["value"]


def batch_work(directory, count, width, height):
    from PIL import Image
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from shiboken6 import delete

    from src.config.database import Database
    from src.config.event_loop import close_app_loop, get_app_loop
    from src.desktop import StudioBridge

    app = QApplication([])
    sources = directory / "batch-inputs"
    sources.mkdir()
    source = Image.linear_gradient("L").resize((width, height)).convert("RGB")
    stream = io.BytesIO()
    source.save(stream, "PNG", compress_level=1)
    data = stream.getvalue()
    del source
    paths = []
    for index in range(count):
        path = sources / f"{index}.png"
        path.write_bytes(data)
        paths.append(str(path))
    del data, stream
    db = Database(str(directory / "batch.db"))
    get_app_loop().run_until_complete(db.connect())
    bridge = StudioBridge()
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda messages: warnings.extend(message.toString() for message in messages))
    engine.rootContext().setContextProperty("studio", bridge)
    engine.load(QUrl.fromLocalFile(str(Path(__file__).parents[1] / "src/ui/Main.qml")))
    assert engine.rootObjects(), warnings
    get_app_loop().run_until_complete(bridge.initialize(db))
    window = engine.rootObjects()[0]
    window.setProperty("currentPage", "tools")
    QTest.qWait(250)

    async def wait_for_tool():
        assert bridge._tool_task
        await bridge._tool_task

    intervals, memory = [], []
    previous = time.perf_counter()

    def tick():
        nonlocal previous
        now = time.perf_counter()
        intervals.append((now - previous) * 1000)
        previous = now
        current = memory_bytes()["current"]
        if current is not None:
            memory.append(current)

    heartbeat = QTimer()
    heartbeat.setInterval(16)
    heartbeat.timeout.connect(tick)
    heartbeat.start()
    started = time.perf_counter()
    try:
        bridge.loadToolImages(paths)
        drive(wait_for_tool())
        inspection_seconds = time.perf_counter() - started
        started = time.perf_counter()
        bridge.runImageTool("resize", "WEBP", 1920, 82)
        drive(wait_for_tool())
        seconds = time.perf_counter() - started
        assert bridge.state["toolCompleted"] == count and bridge.state["galleryTotal"] == count
        assert not warnings, warnings
        return {"images": count, "inputSize": [width, height], "inspectionSeconds": round(inspection_seconds, 3),
                "processingSeconds": round(seconds, 3), "imagesPerSecond": round(count / seconds, 3),
                "uiTimerIntervalMs": distribution(intervals), "sampledWorkloadPeakBytes": max(memory) if memory else None,
                "memoryBytes": memory_bytes(), "qmlLoaded": True, "warnings": warnings,
                "viewport": [window.width(), window.height()]}
    finally:
        heartbeat.stop()
        drive(bridge.shutdown())
        window.close()
        get_app_loop().run_until_complete(db.close())
        delete(engine)
        app.processEvents()
        close_app_loop()


def gallery_work(directory):
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from shiboken6 import delete

    from src.config.database import Database
    from src.config.event_loop import close_app_loop, get_app_loop
    from src.desktop import StudioBridge

    app = QApplication([])
    db = Database(str(directory / "data.db"))
    get_app_loop().run_until_complete(db.connect())
    bridge = StudioBridge()
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda messages: warnings.extend(message.toString() for message in messages))
    engine.rootContext().setContextProperty("studio", bridge)
    engine.load(QUrl.fromLocalFile(str(Path(__file__).parents[1] / "src/ui/Main.qml")))
    assert engine.rootObjects(), warnings
    get_app_loop().run_until_complete(bridge.initialize(db))
    window = engine.rootObjects()[0]
    window.setProperty("currentPage", "gallery")
    QTest.qWait(250)
    page = window.property("activePageLoader").property("item")
    grid = page.findChild(QQuickItem, "galleryGrid")
    assert grid
    frames, ticks = [], []
    previous_frame = previous_tick = time.perf_counter()

    def frame():
        nonlocal previous_frame
        now = time.perf_counter()
        frames.append((now - previous_frame) * 1000)
        previous_frame = now

    def tick():
        nonlocal previous_tick
        now = time.perf_counter()
        ticks.append((now - previous_tick) * 1000)
        previous_tick = now

    window.frameSwapped.connect(frame)
    timer = QTimer()
    timer.setInterval(16)
    timer.timeout.connect(tick)
    timer.start()
    try:
        for _ in range(180):
            maximum = max(0, grid.property("contentHeight") - grid.height())
            grid.setProperty("contentY", min(maximum, grid.property("contentY") + 100))
            window.update()
            QTest.qWait(16)
        assert not warnings, warnings
        return {"totalRecords": bridge.state["galleryTotal"], "loadedRecords": bridge.gallery.rowCount(),
                "scrollSteps": 180, "forcedFrameRequests": True,
                "uiTimerIntervalMs": distribution(ticks), "frameIntervalMs": distribution(frames),
                "memoryBytes": memory_bytes(), "warnings": warnings}
    finally:
        timer.stop()
        window.close()
        drive(bridge.shutdown())
        get_app_loop().run_until_complete(db.close())
        delete(engine)
        app.processEvents()
        close_app_loop()


def startup_work(directory):
    from PySide6.QtCore import QTimer

    from src.app import ImageMakerApp

    app = ImageMakerApp(["WHai", "--smoke-test"])
    timer = QTimer()
    timer.setInterval(20)
    started = time.perf_counter()

    def check():
        if app._bridge and app._bridge.state["ready"]:
            (directory / "ready.json").write_text(json.dumps({"memoryBytes": memory_bytes()}), encoding="utf-8")
            timer.stop()
            app.quit()
        elif time.perf_counter() - started > 30:
            app.quit()

    timer.timeout.connect(check)
    timer.start()
    app.exec()
    assert (directory / "ready.json").exists(), "App did not become ready within 30 seconds"
    return json.loads((directory / "ready.json").read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--history", type=int, default=10000)
    parser.add_argument("--images", type=int, default=200)
    parser.add_argument("--width", type=int, default=4096)
    parser.add_argument("--height", type=int, default=3072)
    parser.add_argument("--startup-runs", type=int, default=3)
    parser.add_argument("--native", action="store_true", help="Use the host display and GPU instead of offscreen software rendering")
    parser.add_argument("--worker", choices=["database", "batch", "gallery", "startup"], help=argparse.SUPPRESS)
    parser.add_argument("--directory", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(args.history, args.images, args.width, args.height, args.startup_runs) < 1 or args.width * args.height > 40000000:
        parser.error("Counts and dimensions must be positive; images must be at most 40 million pixels")
    if args.native:
        os.environ.pop("QT_QPA_PLATFORM", None)
        os.environ.pop("QT_QUICK_BACKEND", None)
    else:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["QT_QUICK_BACKEND"] = "software"
    if args.worker:
        configure(args.directory)
        if args.worker == "database":
            result = asyncio.run(database_work(args.directory, args.history))
        elif args.worker == "batch":
            result = batch_work(args.directory, args.images, args.width, args.height)
        elif args.worker == "gallery":
            result = gallery_work(args.directory)
        else:
            result = startup_work(args.directory)
        (args.directory / (args.worker + ".json")).write_text(json.dumps(result, indent=2), encoding="utf-8")
        return
    if not args.output:
        parser.error("--output is required")
    from PIL import __version__ as pillow_version
    from PySide6.QtCore import qVersion

    report = {"environment": {"os": platform.system() + " " + platform.release(), "python": platform.python_version(),
                              "qt": qVersion(), "pillow": pillow_version, "cpuCount": os.cpu_count(),
                              "platform": os.environ.get("QT_QPA_PLATFORM", "native"),
                              "renderBackend": os.environ.get("QT_QUICK_BACKEND", "native")}}
    with tempfile.TemporaryDirectory(prefix="whai-benchmark-") as temporary:
        root = Path(temporary)
        for work in [*["startup"] * args.startup_runs, "database", "gallery", "batch"]:
            directory = root / ("startup-" + str(len(report.get("startup", [])))) if work == "startup" else root
            directory.mkdir(exist_ok=True)
            command = [sys.executable, str(Path(__file__).resolve()), "--worker", work, "--directory", str(directory),
                       "--history", str(args.history), "--images", str(args.images), "--width", str(args.width), "--height", str(args.height)]
            if args.native:
                command.append("--native")
            started = time.perf_counter()
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0) as process:
                ready_seconds = None
                while work == "startup" and process.poll() is None:
                    if (directory / "ready.json").is_file():
                        ready_seconds = round(time.perf_counter() - started, 3)
                        break
                    if time.perf_counter() - started > 45:
                        process.kill()
                        raise TimeoutError("Startup benchmark timed out")
                    time.sleep(0.01)
                try:
                    stdout, stderr = process.communicate(timeout=600)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                    raise
                if process.returncode:
                    raise RuntimeError(f"{work} failed: " + (stdout + stderr).decode(errors="replace"))
            result = json.loads((directory / (work + ".json")).read_text(encoding="utf-8"))
            if work == "startup":
                # A very fast process may have exited between two polls.
                result["processToReadySeconds"] = ready_seconds or round(time.perf_counter() - started, 3)
                report.setdefault("startup", []).append(result)
            else:
                report[work] = result
            print(f"Completed {work}", flush=True)
    report["limits"] = ["Synthetic gradient images and history; no paid APIs or user data.",
                        "Startup includes subprocess creation and imports; readiness is polled at 10 ms. OS disk caches are not flushed.",
                        "UI timer intervals measure event-loop scheduling, not input latency. Frame intervals depend on the selected renderer.",
                        "Process peak working set includes setup; batch sampled peak covers inspection and processing at 16 ms intervals."]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved report to {args.output}")


if __name__ == "__main__":
    main()
