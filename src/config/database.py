import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

import aiosqlite

from ..config import constants

ALLOWED_UPDATE_COLUMNS = frozenset(
    {
        "status",
        "error",
        "image_path",
        "thumbnail_path",
        "completed_at",
        "result_paths_json",
        "diagnostic",
        "response_summary",
    }
)


class Database:
    _instance: Optional["Database"] = None

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or constants.DEFAULT_DB_PATH
        self._conn: aiosqlite.Connection | None = None
        self._transaction_depth = 0
        self._transaction_owner: asyncio.Task | None = None
        self._access_lock = asyncio.Lock()
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    @classmethod
    def get_instance(cls, db_path: str | None = None) -> "Database":
        if cls._instance is None:
            cls._instance = cls(db_path)
        return cls._instance

    async def connect(self):
        if self._conn is None:
            self._conn = await aiosqlite.connect(self.db_path)
            await self.connection.execute("PRAGMA journal_mode=WAL")
            await self.connection.execute("PRAGMA cache_size=-8000")
            await self.connection.execute("PRAGMA busy_timeout=5000")
            await self._init_tables()

    async def _init_tables(self):
        cursor = await self.connection.execute("PRAGMA user_version")
        row = await cursor.fetchone()
        current_version = row[0] if row else 0

        if current_version == 0:
            await self.connection.executescript("""
                CREATE TABLE IF NOT EXISTS prompt_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    negative_prompt TEXT,
                    platform_id TEXT,
                    params TEXT,
                    category TEXT,
                    tags TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS generation_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL UNIQUE,
                    platform_id TEXT,
                    prompt TEXT,
                    negative_prompt TEXT,
                    params TEXT,
                    image_path TEXT,
                    thumbnail_path TEXT,
                    seed TEXT,
                    status TEXT,
                    error TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    completed_at TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS sources (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    interface_type TEXT NOT NULL DEFAULT 'openai_images',
                    auth_preset TEXT NOT NULL DEFAULT 'openai',
                    api_base_url TEXT NOT NULL,
                    api_key_encrypted BLOB,
                    custom_headers TEXT,
                    proxy TEXT,
                    is_active INTEGER DEFAULT 1,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS source_models (
                    id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    default_size TEXT DEFAULT '1024x1024',
                    default_quality TEXT DEFAULT 'standard',
                    default_n INTEGER DEFAULT 1,
                    sort_order INTEGER DEFAULT 0,
                    is_active INTEGER DEFAULT 1,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(source_id) REFERENCES sources(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS reference_images (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    hash TEXT UNIQUE,
                    path TEXT,
                    width INTEGER,
                    height INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS app_prefs (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
            """)

        if current_version < 1:
            await self._ensure_column("sources", "response_format", "TEXT")
            await self._ensure_column("generation_history", "source_id", "TEXT")
            await self._ensure_column("generation_history", "model_config_id", "TEXT")
            await self._ensure_column("generation_history", "request_url", "TEXT")
            await self._ensure_column("generation_history", "request_payload", "TEXT")
            await self._ensure_column("generation_history", "response_summary", "TEXT")
            await self._ensure_column("generation_history", "diagnostic", "TEXT")
            await self._ensure_column("generation_history", "result_paths_json", "TEXT")
            await self._ensure_column("generation_history", "category", "TEXT")
            await self._ensure_column("generation_history", "tags", "TEXT")
            await self._ensure_column("source_models", "reference_image_enabled", "INTEGER DEFAULT 0")
            await self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_history_created_at ON generation_history(created_at DESC)"
            )
            await self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_history_task_id ON generation_history(task_id)"
            )

        if current_version < 2:
            await self._migrate_to_v2()

        if current_version < 3:
            await self._migrate_to_v3()

        if current_version < 4:
            await self.connection.execute("""
                CREATE TABLE IF NOT EXISTS local_tool_items (
                    id TEXT PRIMARY KEY,
                    position INTEGER NOT NULL,
                    payload TEXT NOT NULL
                )
            """)

        if current_version < 5:
            await self._migrate_to_v5()

        if current_version < 6:
            await self._migrate_to_v6()

        if current_version < 1:
            await self.migrate_legacy_openai_config()

        target_version = 6
        if current_version < target_version:
            await self.connection.execute(f"PRAGMA user_version = {target_version}")
            await self.connection.commit()

    async def _ensure_column(self, table_name: str, column_name: str, column_type: str):
        cursor = await self.connection.execute(f"PRAGMA table_info({table_name})")
        columns = await cursor.fetchall()
        if column_name not in {column[1] for column in columns}:
            await self.connection.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")

    async def close(self):
        if self._conn:
            await self.connection.close()
            self._conn = None

    async def execute(self, sql: str, params=None):
        async with self._access():
            cursor = await self.connection.execute(sql, params or ())
            await cursor.close()
            if not self._transaction_depth:
                await self.connection.commit()
            return cursor

    @asynccontextmanager
    async def _access(self):
        if self._transaction_owner is asyncio.current_task():
            yield
        else:
            async with self._access_lock:
                yield

    @asynccontextmanager
    async def transaction(self):
        if self._transaction_owner is asyncio.current_task():
            raise RuntimeError("Nested transactions are not supported")
        async with self._access_lock:
            await self.connection.execute("BEGIN")
            self._transaction_depth = 1
            self._transaction_owner = asyncio.current_task()
            try:
                yield self
                await self.connection.commit()
            except BaseException:
                await self.connection.rollback()
                raise
            finally:
                self._transaction_depth = 0
                self._transaction_owner = None

    async def fetchone(self, sql: str, params=None):
        async with self._access():
            async with self.connection.execute(sql, params or ()) as cursor:
                return await cursor.fetchone()

    async def fetchall(self, sql: str, params=None):
        async with self._access():
            async with self.connection.execute(sql, params or ()) as cursor:
                return await cursor.fetchall()

    # 来源/模型 CRUD
    async def get_sources(self, active_only: bool = False) -> list[dict]:
        sql = """
            SELECT id, name, interface_type, auth_preset, api_base_url,
                   api_key_encrypted, custom_headers, proxy, is_active,
                   response_format, upload_config_json, extra_config_json,
                   allow_agent_call, health_status, last_checked_at, last_error
            FROM sources
        """
        if active_only:
            sql += " WHERE is_active = 1"
        sql += " ORDER BY created_at ASC, name ASC"
        rows = await self.fetchall(sql)
        return [self._row_to_source(row) for row in rows]

    async def get_source(self, source_id: str) -> dict | None:
        row = await self.fetchone(
            """
            SELECT id, name, interface_type, auth_preset, api_base_url,
                   api_key_encrypted, custom_headers, proxy, is_active,
                   response_format, upload_config_json, extra_config_json,
                   allow_agent_call, health_status, last_checked_at, last_error
            FROM sources WHERE id = ?
            """,
            (source_id,),
        )
        return self._row_to_source(row) if row else None

    @staticmethod
    def _serialize_json_field(value: Any, default: str = "{}") -> str:
        if value is None or value == "":
            return default
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False)

    async def save_source(self, source: dict):
        source_id = source.get("id") or f"src_{uuid4().hex}"
        existing = await self.get_source(source_id)
        api_key_encrypted = source.get("api_key_encrypted")
        if api_key_encrypted is None and existing:
            api_key_encrypted = existing.get("api_key_encrypted")
        upload_config_raw = source.get("upload_config_json")
        if upload_config_raw is None and "upload_config" in source:
            upload_config_raw = source["upload_config"]
        if upload_config_raw is None and existing:
            upload_config_raw = existing.get("upload_config_json")
        extra_config_raw = source.get("extra_config_json")
        if extra_config_raw is None and "extra_config" in source:
            extra_config_raw = source["extra_config"]
        if extra_config_raw is None and existing:
            extra_config_raw = existing.get("extra_config_json")
        allow_agent_call = source.get("allow_agent_call")
        if allow_agent_call is None:
            allow_agent_call = existing.get("allow_agent_call", 1) if existing else 1
        custom_headers_serialized = (
            self._serialize_json_field(source.get("custom_headers"), "{}")
            if source.get("custom_headers") is not None
            else None
        )
        new_iface = source.get("interface_type", "openai_images")
        new_auth = source.get("auth_preset", "openai")
        new_url = source.get("api_base_url", "")

        if existing:
            # Automatically reset stale health errors whenever connection credentials/endpoints change.
            conn_changed = (
                existing.get("interface_type") != new_iface
                or existing.get("auth_preset") != new_auth
                or (existing.get("api_base_url") or "").strip() != (new_url or "").strip()
                or existing.get("api_key_encrypted") != api_key_encrypted
                or (existing.get("custom_headers") or "") != (custom_headers_serialized or "")
            )
            if conn_changed:
                health_status = "unverified"
                last_checked_at = ""
                last_error = ""
            else:
                health_status = str(source.get("health_status") or existing.get("health_status") or "unverified")
                last_checked_at = str(
                    source.get("last_checked_at")
                    if "last_checked_at" in source
                    else (existing.get("last_checked_at") or "")
                )
                last_error = str(
                    source.get("last_error") if "last_error" in source else (existing.get("last_error") or "")
                )
        else:
            health_status = str(source.get("health_status") or "unverified")
            last_checked_at = str(source.get("last_checked_at") or "")
            last_error = str(source.get("last_error") or "")

        await self.execute(
            """
            INSERT INTO sources
            (id, name, interface_type, auth_preset, api_base_url, api_key_encrypted,
             custom_headers, proxy, is_active, response_format,
             upload_config_json, extra_config_json, allow_agent_call,
             health_status, last_checked_at, last_error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name, interface_type=excluded.interface_type,
                auth_preset=excluded.auth_preset, api_base_url=excluded.api_base_url,
                api_key_encrypted=excluded.api_key_encrypted, custom_headers=excluded.custom_headers,
                proxy=excluded.proxy, is_active=excluded.is_active, response_format=excluded.response_format,
                upload_config_json=excluded.upload_config_json, extra_config_json=excluded.extra_config_json,
                allow_agent_call=excluded.allow_agent_call,
                health_status=excluded.health_status, last_checked_at=excluded.last_checked_at,
                last_error=excluded.last_error
            """,
            (
                source_id,
                source["name"],
                new_iface,
                new_auth,
                new_url,
                api_key_encrypted,
                custom_headers_serialized,
                source.get("proxy"),
                source.get("is_active", 1),
                source.get("response_format", "openai"),
                self._serialize_json_field(upload_config_raw, "{}"),
                self._serialize_json_field(extra_config_raw, "{}"),
                int(bool(allow_agent_call)),
                health_status,
                last_checked_at,
                last_error,
            ),
        )
        return source_id

    async def update_source_health(self, source_id: str, health_status: str, last_error: str = "") -> None:
        """Persist source health status (`healthy` | `unverified` | `auth_failed` | `endpoint_error`)."""
        from datetime import datetime

        checked_at = datetime.now().isoformat(timespec="seconds")
        await self.execute(
            "UPDATE sources SET health_status = ?, last_checked_at = ?, last_error = ? WHERE id = ?",
            (health_status, checked_at, (last_error or "")[:300], source_id),
        )

    async def delete_source(self, source_id: str):
        await self.execute("DELETE FROM source_models WHERE source_id = ?", (source_id,))
        await self.execute("DELETE FROM sources WHERE id = ?", (source_id,))

    async def get_source_models(self, source_id: str | None = None, active_only: bool = False) -> list[dict]:
        sql = """
            SELECT id, source_id, display_name, model_id, default_size,
                   default_quality, default_n, sort_order, is_active,
                   reference_image_enabled, capabilities_json
            FROM source_models
        """
        clauses = []
        params = []
        if source_id:
            clauses.append("source_id = ?")
            params.append(source_id)
        if active_only:
            clauses.append("is_active = 1")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY sort_order ASC, created_at ASC, display_name ASC"
        rows = await self.fetchall(sql, params)
        return [self._row_to_source_model(row) for row in rows]

    async def get_source_model(self, model_id: str) -> dict | None:
        row = await self.fetchone(
            """
            SELECT id, source_id, display_name, model_id, default_size,
                   default_quality, default_n, sort_order, is_active,
                   reference_image_enabled, capabilities_json
            FROM source_models WHERE id = ?
            """,
            (model_id,),
        )
        return self._row_to_source_model(row) if row else None

    async def save_source_model(self, model: dict):
        model_config_id = model.get("id") or f"mdl_{uuid4().hex}"
        existing = await self.get_source_model(model_config_id)
        caps_raw = model.get("capabilities_json")
        if caps_raw is None and "capabilities" in model:
            caps_raw = model["capabilities"]
        if caps_raw is None and existing:
            caps_raw = existing.get("capabilities_json")
        caps_json = self._serialize_json_field(caps_raw, "{}")
        ref_enabled = model.get("reference_image_enabled")
        if ref_enabled is None:
            try:
                parsed_caps = json.loads(caps_json)
                if isinstance(parsed_caps, dict) and "reference" in parsed_caps:
                    ref_enabled = bool(parsed_caps["reference"])
                elif existing is not None:
                    ref_enabled = bool(existing.get("reference_image_enabled", False))
                else:
                    ref_enabled = False
            except json.JSONDecodeError:
                ref_enabled = bool(existing.get("reference_image_enabled", False)) if existing else False
        await self.execute(
            """
            INSERT INTO source_models
            (id, source_id, display_name, model_id, default_size, default_quality,
             default_n, sort_order, is_active, reference_image_enabled, capabilities_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                source_id=excluded.source_id,
                display_name=excluded.display_name,
                model_id=excluded.model_id,
                default_size=excluded.default_size,
                default_quality=excluded.default_quality,
                default_n=excluded.default_n,
                sort_order=excluded.sort_order,
                is_active=excluded.is_active,
                reference_image_enabled=excluded.reference_image_enabled,
                capabilities_json=excluded.capabilities_json
            """,
            (
                model_config_id,
                model["source_id"],
                model["display_name"],
                model["model_id"],
                model.get("default_size", "1024x1024"),
                model.get("default_quality", "standard"),
                self._safe_int(model.get("default_n", 1), 1),
                self._safe_int(model.get("sort_order", 0), 0),
                model.get("is_active", 1),
                int(bool(ref_enabled)),
                caps_json,
            ),
        )
        return model_config_id

    def _safe_int(self, value, default: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    async def delete_source_model(self, model_id: str):
        await self.execute("DELETE FROM source_models WHERE id = ?", (model_id,))

    async def get_pref(self, key: str, default: str = "") -> str:
        row = await self.fetchone("SELECT value FROM app_prefs WHERE key = ?", (key,))
        return row[0] if row else default

    async def set_pref(self, key: str, value: str):
        await self.execute(
            "INSERT OR REPLACE INTO app_prefs (key, value) VALUES (?, ?)",
            (key, value),
        )

    async def _migrate_to_v2(self):
        """迁移到版本2：添加任务链表、历史标签字段"""
        await self.execute("""
            CREATE TABLE IF NOT EXISTS task_chains (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT DEFAULT 'idle',
                failure_mode TEXT DEFAULT 'stop',
                tasks_json TEXT NOT NULL
            )
        """)
        await self._ensure_column("generation_history", "tags", "TEXT")

    async def _migrate_to_v3(self):
        """Keep the source/model binding when a prompt is saved and reused."""
        await self._ensure_column("prompt_templates", "source_id", "TEXT")
        await self._ensure_column("prompt_templates", "model_config_id", "TEXT")

    async def _migrate_to_v5(self):
        """Add node capabilities, upload config, extra config, agent access flag, and history origin."""
        await self._ensure_column("sources", "upload_config_json", "TEXT")
        await self._ensure_column("sources", "extra_config_json", "TEXT")
        await self._ensure_column("sources", "allow_agent_call", "INTEGER DEFAULT 1")
        await self._ensure_column("source_models", "capabilities_json", "TEXT")
        await self._ensure_column("generation_history", "origin", "TEXT DEFAULT 'desktop'")
        await self.connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_history_origin ON generation_history(origin)"
        )

    async def _migrate_to_v6(self):
        """Add persisted source health status, last check timestamp, and last error summary."""
        await self._ensure_column("sources", "health_status", "TEXT DEFAULT 'unverified'")
        await self._ensure_column("sources", "last_checked_at", "TEXT DEFAULT ''")
        await self._ensure_column("sources", "last_error", "TEXT DEFAULT ''")

    async def migrate_legacy_openai_config(self):
        existing = await self.get_sources()
        if existing:
            return
        try:
            row = await self.fetchone(
                "SELECT id, name, api_base_url, api_key_encrypted, custom_headers, "
                "model_name, proxy, is_active FROM platform_configs WHERE id = ?",
                ("openai",),
            )
        except Exception:
            return
        if not row or not row[2]:
            return
        legacy = {
            "id": row[0],
            "name": row[1],
            "api_base_url": row[2],
            "api_key_encrypted": row[3],
            "custom_headers": row[4],
            "model_name": row[5] or "",
            "proxy": row[6],
            "is_active": row[7],
        }
        source_id = "legacy_openai"
        await self.save_source(
            {
                "id": source_id,
                "name": legacy.get("name") or "OpenAI 兼容来源",
                "interface_type": "openai_images",
                "auth_preset": "openai",
                "api_base_url": legacy.get("api_base_url", ""),
                "api_key_encrypted": legacy.get("api_key_encrypted"),
                "custom_headers": legacy.get("custom_headers"),
                "proxy": legacy.get("proxy"),
                "is_active": legacy.get("is_active", 1),
            }
        )
        model_name = legacy.get("model_name") or constants.PLATFORM_DEFAULTS["openai"]["model_default"]
        await self.save_source_model(
            {
                "id": "legacy_openai_model",
                "source_id": source_id,
                "display_name": model_name,
                "model_id": model_name,
                "default_size": "1024x1024",
                "default_quality": "standard",
                "default_n": 1,
                "sort_order": 0,
                "is_active": 1,
            }
        )

    def _row_to_source(self, row) -> dict:
        return {
            "id": row[0],
            "name": row[1],
            "interface_type": row[2],
            "auth_preset": row[3],
            "api_base_url": row[4],
            "api_key_encrypted": row[5],
            "custom_headers": row[6],
            "proxy": row[7],
            "is_active": row[8],
            "response_format": row[9] if len(row) > 9 else "openai",
            "upload_config_json": (row[10] if len(row) > 10 and row[10] else "{}"),
            "extra_config_json": (row[11] if len(row) > 11 and row[11] else "{}"),
            "allow_agent_call": 1 if (len(row) <= 12 or row[12] is None) else int(bool(row[12])),
            "health_status": (row[13] if len(row) > 13 and row[13] else "unverified"),
            "last_checked_at": (row[14] if len(row) > 14 and row[14] else ""),
            "last_error": (row[15] if len(row) > 15 and row[15] else ""),
        }

    def _row_to_source_model(self, row) -> dict:
        return {
            "id": row[0],
            "source_id": row[1],
            "display_name": row[2],
            "model_id": row[3],
            "default_size": row[4],
            "default_quality": row[5],
            "default_n": row[6],
            "sort_order": row[7],
            "is_active": row[8],
            "reference_image_enabled": bool(row[9]) if len(row) > 9 else False,
            "capabilities_json": (row[10] if len(row) > 10 and row[10] else "{}"),
        }

    # 提示词模板 CRUD
    async def get_prompt_templates(self, category: str | None = None) -> list[dict]:
        if category:
            rows = await self.fetchall(
                "SELECT * FROM prompt_templates WHERE category = ? ORDER BY created_at DESC", (category,)
            )
        else:
            rows = await self.fetchall("SELECT * FROM prompt_templates ORDER BY created_at DESC")
        return [self._row_to_template(r) for r in rows]

    async def save_prompt_template(self, template: dict) -> int:
        cursor = await self.execute(
            """
            INSERT INTO prompt_templates
            (name, prompt, negative_prompt, platform_id, params, category, tags, source_id, model_config_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                template["name"],
                template["prompt"],
                template.get("negative_prompt"),
                template.get("platform_id"),
                json.dumps(template.get("params", {})),
                template.get("category"),
                template.get("tags"),
                template.get("source_id"),
                template.get("model_config_id"),
            ),
        )
        if cursor.lastrowid is None:
            raise RuntimeError("Template insert returned no row ID")
        return cursor.lastrowid

    async def delete_prompt_template(self, template_id: int):
        await self.execute("DELETE FROM prompt_templates WHERE id = ?", (template_id,))

    async def get_history_by_task_id(self, task_id: str) -> dict | None:
        row = await self.fetchone("SELECT * FROM generation_history WHERE task_id = ?", (task_id,))
        return self._row_to_history(row) if row else None

    async def delete_generation_history(self, task_id: str):
        await self.execute("DELETE FROM generation_history WHERE task_id = ?", (task_id,))

    def _row_to_template(self, row) -> dict:
        return {
            "id": row[0],
            "name": row[1],
            "prompt": row[2],
            "negative_prompt": row[3],
            "platform_id": row[4],
            "params": json.loads(row[5]) if row[5] else {},
            "category": row[6],
            "tags": row[7],
            "created_at": row[8],
            "source_id": row[9] if len(row) > 9 else None,
            "model_config_id": row[10] if len(row) > 10 else None,
        }

    # 历史记录 CRUD
    async def save_generation_history(self, record: dict):
        await self.execute(
            """
            INSERT OR REPLACE INTO generation_history
            (task_id, platform_id, prompt, negative_prompt, params, image_path,
             thumbnail_path, seed, status, error, created_at, completed_at,
             source_id, model_config_id, request_url, request_payload, response_summary,
             diagnostic, result_paths_json, category, tags, origin)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                record["task_id"],
                record.get("platform_id"),
                record.get("prompt"),
                record.get("negative_prompt"),
                json.dumps(record.get("params", {})),
                record.get("image_path"),
                record.get("thumbnail_path"),
                record.get("seed"),
                record.get("status"),
                record.get("error"),
                record.get("created_at"),
                record.get("completed_at"),
                record.get("source_id"),
                record.get("model_config_id"),
                record.get("request_url"),
                json.dumps(record.get("request_payload", {}), ensure_ascii=False),
                record.get("response_summary"),
                json.dumps(record.get("diagnostic", {}), ensure_ascii=False),
                json.dumps(record.get("result_paths_json", []), ensure_ascii=False),
                record.get("category"),
                record.get("tags"),
                record.get("origin") or "desktop",
            ),
        )

    async def get_generation_history(self, limit: int = 100, offset: int = 0) -> list[dict]:
        rows = await self.fetchall(
            "SELECT * FROM generation_history ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset)
        )
        return [self._row_to_history(r) for r in rows]

    async def search_history(
        self, query: str = "", status: str = "", limit: int = 60, offset: int = 0, origin: str = ""
    ) -> tuple[list[dict], int]:
        """Filter before pagination, including records beyond the first page."""
        clauses, values = [], []
        if query.strip():
            pattern = "%" + query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            clauses.append("(prompt LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')")
            values.extend([pattern] * 3)
        if status:
            clauses.append("status = ?")
            values.append(status)
        if origin:
            if origin == "mcp":
                clauses.append("(origin = 'mcp' OR origin LIKE 'mcp:%')")
            else:
                clauses.append("COALESCE(origin, 'desktop') = ?")
                values.append(origin)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        count = await self.fetchone("SELECT COUNT(*) FROM generation_history" + where, values)
        rows = await self.fetchall(
            "SELECT * FROM generation_history" + where + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            [*values, max(1, min(limit, 200)), max(0, offset)],
        )
        return [self._row_to_history(row) for row in rows], count[0] if count else 0

    async def get_generation_stats(self, since_iso: str | None = None) -> dict[str, Any]:
        """Compute generation statistics across desktop, CLI, and MCP origins."""
        from datetime import datetime

        clauses = []
        values: list[Any] = []
        if since_iso:
            clauses.append("created_at >= ?")
            values.append(since_iso)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = await self.fetchall(
            "SELECT id, status, result_paths_json, image_path, COALESCE(origin, 'desktop'), source_id, created_at "
            "FROM generation_history" + where,
            values,
        )
        today_prefix = datetime.now().strftime("%Y-%m-%d")
        total_tasks = 0
        completed_tasks = 0
        failed_tasks = 0
        total_images = 0
        today_tasks = 0
        today_images = 0
        latest_id = 0
        latest_created_at = ""
        by_origin: dict[str, dict[str, int]] = {}
        by_source: dict[str, dict[str, Any]] = {}

        for row in rows:
            row_id, status, result_paths_json, image_path, origin, source_id, created_at = row
            total_tasks += 1
            if row_id and row_id > latest_id:
                latest_id = row_id
            created_str = str(created_at or "")
            if created_str > latest_created_at:
                latest_created_at = created_str
            try:
                paths = json.loads(result_paths_json) if result_paths_json else []
                if not isinstance(paths, list):
                    paths = []
            except json.JSONDecodeError:
                paths = []
            if not paths and image_path:
                paths = [image_path]
            image_count = len(paths) if status == "COMPLETED" else 0
            total_images += image_count
            if status == "COMPLETED":
                completed_tasks += 1
            elif status == "FAILED":
                failed_tasks += 1
            if created_str.startswith(today_prefix):
                today_tasks += 1
                today_images += image_count

            origin_key = "mcp" if origin.startswith("mcp") else (origin or "desktop")
            bucket = by_origin.setdefault(origin_key, {"tasks": 0, "completed": 0, "failed": 0, "images": 0})
            bucket["tasks"] += 1
            if status == "COMPLETED":
                bucket["completed"] += 1
            elif status == "FAILED":
                bucket["failed"] += 1
            bucket["images"] += image_count

            src_key = source_id or "local"
            src_bucket = by_source.setdefault(src_key, {"source_id": src_key, "tasks": 0, "completed": 0, "images": 0})
            src_bucket["tasks"] += 1
            if status == "COMPLETED":
                src_bucket["completed"] += 1
            src_bucket["images"] += image_count

        return {
            "total_tasks": total_tasks,
            "completed_tasks": completed_tasks,
            "failed_tasks": failed_tasks,
            "total_images": total_images,
            "today_tasks": today_tasks,
            "today_images": today_images,
            "by_origin": by_origin,
            "by_source": list(by_source.values()),
            "latest_history_id": latest_id,
            "latest_created_at": latest_created_at,
        }

    async def get_sync_fingerprint(self) -> dict[str, Any]:
        """Lightweight fingerprint for cross-process desktop auto-refresh."""
        h_row = await self.fetchone(
            "SELECT COALESCE(MAX(id), 0), COUNT(*), COALESCE(MAX(completed_at), '') FROM generation_history"
        )
        s_row = await self.fetchone(
            "SELECT COUNT(*), COALESCE(GROUP_CONCAT("
            "id || '|' || name || '|' || interface_type || '|' || api_base_url || '|' || is_active || '|' || "
            "COALESCE(allow_agent_call, 1) || '|' || CASE WHEN api_key_encrypted IS NOT NULL THEN 1 ELSE 0 END || '|' || "
            "COALESCE(upload_config_json, '') || '|' || COALESCE(extra_config_json, '') || '|' || "
            "COALESCE(health_status, 'unverified') || '|' || COALESCE(last_checked_at, '')"
            "), '') FROM sources"
        )
        m_row = await self.fetchone(
            "SELECT COUNT(*), COALESCE(GROUP_CONCAT("
            "id || '|' || source_id || '|' || model_id || '|' || is_active || '|' || "
            "COALESCE(reference_image_enabled, 0) || '|' || COALESCE(capabilities_json, '')"
            "), '') FROM source_models"
        )
        return {
            "history_max_id": h_row[0] if h_row else 0,
            "history_count": h_row[1] if h_row else 0,
            "history_latest_completed": h_row[2] if h_row else "",
            "source_count": s_row[0] if s_row else 0,
            "source_sig": s_row[1] if s_row else "",
            "model_count": m_row[0] if m_row else 0,
            "model_sig": m_row[1] if m_row else "",
        }

    async def update_history_status(self, task_id: str, status: str, **kwargs):
        for key in kwargs:
            if key not in ALLOWED_UPDATE_COLUMNS:
                raise ValueError(f"Disallowed column name: {key}")
        sets = ["status = ?"]
        vals: list[Any] = [status]
        for k, v in kwargs.items():
            # status is always set first from the positional arg; skip duplicates
            # to avoid `SET status = ?, status = ?, ...` in the generated SQL.
            if k == "status":
                continue
            sets.append(f"{k} = ?")
            vals.append(v)
        vals.append(task_id)
        await self.execute(f"UPDATE generation_history SET {', '.join(sets)} WHERE task_id = ?", vals)

    async def update_history_category(self, task_id: str, category: str):
        """更新历史记录的分类"""
        await self.execute(
            "UPDATE generation_history SET category = ? WHERE task_id = ?",
            (category, task_id),
        )

    async def update_history_tags(self, task_id: str, tags: list[str]):
        """更新历史记录的标签"""
        await self.execute(
            "UPDATE generation_history SET tags = ? WHERE task_id = ?",
            (",".join(tags), task_id),
        )

    def _row_to_history(self, row) -> dict:
        return {
            "id": row[0],
            "task_id": row[1],
            "platform_id": row[2],
            "prompt": row[3],
            "negative_prompt": row[4],
            "params": json.loads(row[5]) if row[5] else {},
            "image_path": row[6],
            "thumbnail_path": row[7],
            "seed": row[8],
            "status": row[9],
            "error": row[10],
            "created_at": row[11],
            "completed_at": row[12],
            "source_id": row[13] if len(row) > 13 else None,
            "model_config_id": row[14] if len(row) > 14 else None,
            "request_url": row[15] if len(row) > 15 else None,
            "request_payload": json.loads(row[16]) if len(row) > 16 and row[16] else {},
            "response_summary": row[17] if len(row) > 17 else None,
            "diagnostic": json.loads(row[18]) if len(row) > 18 and row[18] else {},
            "result_paths": json.loads(row[19]) if len(row) > 19 and row[19] else ([row[6]] if row[6] else []),
            "category": row[20] if len(row) > 20 else None,
            "tags": row[21] if len(row) > 21 else None,
            "origin": row[22] if len(row) > 22 and row[22] else "desktop",
        }
