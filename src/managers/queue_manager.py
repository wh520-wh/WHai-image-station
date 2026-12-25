import asyncio
import logging
import threading
from collections import deque
from collections.abc import Callable
from datetime import datetime
from typing import Optional

from src.adapters import get_adapter
from src.adapters.errors import Diagnostic
from src.config import constants, database
from src.config.encryption import decrypt
from src.config.providers import adapter_id, model_capabilities
from src.config.utils import get_thumbnail_path, parse_headers, parse_json_dict
from src.managers.discovery_manager import classify_generation_error_health
from src.managers.image_assets import retain_reference
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask


class QueueManager:
    _instance: Optional["QueueManager"] = None

    def __init__(self):
        self.tasks: deque[GenerationTask] = deque()
        self._max_concurrent = constants.DEFAULT_CONCURRENT
        self._running = False
        self._worker_thread: threading.Thread | None = None
        self._wake_event: asyncio.Event | None = None
        self._tasks_lock = threading.Lock()
        self._events_lock = threading.Lock()
        self._status_events: deque[tuple[GenerationTask, str]] = deque(maxlen=500)
        self._status_callback: Callable | None = None
        self._event_callback: Callable | None = None
        self._db: database.Database | None = None
        self._worker_db: database.Database | None = None
        self._generating_count = 0
        self._generating_lock = threading.Lock()
        self._in_flight_tasks: dict[str, GenerationTask] = {}
        self._finished_tasks: deque[GenerationTask] = deque(maxlen=50)
        self._worker_loop = None
        self._active_jobs: set[asyncio.Task] = set()

    @property
    def max_concurrent(self):
        return self._max_concurrent

    @max_concurrent.setter
    def max_concurrent(self, value):
        self._max_concurrent = max(1, int(value))
        self._wake_worker()

    def _wake_worker(self):
        if self._worker_loop and self._wake_event:
            try:
                self._worker_loop.call_soon_threadsafe(self._wake_event.set)
            except RuntimeError:
                pass  # The worker can finish while a GUI event is being delivered.

    def set_event_callback(self, callback: Callable | None):
        self._event_callback = callback

    async def wait_for_task(self, task: GenerationTask) -> str:
        return await asyncio.shield(asyncio.wrap_future(task._completion))

    @classmethod
    def get_instance(cls) -> "QueueManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    async def initialize(self, db: database.Database):
        self._db = db

    def set_status_callback(self, callback: Callable):
        self._status_callback = callback

    def add_task(self, task: GenerationTask) -> str:
        task.status = "WAITING"
        with self._tasks_lock:
            self.tasks.append(task)
        self._notify(task, "added")
        self._wake_worker()
        return str(task.id)

    async def start(self):
        if self._running:
            return
        self._running = True
        self._worker_thread = threading.Thread(
            target=self._thread_main,
            name="imageMaker-queue-worker",
            daemon=True,
        )
        self._worker_thread.start()

    async def stop(self):
        self._running = False
        self._wake_worker()
        with self._tasks_lock:
            waiting = list(self.tasks)
            self.tasks.clear()
        for task in waiting:
            task.status = "CANCELLED"
            task.completed_at = datetime.now()
            self._notify(task, "cancelled")
        if self._worker_loop and self._worker_loop.is_running():
            self._worker_loop.call_soon_threadsafe(self._cancel_active_jobs)
        if self._worker_thread and self._worker_thread.is_alive():
            await asyncio.to_thread(self._worker_thread.join, 5)
            if self._worker_thread.is_alive():
                raise RuntimeError("任务线程仍在退出，请稍后再关闭。")
        self._worker_thread = None

    def _cancel_active_jobs(self):
        for job in list(self._active_jobs):
            job.cancel()

    def drain_status_events(self) -> list[tuple[GenerationTask, str]]:
        with self._events_lock:
            events = list(self._status_events)
            self._status_events.clear()
        return events

    def _thread_main(self):
        asyncio.run(self._async_thread_main())

    async def _async_thread_main(self):
        self._worker_loop = asyncio.get_running_loop()
        self._wake_event = asyncio.Event()
        # Create a dedicated DB connection for this worker thread's event loop.
        # Only needed when the main DB is a real Database (not a mock) — use
        # the same path so the worker reads/writes the same data file.
        if self._db and hasattr(self._db, "db_path"):
            self._worker_db = database.Database(self._db.db_path)
            await self._worker_db.connect()

        try:
            while self._running:
                self._wake_event.clear()
                self._active_jobs = {job for job in self._active_jobs if not job.done()}
                while len(self._active_jobs) < self.max_concurrent:
                    task = self._pop_next_task()
                    if task is None:
                        break
                    job = asyncio.create_task(self._process_tracked_task(task))
                    self._active_jobs.add(job)
                    job.add_done_callback(lambda _: self._wake_event and self._wake_event.set())
                await self._wake_event.wait()
            if self._active_jobs:
                await asyncio.gather(*self._active_jobs, return_exceptions=True)
        finally:
            from src.adapters import get_all_adapters

            for adapter in get_all_adapters():
                await adapter.close()
            if self._worker_db:
                await self._worker_db.close()
                self._worker_db = None
            self._worker_loop = None
            self._wake_event = None
            self._active_jobs.clear()

    def _pop_next_task(self) -> GenerationTask | None:
        with self._tasks_lock:
            if not self.tasks:
                return None
            return self.tasks.popleft()

    async def _process_task(self, task: GenerationTask):
        task.status = "PENDING"
        task.started_at = datetime.now()
        self._notify(task, "pending")

        try:
            config = await self._load_platform_config(task)
            if not config:
                return

            task.platform_id = adapter_id(config.interface_type)
            raw_refs = task.get_reference_paths()
            if raw_refs:
                retained_refs = [
                    (await asyncio.to_thread(retain_reference, item))
                    if not item.startswith(("http://", "https://"))
                    else item
                    for item in raw_refs
                ]
                task.reference_image_paths = retained_refs
                task.reference_image_path = retained_refs[0]
            if task.mask_image_path and not task.mask_image_path.startswith(("http://", "https://")):
                task.mask_image_path = await asyncio.to_thread(retain_reference, task.mask_image_path)
            adapter = get_adapter(task.platform_id)
            if not adapter:
                await self._fail_task(task, f"未找到平台适配器: {task.platform_id}")
                return

            task.status = "GENERATING"
            self._notify(task, "generating")

            result = await adapter.generate(task, config)
            if result.success:
                task.status = "COMPLETED"
                task.result_paths = result.image_paths or []
                task.completed_at = datetime.now()
            else:
                task.status = "FAILED"
                task.error = result.error or "生成失败"
                task.completed_at = datetime.now()
            raw_diag = (result.raw_response or {}).get("diagnostic")
            if isinstance(raw_diag, Diagnostic):
                task.params["_diagnostic"] = raw_diag
            else:
                # legacy dict or missing — wrap into a fresh Diagnostic
                task.params["_diagnostic"] = Diagnostic.from_dict(raw_diag or {"original": task.error or ""})

            db = self._worker_db or self._db
            if db and task.source_id:
                try:
                    if result.success:
                        await db.update_source_health(task.source_id, "healthy", "")
                    else:
                        classified = classify_generation_error_health(task.error, raw_diag)
                        if classified is not None:
                            await db.update_source_health(task.source_id, classified[0], classified[1])
                except Exception:
                    pass

            await self._save_history(task)
            self._notify(task, "completed" if task.status == "COMPLETED" else "failed")
        except asyncio.CancelledError:
            await self._fail_task(task, "应用已停止，任务执行中断。请确认服务商结果后再重试。")
            raise
        except Exception as exc:
            await self._fail_task(task, f"任务执行异常: {exc}")

    async def _process_tracked_task(self, task: GenerationTask):
        with self._generating_lock:
            self._generating_count += 1
            self._in_flight_tasks[str(task.id)] = task
        try:
            await self._process_task(task)
        finally:
            with self._generating_lock:
                if task.status in ("COMPLETED", "FAILED"):
                    self._finished_tasks.appendleft(task)
                self._generating_count -= 1
                self._in_flight_tasks.pop(str(task.id), None)

    async def _load_platform_config(self, task: GenerationTask) -> PlatformConfig | None:
        db = self._worker_db or self._db
        if not db:
            await self._fail_task(task, "数据库未初始化，无法读取平台配置")
            return None

        if not task.source_id or not task.model_config_id:
            await self._fail_task(task, "任务缺少来源或模型配置，请重新提交任务。")
            return None
        config_data = await self._load_source_model_config(task)
        if not config_data:
            await self._fail_task(task, "来源或模型配置不存在，请先在设置中配置。")
            return None

        try:
            api_key_encrypted = config_data.get("api_key_encrypted")
            api_key = decrypt(api_key_encrypted) if api_key_encrypted else ""
            custom_headers = parse_headers(config_data.get("custom_headers"))
        except Exception as exc:
            await self._fail_task(task, f"平台配置读取失败，请重新保存配置: {exc}")
            return None

        caps = model_capabilities(
            config_data.get("interface_type", "openai_images"),
            config_data.get("model_name", ""),
            overrides=config_data.get("capabilities_json"),
            reference_image_enabled=config_data.get("reference_image_enabled"),
        )
        return PlatformConfig(
            id=config_data["id"],
            name=config_data["name"],
            api_base_url=config_data["api_base_url"],
            api_key=api_key,
            custom_headers=custom_headers,
            model_name=config_data.get("model_name", ""),
            source_id=config_data.get("source_id", task.source_id),
            model_config_id=config_data.get("model_config_id", task.model_config_id),
            source_name=config_data.get("source_name", config_data.get("name", "")),
            model_display_name=config_data.get("model_display_name", config_data.get("model_name", "")),
            auth_preset=config_data.get("auth_preset", "openai"),
            interface_type=config_data.get("interface_type", "openai_images"),
            response_format=config_data.get("response_format", "openai"),
            proxy=config_data.get("proxy"),
            is_active=bool(config_data.get("is_active", 1)),
            capabilities=caps,
            upload_config=parse_json_dict(config_data.get("upload_config_json")),
            extra_config=parse_json_dict(config_data.get("extra_config_json")),
            allow_agent_call=bool(config_data.get("allow_agent_call", 1)),
        )

    async def _load_source_model_config(self, task: GenerationTask) -> dict | None:
        db = self._worker_db or self._db
        if not db:
            return None
        source = await db.get_source(task.source_id)
        model = await db.get_source_model(task.model_config_id)
        if not source or not model:
            return None
        if model.get("source_id") and model["source_id"] != source["id"]:
            return None
        if not source.get("is_active", 1) or not model.get("is_active", 1):
            return None
        interface_type = source.get("interface_type", "openai_images")
        runtime_id = adapter_id(interface_type)
        return {
            "id": runtime_id,
            "name": source["name"],
            "api_base_url": source["api_base_url"],
            "api_key_encrypted": source.get("api_key_encrypted"),
            "custom_headers": source.get("custom_headers"),
            "proxy": source.get("proxy"),
            "is_active": source.get("is_active", 1),
            "model_name": model["model_id"],
            "source_id": source["id"],
            "model_config_id": model["id"],
            "source_name": source["name"],
            "model_display_name": model["display_name"],
            "auth_preset": source.get("auth_preset", "openai"),
            "interface_type": source.get("interface_type", "openai_images"),
            "response_format": source.get("response_format", "openai"),
            "upload_config_json": source.get("upload_config_json", "{}"),
            "extra_config_json": source.get("extra_config_json", "{}"),
            "allow_agent_call": source.get("allow_agent_call", 1),
            "capabilities_json": model.get("capabilities_json", "{}"),
            "reference_image_enabled": model.get("reference_image_enabled", False),
        }

    async def _fail_task(self, task: GenerationTask, error: str):
        task.status = "FAILED"
        task.error = error
        task.completed_at = datetime.now()
        await self._save_history(task)
        self._notify(task, "failed")

    async def _save_history(self, task: GenerationTask):
        db = self._worker_db or self._db
        if not db or not hasattr(db, "save_generation_history"):
            return
        image_path = task.result_paths[0] if task.result_paths else None
        result_paths_json = task.result_paths
        raw_diag = task.params.get("_diagnostic") if isinstance(task.params, dict) else None
        if isinstance(raw_diag, Diagnostic):
            diagnostic_dict = raw_diag.to_dict()
            request_url = next(
                (f.value for f in raw_diag.fields if f.name == "URL"),
                None,
            )
            request_payload = {
                f.name.removeprefix("payload."): f.value for f in raw_diag.fields if f.name.startswith("payload.")
            }
            response_summary = f"[{raw_diag.category.value}] {raw_diag.original[:200] if raw_diag.original else ''}"
        elif isinstance(raw_diag, dict):
            diagnostic_dict = raw_diag
            request_url = raw_diag.get("request_url")
            request_payload = raw_diag.get("payload", {})
            response_summary = raw_diag.get("response_summary")
        else:
            diagnostic_dict = {}
            request_url = None
            request_payload = {}
            response_summary = None
        params = dict(task.params or {})
        params.pop("_diagnostic", None)
        refs = task.get_reference_paths()
        if refs:
            params["reference_image_path"] = refs[0]
            if len(refs) > 1:
                params["reference_image_paths"] = refs
        if task.mask_image_path:
            params["mask_image_path"] = task.mask_image_path
        try:
            await db.save_generation_history(
                {
                    "task_id": str(task.id),
                    "platform_id": task.platform_id,
                    "source_id": task.source_id,
                    "model_config_id": task.model_config_id,
                    "prompt": task.prompt,
                    "negative_prompt": task.negative_prompt,
                    "params": params,
                    "image_path": image_path,
                    "thumbnail_path": get_thumbnail_path(image_path or ""),
                    "result_paths_json": result_paths_json,
                    "status": task.status,
                    "error": task.error,
                    "request_url": request_url,
                    "request_payload": request_payload,
                    "response_summary": response_summary,
                    "diagnostic": diagnostic_dict,
                    "origin": task.origin or "desktop",
                    "created_at": task.created_at.isoformat(),
                    "completed_at": task.completed_at.isoformat() if task.completed_at else None,
                }
            )
        except Exception as exc:
            task.params["_persistence_error"] = f"图片已生成，但历史记录保存失败：{exc}"
            logging.getLogger(__name__).exception("Failed to save history for task %s", task.id)

    def _notify(self, task: GenerationTask, status: str):
        if status in {"completed", "failed", "cancelled"} and not task._completion.done():
            task._completion.set_result(task.status)
        snapshot = GenerationTask.from_dict(task.to_dict())
        if threading.current_thread() is threading.main_thread() and self._status_callback:
            self._status_callback(snapshot, status)
            return
        with self._events_lock:
            self._status_events.append((snapshot, status))
        if self._event_callback:
            self._event_callback()

    def get_queue_info(self) -> dict:
        with self._tasks_lock:
            queued_tasks = list(self.tasks)
        waiting = completed = failed = 0
        for task in queued_tasks:
            if task.status == "WAITING":
                waiting += 1
            elif task.status == "COMPLETED":
                completed += 1
            elif task.status == "FAILED":
                failed += 1
        with self._generating_lock:
            generating = self._generating_count
            completed += sum(1 for task in self._finished_tasks if task.status == "COMPLETED")
            failed += sum(1 for task in self._finished_tasks if task.status == "FAILED")
        return {
            "total": len(queued_tasks),
            "waiting": waiting,
            "generating": generating,
            "completed": completed,
            "failed": failed,
        }

    def get_task_snapshots(self, limit: int = 5) -> list[dict]:
        with self._tasks_lock:
            queued_tasks = list(self.tasks)
        with self._generating_lock:
            in_flight_tasks = list(self._in_flight_tasks.values())
            finished_tasks = list(self._finished_tasks)
        return [task.to_dict() for task in (in_flight_tasks + queued_tasks + finished_tasks)[:limit]]

    def cancel_task(self, task_id: str) -> bool:
        cancelled = None
        with self._tasks_lock:
            for task in list(self.tasks):
                if str(task.id) == task_id and task.status == "WAITING":
                    self.tasks.remove(task)
                    task.status = "CANCELLED"
                    task.completed_at = datetime.now()
                    cancelled = task
                    break
        if cancelled:
            self._notify(cancelled, "cancelled")
            return True
        return False

    def clear_completed(self):
        with self._tasks_lock:
            self.tasks = deque(task for task in self.tasks if task.status not in ("COMPLETED", "FAILED"))
        with self._generating_lock:
            self._finished_tasks.clear()
