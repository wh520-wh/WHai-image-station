"""Headless, Qt-free generation, editing, and statistics service shared by CLI and MCP."""

from __future__ import annotations

import asyncio
import base64
import io
import os
import shutil
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, ImageOps

from src.adapters import ADAPTER_REGISTRY, get_adapter, init_adapters
from src.adapters.errors import Diagnostic
from src.config import constants, encryption
from src.config.database import Database
from src.config.generation import generation_options, is_http_url
from src.config.providers import adapter_id, make_preset, model_capabilities
from src.config.utils import get_thumbnail_path, parse_headers, parse_json_dict, safe_int
from src.managers import image_assets
from src.managers.discovery_manager import (
    AUTH_HEADER_NAMES,
    classify_generation_error_health,
    is_placeholder_url,
)
from src.managers.history_manager import LOCAL_EDIT_PLATFORM
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask

ALLOWED_OUTPUT_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
DEFAULT_MCP_MAX_PER_CALL = 3
DEFAULT_MCP_HOURLY_LIMIT = 0  # Unlimited by default per user preference
DEFAULT_MCP_DAILY_LIMIT = 0   # Unlimited by default per user preference

ProgressCallback = Callable[[float, float, str], Awaitable[None] | None]


async def open_database(db_path: str | None = None) -> Database:
    """Open SQLite database in headless mode without Qt dependencies."""
    os.makedirs(constants.GENERATIONS_DIR, exist_ok=True)
    os.makedirs(constants.THUMBNAILS_DIR, exist_ok=True)
    db = Database(db_path or constants.DEFAULT_DB_PATH)
    await db.connect()
    if not ADAPTER_REGISTRY:
        init_adapters()
    if not await db.get_sources():
        async with db.transaction():
            for key in ("openai", "gemini", "bfl", "minimax"):
                source, models = make_preset(key, "src_" + uuid4().hex)
                await db.save_source(source)
                for model in models:
                    await db.save_source_model(model)
    return db


HEALTH_PRIORITY = {
    "healthy": 0,
    "unverified": 1,
    "endpoint_error": 2,
    "auth_failed": 3,
}


def _decrypt_source_key(source: dict[str, Any]) -> str:
    enc = source.get("api_key_encrypted")
    if not enc:
        return ""
    try:
        return (encryption.decrypt(enc) or "").strip()
    except Exception:
        return ""


def _has_auth_header(source: dict[str, Any]) -> bool:
    headers = parse_headers(source.get("custom_headers"))
    return any(k.strip().lower() in AUTH_HEADER_NAMES and str(v).strip() for k, v in headers.items())


def is_source_configured(source: dict[str, Any], api_key_override: str = "") -> bool:
    base_url = str(source.get("api_base_url") or "").strip()
    if is_placeholder_url(base_url):
        return False
    if source.get("auth_preset") == "none":
        return True
    if (api_key_override or "").strip():
        return True
    if _decrypt_source_key(source):
        return True
    return _has_auth_header(source)


