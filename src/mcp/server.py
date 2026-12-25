"""Native zero-dependency async JSON-RPC 2.0 MCP stdio server for WHai Image Station."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from src.config import constants
from src.managers.generation_service import (
    edit_local_image,
    generate_image,
    get_mcp_settings,
    list_available_models,
    make_preview_thumbnail_b64,
    open_database,
    pick_recommended_model,
)

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]
DEFAULT_PROGRESS_HEARTBEAT_SECONDS = 3.0

SERVER_INSTRUCTIONS = (
    "WHai Image Station is the user's local unified image generation and processing hub "
    "(sharing sources, keys, history, and gallery with the desktop app). "
    "Before generating images, tell the user you are using WHai Image Station and which source/model you picked. "
    "Call list_image_models first when unsure which models are healthy or what capabilities are supported. "
    "Prefer the `recommended` model or models with `health_status == 'healthy'`. "
    "Do NOT blindly retry sources marked `auth_failed` or `endpoint_error` unless the user explicitly asks; "
    "if no healthy or unverified source is available, stop and ask the user to update the API key or endpoint. "
    "After finishing, explicitly report how many images were generated, the model/size used, and the saved local file path(s)."
)

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "list_image_models",
        "description": (
            "List active image generation sources/models available to AI agents, including whether each source is configured, "
            "protocol type (OpenAI Images, New-API Chat Image, Gemini, FLUX, MiniMax, local ComfyUI), default size/quality, "
            "and capabilities (reference image editing, transparent background, negative prompt, seed)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "configured_only": {
                    "type": "boolean",
                    "description": "When true, only return models whose source already has a valid API key or requires no key (e.g. local ComfyUI).",
                    "default": False,
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "generate_image",
        "description": (
            "Generate one or more images (text-to-image or reference-image editing) using a configured source/model in WHai Image Station. "
            "All generated images are automatically saved to the desktop gallery with origin tracking and optionally copied to output_path. "
            "By default returns structured JSON metadata plus a compact visual preview thumbnail so you can inspect quality."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Detailed image generation or editing prompt."},
                "source": {"type": "string", "description": "Optional source ID or name. Omit to use default configured source."},
                "model": {"type": "string", "description": "Optional model ID, config ID, or display name. Omit to use default model."},
                "size": {"type": "string", "description": "Size or aspect ratio (e.g. '1024x1024', '1536x1024', '16:9')."},
                "quality": {"type": "string", "description": "Quality or resolution (e.g. 'auto', 'high', '1K', '2K', '4K')."},
                "n": {"type": "integer", "minimum": 1, "description": "Number of images to generate in this call (default 1, capped by mcp_max_per_call, default 3)."},
                "seed": {"type": "integer", "description": "Optional integer random seed for models that support seeds."},
                "negative_prompt": {"type": "string", "description": "Optional negative prompt for models that support it."},
                "reference_image": {"type": "string", "description": "Optional single local image path or HTTP(S) URL for reference/img2img editing (alias for reference_images[0])."},
                "reference_images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 8,
                    "description": "Optional list of up to 8 local image paths or HTTP(S) URLs for multi-image fusion / subject+style reference editing.",
                },
                "mask_image": {
                    "type": "string",
                    "description": "Optional local PNG/image path or HTTP(S) URL specifying the inpainting mask (transparent pixels mark regions to edit; requires at least one reference image).",
                },
                "output_format": {"type": "string", "enum": ["png", "jpeg", "webp"], "default": "png"},
                "transparent": {"type": "boolean", "default": False, "description": "Request transparent background (PNG/WebP on supported models)."},
                "extra_body": {"type": "object", "description": "Optional extra JSON fields passed through to relay/provider APIs."},
                "output_path": {"type": "string", "description": "Optional destination file path (.png/.jpg/.webp) to copy the generated image(s) directly into a project."},
                "include_preview": {"type": "boolean", "description": "Whether to attach compact JPEG preview thumbnail(s) for visual self-check (default follows settings, true)."},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "edit_local_image",
        "description": (
            "Run zero-cost offline local image processing (convert format, resize, compress, crop, or rotate) "
            "using WHai Image Station's local Pillow pipeline and record the result in the shared gallery."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "Local path to an existing PNG, JPEG, or WebP image."},
                "operation": {"type": "string", "enum": ["convert", "resize", "compress", "crop", "rotate"], "default": "convert"},
                "output_format": {"type": "string", "enum": ["PNG", "JPEG", "WEBP"], "default": "PNG"},
                "edge": {"type": "integer", "minimum": 64, "maximum": 8192, "default": 2048, "description": "Target max edge in pixels for resize."},
                "quality": {"type": "integer", "minimum": 1, "maximum": 100, "default": 85},
                "crop": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 4,
                    "maxItems": 4,
                    "description": "Normalized crop box [left, top, right, bottom] in 0..1 for crop operation.",
                },
                "rotation": {"type": "integer", "enum": [90, 180, 270], "default": 90, "description": "Clockwise rotation degrees for rotate operation."},
                "output_path": {"type": "string", "description": "Optional destination path to also copy the processed image."},
            },
            "required": ["input_path", "operation"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_gallery",
        "description": (
            "Search the shared WHai Image Station gallery/history by keyword, status, or origin (desktop/cli/mcp) "
            "to reuse past images, inspect parameters, or iterate on existing assets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": "", "description": "Keyword matching prompt, category, or tags."},
                "status": {"type": "string", "enum": ["", "COMPLETED", "FAILED", "GENERATING"], "default": ""},
                "origin": {"type": "string", "enum": ["", "desktop", "cli", "mcp"], "default": ""},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_prompt_templates",
        "description": "List saved prompt/style templates from WHai Image Station so agents can reuse consistent visual styles.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "default": "", "description": "Optional template category filter."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_generation_stats",
        "description": (
            "Get generation history statistics (total tasks/images, today's count, breakdown by desktop/cli/mcp and source) "
            "or inspect a specific task record by task_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "default": "", "description": "Optional task_id to inspect a specific generation record."},
            },
            "additionalProperties": False,
        },
    },
]

SendNotificationFn = Callable[[dict[str, Any]], Awaitable[None]]


def _setup_mcp_logging():
    log_dir = Path(constants.DEFAULT_DB_PATH).parent / "logs"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_dir / "mcp.log", encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _opt_int(arguments: dict[str, Any], key: str, default: int) -> int:
    val = arguments.get(key)
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, (int, str)):
        raise ValueError(f"参数 {key} 必须为整数。")
    try:
        return int(val)
    except ValueError as exc:
        raise ValueError(f"参数 {key} 必须为整数。") from exc


def _opt_optional_int(arguments: dict[str, Any], key: str) -> int | None:
    val = arguments.get(key)
    if val is None or val == "":
        return None
    if isinstance(val, bool) or not isinstance(val, (int, str)):
        raise ValueError(f"参数 {key} 必须为整数。")
    try:
        return int(val)
    except ValueError as exc:
        raise ValueError(f"参数 {key} 必须为整数。") from exc


class McpStdioServer:
    """Protocol-compliant MCP JSON-RPC 2.0 request handler over stdio."""

    def __init__(
        self,
        *,
        db_path: str | None = None,
        client_label: str = "",
        send_notification: SendNotificationFn | None = None,
        heartbeat_interval: float = DEFAULT_PROGRESS_HEARTBEAT_SECONDS,
    ):
        self.db_path = db_path
        self.client_label = client_label.strip()
        self.negotiated_version = LATEST_PROTOCOL_VERSION
        self._send_notification = send_notification
        self._heartbeat_interval = max(0.05, float(heartbeat_interval))
        self._active_requests: dict[tuple[str, str], asyncio.Task[Any]] = {}
        self._cancelled_requests: set[tuple[str, str]] = set()

    @staticmethod
    def _request_key(req_id: Any) -> tuple[str, str]:
        return (type(req_id).__name__, str(req_id))

    def register_inflight(self, req_id: Any, task: asyncio.Task[Any]) -> None:
        if req_id is None:
            return
        key = self._request_key(req_id)
        if key in self._cancelled_requests:
            task.cancel()
            return
        self._active_requests[key] = task

    def finish_inflight(self, req_id: Any) -> None:
        if req_id is None:
            return
        key = self._request_key(req_id)
        self._active_requests.pop(key, None)
        self._cancelled_requests.discard(key)

    def is_cancelled(self, req_id: Any) -> bool:
        if req_id is None:
            return False
        return self._request_key(req_id) in self._cancelled_requests

    def cancel_request(self, req_id: Any, reason: str = "") -> bool:
        if req_id is None:
            return False
        key = self._request_key(req_id)
        self._cancelled_requests.add(key)
        task = self._active_requests.get(key)
        if task is not None and not task.done():
            logging.getLogger(__name__).info("Cancelling MCP request %r (%s)", req_id, reason or "client requested")
            task.cancel()
            return True
        return False

    @property
    def origin_tag(self) -> str:
        if self.client_label:
            safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in self.client_label.lower())[:40]
            return f"mcp:{safe}" if safe else "mcp"
        return "mcp"

    async def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Handle a single JSON-RPC 2.0 message and return a response dict (or None for notifications)."""
        if not isinstance(message, dict):
            return self._error_response(None, -32600, "Invalid Request")

        msg_id = message.get("id")
        method = message.get("method")
        raw_params = message.get("params")
        if raw_params is None:
            params: dict[str, Any] = {}
        elif isinstance(raw_params, dict):
            params = raw_params
        else:
            if msg_id is None:
                return None
            return self._error_response(msg_id, -32602, "Invalid params: expected JSON object")

        # Notifications have no `id` and expect no reply.
        if msg_id is None:
            if method == "notifications/cancelled":
                req_id = params.get("requestId")
                reason = str(params.get("reason") or "")
                self.cancel_request(req_id, reason=reason)
                return None
            if method == "notifications/initialized":
                return None
            return None

        if not isinstance(method, str):
            return self._error_response(msg_id, -32600, "Missing method")

        try:
            if method == "initialize":
                return self._ok_response(msg_id, self._handle_initialize(params))
            if method == "ping":
                return self._ok_response(msg_id, {})
            if method == "tools/list":
                return self._ok_response(msg_id, {"tools": TOOLS_SPEC})
            if method == "tools/call":
                result = await self._handle_tools_call(params)
                if self.is_cancelled(msg_id):
                    return None
                return self._ok_response(msg_id, result)
            if method == "resources/list":
                return self._ok_response(msg_id, {"resources": []})
            if method == "prompts/list":
                return self._ok_response(msg_id, {"prompts": []})
            return self._error_response(msg_id, -32601, f"Method not found: {method}")
        except asyncio.CancelledError:
            # Per MCP spec, cancelled requests MUST NOT produce a response.
            return None
        except Exception as exc:
            logging.getLogger(__name__).exception("Unhandled MCP error for method %s", method)
            return self._error_response(msg_id, -32603, str(exc) or exc.__class__.__name__)

    def _handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = str(params.get("protocolVersion") or "")
        if requested in SUPPORTED_PROTOCOL_VERSIONS:
            self.negotiated_version = requested
        else:
            self.negotiated_version = LATEST_PROTOCOL_VERSION
        client_info = params.get("clientInfo")
        if not self.client_label and isinstance(client_info, dict) and client_info.get("name"):
            self.client_label = str(client_info["name"]).strip()
        return {
            "protocolVersion": self.negotiated_version,
            "capabilities": {
                "tools": {"listChanged": False},
            },
            "serverInfo": {
                "name": "whai-image-station",
                "version": constants.APP_VERSION,
            },
            "instructions": SERVER_INSTRUCTIONS,
        }

    async def _handle_tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(params.get("name") or "").strip()
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return self._tool_error("Tool arguments must be a JSON object.")
        raw_meta = params.get("_meta")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        progress_token = meta.get("progressToken")
        progress_state = {"current": 0.0, "total": 5.0, "last_sent": time.monotonic(), "started": time.monotonic(), "message": "准备中"}

        async def _send_progress(current: float, total: float, text: str):
            if progress_token is None or self._send_notification is None:
                return
            next_val = max(progress_state["current"], float(current))
            progress_state["current"] = next_val
            progress_state["total"] = float(total)
            progress_state["last_sent"] = time.monotonic()
            if text:
                progress_state["message"] = text
            await self._send_notification(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/progress",
                    "params": {
                        "progressToken": progress_token,
                        "progress": round(next_val, 3),
                        "total": float(total),
                        "message": text,
                    },
                }
            )

        async def _heartbeat_loop():
            while True:
                await asyncio.sleep(self._heartbeat_interval)
                now = time.monotonic()
                if now - progress_state["last_sent"] < self._heartbeat_interval * 0.85:
                    continue
                elapsed = int(now - progress_state["started"])
                next_p = min(progress_state["total"] - 0.1, progress_state["current"] + 0.05)
                msg = f"{progress_state['message']}（已耗时 {elapsed}s）"
                await _send_progress(next_p, progress_state["total"], msg)

        db = await open_database(self.db_path)
        try:
            if tool_name == "list_image_models":
                models = await list_available_models(
                    db,
                    agent_only=True,
                    configured_only=bool(arguments.get("configured_only", False)),
                )
                settings = await get_mcp_settings(db)
                recommended = pick_recommended_model(models)
                payload: dict[str, Any] = {
                    "success": True,
                    "count": len(models),
                    "mcp_max_per_call": settings["max_per_call"],
                    "recommended": (
                        {
                            "source_id": recommended["source_id"],
                            "source_name": recommended["source_name"],
                            "model_config_id": recommended["model_config_id"],
                            "model_id": recommended["model_id"],
                            "display_name": recommended["display_name"],
                            "health_status": recommended["health_status"],
                        }
                        if recommended
                        else None
                    ),
                    "models": models,
                }
                if not recommended:
                    payload["warning"] = (
                        "当前没有健康或待验证的可用生图节点（所有节点可能未配密钥或已标记 auth_failed/endpoint_error）。"
                        "请不要盲目重试失效节点，先提示用户在 WHai 桌面端或运行 `whai node test` / `whai setup` 检查密钥。"
                    )
                return self._tool_json(payload)

            if tool_name == "generate_image":
                settings = await get_mcp_settings(db)
                n_val = _opt_int(arguments, "n", 1)
                seed_val = _opt_optional_int(arguments, "seed")
                raw_refs = arguments.get("reference_images")
                ref_list: list[str] | None = None
                if raw_refs is not None:
                    if not isinstance(raw_refs, list) or not all(isinstance(x, str) for x in raw_refs):
                        return self._tool_error("参数 reference_images 必须为字符串路径/URL 数组。")
                    ref_list = [x.strip() for x in raw_refs if x.strip()]
                heartbeat_task: asyncio.Task[None] | None = None
                if progress_token is not None and self._send_notification is not None:
                    heartbeat_task = asyncio.create_task(_heartbeat_loop())
                try:
                    result = await generate_image(
                        db,
                        prompt=str(arguments.get("prompt") or ""),
                        source=str(arguments.get("source") or ""),
                        model=str(arguments.get("model") or ""),
                        size=str(arguments.get("size") or ""),
                        quality=str(arguments.get("quality") or ""),
                        n=n_val,
                        seed=seed_val,
                        negative_prompt=str(arguments.get("negative_prompt") or ""),
                        reference_image=str(arguments.get("reference_image") or ""),
                        reference_images=ref_list,
                        mask_image=str(arguments.get("mask_image") or ""),
                        output_format=str(arguments.get("output_format") or "png"),
                        transparent=bool(arguments.get("transparent", False)),
                        extra_body=arguments.get("extra_body") if isinstance(arguments.get("extra_body"), dict) else None,
                        output_path=str(arguments.get("output_path") or ""),
                        origin=self.origin_tag,
                        agent_only=True,
                        max_n=int(settings["max_per_call"]),
                        progress_callback=_send_progress,
                    )
                finally:
                    if heartbeat_task is not None:
                        heartbeat_task.cancel()
                        try:
                            await heartbeat_task
                        except asyncio.CancelledError:
                            pass
                stats = await db.get_generation_stats()
                result["stats_snapshot"] = {
                    "today_images": stats["today_images"],
                    "total_images": stats["total_images"],
                    "mcp_total_images": stats["by_origin"].get("mcp", {}).get("images", 0),
                }
                if not result["success"]:
                    return self._tool_json(result, is_error=True)

                content: list[dict[str, Any]] = [
                    {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
                ]
                include_preview = (
                    bool(arguments["include_preview"])
                    if "include_preview" in arguments and arguments["include_preview"] is not None
                    else bool(settings["include_preview"])
                )
                if include_preview:
                    for path in result["gallery_paths"][:3]:
                        try:
                            b64, mime = await asyncio.to_thread(make_preview_thumbnail_b64, path)
                            content.append({"type": "image", "data": b64, "mimeType": mime})
                        except Exception:
                            pass
                return {"content": content, "isError": False}

            if tool_name == "edit_local_image":
                crop_arg = arguments.get("crop")
                crop_list = [float(v) for v in crop_arg] if isinstance(crop_arg, list) else None
                result = await edit_local_image(
                    db,
                    input_path=str(arguments.get("input_path") or ""),
                    operation=str(arguments.get("operation") or "convert"),
                    output_format=str(arguments.get("output_format") or "PNG"),
                    edge=_opt_int(arguments, "edge", 2048),
                    quality=_opt_int(arguments, "quality", 85),
                    crop=crop_list,
                    rotation=_opt_int(arguments, "rotation", 90),
                    output_path=str(arguments.get("output_path") or ""),
                    origin=self.origin_tag,
                )
                return self._tool_json(result)

            if tool_name == "search_gallery":
                rows, total = await db.search_history(
                    query=str(arguments.get("query") or ""),
                    status=str(arguments.get("status") or ""),
                    limit=_opt_int(arguments, "limit", 20),
                    offset=_opt_int(arguments, "offset", 0),
                    origin=str(arguments.get("origin") or ""),
                )
                compact = [
                    {
                        "task_id": r["task_id"],
                        "origin": r.get("origin", "desktop"),
                        "status": r["status"],
                        "prompt": r["prompt"],
                        "source_id": r.get("source_id"),
                        "model_config_id": r.get("model_config_id"),
                        "image_path": r.get("image_path"),
                        "result_paths": r.get("result_paths", []),
                        "created_at": r.get("created_at"),
                        "error": r.get("error"),
                    }
                    for r in rows
                ]
                return self._tool_json({"success": True, "total": total, "count": len(compact), "items": compact})

            if tool_name == "list_prompt_templates":
                category = str(arguments.get("category") or "").strip() or None
                templates = await db.get_prompt_templates(category=category)
                return self._tool_json({"success": True, "count": len(templates), "templates": templates})

            if tool_name == "get_generation_stats":
                task_id = str(arguments.get("task_id") or "").strip()
                if task_id:
                    record = await db.get_history_by_task_id(task_id)
                    if not record:
                        return self._tool_error(f"未找到任务记录: {task_id}")
                    return self._tool_json({"success": True, "task": record})
                stats = await db.get_generation_stats()
                settings = await get_mcp_settings(db)
                return self._tool_json({"success": True, "stats": stats, "mcp_settings": settings})

            return self._tool_error(f"Unknown tool: {tool_name}")
        except Exception as exc:
            return self._tool_error(str(exc) or exc.__class__.__name__)
        finally:
            await db.close()

    @staticmethod
    def _ok_response(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error_response(msg_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    @staticmethod
    def _tool_json(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
        return {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
            "isError": is_error,
        }

    @staticmethod
    def _tool_error(message: str) -> dict[str, Any]:
        return {
            "content": [{"type": "text", "text": json.dumps({"success": False, "error": message}, ensure_ascii=False)}],
            "isError": True,
        }


async def run_stdio_server(*, db_path: str | None = None, client_label: str = "") -> None:
    """Run the MCP server over binary UTF-8 stdin/stdout without ever polluting stdout."""
    _setup_mcp_logging()
    os.environ.setdefault("PYTHONUTF8", "1")
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    write_lock = asyncio.Lock()

    async def write_json(payload: dict[str, Any]):
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        async with write_lock:
            stdout_buf.write(line)
            stdout_buf.flush()

    server = McpStdioServer(db_path=db_path, client_label=client_label, send_notification=write_json)
    in_flight: set[asyncio.Task[None]] = set()

    async def _dispatch(msg: dict[str, Any]):
        req_id = msg.get("id") if isinstance(msg, dict) else None
        try:
            response = await server.handle_message(msg)
            if response is not None and not server.is_cancelled(req_id):
                await write_json(response)
        except asyncio.CancelledError:
            pass
        finally:
            server.finish_inflight(req_id)

    try:
        while True:
            raw_line = await asyncio.to_thread(stdin_buf.readline)
            if not raw_line:
                break
            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                message = json.loads(text)
            except json.JSONDecodeError as exc:
                await write_json(server._error_response(None, -32700, f"Parse error: {exc}"))
                continue
            # Handle initialize and notifications/cancelled synchronously so state & cancellation apply immediately.
            if isinstance(message, dict) and (
                message.get("method") == "initialize"
                or (message.get("id") is None and message.get("method") == "notifications/cancelled")
            ):
                await _dispatch(message)
            else:
                req_id = message.get("id") if isinstance(message, dict) else None
                task = asyncio.create_task(_dispatch(message))
                if req_id is not None:
                    server.register_inflight(req_id, task)
                in_flight.add(task)
                task.add_done_callback(in_flight.discard)
    finally:
        for task in list(in_flight):
            task.cancel()
        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)
        from src.adapters import get_all_adapters

        for adapter in get_all_adapters():
            await adapter.close()
