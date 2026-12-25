"""Qt Quick presentation bridge. Network and persistence stay in the Python services."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QBuffer,
    QIODevice,
    QModelIndex,
    QObject,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QDesktopServices, QGuiApplication, QImage
from PySide6.QtWidgets import QFileDialog

from src.config import constants, encryption
from src.config.database import Database
from src.config.event_loop import schedule_async
from src.config.generation import MAX_REFERENCE_IMAGES, generation_options
from src.config.providers import (
    INTERFACE_LABELS,
    PROVIDER_PRESETS,
    RETIRED_MODELS,
    adapter_id,
    make_preset,
    model_capabilities,
    sanitize_capabilities_override,
)
from src.config.utils import parse_headers, safe_int
from src.managers import image_assets
from src.managers.batch_ops_manager import BatchOpsManager
from src.managers.discovery_manager import discover_models, probe_source_health
from src.managers.generation_service import DEFAULT_MCP_MAX_PER_CALL, get_mcp_settings, is_source_configured
from src.managers.history_manager import HistoryManager
from src.managers.local_batch_manager import LocalBatchManager
from src.managers.migration_manager import ExportOptions, ImportOptions, MigrationManager
from src.managers.node_profile_manager import export_profile, export_share_code, import_profile
from src.managers.prompt_manager import PromptManager
from src.managers.queue_manager import QueueManager
from src.managers.storage_manager import StorageManager
from src.managers.task_chain_manager import TaskChainManager
from src.mcp.installer import (
    detect_agents,
    doctor_mcp,
    install_cli_to_path,
    install_companion_skill,
    install_mcp_for_agents,
    list_skill_targets,
    uninstall_mcp_for_agents,
)
from src.models.task import GenerationTask


class RecordModel(QAbstractListModel):
    """Incremental gallery model; delegates and images exist only around the viewport."""

    ItemRole = int(Qt.ItemDataRole.UserRole) + 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.records: list[dict] = []

    def roleNames(self):
        return {self.ItemRole: b"record"}

    def rowCount(self, parent=None):
        parent = parent or QModelIndex()
        return 0 if parent.isValid() else len(self.records)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role == self.ItemRole and 0 <= index.row() < len(self.records):
            return self.records[index.row()]
        return None

    def replace(self, records):
        self.beginResetModel()
        self.records = records
        self.endResetModel()

    def append(self, records):
        if not records:
            return
        start = len(self.records)
        self.beginInsertRows(QModelIndex(), start, start + len(records) - 1)
        self.records.extend(records)
        self.endInsertRows()

    def patch(self, row, **values):
        self.records[row] = dict(self.records[row], **values)
        index = self.index(row, 0)
        self.dataChanged.emit(index, index, [self.ItemRole])


def file_url(path):
    return QUrl.fromLocalFile(str(path)).toString() if path else ""


def valid_dimensions(value):
    parts = str(value).replace("×", "x").lower().split("x")
    return len(parts) == 2 and all(part.isdigit() and int(part) > 0 for part in parts)


def system_reduced_motion():
    if os.name == "nt":
        import ctypes

        enabled = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return not bool(enabled.value)
    elif sys.platform == "darwin":
        import subprocess

        try:
            proc = subprocess.run(
                ["defaults", "read", "com.apple.universalaccess", "reduceMotion"],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            return proc.returncode == 0 and proc.stdout.strip() in ("1", "true", "YES")
        except Exception:
            return False
    return False


class StudioBridge(QObject):
    stateChanged = Signal()
    message = Signal(str, bool)
    navigate = Signal(str)
    viewerRequested = Signal(dict)
    eventsAvailable = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.db: Database | None = None
        self.queue = QueueManager.get_instance()
        self.chains: TaskChainManager | None = None
        self.gallery = RecordModel(self)
        self.tools = RecordModel(self)
        self.local_batch: LocalBatchManager | None = None
        self.storage: StorageManager | None = None
        self._storage_task: asyncio.Task | None = None
        self._tool_task: asyncio.Task | None = None
        self._tool_closing = False
        self._sources: list[dict] = []
        self._models: list[dict] = []
        self._query = ""
        self._filter = ""
        self._origin_filter = ""
        self._gallery_revision = 0
        self._preview_revision = 0
        self._reference_revision = 0
        self._reference_task: asyncio.Task | None = None
        self._sync_fingerprint: dict | None = None
        self._sync_checking = False
        self._state = {
            "ready": False,
            "loadingText": "正在打开工作台…",
            "busy": False,
            "galleryLoading": False,
            "sources": [],
            "models": [],
            "activeSources": [],
            "activeModels": [],
            "tasks": [],
            "selectedTaskId": "",
            "preview": {},
            "previewImageIndex": 0,
            "previewElapsed": "",
            "prompts": [],
            "chains": [],
            "toolInput": {},
            "toolResult": {},
            "toolBusy": False,
            "toolLoading": False,
            "toolError": "",
            "toolTotal": 0,
            "toolCompleted": 0,
            "toolFailed": 0,
            "toolOutputCount": 0,
            "toolSelectedIndex": -1,
            "toolStopRequested": False,
            "toolExporting": False,
            "toolRestored": False,
            "toolOptions": {"operation": "convert", "output_format": "PNG", "edge": 2048, "quality": 85},
            "storageBusy": False,
            "storageReport": {},
            "storageMessage": "",
            "sourceId": "",
            "modelId": "",
            "sourceName": "",
            "modelDisplayName": "",
            "sourceConfigured": False,
            "sourceHealth": "unverified",
            "sourceLastError": "",
            "caps": model_capabilities("openai_images", "gpt-image-2"),
            "draft": {
                "prompt": "",
                "negative_prompt": "",
                "size": "1024x1024",
                "quality": "auto",
                "n": 1,
                "seed": "",
                "output_format": "png",
                "transparent": False,
                "reference": "",
                "references": [],
                "referenceUrls": [],
                "mask": "",
                "maskUrl": "",
            },
            "presets": [
                {"id": key, **{k: v for k, v in value.items() if k != "models"}}
                for key, value in PROVIDER_PRESETS.items()
            ],
            "interfaces": [{"id": key, "name": value} for key, value in INTERFACE_LABELS.items()],
            "galleryTotal": 0,
            "galleryHasMore": False,
            "selected": [],
            "activeCount": 0,
            "reducedMotion": system_reduced_motion(),
            "dark": False,
            "concurrent": constants.DEFAULT_CONCURRENT,
            "version": constants.APP_VERSION,
            "dataPath": str(Path(constants.DEFAULT_DB_PATH).parent),
            "imagePath": constants.GENERATIONS_DIR,
            "discoveryBusy": False,
            "discoveredModels": [],
            "aiBusy": False,
            "aiAgents": [],
            "skillTargets": [],
            "mcpDoctor": {},
            "mcpSettings": {
                "max_per_call": DEFAULT_MCP_MAX_PER_CALL,
                "hourly_limit": 0,
                "daily_limit": 0,
                "include_preview": True,
            },
            "genStats": {
                "total_tasks": 0,
                "completed_tasks": 0,
                "failed_tasks": 0,
                "total_images": 0,
                "today_tasks": 0,
                "today_images": 0,
                "by_origin": {},
            },
        }
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._refresh_preview_elapsed)
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(5000)
        self._sync_timer.timeout.connect(self.refreshExternalChanges)
        self.eventsAvailable.connect(self._drain_events, Qt.ConnectionType.QueuedConnection)
        self.queue.set_event_callback(self.eventsAvailable.emit)

    @Property(dict, notify=stateChanged)
    def state(self):
        return self._state

    @Property(QObject, constant=True)
    def galleryModel(self):
        return self.gallery

    @Property(QObject, constant=True)
    def toolModel(self):
        return self.tools

    def update(self, **values):
        changed = {key: value for key, value in values.items() if self._state.get(key) != value}
        if changed:
            self._state.update(changed)
            self.stateChanged.emit()

    def launch(self, operation, success=None, busy=False):
        if busy and self._state["busy"]:
            operation.close()
            return
        if busy:
            self.update(busy=True)

        def done(value):
            if busy:
                self.update(busy=False)
            if success:
                success(value)

        def failed(error):
            if busy:
                self.update(busy=False)
            self.message.emit(str(error), True)

        return schedule_async(operation, on_success=done, on_error=failed)

    async def initialize(self, db: Database):
        self.db = db
        self.update(loadingText="正在整理来源与作品…")
        # Presets contain no credentials and never make a network request.
        if not await db.get_sources():
            async with db.transaction():
                for key in ("openai", "gemini", "bfl", "minimax"):
                    source, models = make_preset(key, "src_" + uuid4().hex)
                    await db.save_source(source)
                    for model in models:
                        await db.save_source_model(model)
        # Preserve custom relays and old records, but retire unsupported official defaults.
        for source in await db.get_sources():
            if QUrl(source["api_base_url"]).host() != "api.openai.com":
                continue
            models = await db.get_source_models(source["id"])
            retired = [model for model in models if model["model_id"] in RETIRED_MODELS and model["is_active"]]
            if retired:
                async with db.transaction():
                    for model in retired:
                        await db.save_source_model(dict(model, is_active=0))
                    if not any(m["is_active"] and m["model_id"] not in RETIRED_MODELS for m in models):
                        _, replacements = make_preset("openai", source["id"])
                        for model in replacements:
                            model["id"] = "mdl_" + uuid4().hex
                            await db.save_source_model(model)
        self.chains = TaskChainManager(db, self.queue)
        self.chains.set_status_callback(lambda _: self.refresh_chains())
        self.chains.set_event_callback(self.eventsAvailable.emit)
        await self.chains.load_chains()
        await self.reload_sources()
        self.selectSource(await db.get_pref("last_source"))
        self.selectModel(await db.get_pref("last_model"))
        await self.reload_prompts()
        await self.load_gallery()
        self.local_batch = LocalBatchManager(db, self._batch_changed)
        self.storage = StorageManager(db)
        restored = await self.local_batch.restore()
        try:
            options = json.loads(await db.get_pref("local_tool_options", "{}"))
            if options:
                image_assets.validate_edit_options(**options)
                self.update(toolOptions=options)
        except (TypeError, ValueError):
            pass
        self.update(toolRestored=bool(restored))
        self.refresh_chains()
        motion = await db.get_pref("reduced_motion", "system")
        concurrent = max(1, min(4, safe_int(await db.get_pref("concurrent"), constants.DEFAULT_CONCURRENT)))
        self.queue.max_concurrent = concurrent
        self.update(
            ready=True,
            dark=await db.get_pref("theme", "light") == "dark",
            reducedMotion=system_reduced_motion() if motion == "system" else motion == "true",
            concurrent=concurrent,
        )
        await self._refresh_ai_state(scan_agents=True)
        self._sync_fingerprint = await db.get_sync_fingerprint()
        self._sync_timer.start()
        self._drain_events()

    async def reload_sources(self):
        assert self.db
        self._sources = await self.db.get_sources()
        self._models = await self.db.get_source_models()
        safe = []
        for source in self._sources:
            item = {k: v for k, v in source.items() if k != "api_key_encrypted"}
            item["has_key"] = is_source_configured(source)
            safe.append(item)
        self.update(sources=safe, models=self._models, activeSources=[s for s in safe if s["is_active"]])
        self.selectSource(self._state["sourceId"])

    @Slot(str)
    def selectSource(self, source_id):
        active = self._state["activeSources"]
        fallback = next((s for s in active if s["interface_type"] == "openai_images"), active[0] if active else {})
        source_id = source_id if any(s["id"] == source_id for s in active) else fallback.get("id", "")
        models = [m for m in self._models if m["source_id"] == source_id and m["is_active"]]
        self.update(sourceId=source_id, activeModels=models)
        source = next((s for s in self._sources if s["id"] == source_id), {})
        self.update(
            sourceName=source.get("name", "") if source else "",
            sourceConfigured=is_source_configured(source) if source else False,
            sourceHealth=(source.get("health_status") or "unverified") if source else "unverified",
            sourceLastError=(source.get("last_error") or "") if source else "",
        )
        self.selectModel(self._state["modelId"])

    @Slot()
    def configureSource(self):
        self.update(editSourceId=self._state["sourceId"])
        self.navigate.emit("sources")

    @Slot(str)
    def selectModel(self, model_id):
        models = self._state["activeModels"]
        model = next((m for m in models if m["id"] == model_id), models[0] if models else None)
        changed = (model["id"] if model else "") != self._state["modelId"]
        source = next((s for s in self._sources if s["id"] == self._state["sourceId"]), {})
        caps = model_capabilities(
            source.get("interface_type", "openai_images"),
            model["model_id"] if model else "",
            overrides=model.get("capabilities_json") if model else None,
            reference_image_enabled=model.get("reference_image_enabled") if model else None,
        )
        draft = dict(self._state["draft"])
        if changed and model:
            draft.update(size=model["default_size"], quality=model["default_quality"], n=model["default_n"])
        if draft["size"] not in caps["sizes"] and not (caps["custom_size"] and valid_dimensions(draft["size"])):
            draft["size"] = caps["sizes"][0]
        compatible = source.get("interface_type") in {"custom", "openai_chat_image", "comfyui"} or (
            source.get("interface_type") == "openai_images" and model and not model["model_id"].startswith("gpt-image-")
        )
        if not str(draft["quality"]).strip() or (not compatible and draft["quality"] not in caps["qualities"]):
            draft["quality"] = caps["qualities"][0]
        count = safe_int(draft["n"], 1)
        if count < 1 or (len(caps["counts"]) == 1 and count != caps["counts"][0]):
            draft["n"] = caps["counts"][0]
        else:
            draft["n"] = count
        self.update(
            modelId=model["id"] if model else "",
            modelDisplayName=model["display_name"] if model else "",
            caps=caps,
            draft=draft,
        )

    def _sync_draft_media(self, draft: dict) -> dict:
        refs = [str(p).strip() for p in (draft.get("references") or []) if str(p or "").strip()]
        seen: set[str] = set()
        deduped: list[str] = []
        for p in refs:
            if p not in seen:
                seen.add(p)
                deduped.append(p)
        deduped = deduped[:MAX_REFERENCE_IMAGES]
        draft["references"] = deduped
        draft["reference"] = deduped[0] if deduped else ""
        draft["referenceUrls"] = [file_url(p) if not p.startswith(("http://", "https://")) else p for p in deduped]
        mask = str(draft.get("mask") or "").strip() if deduped else ""
        draft["mask"] = mask
        draft["maskUrl"] = (file_url(mask) if not mask.startswith(("http://", "https://")) else mask) if mask else ""
        return draft

    @Slot(str, "QVariant")
    def setDraft(self, key, value):
        if key in ("reference", "references"):
            self._reference_revision += 1
        if key in self._state["draft"]:
            draft = dict(self._state["draft"])
            if key == "reference":
                cleaned = str(value or "").strip()
                draft["references"] = [cleaned] if cleaned else []
                self._sync_draft_media(draft)
            elif key == "references":
                draft["references"] = list(value) if isinstance(value, (list, tuple)) else []
                self._sync_draft_media(draft)
            elif key == "mask":
                draft["mask"] = str(value or "").strip()
                self._sync_draft_media(draft)
            else:
                draft[key] = value
            self.update(draft=draft)

    def task_from_draft(self, prompt=None, require_key=True):
        source = next((s for s in self._sources if s["id"] == self._state["sourceId"]), None)
        model = next((m for m in self._models if m["id"] == self._state["modelId"]), None)
        draft = self._state["draft"]
        if not source or not model or model["source_id"] != source["id"]:
            raise ValueError("请先添加来源，并至少启用一个模型。")
        if (
            require_key
            and not source.get("api_key_encrypted")
            and source["auth_preset"] != "none"
            and not parse_headers(source.get("custom_headers"))
        ):
            raise ValueError("这个来源还没有密钥。请在「来源」中填写后保存。")
        text = (prompt if prompt is not None else draft["prompt"]).strip()
        if not text:
            raise ValueError("先写下你想生成的画面。")
        if model["model_id"] in RETIRED_MODELS and QUrl(source["api_base_url"]).host() == "api.openai.com":
            raise ValueError("这个官方模型已退役，请选择 GPT Image 模型。")
        return GenerationTask(
            platform_id=adapter_id(source["interface_type"]),
            source_id=source["id"],
            model_config_id=model["id"],
            prompt=text,
            origin="desktop",
            **generation_options(
                source["interface_type"],
                model["model_id"],
                dict(draft, prompt=text),
                capabilities_overrides=model.get("capabilities_json"),
                reference_image_enabled=model.get("reference_image_enabled"),
            ),
        )

    @Slot()
    def generate(self):
        try:
            task = self.task_from_draft()
            self.queue.add_task(task)
            self.refresh_tasks()
            self.selectTask(str(task.id))
            self.message.emit("已加入队列，可以继续编辑下一张。", False)
        except (ValueError, TypeError) as error:
            self.message.emit(str(error), True)

    @Slot(str)
    def cancelTask(self, task_id):
        cancelled = self.queue.cancel_task(task_id)
        if cancelled and self._state["selectedTaskId"] == task_id:
            self._publish_preview(
                dict(self._state["preview"], status="CANCELLED", completed_at=datetime.now().isoformat())
            )
        self.refresh_tasks()

    def refresh_tasks(self):
        tasks = self.queue.get_task_snapshots(100)
        items = []
        for task in tasks:
            item = dict(task)
            item.pop("id", None)
            item["params"] = {k: v for k, v in item["params"].items() if not k.startswith("_")}
            items.append(item)
        self.update(tasks=items, activeCount=sum(t["status"] in ("WAITING", "PENDING", "GENERATING") for t in items))
        selected = next((task for task in items if task["task_id"] == self._state["selectedTaskId"]), None)
        if selected:
            # Keep persisted diagnostics when a later refresh contains only queue fields.
            self._publish_preview(dict(self._state["preview"], **selected))

    def _present_record(self, row):
        record = dict(row)
        paths = list(record.get("result_paths") or [])
        if not paths and record.get("image_path"):
            paths = [record["image_path"]]
        record["result_paths"] = paths
        record["image_path"] = record.get("image_path") or (paths[0] if paths else "")
        record["images"] = [file_url(path) for path in paths]
        record["imageUrl"] = file_url(record["image_path"])
        record["thumbnailUrl"] = file_url(record.get("thumbnail_path") or record["image_path"])
        record["dateText"] = (record.get("created_at") or "").replace("T", " ")[:16]
        record["modelText"] = next(
            (model["display_name"] for model in self._models if model["id"] == record.get("model_config_id")),
            record.get("platform_id") or "",
        )
        record["isLocalEdit"] = HistoryManager.is_local_edit(record)
        if record["isLocalEdit"]:
            record["modelText"] = "本地图片工具"
        record["sourceText"] = next(
            (source["name"] for source in self._sources if source["id"] == record.get("source_id")), ""
        )
        origin = str(record.get("origin") or "desktop")
        record["origin"] = origin
        if origin == "cli":
            record["originText"] = "CLI"
        elif origin.startswith("mcp:"):
            record["originText"] = "MCP · " + origin.removeprefix("mcp:")
        elif origin == "mcp":
            record["originText"] = "MCP"
        else:
            record["originText"] = "桌面"
        record.pop("id", None)
        record["params"] = {
            key: value for key, value in (record.get("params") or {}).items() if not key.startswith("_")
        }
        return record

    def _publish_preview(self, record):
        record = self._present_record(record)
        index = min(self._state["previewImageIndex"], max(0, len(record["images"]) - 1))
        self.update(preview=record, previewImageIndex=index)
        if record.get("status") in ("WAITING", "PENDING", "GENERATING"):
            self._timer.start()
        else:
            self._timer.stop()
        self._refresh_preview_elapsed()

    def _refresh_preview_elapsed(self):
        record = self._state["preview"]
        start = record.get("started_at") or record.get("created_at")
        elapsed = ""
        if start and (record.get("completed_at") or record.get("status") in ("WAITING", "PENDING", "GENERATING")):
            try:
                begin = datetime.fromisoformat(start)
                end = (
                    datetime.fromisoformat(record["completed_at"])
                    if record.get("completed_at")
                    else datetime.now(begin.tzinfo)
                )
                seconds = max(0, int((end - begin).total_seconds()))
                label = (
                    "已等待" if record.get("status") == "WAITING" else "耗时" if record.get("started_at") else "总用时"
                )
                elapsed = f"{label} {seconds // 60}:{seconds % 60:02d}"
            except (TypeError, ValueError):
                pass
        self.update(previewElapsed=elapsed)

    @Slot(str)
    def selectTask(self, task_id):
        self._preview_revision += 1
        revision = self._preview_revision
        if task_id != self._state["selectedTaskId"]:
            self.update(selectedTaskId=task_id, preview={}, previewImageIndex=0, previewElapsed="")
        queued = next((task for task in self._state["tasks"] if task["task_id"] == task_id), None)
        if queued:
            self._publish_preview(dict(self._state["preview"], **queued))
        if not self.db or (queued and queued["status"] not in ("COMPLETED", "FAILED")):
            return

        async def load():
            assert self.db
            record = await self.db.get_history_by_task_id(task_id)
            if record and revision == self._preview_revision and task_id == self._state["selectedTaskId"]:
                self._publish_preview(dict(self._state["preview"], **record))

        self.launch(load())

    @Slot(int)
    def selectPreviewImage(self, index):
        if 0 <= index < len(self._state["preview"].get("images", [])):
            self.update(previewImageIndex=index)

    @Slot()
    def viewPreview(self):
        if self._state["preview"]:
            self.viewRecord(dict(self._state["preview"], selected_image_index=self._state["previewImageIndex"]))

    def _append_reference_paths(self, paths: list[str], *, navigate_to_create: bool = False):
        if self._state["storageBusy"]:
            return
        if not self._state["caps"]["reference"]:
            self.message.emit("当前模型不支持参考图，请先选择支持参考图的模型。", True)
            return
        cleaned: list[str] = []
        for raw in paths:
            s = str(raw or "").strip()
            if not s:
                continue
            if s.startswith("file://"):
                s = QUrl(s).toLocalFile()
            if Path(s).is_file():
                cleaned.append(s)
        if not cleaned:
            self.message.emit("图片文件不存在，请重新选择。", True)
            return
        existing = list(self._state["draft"].get("references") or [])
        remaining = max(0, MAX_REFERENCE_IMAGES - len(existing))
        if remaining <= 0:
            self.message.emit(f"最多可挂载 {MAX_REFERENCE_IMAGES} 张参考图，请先移除部分图片。", True)
            return
        to_add = cleaned[:remaining]
        self._reference_revision += 1
        revision = self._reference_revision

        async def retain():
            retained_list = [await asyncio.to_thread(image_assets.retain_reference, p) for p in to_add]
            if revision != self._reference_revision or not self._state["caps"]["reference"]:
                return
            draft = dict(self._state["draft"])
            merged = list(draft.get("references") or [])
            added = 0
            for item in retained_list:
                if item not in merged and len(merged) < MAX_REFERENCE_IMAGES:
                    merged.append(item)
                    added += 1
            draft["references"] = merged
            self._sync_draft_media(draft)
            self.update(draft=draft)
            if navigate_to_create:
                self.navigate.emit("create")
            if added:
                msg = (
                    f"已添加 {added} 张参考图（共 {len(merged)} 张），可支持多图融合或涂抹蒙版。"
                    if len(merged) > 1
                    else "已作为参考图，可修改提示词继续创作。"
                )
                self.message.emit(msg, False)

        self._reference_task = self.launch(retain())

    @Slot(str)
    def useImageAsReference(self, path):
        self._append_reference_paths([path], navigate_to_create=True)

    def _drain_events(self):
        events = self.queue.drain_status_events()
        if events:
            self.refresh_tasks()
            if any(event in ("completed", "failed") for _, event in events):
                self.launch(self.load_gallery())
                if any(
                    str(task.id) == self._state["selectedTaskId"] and event in ("completed", "failed")
                    for task, event in events
                ):
                    self.selectTask(self._state["selectedTaskId"])
            for task, event in events:
                if task.params.get("_persistence_error"):
                    self.message.emit("图片已处理，但历史记录保存失败：" + str(task.params["_persistence_error"]), True)
                elif event == "failed":
                    self.message.emit(task.error or "生成失败，请在作品详情查看诊断。", True)
        if self.chains and self.chains.drain_status_events():
            self.refresh_chains()

    @Slot("QVariantList")
    def addReferenceFiles(self, paths):
        self._append_reference_paths([str(p) for p in (paths or [])], navigate_to_create=False)

    @Slot()
    def chooseReference(self):
        paths, _ = QFileDialog.getOpenFileNames(None, "选择参考图（可多选）", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if paths:
            self._append_reference_paths(paths, navigate_to_create=False)

    @Slot()
    def pasteReferenceFromClipboard(self):
        if self._state["storageBusy"]:
            return
        if not self._state["caps"]["reference"]:
            self.message.emit("当前模型不支持参考图，请先选择支持参考图的模型。", True)
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is None:
            return
        img: QImage = clipboard.image()
        if img.isNull():
            mime = clipboard.mimeData()
            if mime and mime.hasUrls():
                local_paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
                if local_paths:
                    self._append_reference_paths(local_paths, navigate_to_create=False)
                    return
            self.message.emit("剪贴板中没有图片，请先截图或复制图片后再粘贴。", True)
            return
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, b"PNG")
        png_bytes = bytes(buf.data().data())
        buf.close()

        async def save_clip():
            saved_path, _ = await asyncio.to_thread(image_assets.store_reference, png_bytes)
            draft = dict(self._state["draft"])
            merged = list(draft.get("references") or [])
            if len(merged) >= MAX_REFERENCE_IMAGES:
                raise ValueError(f"最多可挂载 {MAX_REFERENCE_IMAGES} 张参考图。")
            if saved_path not in merged:
                merged.append(saved_path)
            draft["references"] = merged
            self._sync_draft_media(draft)
            self.update(draft=draft)

        self.launch(save_clip(), lambda _: self.message.emit("已从剪贴板粘贴参考图。", False))

    @Slot(int)
    def removeReferenceAt(self, index):
        self._reference_revision += 1
        draft = dict(self._state["draft"])
        refs = list(draft.get("references") or [])
        if 0 <= index < len(refs):
            refs.pop(index)
            draft["references"] = refs
            self._sync_draft_media(draft)
            self.update(draft=draft)

    @Slot(int)
    def moveReferenceToFront(self, index):
        draft = dict(self._state["draft"])
        refs = list(draft.get("references") or [])
        if 1 <= index < len(refs):
            item = refs.pop(index)
            refs.insert(0, item)
            draft["references"] = refs
            self._sync_draft_media(draft)
            self.update(draft=draft)
            self.message.emit("已设为首图（局部重绘底图）。", False)

    @Slot()
    def clearReferences(self):
        self._reference_revision += 1
        draft = dict(self._state["draft"])
        draft["references"] = []
        draft["mask"] = ""
        self._sync_draft_media(draft)
        self.update(draft=draft)

    @Slot()
    def chooseMask(self):
        if not self._state["draft"].get("references"):
            self.message.emit("请先添加至少一张参考图，再设置局部重绘蒙版。", True)
            return
        path, _ = QFileDialog.getOpenFileName(None, "选择蒙版图片（透明区为重绘区域）", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if not path:
            return

        async def retain_mask():
            saved = await asyncio.to_thread(image_assets.retain_reference, path)
            draft = dict(self._state["draft"])
            draft["mask"] = saved
            self._sync_draft_media(draft)
            self.update(draft=draft)

        self.launch(retain_mask(), lambda _: self.message.emit("已加载局部重绘蒙版。", False))

    @Slot("QVariantList")
    def savePaintedMask(self, strokes):
        refs = list(self._state["draft"].get("references") or [])
        if not refs:
            self.message.emit("请先添加参考图后再绘制蒙版。", True)
            return
        base_path = refs[0]
        parsed_strokes = list(strokes or [])

        async def render():
            saved = await asyncio.to_thread(image_assets.render_mask_from_strokes, base_path, parsed_strokes)
            draft = dict(self._state["draft"])
            draft["mask"] = saved
            self._sync_draft_media(draft)
            self.update(draft=draft)

        self.launch(render(), lambda _: self.message.emit("局部重绘蒙版已保存。", False))

    @Slot()
    def clearMask(self):
        draft = dict(self._state["draft"])
        draft["mask"] = ""
        self._sync_draft_media(draft)
        self.update(draft=draft)

    @Slot(str)
    def addPreset(self, preset_id):
        async def add():
            assert self.db
            source, models = make_preset(preset_id, "src_" + uuid4().hex)
            async with self.db.transaction():
                await self.db.save_source(source)
                for model in models:
                    await self.db.save_source_model(model)
            await self.reload_sources()
            return source["id"]

        def added(source_id):
            self.update(editSourceId=source_id)
            self.message.emit("来源已添加，请填写密钥后保存。", False)

        self.launch(add(), added, busy=True)

    @Slot("QVariantMap", "QVariantList", str)
    def saveSource(self, source, models, key):
        async def save():
            assert self.db
            if not source.get("name", "").strip():
                raise ValueError("请输入来源名称。")
            url = QUrl(source.get("api_base_url", ""))
            if url.scheme() not in ("https", "http") or not url.host():
                raise ValueError("请输入完整的 HTTP 或 HTTPS 地址。")
            raw_headers = source.get("custom_headers") or "{}"
            try:
                decoded = json.loads(raw_headers) if isinstance(raw_headers, str) else raw_headers
            except json.JSONDecodeError as error:
                raise ValueError("自定义请求头不是有效的 JSON 对象。") from error
            if not isinstance(decoded, dict) or any(not isinstance(value, str) for value in decoded.values()):
                raise ValueError("请求头需为 JSON 对象，键和值都使用字符串。")
            headers = parse_headers(decoded)

            def _validate_json_obj(raw_value, label):
                if not raw_value or (isinstance(raw_value, str) and not raw_value.strip()):
                    return "{}"
                try:
                    parsed = json.loads(raw_value) if isinstance(raw_value, str) else raw_value
                except json.JSONDecodeError as err:
                    raise ValueError(f"{label}不是有效的 JSON 对象。") from err
                if not isinstance(parsed, dict):
                    raise ValueError(f"{label}必须是 JSON 对象。")
                return json.dumps(parsed, ensure_ascii=False)

            saved = {k: v for k, v in source.items() if k != "has_key"}
            saved["custom_headers"] = json.dumps(headers)
            saved["upload_config_json"] = _validate_json_obj(source.get("upload_config_json"), "参考图上传配置")
            saved["extra_config_json"] = _validate_json_obj(source.get("extra_config_json"), "节点扩展配置")
            saved["allow_agent_call"] = 1 if source.get("allow_agent_call", 1) else 0
            if key.strip():
                saved["api_key_encrypted"] = encryption.encrypt(key.strip())
            existing = {m["id"] for m in await self.db.get_source_models(source["id"])}
            keep = set()
            async with self.db.transaction():
                await self.db.save_source(saved)
                for i, item in enumerate(models):
                    model_id = item.get("model_id", "").strip()
                    if not model_id:
                        raise ValueError("模型 ID 不能为空；不需要的行请先移除。")
                    overrides = sanitize_capabilities_override(item.get("capabilities_json"))
                    if "reference_image_enabled" in item and item["reference_image_enabled"] is not None:
                        overrides["reference"] = bool(item["reference_image_enabled"])
                    if item.get("reference_transport"):
                        overrides["reference_transport"] = str(item["reference_transport"])
                    caps = model_capabilities(
                        source["interface_type"],
                        model_id,
                        overrides=overrides,
                    )
                    model = dict(
                        item,
                        id=item.get("id") or "mdl_" + uuid4().hex,
                        source_id=source["id"],
                        display_name=item.get("display_name") or model_id,
                        model_id=model_id,
                        sort_order=i,
                        default_size=item.get("default_size") or caps["sizes"][0],
                        default_quality=item.get("default_quality") or caps["qualities"][0],
                        default_n=item.get("default_n", 1),
                        is_active=item.get("is_active", 1),
                        reference_image_enabled=bool(caps["reference"]),
                        capabilities_json=json.dumps(sanitize_capabilities_override(overrides), ensure_ascii=False),
                    )
                    await self.db.save_source_model(model)
                    keep.add(model["id"])
                for removed in existing - keep:
                    await self.db.delete_source_model(removed)
            await self.reload_sources()

        self.launch(save(), lambda _: self.message.emit("来源与模型已保存。", False), busy=True)

    @Slot(str)
    def deleteSource(self, source_id):
        async def delete():
            assert self.db
            async with self.db.transaction():
                await self.db.delete_source(source_id)
            await self.reload_sources()

        self.launch(delete(), busy=True)

    async def reload_prompts(self):
        assert self.db
        self.update(prompts=await self.db.get_prompt_templates())

    @Slot(str, str)
    def savePrompt(self, name, category):
        async def save():
            assert self.db
            draft = self._state["draft"]
            if not name.strip() or not draft["prompt"].strip():
                raise ValueError("模板需要名称和提示词，请先在创作页填写画面。")
            task = self.task_from_draft(require_key=False)
            extra_media: dict = {}
            refs = task.get_reference_paths()
            if refs:
                extra_media["reference_image_path"] = refs[0]
                if len(refs) > 1:
                    extra_media["reference_image_paths"] = refs
            if task.mask_image_path:
                extra_media["mask_image_path"] = task.mask_image_path
            await PromptManager(self.db).save_template(
                {
                    "name": name.strip(),
                    "prompt": draft["prompt"],
                    "negative_prompt": task.negative_prompt,
                    "category": category,
                    "source_id": self._state["sourceId"],
                    "model_config_id": self._state["modelId"],
                    "params": {**task.params, **extra_media},
                }
            )
            await self.reload_prompts()

        self.launch(save(), lambda _: self.message.emit("模板已保存，包含当前来源和参数。", False))

    @Slot(int)
    def deletePrompt(self, template_id):
        async def delete():
            assert self.db
            await self.db.delete_prompt_template(template_id)
            await self.reload_prompts()

        self.launch(delete())

    @Slot("QVariantMap")
    def usePrompt(self, template):
        self.selectSource(template.get("source_id", ""))
        self.selectModel(template.get("model_config_id", ""))
        draft = dict(self._state["draft"])
        draft.update(
            prompt=template.get("prompt", ""),
            negative_prompt=template.get("negative_prompt") or "",
            seed="",
            reference="",
            references=[],
            referenceUrls=[],
            mask="",
            maskUrl="",
            transparent=False,
            output_format="png",
        )
        params = template.get("params") or {}
        for key in draft:
            if key in params and key not in ("prompt", "negative_prompt", "reference", "references", "referenceUrls", "mask", "maskUrl"):
                draft[key] = params[key]
        if params.get("background") == "transparent":
            draft["transparent"] = True
        restored_refs: list[str] = []
        for raw_list in (template.get("reference_image_paths"), params.get("reference_image_paths")):
            if isinstance(raw_list, (list, tuple)):
                restored_refs.extend(str(p).strip() for p in raw_list if str(p or "").strip())
        single_ref = template.get("reference_image_path") or params.get("reference_image_path") or ""
        if single_ref and single_ref not in restored_refs:
            restored_refs.insert(0, str(single_ref))
        draft["references"] = restored_refs
        draft["mask"] = str(template.get("mask_image_path") or params.get("mask_image_path") or "").strip()
        self._sync_draft_media(draft)
        self.update(draft=draft)
        self.selectModel(self._state["modelId"])
        self.navigate.emit("create")

    async def load_gallery(self, append=False):
        assert self.db
        self._gallery_revision += 1
        revision = self._gallery_revision
        self.update(galleryLoading=True)
        try:
            rows, total = await self.db.search_history(
                self._query,
                self._filter,
                60,
                len(self.gallery.records) if append else 0,
                origin=self._origin_filter,
            )
            if revision != self._gallery_revision:
                return
            rows = [self._present_record(row) for row in rows]
            self.gallery.append(rows) if append else self.gallery.replace(rows)
            self.update(galleryTotal=total, galleryHasMore=len(self.gallery.records) < total)
            if not append and not self._query and not self._filter and not self._origin_filter:
                self.update(latest=next((row for row in rows if row.get("image_path")), {}))
                if not self._state["selectedTaskId"] and self._state["latest"]:
                    self.update(selectedTaskId=self._state["latest"]["task_id"])
                    self._publish_preview(self._state["latest"])
        finally:
            if revision == self._gallery_revision:
                self.update(galleryLoading=False)

    @Slot(str, str)
    def searchGallery(self, query, status):
        self._query, self._filter = query, status
        self.launch(self.load_gallery())

    @Slot(str, str, str)
    def searchGalleryWithOrigin(self, query, status, origin):
        self._query, self._filter, self._origin_filter = query, status, origin
        self.launch(self.load_gallery())

    @Slot()
    def moreGallery(self):
        if not self._state["galleryLoading"] and self._state["galleryHasMore"]:
            self.launch(self.load_gallery(True))

    @Slot(str)
    def toggleSelection(self, task_id):
        selected = list(self._state["selected"])
        selected.remove(task_id) if task_id in selected else selected.append(task_id)
        self.update(selected=selected)

    @Slot()
    def clearSelection(self):
        self.update(selected=[])

    @Slot("QVariantMap")
    def viewRecord(self, record):
        self.viewerRequested.emit(record)

    @Slot("QVariantMap")
    def reuseRecord(self, record):
        if HistoryManager.is_local_edit(record):
            self.editImage(record.get("image_path") or "")
        else:
            self.usePrompt(record)

    @Slot(str, str)
    def batchAction(self, action, value):
        ids = list(self._state["selected"])
        if not ids:
            return
        path = ""
        if action == "export":
            path, _ = QFileDialog.getSaveFileName(None, "导出作品", "作品.zip", "ZIP (*.zip)")
            if not path:
                return

        async def run():
            assert self.db
            batch = BatchOpsManager(HistoryManager(self.db), self.db, constants.GENERATIONS_DIR)
            if action == "delete":
                result = await batch.delete_records(ids)
            elif action == "category":
                result = await batch.move_records(ids, value)
            elif action == "tags":
                result = await batch.add_tags(ids, [t.strip() for t in value.split(",") if t.strip()])
            else:
                await batch.export_records(ids, path)
                result = None
            if result and result.failed_count:
                raise ValueError("部分操作失败：" + "; ".join(result.errors))
            self.clearSelection()
            await self.load_gallery()

        self.launch(run(), lambda _: self.message.emit("作品操作完成。", False), busy=True)

    def refresh_chains(self):
        if self.chains:
            self.update(chains=self.chains.get_all_chains())

    @Slot(str, str, str)
    @Slot(str, str, str, bool)
    def saveChain(self, chain_id, name, prompts, use_current_settings=False):
        async def save():
            assert self.chains
            if not name.strip():
                raise ValueError("请输入流程名称。")
            lines = [line.strip() for line in prompts.splitlines() if line.strip()]
            if not lines:
                raise ValueError("每行填写一个提示词，至少添加一步。")
            existing = self.chains.get_chain(chain_id) if chain_id else None
            if existing and existing["status"] in ("running", "paused"):
                raise ValueError("先停止流程，再修改步骤。")
            tasks = []
            previous = (existing or {}).get("tasks", [])
            current = None
            if not previous or use_current_settings:
                current = self.task_from_draft(prompt=lines[0], require_key=False)
            for i, line in enumerate(lines):
                if current:
                    settings = {
                        "source_id": current.source_id,
                        "model_config_id": current.model_config_id,
                        "negative_prompt": current.negative_prompt,
                        "params": dict(current.params),
                        "reference_image_path": current.reference_image_path,
                    }
                else:
                    settings = dict(previous[min(i, len(previous) - 1)])
                    settings["params"] = dict(settings.get("params") or {})
                    if i >= len(previous):
                        settings.pop("task_id", None)
                tasks.append(dict(settings, chain_order=i, prompt=line, status="pending"))
            await self.chains.create_chain(
                {
                    "id": chain_id,
                    "name": name.strip(),
                    "tasks": tasks,
                    "status": "idle",
                    "failure_mode": (existing or {}).get("failure_mode", "stop"),
                }
            )
            self.refresh_chains()

        self.launch(save(), lambda _: self.message.emit("流程已保存。", False))

    @Slot(str, str)
    def chainAction(self, chain_id, action):
        if not self.chains:
            return
        if action == "start":
            chain = self.chains.get_chain(chain_id)
            if not chain or not chain["tasks"]:
                self.message.emit("流程没有可执行步骤，请先编辑流程。", True)
                return
            prepared = []
            for task in (chain or {}).get("tasks", []):
                source = next((s for s in self._sources if s["id"] == task["source_id"]), {})
                if not source.get("is_active") or not any(
                    m["id"] == task["model_config_id"] and m["source_id"] == source.get("id") and m["is_active"]
                    for m in self._models
                ):
                    self.message.emit("流程的来源或模型已停用，请先编辑流程。", True)
                    return
                if not (
                    source.get("api_key_encrypted")
                    or source.get("auth_preset") == "none"
                    or parse_headers(source.get("custom_headers"))
                ):
                    self.message.emit("流程的来源还没有配置密钥，请先在「来源」保存配置。", True)
                    return
                model = next(model for model in self._models if model["id"] == task["model_config_id"])
                params = task.get("params") or {}
                try:
                    effective_caps = model_capabilities(
                        source["interface_type"],
                        model["model_id"],
                        overrides=model.get("capabilities_json"),
                        reference_image_enabled=model.get("reference_image_enabled"),
                    )
                    if task.get("reference_image_path") and not effective_caps["reference"]:
                        raise ValueError("当前模型不支持流程中的参考图，请更换模型或重新保存设置。")
                    options = generation_options(
                        source["interface_type"],
                        model["model_id"],
                        dict(
                            params,
                            prompt=task["prompt"],
                            negative_prompt=task.get("negative_prompt") or "",
                            reference=task.get("reference_image_path") or "",
                            transparent=params.get("background") == "transparent" or params.get("transparent", False),
                        ),
                        capabilities=effective_caps,
                    )
                    managed = {"size", "quality", "n", "seed", "output_format", "background", "transparent"}
                    options["params"] = {
                        **{key: value for key, value in params.items() if key not in managed},
                        **options["params"],
                    }
                    prepared.append(options)
                except ValueError as error:
                    self.message.emit("流程参数需要调整：" + str(error), True)
                    return
            runtime_chain = self.chains.get_chain_status(chain_id)
            assert runtime_chain
            for task, options in zip(runtime_chain.tasks, prepared, strict=True):
                task.params = options["params"]
                task.negative_prompt = options["negative_prompt"]
                task.reference_image_path = options["reference_image_path"]
            self.chains.start_chain_background(chain_id)
            self.refresh_chains()
        elif action in ("pause", "stop"):
            operation = self.chains.pause_chain(chain_id) if action == "pause" else self.chains.stop_chain(chain_id)
            self.launch(operation, lambda _: self.refresh_chains())
        elif action == "delete":
            self.launch(self.chains.delete_chain_async(chain_id), lambda _: self.refresh_chains(), busy=True)

    @Slot(bool, bool, int)
    def savePreferences(self, dark, reduced, concurrent):
        async def save():
            assert self.db
            concurrent_limit = max(1, min(4, concurrent))
            self.queue.max_concurrent = concurrent_limit
            self.update(dark=dark, reducedMotion=reduced, concurrent=concurrent_limit)
            async with self.db.transaction():
                await self.db.set_pref("theme", "dark" if dark else "light")
                await self.db.set_pref("reduced_motion", "true" if reduced else "false")
                await self.db.set_pref("concurrent", str(concurrent_limit))

        self.launch(save())

    @Slot(str, str, bool)
    def backup(self, action, password, include_keys):
        if action == "import" and (
            self._state["activeCount"] or any(c["status"] in ("running", "paused") for c in self._state["chains"])
        ):
            self.message.emit("请先完成或停止当前任务和流程，再导入备份。", True)
            return
        if include_keys and len(password) < 8:
            self.message.emit("包含密钥时，备份密码至少需要 8 位。", True)
            return
        if action == "export":
            path, _ = QFileDialog.getSaveFileName(None, "备份工作台", "WHai.imbackup", "工作台备份 (*.imbackup)")
        else:
            path, _ = QFileDialog.getOpenFileName(None, "导入工作台备份", "", "工作台备份 (*.imbackup)")
        if not path:
            return

        async def run():
            assert self.db
            manager = MigrationManager(self.db, HistoryManager(self.db), PromptManager(self.db))
            if action == "export":
                await manager.export(path, ExportOptions(include_keys=include_keys, key_password=password or None))
            else:
                await manager.import_data(path, ImportOptions(include_keys=include_keys, key_password=password or None))
                await self.reload_sources()
                await self.reload_prompts()
                await self.load_gallery()
                if self.chains:
                    await self.chains.load_chains()
                    self.refresh_chains()

        self.launch(
            run(),
            lambda _: self.message.emit(
                "备份已导出。" if action == "export" else "备份已导入，重名配置保留现有内容。", False
            ),
            busy=True,
        )

    @Slot(str)
    def openPath(self, path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _storage_live_paths(self):
        return [self._state["draft"], self._state["preview"], self.queue.get_task_snapshots(100000),
                self.local_batch.items if self.local_batch else []]

    @Slot()
    def scanStorage(self):
        self._storage_action("scan")

    @Slot("QVariantList")
    def quarantineStorage(self, paths):
        self._storage_action("quarantine", list(paths))

    @Slot()
    def restoreStorage(self):
        self._storage_action("restore")

    @Slot()
    def emptyStorageTrash(self):
        self._storage_action("empty")

    def _storage_action(self, action, paths=None):
        if not self.storage or self._state["storageBusy"] or self._tool_closing:
            return
        queue_info = self.queue.get_queue_info()
        if self._state["busy"] or (action != "scan" and (
            self._tool_unavailable() or queue_info["waiting"] or queue_info["generating"]
            or (self._reference_task is not None and not self._reference_task.done())
            or any(chain["status"] in {"running", "paused"} for chain in self._state["chains"])
        )):
            self.update(storageMessage="请先完成图片处理、生成任务和流程，再清理存储。")
            return
        self.update(storageBusy=True, storageMessage="正在扫描…" if action == "scan" else "正在处理存储…")

        async def run():
            assert self.storage
            try:
                if action == "quarantine":
                    result = await self.storage.quarantine(paths or [], self._storage_live_paths())
                    text = f"已将 {result['count']} 个文件移入回收区，可撤销；清空回收区后释放磁盘空间。"
                elif action == "restore":
                    result = await self.storage.restore_latest()
                    text = f"已恢复 {result['count']} 个文件。"
                elif action == "empty":
                    result = await self.storage.empty_trash(self._storage_live_paths())
                    text = f"已彻底清理 {result['count']} 个文件。"
                else:
                    result, text = {"errors": []}, "扫描完成。最近 24 小时的文件及所有已引用文件会保留。"
                report = await self.storage.scan(self._storage_live_paths())
                errors = result["errors"]
                self.update(storageReport=report, storageMessage=text + (" " + "；".join(errors[:3]) if errors else ""))
            except Exception as error:
                self.update(storageMessage="存储操作未完成：" + str(error))
            finally:
                self.update(storageBusy=False)

        self._storage_task = self.launch(run())

    @Slot(str)
    def openLink(self, url):
        if QUrl(url).scheme() in ("https", "http"):
            QDesktopServices.openUrl(QUrl(url))

    @Slot(str)
    def copyText(self, text):
        clipboard = QGuiApplication.clipboard()
        if clipboard:
            clipboard.setText(text)
            self.message.emit("已复制。", False)

    @Slot(str)
    def saveImage(self, path):
        original = Path(path)
        suffix = original.suffix or ".png"
        target, _ = QFileDialog.getSaveFileName(
            None, "图片另存为", original.name, f"{suffix[1:].upper()} 图片 (*{suffix})"
        )
        if not target:
            return
        destination = Path(target)
        if destination.suffix.lower() != suffix.lower():
            destination = destination.with_suffix(suffix)

        async def save():
            await asyncio.to_thread(shutil.copy2, original, destination)

        self.launch(save(), lambda _: self.message.emit("图片已另存。", False), busy=True)

    @Slot(str)
    def copyImage(self, path):
        async def decode():
            image = await asyncio.to_thread(QImage, path)
            if image.isNull():
                raise ValueError("图片无法读取，请确认本地文件仍然存在。")
            return image

        def copied(image):
            clipboard = QGuiApplication.clipboard()
            if clipboard:
                clipboard.setImage(image)
                self.message.emit("图片已复制。", False)

        self.launch(decode(), copied)

    @Slot()
    def chooseToolImage(self):
        if self._state["toolBusy"] or self._state["toolLoading"] or self._state["toolExporting"] or self._tool_closing:
            return
        paths, _ = QFileDialog.getOpenFileNames(None, "选择要处理的图片（可多选）", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if paths:
            self.loadToolImages(paths)

    @Slot(str)
    def editImage(self, path):
        self.loadToolImage(path)
        self.navigate.emit("tools")

    @Slot(str)
    def loadToolImage(self, path):
        self._load_tool_images([path], replace=True)

    @Slot("QVariantList")
    def loadToolImages(self, paths):
        if not self._state["toolLoading"]:
            self._load_tool_images(paths, replace=False)

    def _load_tool_images(self, paths, *, replace):
        if self._tool_unavailable() or not self.local_batch:
            return
        normalized = []
        for raw in paths:
            url = QUrl(str(raw))
            normalized.append(url.toLocalFile() if url.isLocalFile() else str(raw))
        added = self.local_batch.add(normalized, replace=replace)
        if not added:
            return
        self.local_batch.stop_requested = False
        self.update(toolLoading=True, toolStopRequested=False, toolRestored=False if replace else self._state["toolRestored"])
        if replace or self._state["toolSelectedIndex"] < 0:
            self.selectToolImage(0)

        async def read():
            assert self.local_batch
            try:
                await self.local_batch.inspect(added)
            finally:
                self.update(toolLoading=False)

        self._tool_task = self.launch(read())

    def _tool_unavailable(self):
        return (self._state["toolBusy"] or self._state["toolLoading"] or self._state["toolExporting"]
                or self._state.get("storageBusy", False) or self._tool_closing)

    @staticmethod
    def _tool_values(values):
        return {key: dict(value, imageUrl=file_url(value["path"])) if key in {"input", "result"} and value else value
                for key, value in values.items()}

    def _batch_changed(self, kind, row, values):
        if kind == "patch":
            self._set_tool_item(row, **self._tool_values(values))
            return
        items = self.local_batch.items if self.local_batch else []
        self.tools.replace([self._tool_values(item) for item in items])
        self.update(toolTotal=len(items), toolCompleted=sum(item["status"] == "completed" for item in items),
                    toolFailed=sum(item["status"] == "failed" for item in items),
                    toolOutputCount=sum(bool(item["result"]) for item in items))
        self.selectToolImage(min(max(0, self._state["toolSelectedIndex"]), len(items) - 1))

    def _set_tool_item(self, row, **values):
        previous = self.tools.records[row]["status"]
        had_result = bool(self.tools.records[row]["result"])
        status = values.get("status", previous)
        self.tools.patch(row, **values)
        self.update(
            toolCompleted=self._state["toolCompleted"] + int(status == "completed") - int(previous == "completed"),
            toolFailed=self._state["toolFailed"] + int(status == "failed") - int(previous == "failed"),
            toolOutputCount=self._state["toolOutputCount"] + int(bool(self.tools.records[row]["result"])) - int(had_result),
        )
        if row == self._state["toolSelectedIndex"]:
            self.selectToolImage(row)

    @Slot(int)
    def selectToolImage(self, row):
        item = self.tools.records[row] if 0 <= row < len(self.tools.records) else {}
        self.update(toolSelectedIndex=row if item else -1, toolInput=item.get("input", {}),
                    toolResult=item.get("result", {}), toolError=item.get("error", ""))

    @Slot(int)
    def removeToolImage(self, row):
        if self._tool_unavailable() or not self.local_batch:
            return
        if 0 <= row < len(self.tools.records):
            selected = self._state["toolSelectedIndex"]
            self.local_batch.remove(row)
            self.selectToolImage(min(selected - int(row < selected), len(self.tools.records) - 1))
            self._persist_tool_list()

    @Slot()
    def clearToolImages(self):
        if self._tool_unavailable() or not self.local_batch:
            return
        self.local_batch.clear()
        self.update(toolStopRequested=False, toolRestored=False)
        self.selectToolImage(-1)
        self._persist_tool_list()

    def _persist_tool_list(self):
        async def save():
            assert self.local_batch
            await self.local_batch.persist_all()

        self._tool_task = self.launch(save())

    @Slot()
    def stopImageTools(self):
        if self._state["toolBusy"]:
            self.update(toolStopRequested=True)
        if self.local_batch:
            self.local_batch.stop_requested = True

    @Slot()
    def exportImageTools(self):
        if self._state["toolBusy"] or self._state["toolLoading"] or self._state["toolExporting"] or self._tool_closing:
            return
        images = [(item["result"]["path"], item["name"]) for item in self.tools.records if item["result"]]
        if not images:
            return
        folder = QFileDialog.getExistingDirectory(None, "导出本批处理结果")
        if not folder:
            return
        self.update(toolExporting=True)

        async def export():
            try:
                count, errors = await asyncio.to_thread(image_assets.export_processed_images, images, folder)
                self.message.emit(f"已导出 {count} 张图片。" + (f"失败 {len(errors)} 张：" + errors[0] if errors else ""), bool(errors))
            except OSError as error:
                self.message.emit("导出失败：" + str(error), True)
            finally:
                self.update(toolExporting=False)

        self._tool_task = self.launch(export())

    @Slot(str, str, int, int)
    def runImageTool(self, operation, output_format, edge, quality):
        self.runImageEdit({"operation": operation, "output_format": output_format, "edge": edge, "quality": quality})

    @Slot("QVariantMap")
    def runImageEdit(self, options):
        pending = [row for row, item in enumerate(self.tools.records) if item["status"] in {"waiting", "cancelled"}]
        self._run_image_tools(pending or list(range(len(self.tools.records))), dict(options))

    @Slot()
    def resumeImageTools(self):
        rows = [row for row, item in enumerate(self.tools.records) if item["status"] in {"waiting", "cancelled", "loading"}]
        self._run_image_tools(rows, self._state["toolOptions"], resume=True)

    @Slot()
    def retryCurrentImageTools(self):
        rows = [row for row, item in enumerate(self.tools.records) if item["status"] == "failed"]
        self._run_image_tools(rows, self._state["toolOptions"], retry=True)

    @Slot()
    @Slot(str, str, int, int)
    def retryImageTools(self, operation="convert", output_format="PNG", edge=2048, quality=85):
        rows = [row for row, item in enumerate(self.tools.records) if item["status"] == "failed"]
        self._run_image_tools(rows,
                              {"operation": operation, "output_format": output_format, "edge": edge, "quality": quality},
                              retry=True)

    def _run_image_tools(self, rows, options=None, *, retry=False, resume=False):
        if self._tool_unavailable() or not self.local_batch or not rows:
            return
        try:
            work = self.local_batch.prepare(rows, options or {}, retry=retry, resume=resume)
        except (TypeError, ValueError) as error:
            self.update(toolError=str(error))
            return
        self.update(toolBusy=True, toolStopRequested=False, toolError="", toolRestored=False, toolOptions=work[0][1])

        async def run():
            assert self.db and self.local_batch
            try:
                await self.db.set_pref("local_tool_options", json.dumps(work[0][1]))
                saved = await self.local_batch.execute(work)
                if saved:
                    try:
                        await self.load_gallery()
                    except Exception as error:
                        self.update(toolError="文件已保存，作品库刷新失败：" + str(error))
            finally:
                self.update(toolBusy=False)

        self._tool_task = self.launch(run())

    @Slot()
    def refreshExternalChanges(self):
        """Detect writes from external CLI/MCP processes and silently refresh desktop state."""
        if not self.db or self.db._conn is None or self._sync_checking or self._tool_closing:
            if not self.db or self.db._conn is None:
                self._sync_timer.stop()
            return
        self._sync_checking = True

        async def check():
            assert self.db
            try:
                fp = await self.db.get_sync_fingerprint()
                prev = self._sync_fingerprint
                self._sync_fingerprint = fp
                if prev is None or fp == prev:
                    return
                if (
                    fp["history_max_id"] != prev["history_max_id"]
                    or fp["history_count"] != prev["history_count"]
                    or fp["history_latest_completed"] != prev["history_latest_completed"]
                ):
                    await self.load_gallery()
                    await self._refresh_ai_state(scan_agents=False)
                if (
                    fp["source_sig"] != prev["source_sig"]
                    or fp["model_count"] != prev["model_count"]
                    or fp.get("model_sig") != prev.get("model_sig")
                ):
                    await self.reload_sources()
            finally:
                self._sync_checking = False

        self.launch(check())

    async def _refresh_ai_state(self, *, scan_agents: bool = True):
        if not self.db:
            return
        stats = await self.db.get_generation_stats()
        mcp_settings = await get_mcp_settings(self.db)
        updates = {"genStats": stats, "mcpSettings": mcp_settings}
        if scan_agents:
            agents = await asyncio.to_thread(detect_agents)
            agents.sort(key=lambda a: (0 if a["detected"] else 1, 0 if a["mcp_installed"] else 1, a["name"]))
            skills = await asyncio.to_thread(list_skill_targets)
            updates["aiAgents"] = agents
            updates["skillTargets"] = skills
        self.update(**updates)

    @Slot()
    def refreshAiIntegration(self):
        agents = detect_agents()
        agents.sort(key=lambda a: (0 if a["detected"] else 1, 0 if a["mcp_installed"] else 1, a["name"]))
        skills = list_skill_targets()
        self.update(aiAgents=agents, skillTargets=skills)
        if self.db:
            self.launch(self._refresh_ai_state(scan_agents=False))

    @Slot("QVariantMap", str)
    def discoverSourceModels(self, source_draft, temp_key=""):
        if self._state["discoveryBusy"]:
            return
        draft = dict(source_draft or {})
        self.update(discoveryBusy=True, discoveredModels=[])

        async def run():
            assert self.db
            try:
                source_id = str(draft.get("id") or "")
                saved = await self.db.get_source(source_id) if source_id else None
                merged_source = {
                    **(saved or {}),
                    "id": source_id,
                    "name": draft.get("name") or (saved["name"] if saved else ""),
                    "interface_type": draft.get("interface_type") or (saved["interface_type"] if saved else "openai_images"),
                    "auth_preset": draft.get("auth_preset") or (saved["auth_preset"] if saved else "openai"),
                    "api_base_url": str(draft.get("api_base_url") or "").strip() or (saved["api_base_url"] if saved else ""),
                    "proxy": draft.get("proxy") if "proxy" in draft else (saved.get("proxy") if saved else None),
                    "custom_headers": draft.get("custom_headers")
                    if "custom_headers" in draft
                    else (saved.get("custom_headers") if saved else "{}"),
                }
                api_key = temp_key.strip() or (
                    encryption.decrypt(saved["api_key_encrypted"])
                    if saved and saved.get("api_key_encrypted")
                    else ""
                )
                existing_ids = {m["model_id"] for m in await self.db.get_source_models(source_id)} if source_id else set()
                discovered = await discover_models(merged_source, api_key=api_key, existing_model_ids=existing_ids)
                self.update(discoveredModels=[m.to_dict() for m in discovered])
                image_count = sum(1 for m in discovered if m.is_image_candidate)
                self.message.emit(f"发现 {len(discovered)} 个模型，其中 {image_count} 个候选图像模型。", False)
            finally:
                self.update(discoveryBusy=False)

        self.launch(run())

    @Slot("QVariantMap", str)
    def testSourceConnection(self, source_draft, temp_key=""):
        if self._state["discoveryBusy"]:
            return
        draft = dict(source_draft or {})
        self.update(discoveryBusy=True)

        async def run():
            assert self.db
            try:
                source_id = str(draft.get("id") or "")
                saved = await self.db.get_source(source_id) if source_id else None
                merged_source = {
                    **(saved or {}),
                    "id": source_id,
                    "name": draft.get("name") or (saved["name"] if saved else ""),
                    "interface_type": draft.get("interface_type") or (saved["interface_type"] if saved else "openai_images"),
                    "auth_preset": draft.get("auth_preset") or (saved["auth_preset"] if saved else "openai"),
                    "api_base_url": str(draft.get("api_base_url") or "").strip() or (saved["api_base_url"] if saved else ""),
                    "proxy": draft.get("proxy") if "proxy" in draft else (saved.get("proxy") if saved else None),
                    "custom_headers": draft.get("custom_headers")
                    if "custom_headers" in draft
                    else (saved.get("custom_headers") if saved else "{}"),
                }
                api_key = temp_key.strip() or (
                    encryption.decrypt(saved["api_key_encrypted"])
                    if saved and saved.get("api_key_encrypted")
                    else ""
                )
                probe = await probe_source_health(merged_source, api_key=api_key)
                if saved and source_id:
                    await self.db.update_source_health(source_id, probe["health_status"], "" if probe["ok"] else probe["message"])
                    await self.reload_sources()
                    self._sync_fingerprint = await self.db.get_sync_fingerprint()
                self.message.emit(probe["message"], not probe["ok"])
            finally:
                self.update(discoveryBusy=False)

        self.launch(run())

    @Slot(str, str)
    def importNodeProfileText(self, raw_text, conflict_mode="rename"):
        async def run():
            assert self.db
            result = await import_profile(self.db, raw_text, conflict_mode=conflict_mode)
            await self.reload_sources()
            self._sync_fingerprint = await self.db.get_sync_fingerprint()
            return result

        def done(r):
            extra = f"；待填密钥：{', '.join(r['nodes_needing_key'])}" if r.get("nodes_needing_key") else ""
            self.message.emit(
                f"节点导入完成：新增 {r['imported_nodes']}、更新 {r['updated_nodes']}、模型 {r['imported_models']} 个{extra}",
                False,
            )

        self.launch(run(), done, busy=True)

    @Slot(str)
    def importNodeProfileFile(self, conflict_mode="rename"):
        path, _ = QFileDialog.getOpenFileName(None, "导入节点配置文件", "", "Node Profile (*.json);;所有文件 (*)")
        if path:
            self.importNodeProfileText(path, conflict_mode)

    @Slot(str)
    def exportNodeProfileFile(self, source_id=""):
        path, _ = QFileDialog.getSaveFileName(None, "导出节点配置文件", "whai-nodes.json", "Node Profile (*.json)")
        if not path:
            return

        async def run():
            assert self.db
            ids = [source_id] if source_id else None
            profile = await export_profile(self.db, source_ids=ids)
            await asyncio.to_thread(Path(path).write_text, json.dumps(profile, ensure_ascii=False, indent=2), "utf-8")

        self.launch(run(), lambda _: self.message.emit("已导出脱敏节点配置（不包含密钥）。", False), busy=True)

    @Slot(str)
    def copyNodeShareCode(self, source_id=""):
        async def run():
            assert self.db
            ids = [source_id] if source_id else None
            return await export_share_code(self.db, source_ids=ids)

        def done(code):
            QGuiApplication.clipboard().setText(code)
            self.message.emit("已复制单行分享码（已自动剥离 API Key）。", False)

        self.launch(run(), done, busy=True)

    @Slot(str, bool)
    def installAgentMcp(self, agent_id, include_skill=True):
        if self._state["aiBusy"]:
            return
        self.update(aiBusy=True)

        async def run():
            try:
                res = await asyncio.to_thread(install_mcp_for_agents, targets=[agent_id], include_skill=include_skill)
                await self._refresh_ai_state(scan_agents=True)
                return res
            finally:
                self.update(aiBusy=False)

        def done(res):
            item = res["results"][0] if res.get("results") else {}
            ok = bool(item.get("success"))
            self.message.emit(f"{item.get('name', agent_id)}：{item.get('message', '完成')}", not ok)

        self.launch(run(), done)

    @Slot(bool)
    def installAllDetectedAgents(self, include_skill=True):
        if self._state["aiBusy"]:
            return
        self.update(aiBusy=True)

        async def run():
            try:
                res = await asyncio.to_thread(install_mcp_for_agents, include_skill=include_skill, all_detected=True)
                await self._refresh_ai_state(scan_agents=True)
                return res
            finally:
                self.update(aiBusy=False)

        def done(res):
            ok_count = sum(1 for item in res.get("results", []) if item.get("success"))
            total = len(res.get("results", []))
            self.message.emit(f"已完成一键接入：{ok_count}/{total} 个已检测 Agent 接入成功。", ok_count == 0)

        self.launch(run(), done)

    @Slot(str)
    def uninstallAgentMcp(self, agent_id):
        if self._state["aiBusy"]:
            return
        self.update(aiBusy=True)

        async def run():
            try:
                res = await asyncio.to_thread(uninstall_mcp_for_agents, targets=[agent_id])
                await self._refresh_ai_state(scan_agents=True)
                return res
            finally:
                self.update(aiBusy=False)

        def done(res):
            item = res["results"][0] if res.get("results") else {}
            self.message.emit(f"{item.get('name', agent_id)}：{item.get('message', '已移除')}", not item.get("success"))

        self.launch(run(), done)

    @Slot()
    def installCompanionSkills(self):
        if self._state["aiBusy"]:
            return
        self.update(aiBusy=True)

        async def run():
            try:
                res = await asyncio.to_thread(install_companion_skill, all_detected=True)
                await self._refresh_ai_state(scan_agents=True)
                return res
            finally:
                self.update(aiBusy=False)

        def done(res):
            ok_count = sum(1 for item in res.get("results", []) if item.get("success"))
            self.message.emit(f"配套主动触发 Skill 已安装到 {ok_count} 个目录。", ok_count == 0)

        self.launch(run(), done)

    @Slot()
    def runMcpDoctor(self):
        if self._state["aiBusy"]:
            return
        self.update(aiBusy=True)

        async def run():
            try:
                report = await doctor_mcp()
                self.update(mcpDoctor=report)
                return report
            finally:
                self.update(aiBusy=False)

        def done(report):
            if report.get("ok"):
                self.message.emit(f"MCP 自检通过（协议 {report.get('protocol_version')}，{len(report.get('tools', []))} 个工具就绪）。", False)
            else:
                self.message.emit("MCP 自检失败：" + str(report.get("error", "")), True)

        self.launch(run(), done)

    @Slot()
    def installCliToPath(self):
        if self._state["aiBusy"]:
            return
        self.update(aiBusy=True)

        async def run():
            try:
                return await asyncio.to_thread(install_cli_to_path)
            finally:
                self.update(aiBusy=False)

        def done(res):
            self.message.emit(str(res.get("message", "已更新全局 whai 命令。")), not res.get("success", False))

        self.launch(run(), done)

    @Slot(int, int, int, bool)
    def saveMcpSettings(self, max_per_call, hourly_limit, daily_limit, include_preview):
        async def run():
            assert self.db
            await self.db.set_pref("mcp_max_per_call", str(max(1, int(max_per_call))))
            await self.db.set_pref("mcp_hourly_limit", str(max(0, int(hourly_limit))))
            await self.db.set_pref("mcp_daily_limit", str(max(0, int(daily_limit))))
            await self.db.set_pref("mcp_include_preview", "true" if include_preview else "false")
            await self._refresh_ai_state(scan_agents=False)

        self.launch(run(), lambda _: self.message.emit("AI / MCP 策略已保存。", False))

    async def shutdown(self):
        self._tool_closing = True
        self._timer.stop()
        self._sync_timer.stop()
        self.queue.set_event_callback(None)
        self.stopImageTools()
        if self._storage_task and not self._storage_task.done():
            await self._storage_task
        if self.chains:
            await self.chains.shutdown()
        if self._tool_task and not self._tool_task.done():
            await self._tool_task
        if self.db:
            await self.db.set_pref("last_source", self._state["sourceId"])
            await self.db.set_pref("last_model", self._state["modelId"])
