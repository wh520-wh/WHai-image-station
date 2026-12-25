import asyncio

import pytest

from src.managers.queue_manager import QueueManager
from src.models.task import GenerationTask


@pytest.mark.asyncio
async def test_waiting_tasks_remain_visible_and_cancellable_while_worker_is_busy():
    manager = QueueManager()
    manager.max_concurrent = 1
    manager._running = True
    release = asyncio.Event()

    async def process(task):
        task.status = "GENERATING"
        await release.wait()
        task.status = "COMPLETED"

    manager._process_task = process
    tasks = [GenerationTask(prompt=str(i)) for i in range(5)]
    for task in tasks:
        manager.add_task(task)
    worker = asyncio.create_task(manager._async_thread_main())
    try:
        await asyncio.sleep(0.05)
        assert manager.get_queue_info()["waiting"] == 4
        assert len(manager.get_task_snapshots(20)) == 5
        assert manager.cancel_task(str(tasks[-1].id))
        assert tasks[-1].status == "CANCELLED"
    finally:
        manager._running = False
        release.set()
        await worker


@pytest.mark.asyncio
async def test_template_preserves_source_and_model_binding(temp_db_path):
    from src.config.database import Database

    db = Database(temp_db_path)
    await db.connect()
    try:
        await db.save_prompt_template(
            {
                "name": "Test",
                "prompt": "test",
                "source_id": "source",
                "model_config_id": "model",
            }
        )
        saved = (await db.get_prompt_templates())[0]
        assert saved["source_id"] == "source"
        assert saved["model_config_id"] == "model"
    finally:
        await db.close()
