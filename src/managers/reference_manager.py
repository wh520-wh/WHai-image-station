"""Reference-field compatibility and migration for saved application data."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from src.config.database import Database
from src.managers.image_assets import reference_dir, retain_reference


def get_reference_path(settings: dict) -> str | None:
    paths = get_reference_paths(settings)
    return paths[0] if paths else None


def get_reference_paths(settings: dict) -> list[str]:
    params = settings.get("params") or {}
    candidates: list[str] = []
    for raw in (settings.get("reference_image_paths"), params.get("reference_image_paths")):
        if isinstance(raw, (list, tuple)):
            candidates.extend(str(item).strip() for item in raw if str(item or "").strip())
    for single in (settings.get("reference_image_path"), params.get("reference_image_path")):
        if isinstance(single, str) and single.strip():
            candidates.append(single.strip())
    seen: set[str] = set()
    result: list[str] = []
    for item in candidates:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def get_mask_path(settings: dict) -> str | None:
    params = settings.get("params") or {}
    raw = settings.get("mask_image_path") or params.get("mask_image_path")
    cleaned = str(raw or "").strip()
    return cleaned or None


def replace_reference_path(settings: dict, path: str) -> dict:
    saved = deepcopy(settings)
    if saved.get("reference_image_path"):
        saved["reference_image_path"] = path
    else:
        saved["params"] = dict(saved.get("params") or {}, reference_image_path=path)
    return saved


async def _retain_one(path: str, *, missing_ok: bool) -> str:
    if path.startswith(("http://", "https://")):
        return path
    if missing_ok and not Path(path).is_file():
        return path
    if missing_ok and Path(path).parent.resolve() == reference_dir().resolve():
        return path
    return await asyncio.to_thread(retain_reference, path)


async def retain_settings(settings: dict, missing_ok=False) -> dict:
    saved = deepcopy(settings)
    refs = get_reference_paths(saved)
    if refs:
        retained_refs = [await _retain_one(ref, missing_ok=missing_ok) for ref in refs]
        if saved.get("reference_image_path") or saved.get("reference_image_paths"):
            saved["reference_image_path"] = retained_refs[0]
            if len(retained_refs) > 1 or "reference_image_paths" in saved:
                saved["reference_image_paths"] = retained_refs
        else:
            params: dict[str, Any] = dict(saved.get("params") or {}, reference_image_path=retained_refs[0])
            if len(retained_refs) > 1 or "reference_image_paths" in params:
                params["reference_image_paths"] = retained_refs
            saved["params"] = params

    mask = get_mask_path(saved)
    if mask:
        retained_mask = await _retain_one(mask, missing_ok=missing_ok)
        if saved.get("mask_image_path"):
            saved["mask_image_path"] = retained_mask
        else:
            saved["params"] = dict(saved.get("params") or {}, mask_image_path=retained_mask)
    return saved


async def migrate_references(db: Database):
    """Retain readable legacy references; leave broken paths available for replacement."""
    for template in await db.get_prompt_templates():
        try:
            saved = await retain_settings(template, missing_ok=True)
        except (OSError, ValueError):
            continue
        if saved != template:
            await db.execute(
                "UPDATE prompt_templates SET params = ? WHERE id = ?",
                (json.dumps(saved["params"]), template["id"]),
            )
    for chain_id, raw in await db.fetchall("SELECT id, tasks_json FROM task_chains"):
        tasks = json.loads(raw or "[]")
        saved = []
        for task in tasks:
            try:
                saved.append(await retain_settings(task, missing_ok=True))
            except (OSError, ValueError):
                saved.append(task)
        if saved != tasks:
            await db.execute("UPDATE task_chains SET tasks_json = ? WHERE id = ?", (json.dumps(saved), chain_id))