def pick_recommended_model(models: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the top recommended configured model that is not known-broken."""
    for item in models:
        if item.get("configured") and item.get("health_status", "unverified") in ("healthy", "unverified"):
            return item
    return None


def _redact_text(text: str | None, secret: str) -> str:
    if not text:
        return ""
    if secret:
        return text.replace(secret, "***")
    return text


async def _emit_progress(callback: ProgressCallback | None, current: float, total: float, message: str):
    if callback is None:
        return
    result = callback(current, total, message)
    if asyncio.iscoroutine(result):
        await result


def _validate_output_path(output_path: str) -> Path | None:
    if not output_path:
        return None
    target = Path(output_path).expanduser()
    if target.suffix.lower() not in ALLOWED_OUTPUT_SUFFIXES:
        raise ValueError("输出文件路径必须以 .png、.jpg、.jpeg 或 .webp 结尾。")
    return target


def _copy_to_output_paths(gallery_paths: list[str], output_path: str) -> list[str]:
    target = _validate_output_path(output_path)
    if target is None or not gallery_paths:
        return list(gallery_paths)
    target.parent.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for idx, src_path in enumerate(gallery_paths):
        dest = target if len(gallery_paths) == 1 else target.with_name(f"{target.stem}_{idx + 1}{target.suffix}")
        shutil.copy2(src_path, dest)
        copied.append(str(dest.resolve()))
    return copied


def make_preview_thumbnail_b64(image_path: str, max_edge: int = 512) -> tuple[str, str]:
    """Build a compact base64 JPEG preview so multimodal agents can inspect generated images."""
    with Image.open(image_path) as original:
        img = ImageOps.exif_transpose(original)
        if max(img.size) > max_edge:
            img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        if img.mode != "RGB":
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, "white")
            bg.paste(rgba, mask=rgba.getchannel("A"))
            img = bg
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii"), "image/jpeg"


async def get_mcp_settings(db: Database) -> dict[str, int | bool]:
    max_per_call = max(1, safe_int(await db.get_pref("mcp_max_per_call", str(DEFAULT_MCP_MAX_PER_CALL)), DEFAULT_MCP_MAX_PER_CALL))
    hourly_limit = max(0, safe_int(await db.get_pref("mcp_hourly_limit", str(DEFAULT_MCP_HOURLY_LIMIT)), DEFAULT_MCP_HOURLY_LIMIT))
    daily_limit = max(0, safe_int(await db.get_pref("mcp_daily_limit", str(DEFAULT_MCP_DAILY_LIMIT)), DEFAULT_MCP_DAILY_LIMIT))
    include_preview = (await db.get_pref("mcp_include_preview", "true")).lower() != "false"
    return {
        "max_per_call": max_per_call,
        "hourly_limit": hourly_limit,
        "daily_limit": daily_limit,
        "include_preview": include_preview,
    }


async def list_available_models(
    db: Database,
    *,
    agent_only: bool = False,
    configured_only: bool = False,
) -> list[dict[str, Any]]:
    sources = await db.get_sources(active_only=True)
    source_map = {s["id"]: s for s in sources}
    all_models = await db.get_source_models(active_only=True)
    last_source = await db.get_pref("last_source", "")
    last_model = await db.get_pref("last_model", "")

    items: list[dict[str, Any]] = []
    for model in all_models:
        source = source_map.get(model["source_id"])
        if not source:
            continue
        if agent_only and not source.get("allow_agent_call", 1):
            continue
        configured = is_source_configured(source)
        if configured_only and not configured:
            continue
        caps = model_capabilities(
            source["interface_type"],
            model["model_id"],
            overrides=model.get("capabilities_json"),
            reference_image_enabled=model.get("reference_image_enabled"),
        )
        items.append(
            {
                "source_id": source["id"],
                "source_name": source["name"],
                "interface_type": source["interface_type"],
                "configured": configured,
                "allow_agent_call": bool(source.get("allow_agent_call", 1)),
                "health_status": source.get("health_status") or "unverified",
                "last_checked_at": source.get("last_checked_at") or "",
                "last_error": source.get("last_error") or "",
                "model_config_id": model["id"],
                "model_id": model["model_id"],
                "display_name": model["display_name"],
                "is_default": (source["id"] == last_source and model["id"] == last_model),
                "defaults": {
                    "size": model.get("default_size") or caps["sizes"][0],
                    "quality": model.get("default_quality") or caps["qualities"][0],
                    "n": int(model.get("default_n", 1)),
                },
                "capabilities": {
                    "sizes": caps["sizes"],
                    "qualities": caps["qualities"],
                    "counts": caps["counts"],
                    "custom_size": caps["custom_size"],
                    "reference": caps["reference"],
                    "reference_transport": caps.get("reference_transport", "multipart"),
                    "negative": caps["negative"],
                    "seed": caps["seed"],
                    "format": caps["format"],
                },
            }
        )
    items.sort(
        key=lambda row: (
            0 if row["configured"] else 1,
            HEALTH_PRIORITY.get(row["health_status"], 1),
            0 if row["is_default"] else 1,
            row["source_name"].lower(),
            row["display_name"].lower(),
        )
    )
    return items


async def resolve_target(
    db: Database,
    *,
    source: str = "",
    model: str = "",
    agent_only: bool = False,
    api_key_override: str = "",
) -> tuple[dict[str, Any], dict[str, Any], PlatformConfig]:
    sources = await db.get_sources(active_only=True)
    if agent_only:
        sources = [s for s in sources if s.get("allow_agent_call", 1)]
    if not sources:
        raise ValueError("没有可用的激活来源（请先在 WHai 桌面端或 `whai node import` 中配置来源并启用）。")

    all_models = await db.get_source_models(active_only=True)
    models_by_source: dict[str, list[dict[str, Any]]] = {}
    for m in all_models:
        models_by_source.setdefault(m["source_id"], []).append(m)

    chosen_source: dict[str, Any] | None = None
    chosen_model: dict[str, Any] | None = None

    if source.strip():
        needle = source.strip().lower()
        chosen_source = next(
            (s for s in sources if s["id"].lower() == needle or s["name"].strip().lower() == needle),
            None,
        )
        if not chosen_source:
            raise ValueError(f"未找到指定来源「{source}」，或该来源已停用/不允许 AI 调用。")

    if model.strip():
        needle = model.strip().lower()
        search_sources = [chosen_source] if chosen_source else sources
        for cand_source in search_sources:
            for cand_model in models_by_source.get(cand_source["id"], []):
                if (
                    cand_model["id"].lower() == needle
                    or cand_model["model_id"].strip().lower() == needle
                    or cand_model["display_name"].strip().lower() == needle
                ):
                    chosen_source = cand_source
                    chosen_model = cand_model
                    break
            if chosen_model:
                break
        if not chosen_model:
            raise ValueError(f"未找到指定模型「{model}」。请先调用 list_image_models / `whai models` 查看可用模型。")

    env_key = api_key_override or os.environ.get("WHAI_API_KEY", "").strip()
    if chosen_source is None:
        last_source_id = await db.get_pref("last_source", "")
        last_model_id = await db.get_pref("last_model", "")
        configured_sources = [
            s for s in sources if is_source_configured(s, env_key) and models_by_source.get(s["id"])
        ]
        if not configured_sources:
            raise ValueError(
                "尚未找到配置完整且有效的可用来源（请先在桌面端「来源」或 `whai setup` 中填写真实接口地址与有效 API Key，或启动本地 ComfyUI）。"
            )
        # Prefer healthy & default sources; avoid auth_failed/endpoint_error when a healthy/unverified source exists.
        configured_sources.sort(
            key=lambda s: (
                HEALTH_PRIORITY.get(str(s.get("health_status") or "unverified"), 1),
                0 if s["id"] == last_source_id else 1,
            )
        )
        chosen_source = configured_sources[0]
        if chosen_source["id"] == last_source_id and last_model_id:
            chosen_model = next((m for m in models_by_source[chosen_source["id"]] if m["id"] == last_model_id), None)

    if chosen_model is None:
        src_models = models_by_source.get(chosen_source["id"], [])
        if not src_models:
            raise ValueError(f"来源「{chosen_source['name']}」下没有启用的模型。")
        chosen_model = src_models[0]

    api_key = env_key or _decrypt_source_key(chosen_source)
    if is_placeholder_url(str(chosen_source.get("api_base_url") or "")):
        raise ValueError(f"来源「{chosen_source['name']}」的接口地址仍是示例占位地址，请先填写真实 URL。")
    if not is_source_configured(chosen_source, api_key):
        raise ValueError(
            f"来源「{chosen_source['name']}」缺少有效的 API Key（或本机密文解密为空）。"
            "请在桌面端「来源」重新保存密钥，或运行 `whai node set-key`。"
        )

    caps = model_capabilities(
        chosen_source["interface_type"],
        chosen_model["model_id"],
        overrides=chosen_model.get("capabilities_json"),
        reference_image_enabled=chosen_model.get("reference_image_enabled"),
    )
    config = PlatformConfig(
        id=adapter_id(chosen_source["interface_type"]),
        name=chosen_source["name"],
        api_base_url=chosen_source["api_base_url"],
        api_key=api_key,
        custom_headers=parse_headers(chosen_source.get("custom_headers")),
        model_name=chosen_model["model_id"],
        source_id=chosen_source["id"],
        model_config_id=chosen_model["id"],
        source_name=chosen_source["name"],
        model_display_name=chosen_model["display_name"],
        auth_preset=chosen_source.get("auth_preset", "openai"),
        interface_type=chosen_source["interface_type"],
        response_format=chosen_source.get("response_format") or "auto",
        proxy=chosen_source.get("proxy"),
        is_active=True,
        capabilities=caps,
        upload_config=parse_json_dict(chosen_source.get("upload_config_json")),
        extra_config=parse_json_dict(chosen_source.get("extra_config_json")),
        allow_agent_call=bool(chosen_source.get("allow_agent_call", 1)),
    )
    return chosen_source, chosen_model, config


async def _enforce_optional_limits(db: Database, *, n: int, origin: str, max_n: int | None):
    if max_n is not None and n > max_n:
        raise ValueError(f"单次生成数量不能超过 {max_n} 张（当前请求 {n} 张）。如需更多请分批调用或在设置中调整。")
    if not origin.startswith("mcp"):
        return
    settings = await get_mcp_settings(db)
    hourly_limit = int(settings["hourly_limit"])
    daily_limit = int(settings["daily_limit"])
    if hourly_limit > 0:
        since = (datetime.now() - timedelta(hours=1)).isoformat()
        stats = await db.get_generation_stats(since_iso=since)
        used = int(stats["by_origin"].get("mcp", {}).get("images", 0))
        if used + n > hourly_limit:
            raise ValueError(f"已触发每小时 MCP 生图上限（{used}/{hourly_limit} 张），可在桌面端「AI 接入」中调整。")
    if daily_limit > 0:
        since = datetime.now().strftime("%Y-%m-%dT00:00:00")
        stats = await db.get_generation_stats(since_iso=since)
        used = int(stats["by_origin"].get("mcp", {}).get("images", 0))
        if used + n > daily_limit:
            raise ValueError(f"已触发每日 MCP 生图上限（{used}/{daily_limit} 张），可在桌面端「AI 接入」中调整。")


async def generate_image(
    db: Database,
    *,
    prompt: str,
    source: str = "",
    model: str = "",
    size: str = "",
    quality: str = "",
    n: int = 1,
    seed: int | None = None,
    negative_prompt: str = "",
    reference_image: str = "",
    reference_images: list[str] | None = None,
    mask_image: str = "",
    output_format: str = "png",
    transparent: bool = False,
    extra_body: dict[str, Any] | None = None,
    output_path: str = "",
    origin: str = "cli",
    agent_only: bool = False,
    max_n: int | None = None,
    api_key_override: str = "",
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Execute one image generation end-to-end, persist history with origin, and optionally copy output."""
    text = (prompt or "").strip()
    if not text:
        raise ValueError("提示词（prompt）不能为空。")
    _validate_output_path(output_path)

    await _enforce_optional_limits(db, n=n, origin=origin, max_n=max_n)
    await _emit_progress(progress_callback, 1.0, 5.0, "预检来源与模型配置")
    chosen_source, chosen_model, config = await resolve_target(
        db,
        source=source,
        model=model,
        agent_only=agent_only,
        api_key_override=api_key_override,
    )
    caps = config.capabilities
    saved_size = chosen_model.get("default_size") or ""
    if saved_size and saved_size not in caps["sizes"] and not caps.get("custom_size"):
        saved_size = ""
    saved_quality = chosen_model.get("default_quality") or ""
    if saved_quality and saved_quality not in caps["qualities"]:
        saved_quality = ""
    merged_refs: list[str] = []
    for item in (*(reference_images or []), reference_image):
        cleaned = str(item or "").strip()
        if cleaned and cleaned not in merged_refs:
            merged_refs.append(cleaned)
    draft = {
        "prompt": text,
        "negative_prompt": negative_prompt,
        "size": size or saved_size or caps["sizes"][0],
        "quality": quality or saved_quality or caps["qualities"][0],
        "n": n,
        "seed": seed,
        "reference": merged_refs[0] if merged_refs else "",
        "references": merged_refs,
        "mask": mask_image,
        "output_format": output_format,
        "transparent": transparent,
        "extra_body": extra_body or {},
    }
    validated = generation_options(
        chosen_source["interface_type"],
        chosen_model["model_id"],
        draft,
        capabilities=caps,
        strict_reference=True,
    )

    retained_refs: list[str] = []
    for ref_item in validated["reference_image_paths"]:
        if not is_http_url(ref_item):
            retained_refs.append(await asyncio.to_thread(image_assets.retain_reference, ref_item))
        else:
            retained_refs.append(ref_item)
    ref_path = retained_refs[0] if retained_refs else None

    mask_path = validated["mask_image_path"]
    if mask_path and not is_http_url(mask_path):
        mask_path = await asyncio.to_thread(image_assets.retain_reference, mask_path)

    task = GenerationTask(
        platform_id=config.id,
        source_id=chosen_source["id"],
        model_config_id=chosen_model["id"],
        prompt=text,
        negative_prompt=validated["negative_prompt"],
        params=validated["params"],
        reference_image_path=ref_path,
        reference_image_paths=retained_refs,
        mask_image_path=mask_path,
        origin=origin,
        status="GENERATING",
        started_at=datetime.now(),
        _progress_callback=progress_callback,
    )

    if not ADAPTER_REGISTRY:
        init_adapters()
    adapter = get_adapter(task.platform_id)
    if not adapter:
        raise ValueError(f"未找到平台适配器: {task.platform_id}")

    ref_meta_params: dict[str, Any] = {}
    if ref_path:
        ref_meta_params["reference_image_path"] = ref_path
    if len(retained_refs) > 1:
        ref_meta_params["reference_image_paths"] = retained_refs
    if mask_path:
        ref_meta_params["mask_image_path"] = mask_path

    # Persist in-progress record so desktop & status queries can observe it immediately.
    await db.save_generation_history(
        {
            "task_id": str(task.id),
            "platform_id": task.platform_id,
            "source_id": task.source_id,
            "model_config_id": task.model_config_id,
            "prompt": task.prompt,
            "negative_prompt": task.negative_prompt,
            "params": {**task.params, **ref_meta_params},
            "status": "GENERATING",
            "origin": origin,
            "created_at": task.created_at.isoformat(),
        }
    )

    await _emit_progress(progress_callback, 2.0, 5.0, f"正在调用 {config.source_name} / {config.model_display_name}")
    started = time.perf_counter()
    try:
        result = await adapter.generate(task, config)
    except asyncio.CancelledError:
        task.completed_at = datetime.now()
        task.status = "CANCELLED"
        task.error = "任务已被调用方取消。"
        try:
            await asyncio.shield(
                db.save_generation_history(
                    {
                        "task_id": str(task.id),
                        "platform_id": task.platform_id,
                        "source_id": task.source_id,
                        "model_config_id": task.model_config_id,
                        "prompt": task.prompt,
                        "negative_prompt": task.negative_prompt,
                        "params": {**task.params, **ref_meta_params},
                        "status": "CANCELLED",
                        "error": task.error,
                        "origin": origin,
                        "created_at": task.created_at.isoformat(),
                        "completed_at": task.completed_at.isoformat(),
                    }
                )
            )
        except Exception:
            pass
        raise
    duration_ms = int((time.perf_counter() - started) * 1000)
    task.completed_at = datetime.now()

    raw_diag = (result.raw_response or {}).get("diagnostic")
    if isinstance(raw_diag, Diagnostic):
        diagnostic_dict = raw_diag.to_dict()
        request_url = next((f.value for f in raw_diag.fields if f.name == "URL"), None)
        request_payload = {
            f.name.removeprefix("payload."): f.value for f in raw_diag.fields if f.name.startswith("payload.")
        }
        response_summary = f"[{raw_diag.category.value}] {_redact_text(raw_diag.original, config.api_key)[:200]}"
    else:
        diagnostic_dict = raw_diag if isinstance(raw_diag, dict) else {}
        request_url = diagnostic_dict.get("request_url")
        request_payload = diagnostic_dict.get("payload", {})
        response_summary = diagnostic_dict.get("response_summary")

    error_msg = _redact_text(result.error, config.api_key) if not result.success else None
    gallery_paths = list(result.image_paths or []) if result.success else []
    task.status = "COMPLETED" if result.success else "FAILED"
    task.result_paths = gallery_paths
    task.error = error_msg

    # Passive health self-learning: mark healthy on success, or auth_failed/endpoint_error on hard failures.
    if result.success:
        await db.update_source_health(chosen_source["id"], "healthy", "")
    else:
        classified = classify_generation_error_health(error_msg, raw_diag)
        if classified is not None:
            await db.update_source_health(chosen_source["id"], classified[0], classified[1])

    saved_params = {**task.params, **ref_meta_params}
    await db.save_generation_history(
        {
            "task_id": str(task.id),
            "platform_id": task.platform_id,
            "source_id": task.source_id,
            "model_config_id": task.model_config_id,
            "prompt": task.prompt,
            "negative_prompt": task.negative_prompt,
            "params": saved_params,
            "image_path": gallery_paths[0] if gallery_paths else None,
            "thumbnail_path": get_thumbnail_path(gallery_paths[0]) if gallery_paths else None,
            "result_paths_json": gallery_paths,
            "status": task.status,
            "error": error_msg,
            "request_url": request_url,
            "request_payload": request_payload,
            "response_summary": response_summary,
            "diagnostic": diagnostic_dict,
            "origin": origin,
            "created_at": task.created_at.isoformat(),
            "completed_at": task.completed_at.isoformat(),
        }
    )

    output_paths = list(gallery_paths)
    copy_warning = None
    if result.success and output_path:
        await _emit_progress(progress_callback, 4.5, 5.0, "保存图片到目标路径")
        try:
            output_paths = await asyncio.to_thread(_copy_to_output_paths, gallery_paths, output_path)
        except OSError as exc:
            copy_warning = f"图片已生成并保存到作品库，但复制到目标路径失败：{exc}"

    await _emit_progress(progress_callback, 5.0, 5.0, "已完成" if result.success else "生成失败")
    return {
        "success": result.success and copy_warning is None,
        "task_id": str(task.id),
        "origin": origin,
        "source_id": chosen_source["id"],
        "source_name": chosen_source["name"],
        "interface_type": chosen_source["interface_type"],
        "model_config_id": chosen_model["id"],
        "model_id": chosen_model["model_id"],
        "model_display_name": chosen_model["display_name"],
        "size": task.params.get("size"),
        "quality": task.params.get("quality"),
        "count": len(gallery_paths),
        "reference_count": len(retained_refs),
        "has_mask": bool(mask_path),
        "gallery_paths": gallery_paths,
        "output_paths": output_paths,
        "duration_ms": duration_ms,
        "error": copy_warning or error_msg,
        "diagnostic": diagnostic_dict,
    }


async def edit_local_image(
    db: Database,
    *,
    input_path: str,
    operation: str,
    output_format: str = "PNG",
    edge: int = 2048,
    quality: int = 85,
    crop: list[float] | None = None,
    rotation: int = 90,
    output_path: str = "",
    origin: str = "cli",
) -> dict[str, Any]:
    """Run offline local image processing, record it in the shared gallery, and optionally copy to output_path."""
    _validate_output_path(output_path)
    task_id = str(uuid4())
    fmt = image_assets.validate_edit_options(operation, output_format, edge, quality, crop, rotation)
    gallery_target = image_assets.edit_output_path(task_id, fmt)
    info = await asyncio.to_thread(
        image_assets.process_image,
        input_path,
        operation,
        fmt,
        edge,
        quality,
        crop,
        rotation,
        gallery_target,
    )
    now_iso = datetime.now().isoformat()
    await db.save_generation_history(
        {
            "task_id": task_id,
            "platform_id": LOCAL_EDIT_PLATFORM,
            "prompt": f"本地图片处理：{operation} ({Path(input_path).name})",
            "params": {
                "operation": operation,
                "output_format": fmt,
                "edge": edge,
                "quality": quality,
                "crop": crop,
                "rotation": rotation,
                "source_file": str(Path(input_path).resolve()),
            },
            "image_path": info["path"],
            "thumbnail_path": get_thumbnail_path(info["path"]),
            "result_paths_json": [info["path"]],
            "status": "COMPLETED",
            "origin": origin,
            "created_at": now_iso,
            "completed_at": now_iso,
        }
    )
    final_path = info["path"]
    if output_path:
        copied = await asyncio.to_thread(_copy_to_output_paths, [info["path"]], output_path)
        final_path = copied[0]
    return {
        "success": True,
        "task_id": task_id,
        "origin": origin,
        "operation": operation,
        "format": info["format"],
        "width": info["width"],
        "height": info["height"],
        "bytes": info["bytes"],
        "size_text": info["sizeText"],
        "saved_percent": info["savedPercent"],
        "gallery_path": info["path"],
        "output_path": final_path,
    }
