"""Account for managed image files and clean previewed orphans with reversible moves."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import time
from pathlib import Path
from uuid import uuid4

from src.config import constants
from src.config.database import Database
from src.config.utils import get_thumbnail_path
from src.managers.image_assets import edit_dir, reference_dir

KEEP_SECONDS = 24 * 60 * 60


def path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def collect_paths(value) -> set[str]:
    paths = set()
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if Path(item).is_absolute():
                paths.add(path_key(item))
        elif isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)
    return paths


class StorageManager:
    def __init__(self, db: Database):
        self.db = db
        base = Path(constants.GENERATIONS_DIR).parent
        self.roots = {"生成图片": Path(constants.GENERATIONS_DIR), "处理结果": edit_dir(),
                      "缩略图": Path(constants.THUMBNAILS_DIR), "参考副本": reference_dir()}
        self.trash = base / "trash"
        self.preview: dict[str, dict] = {}

    def _safe(self, path: Path, roots=None) -> bool:
        """Do not follow links/junctions, including in a parent directory."""
        roots = list(self.roots.values()) if roots is None else roots
        for root in roots:
            try:
                absolute = Path(os.path.abspath(path))
                relative = absolute.relative_to(Path(os.path.abspath(root)))
                if not relative.parts:
                    continue
                current = Path(os.path.abspath(root))
                for ancestor in current.parents:
                    if ancestor.exists() and getattr(ancestor.lstat(), "st_file_attributes", 0) & 0x400:
                        return False
                    if ancestor.is_symlink():
                        return False
                for part in ("", *relative.parts):
                    if part:
                        current /= part
                    if current.exists() or current.is_symlink():
                        info = current.lstat()
                        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                            return False
                return True
            except (ValueError, OSError):
                continue
        return False

    async def references(self, extra=()) -> set[str]:
        history = await self.db.fetchall(
            "SELECT image_path, thumbnail_path, result_paths_json, params FROM generation_history"
        )
        templates = await self.db.fetchall("SELECT params FROM prompt_templates")
        chains = await self.db.fetchall("SELECT tasks_json FROM task_chains")
        batch = await self.db.fetchall("SELECT payload FROM local_tool_items")
        references = await self.db.fetchall("SELECT path FROM reference_images")

        def collect():
            protected = collect_paths(extra)
            for path, thumb, results, params in history:
                protected.update(collect_paths([path, thumb, json.loads(results or "[]"), json.loads(params or "{}")]))
            for (params,) in templates:
                protected.update(collect_paths(json.loads(params or "{}")))
            for (tasks,) in chains:
                protected.update(collect_paths(json.loads(tasks or "[]")))
            for (payload,) in batch:
                protected.update(collect_paths(json.loads(payload)))
            for (path,) in references:
                protected.update(collect_paths(path))
            protected.update(path_key(get_thumbnail_path(path)) for path in list(protected))
            return protected

        return await asyncio.to_thread(collect)

    def _files(self, root: Path):
        if not root.is_dir() or not self._safe(root / ".boundary", [root]):
            return
        with os.scandir(root) as entries:
            for entry in entries:
                path = Path(entry.path)
                if not self._safe(path, [root]):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    yield from self._files(path)
                elif entry.is_file(follow_symlinks=False):
                    yield path

    def _scan(self, protected: set[str]) -> dict:
        groups, candidates, total = [], [], 0
        cutoff = time.time() - KEEP_SECONDS
        seen = set()
        for label, root in self.roots.items():
            size, count = 0, 0
            for path in self._files(root):
                key = path_key(path)
                if key in seen:
                    continue
                seen.add(key)
                info = path.stat()
                size += info.st_size
                count += 1
                if key not in protected and info.st_mtime < cutoff and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                    candidates.append({"path": str(path), "name": path.name, "category": label,
                                       "bytes": info.st_size, "modified": info.st_mtime_ns})
            groups.append({"name": label, "bytes": size, "count": count})
            total += size
        trash_bytes = sum(path.stat().st_size for path in self._files(self.trash))
        self.preview = {path_key(item["path"]): item for item in candidates}
        return {"revision": uuid4().hex, "groups": groups, "totalBytes": total, "candidates": candidates,
                "candidateBytes": sum(item["bytes"] for item in candidates), "trashBytes": trash_bytes,
                "restoreCount": sum(Path(item["stored"]).is_file() for _, entries in self._manifests() for item in entries)}

    async def scan(self, extra=()) -> dict:
        return await asyncio.to_thread(self._scan, await self.references(extra))

    def _write_manifest(self, folder: Path, entries: list[dict]):
        if not self._safe(folder / "manifest.json", [self.trash]):
            raise ValueError("回收区位置无效。")
        staging = folder / "manifest.tmp"
        try:
            with staging.open("w", encoding="utf-8") as stream:
                json.dump(entries, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(staging, folder / "manifest.json")
        finally:
            staging.unlink(missing_ok=True)

    def _manifests(self):
        if not self.trash.exists():
            return []
        manifests = []
        for path in sorted(self.trash.glob("*/manifest.json"), reverse=True):
            if not self._safe(path, [self.trash]):
                continue
            entries = json.loads(path.read_text(encoding="utf-8"))
            manifests.append((path.parent, entries))
        return manifests

    async def quarantine(self, paths: list[str], extra=()) -> dict:
        # Re-read references while holding the DB lock until moves finish.
        async with self.db.transaction():
            protected = await self.references(extra)
            return await asyncio.to_thread(self._quarantine, paths, protected)

    def _quarantine(self, paths: list[str], protected: set[str]) -> dict:
        folder = self.trash / (f"{time.time_ns()}_" + uuid4().hex)
        if not self._safe(folder / "manifest.json", [self.trash]):
            raise ValueError("回收区不可用。")
        moved, errors, entries = 0, [], []
        for raw in dict.fromkeys(paths):
            item = self.preview.get(path_key(raw))
            path = Path(raw)
            if not item or path_key(path) in protected or not self._safe(path):
                continue
            try:
                info = path.stat()
                if info.st_size != item["bytes"] or info.st_mtime_ns != item["modified"]:
                    continue
                folder.mkdir(parents=True, exist_ok=True)
                stored = folder / (str(len(entries)) + path.suffix)
                if not self._safe(stored, [self.trash]) or stored.exists():
                    raise ValueError("回收区目标无效。")
                entries.append({"source": str(path.absolute()), "stored": str(stored.absolute())})
                self._write_manifest(folder, entries)
                os.replace(path, stored)
                moved += 1
            except (OSError, ValueError) as error:
                errors.append(f"{path.name}：{error}")
        self.preview = {}
        return {"count": moved, "errors": errors}

    async def restore_latest(self) -> dict:
        return await asyncio.to_thread(self._restore_latest)

    def _restore_latest(self) -> dict:
        for folder, entries in self._manifests():
            if not any(Path(item["stored"]).is_file() for item in entries):
                continue
            restored, errors = 0, []
            for item in entries:
                source, stored = Path(item["source"]), Path(item["stored"])
                if not self._safe(source) or not self._safe(stored, [folder]) or not stored.is_file():
                    continue
                if source.exists():
                    errors.append(f"{source.name} 已存在，保留回收区副本。")
                    continue
                try:
                    source.parent.mkdir(parents=True, exist_ok=True)
                    # Exclusive creation keeps a concurrent replacement safe.
                    created = False
                    try:
                        with source.open("xb") as output:
                            created = True
                            with stored.open("rb") as original:
                                shutil.copyfileobj(original, output)
                    except BaseException:
                        if created:
                            source.unlink(missing_ok=True)
                        raise
                    stored.unlink()
                    restored += 1
                except OSError as error:
                    errors.append(f"{source.name}：{error}")
            return {"count": restored, "errors": errors}
        return {"count": 0, "errors": []}

    async def empty_trash(self, extra=()) -> dict:
        protected = await self.references(extra)

        def remove():
            count, errors = 0, []
            for folder, entries in self._manifests():
                for item in entries:
                    path = Path(item["stored"])
                    if path_key(path) in protected or not self._safe(path, [folder]) or not path.is_file():
                        continue
                    try:
                        path.unlink()
                        count += 1
                    except OSError as error:
                        errors.append(f"{path.name}：{error}")
                if not any(Path(item["stored"]).exists() for item in entries):
                    (folder / "manifest.json").unlink(missing_ok=True)
                    if not any(folder.iterdir()):
                        folder.rmdir()
            return {"count": count, "errors": errors}

        return await asyncio.to_thread(remove)
