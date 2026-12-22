"""Import, export, preview, and share structured Node Profiles."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from src.config import encryption
from src.config.database import Database
from src.config.providers import model_capabilities, sanitize_capabilities_override
from src.config.utils import parse_json_dict, strip_sensitive_headers
from src.models.node_profile import (
    PROFILE_SCHEMA,
    SHARE_PREFIX,
    NodeProfileItem,
    NodeProfileModel,
    decode_share_code,
    encode_share_code,
    validate_profile,
)


def parse_profile_input(raw: str | dict[str, Any] | Path) -> dict[str, Any]:
    """Load a profile from a dict, JSON string, whai://node/v1 share code, or local JSON file."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, Path):
        text = raw.read_text(encoding="utf-8")
    else:
        text = str(raw).strip()
        if not text:
            raise ValueError("请输入节点配置 JSON、分享码或选择 JSON 文件。")
        if text.startswith(SHARE_PREFIX):
            return decode_share_code(text)
        possible_path = Path(text)
        if not text.startswith("{") and possible_path.is_file():
            text = possible_path.read_text(encoding="utf-8")
    if text.startswith(SHARE_PREFIX):
        return decode_share_code(text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"节点配置 JSON 解析失败: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("节点配置顶层必须是 JSON 对象。")
    return parsed


def preview_profile(raw: str | dict[str, Any] | Path) -> dict[str, Any]:
    """Validate and return a safe preview summary before writing to the database."""
    return validate_profile(parse_profile_input(raw))


async def export_profile(
    db: Database,
    *,
    source_ids: list[str] | None = None,
    name: str = "WHai Node Profile",
    description: str = "",
) -> dict[str, Any]:
    """Export selected (or all) sources and models as a sanitized whai-node-profile/v1 dict."""
    all_sources = await db.get_sources()
    selected = [s for s in all_sources if not source_ids or s["id"] in source_ids]
    if not selected:
        raise ValueError("没有可导出的来源节点。")

    nodes: list[dict[str, Any]] = []
    for source in selected:
        db_models = await db.get_source_models(source["id"])
        profile_models = [
            NodeProfileModel(
                model_id=m["model_id"],
                display_name=m["display_name"],
                default_size=m.get("default_size") or "",
                default_quality=m.get("default_quality") or "",
                default_n=int(m.get("default_n", 1)),
                is_active=bool(m.get("is_active", 1)),
                capabilities=sanitize_capabilities_override(m.get("capabilities_json")),
            )
            for m in db_models
        ]
        item = NodeProfileItem(
            name=source["name"],
            interface_type=source["interface_type"],
            auth_preset=source["auth_preset"],
            api_base_url=source["api_base_url"],
            response_format=source.get("response_format") or "auto",
            proxy=source.get("proxy"),
            custom_headers=strip_sensitive_headers(source.get("custom_headers")),
            upload_config=parse_json_dict(source.get("upload_config_json")),
            extra_config=parse_json_dict(source.get("extra_config_json")),
            allow_agent_call=bool(source.get("allow_agent_call", 1)),
            is_active=bool(source.get("is_active", 1)),
            models=profile_models,
        )
        nodes.append(item.to_dict())

    return {
        "schema": PROFILE_SCHEMA,
        "name": name,
        "description": description,
        "nodes": nodes,
    }


async def export_share_code(db: Database, *, source_ids: list[str] | None = None, name: str = "WHai Node Profile") -> str:
    profile = await export_profile(db, source_ids=source_ids, name=name)
    return encode_share_code(profile)


async def import_profile(
    db: Database,
    raw: str | dict[str, Any] | Path,
    *,
    conflict_mode: str = "rename",
    api_keys: dict[str, str] | None = None,
    allow_env_keys: bool = False,
) -> dict[str, Any]:
    """Import a validated Node Profile into SQLite with conflict governance and secret safety."""
    if conflict_mode not in {"rename", "overwrite", "skip"}:
        raise ValueError("conflict_mode 仅支持 rename、overwrite 或 skip。")

    validated = preview_profile(raw)
    existing_sources = await db.get_sources()
    existing_by_name = {s["name"]: s for s in existing_sources}
    used_names = set(existing_by_name.keys())
    provided_keys = api_keys or {}

    imported_nodes = 0
    updated_nodes = 0
    skipped_nodes = 0
    imported_models = 0
    nodes_needing_key: list[str] = []
    node_ids: list[str] = []

    async with db.transaction():
        for node in validated["nodes"]:
            original_name = node["name"]
            existing = existing_by_name.get(original_name)
            final_name = original_name
            source_id = f"src_{uuid4().hex}"

            if existing:
                if conflict_mode == "skip":
                    skipped_nodes += 1
                    continue
                if conflict_mode == "overwrite":
                    source_id = existing["id"]
                    updated_nodes += 1
                else:
                    suffix = 2
                    while f"{original_name} ({suffix})" in used_names:
                        suffix += 1
                    final_name = f"{original_name} ({suffix})"
                    used_names.add(final_name)
                    imported_nodes += 1
            else:
                used_names.add(final_name)
                imported_nodes += 1

            raw_key = provided_keys.get(original_name) or provided_keys.get(final_name) or ""
            if not raw_key and allow_env_keys and node.get("api_key_env"):
                raw_key = os.environ.get(node["api_key_env"], "").strip()
            api_key_encrypted = encryption.encrypt(raw_key) if raw_key else None
            if not api_key_encrypted and not (existing and conflict_mode == "overwrite" and existing.get("api_key_encrypted")):
                if node["auth_preset"] != "none" and not node["custom_headers"]:
                    nodes_needing_key.append(final_name)

            await db.save_source(
                {
                    "id": source_id,
                    "name": final_name,
                    "interface_type": node["interface_type"],
                    "auth_preset": node["auth_preset"],
                    "api_base_url": node["api_base_url"],
                    "api_key_encrypted": api_key_encrypted,
                    "custom_headers": json.dumps(node["custom_headers"], ensure_ascii=False),
                    "proxy": node["proxy"],
                    "is_active": 1 if node["is_active"] else 0,
                    "response_format": node["response_format"],
                    "upload_config_json": json.dumps(node["upload_config"], ensure_ascii=False),
                    "extra_config_json": json.dumps(node["extra_config"], ensure_ascii=False),
                    "allow_agent_call": 1 if node["allow_agent_call"] else 0,
                }
            )
            node_ids.append(source_id)

            existing_models_by_model_id: dict[str, dict[str, Any]] = {}
            if existing and conflict_mode == "overwrite":
                for old_model in await db.get_source_models(source_id):
                    existing_models_by_model_id[old_model["model_id"]] = old_model

            kept_model_ids: set[str] = set()
            for sort_order, model in enumerate(node["models"]):
                overrides = sanitize_capabilities_override(model.get("capabilities"))
                effective_caps = model_capabilities(node["interface_type"], model["model_id"], overrides=overrides)
                reused = existing_models_by_model_id.get(model["model_id"])
                model_config_id = reused["id"] if reused else f"mdl_{uuid4().hex}"
                kept_model_ids.add(model_config_id)
                await db.save_source_model(
                    {
                        "id": model_config_id,
                        "source_id": source_id,
                        "display_name": model["display_name"],
                        "model_id": model["model_id"],
                        "default_size": model["default_size"] or effective_caps["sizes"][0],
                        "default_quality": model["default_quality"] or effective_caps["qualities"][0],
                        "default_n": model["default_n"],
                        "sort_order": sort_order,
                        "is_active": 1 if model["is_active"] else 0,
                        "reference_image_enabled": bool(effective_caps["reference"]),
                        "capabilities_json": json.dumps(overrides, ensure_ascii=False),
                    }
                )
                imported_models += 1

            if existing and conflict_mode == "overwrite":
                for old_model in existing_models_by_model_id.values():
                    if old_model["id"] not in kept_model_ids:
                        await db.delete_source_model(old_model["id"])

    return {
        "imported_nodes": imported_nodes,
        "updated_nodes": updated_nodes,
        "skipped_nodes": skipped_nodes,
        "imported_models": imported_models,
        "nodes_needing_key": nodes_needing_key,
        "node_ids": node_ids,
        "warnings": validated["summary"]["warnings"],
    }
