"""Durable local image batches. No Qt objects or paid generation tasks live here."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import cast
from uuid import uuid4

from src.config.database import Database
from src.managers import image_assets
from src.managers.history_manager import HistoryManager


class LocalBatchManager:
    def __init__(self, db: Database, changed: Callable | None = None):
        self.db = db
        self.items: list[dict] = []
        self.changed = changed
        self.stop_requested = False

    def _notify(self, kind: str, row: int = -1, values: dict | None = None):
        if self.changed:
            self.changed(kind, row, values or {})

    def patch(self, row: int, **values):
        self.items[row] = dict(self.items[row], **values)
        self._notify("patch", row, values)

    async def persist(self, row: int):
        item = self.items[row]
        await self.db.execute(
            "INSERT INTO local_tool_items (id, position, payload) VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET position=excluded.position, payload=excluded.payload",
            (item["id"], row, json.dumps(item, ensure_ascii=False)),
        )

    async def persist_all(self):
        async with self.db.transaction():
            await self.db.execute("DELETE FROM local_tool_items")
            cursor = await self.db.connection.executemany(
                "INSERT INTO local_tool_items (id, position, payload) VALUES (?, ?, ?)",
                [(item["id"], row, json.dumps(item, ensure_ascii=False)) for row, item in enumerate(self.items)],
            )
            await cursor.close()

    async def restore(self) -> int:
        rows = await self.db.fetchall("SELECT payload FROM local_tool_items ORDER BY position")
        items = [json.loads(row[0]) for row in rows]

        def check_files():
            for item in items:
                if item["status"] in {"running", "loading"}:
                    item.update(status="waiting", error="上次处理中断，点击继续。")
                result = item.get("result") or {}
                if result and not Path(result["path"]).is_file():
                    item.update(status="failed", result={}, outputPath="", error="处理结果已丢失，请重试。")
                elif not result and not Path(item["path"]).is_file() and not (
                    item.get("outputPath") and Path(item["outputPath"]).is_file()
                ):
                    item.update(status="failed", error="原图已丢失，请恢复原文件后重试。")
            return items

        self.items = await asyncio.to_thread(check_files)
        self._notify("reset")
        return len(items)

    def add(self, paths: list[str], *, replace: bool = False) -> list[int]:
        items = [] if replace else list(self.items)
        known = {os.path.normcase(item["path"]) for item in items}
        added = []
        for raw in paths:
            path = str(Path(raw).resolve())
            key = os.path.normcase(path)
            if key in known:
                continue
            known.add(key)
            added.append(len(items))
            items.append({"id": uuid4().hex, "path": path, "name": Path(path).name,
                          "input": {}, "result": {}, "status": "loading", "error": "", "options": {},
                          "historyTaskId": "", "outputPath": ""})
        if added:
            self.items = items
            self._notify("reset")
        return added

    async def inspect(self, rows: list[int]):
        await self.persist_all()
        for row in rows:
            try:
                info = await asyncio.to_thread(image_assets.inspect_image, self.items[row]["path"])
                self.patch(row, input=info, status="waiting", error="")
            except Exception as error:
                self.patch(row, status="failed", error="图片无法打开：" + str(error))
            await self.persist(row)
            if self.stop_requested:
                break

    def remove(self, row: int):
        self.items.pop(row)
        self._notify("reset")

    def clear(self):
        self.items = []
        self._notify("reset")

    def prepare(self, rows: list[int], options: dict, *, retry=False, resume=False) -> list[tuple[int, dict]]:
        work = []
        for row in rows:
            item = self.items[row]
            settings = dict(item["options"] if (retry or resume) and item["options"] else options)
            settings["output_format"] = image_assets.validate_edit_options(**settings)
            work.append((row, settings))
        for row, settings in work:
            item = self.items[row]
            preserve = retry or resume or (item["status"] == "cancelled" and item["options"] == settings
                                          and item["result"] and not item["result"].get("recordSaved"))
            values = {"status": "waiting", "error": "", "options": settings}
            if not preserve or not item["historyTaskId"]:
                task_id = "local_" + uuid4().hex
                values.update(result={}, historyTaskId=task_id,
                              outputPath=image_assets.edit_output_path(task_id, settings["output_format"]))
            elif not item["outputPath"]:
                values["outputPath"] = image_assets.edit_output_path(item["historyTaskId"], settings["output_format"])
            self.patch(row, **values)
        self.stop_requested = False
        return work

    async def execute(self, work: list[tuple[int, dict]]) -> bool:
        saved = False
        # Persist all parameters and reserved output names before any encoding starts.
        await self.persist_all()
        for row, settings in work:
            if self.stop_requested:
                self.patch(row, status="cancelled")
                await self.persist(row)
                continue
            self.patch(row, status="running")
            await self.persist(row)
            try:
                item = self.items[row]
                source = item["input"]
                result = item["result"]
                if not result:
                    if Path(item["outputPath"]).is_file():
                        result = await asyncio.to_thread(image_assets.inspect_image, item["outputPath"])
                        await asyncio.to_thread(image_assets.create_thumbnail, item["outputPath"])
                        result = dict(result, operation=settings["operation"],
                                      savedPercent=round((1 - result["bytes"] / max(1, source["bytes"])) * 100, 1))
                    else:
                        source = await asyncio.to_thread(image_assets.inspect_image, item["path"])
                        self.patch(row, input=source)
                        if source != item["input"]:
                            await self.persist(row)
                        result = await asyncio.to_thread(image_assets.process_image, item["path"],
                                                         **settings, output_path=item["outputPath"])
                    result = dict(result, recordSaved=False)
                    self.patch(row, result=result)
                    # A crash after publication can recover the reserved file even before this write.
                    await self.persist(row)
                elif not Path(result["path"]).is_file():
                    self.patch(row, result={}, outputPath="")
                    raise ValueError("处理结果已丢失，请重试。")
                await HistoryManager(self.db).save_local_edit(source, cast(image_assets.ImageInfo, result), settings, item["historyTaskId"])
                self.patch(row, result=dict(result, recordSaved=True), status="completed", error="")
                saved = True
            except Exception as error:
                self.patch(row, status="failed", error=str(error))
            await self.persist(row)
        return saved
