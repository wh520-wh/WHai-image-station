"""Official source presets, New-API/One-API/ComfyUI templates, and model capabilities."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from src.config.utils import parse_json_dict

REFERENCE_TRANSPORTS = ("multipart", "base64_json", "data_uri", "url_only")

INTERFACE_LABELS = {
    "openai_images": "OpenAI / 兼容图像 API",
    "openai_chat_image": "OpenAI 对话生图 · Chat Completions (New-API / One-API)",
    "gemini": "Google Gemini · Interactions",
    "gemini_generate_content": "Google Gemini · generateContent (New-API / 反代)",
    "bfl": "Black Forest Labs · FLUX",
    "minimax": "MiniMax 图像 API",
    "comfyui": "本地 ComfyUI 工作流",
    "custom": "自定义完整地址 · OpenAI 请求格式",
}

PROVIDER_PRESETS = {
    "openai": {
        "name": "OpenAI",
        "interface_type": "openai_images",
        "auth_preset": "openai",
        "api_base_url": "https://api.openai.com/v1",
        "response_format": "openai",
        "docs_url": "https://developers.openai.com/api/docs/guides/image-generation",
        "description": "GPT Image · 图像生成、参考图编辑与透明背景",
        "models": [
            ("GPT Image 2.5 Flare · 快速", "gpt-image-2.5-flare"),
            ("GPT Image 2.5 Sunburst · 精细", "gpt-image-2.5-sunburst"),
            ("GPT Image 2", "gpt-image-2"),
            ("GPT Image 1 Mini · 轻量", "gpt-image-1-mini"),
        ],
    },
    "gemini": {
        "name": "Google Gemini",
        "interface_type": "gemini",
        "auth_preset": "gemini",
        "api_base_url": "https://generativelanguage.googleapis.com/v1beta",
        "response_format": "auto",
        "docs_url": "https://ai.google.dev/gemini-api/docs/image-generation",
        "description": "Nano Banana · 图像生成、参考图编辑与多种画幅",
        "models": [
            ("Nano Banana 2.1", "gemini-nano-banana-2.1"),
            ("Nano Banana Pro", "gemini-3-pro-image"),
            ("Nano Banana 2 Lite", "gemini-3.1-flash-lite-image"),
        ],
    },
    "bfl": {
        "name": "Black Forest Labs",
        "interface_type": "bfl",
        "auth_preset": "bfl",
        "api_base_url": "https://api.bfl.ai/v1",
        "response_format": "auto",
        "docs_url": "https://docs.bfl.ai/quick_start/generating_images",
        "description": "FLUX.2 · 摄影与设计，自动等待异步生成结果",
        "models": [
            ("FLUX.2 Pro", "flux-2-pro"),
            ("FLUX.2 Max", "flux-2-max"),
            ("FLUX.2 Klein 4B", "flux-2-klein-4b"),
        ],
    },
    "minimax": {
        "name": "MiniMax",
        "interface_type": "minimax",
        "auth_preset": "openai",
        "api_base_url": "https://api.minimax.io/v1",
        "response_format": "minimax",
        "docs_url": "https://platform.minimax.io/docs/api-reference/image-generation-t2i",
        "description": "Image-01 · 图像生成与人物参考图",
        "models": [("MiniMax Image-01", "image-01")],
    },
    "new_api_images": {
        "name": "New-API / One-API · 图像接口",
        "interface_type": "openai_images",
        "auth_preset": "openai",
        "api_base_url": "https://your-relay.example.com/v1",
        "response_format": "auto",
        "docs_url": "https://docs.newapi.pro/",
        "description": "通过 /v1/images/generations 与 /v1/images/edits 调用中转站图像模型，支持自动发现与能力配置",
        "models": [
            ("GPT Image 1 (中转)", "gpt-image-1"),
            ("FLUX Kontext Pro (中转)", "flux-kontext-pro"),
        ],
    },
    "new_api_chat": {
        "name": "New-API / One-API · 对话生图",
        "interface_type": "openai_chat_image",
        "auth_preset": "openai",
        "api_base_url": "https://your-relay.example.com/v1",
        "response_format": "auto",
        "docs_url": "https://docs.newapi.pro/",
        "description": "通过 /v1/chat/completions 调用中转站对话生图模型（如 gpt-4o-image、gemini-*-image、nano-banana）",
        "models": [
            ("GPT-4o Image (对话生图)", "gpt-4o-image"),
            ("Gemini Flash Image (对话生图)", "gemini-2.5-flash-image"),
        ],
    },
    "new_api_gemini": {
        "name": "New-API / One-API · Gemini 反代",
        "interface_type": "gemini_generate_content",
        "auth_preset": "gemini",
        "api_base_url": "https://your-relay.example.com/v1beta",
        "response_format": "auto",
        "docs_url": "https://ai.google.dev/gemini-api/docs/image-generation",
        "description": "通过经典 :generateContent (responseModalities=IMAGE) 调用中转站 Gemini 图像反代",
        "models": [
            ("Gemini 2.5 Flash Image", "gemini-2.5-flash-image"),
            ("Gemini 3 Pro Image", "gemini-3-pro-image"),
        ],
    },
    "comfyui": {
        "name": "本地 ComfyUI",
        "interface_type": "comfyui",
        "auth_preset": "none",
        "api_base_url": "http://127.0.0.1:8188",
        "response_format": "auto",
        "docs_url": "https://docs.comfy.org/",
        "description": "连接本机或局域网 ComfyUI，支持内置文生图/图生图及自定义 API Workflow JSON，零 API 费用",
        "models": [("默认 Checkpoint（自动发现替换）", "v1-5-pruned-emaonly.safetensors")],
    },
    "compatible": {
        "name": "OpenAI 兼容来源",
        "interface_type": "openai_images",
        "auth_preset": "openai",
        "api_base_url": "",
        "response_format": "auto",
        "docs_url": "",
        "description": "用于中转或企业自托管图像服务，自行填写地址、模型与能力配置",
        "models": [],
    },
}

RETIRED_MODELS = {"dall-e-2", "dall-e-3", "gpt-image-1"}
ASPECT_RATIOS = ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3"]


def make_preset(preset_id: str, source_id: str) -> tuple[dict, list[dict]]:
    preset = deepcopy(PROVIDER_PRESETS[preset_id])
    pairs = preset.pop("models")
    preset.pop("description")
    preset.pop("docs_url")
    preset.update(
        id=source_id,
        api_key_encrypted=None,
        custom_headers="{}",
        proxy=None,
        is_active=1,
        upload_config_json="{}",
        extra_config_json="{}",
        allow_agent_call=1,
    )
    models = []
    for index, (label, model_id) in enumerate(pairs):
        caps = model_capabilities(preset["interface_type"], model_id)
        models.append(
            {
                "id": f"{source_id}_model_{index}",
                "source_id": source_id,
                "display_name": label,
                "model_id": model_id,
                "default_size": caps["sizes"][0],
                "default_quality": caps["qualities"][0],
                "default_n": 1,
                "sort_order": index,
                "is_active": 1,
                "reference_image_enabled": bool(caps["reference"]),
                "capabilities_json": "{}",
            }
        )
    return preset, models


def sanitize_capabilities_override(raw: dict[str, Any] | str | None) -> dict[str, Any]:
    """Normalize explicit model capability overrides to a clean JSON-serializable dict."""
    data = parse_json_dict(raw)
    cleaned: dict[str, Any] = {}
    if not data:
        return cleaned
    for bool_key in ("reference", "negative", "seed", "format", "custom_size", "transparent"):
        if bool_key in data and data[bool_key] is not None:
            cleaned[bool_key] = bool(data[bool_key])
    if "reference_transport" in data and str(data["reference_transport"]) in REFERENCE_TRANSPORTS:
        cleaned["reference_transport"] = str(data["reference_transport"])
    if "max_reference_images" in data and data["max_reference_images"] is not None:
        try:
            cleaned["max_reference_images"] = max(0, int(data["max_reference_images"]))
        except (TypeError, ValueError):
            pass
    for str_key in ("reference_field", "edit_endpoint", "size_label", "quality_label"):
        if str_key in data and isinstance(data[str_key], str) and data[str_key].strip():
            cleaned[str_key] = data[str_key].strip()
    for list_key in ("sizes", "qualities"):
        val = data.get(list_key)
        if isinstance(val, list) and val:
            items = [str(item).strip() for item in val if str(item).strip()]
            if items:
                cleaned[list_key] = items
    if isinstance(data.get("counts"), list) and data["counts"]:
        counts = []
        for item in data["counts"]:
            try:
                num = int(item)
                if num > 0:
                    counts.append(num)
            except (TypeError, ValueError):
                continue
        if counts:
            cleaned["counts"] = counts
    if isinstance(data.get("extra_body"), dict):
        cleaned["extra_body"] = dict(data["extra_body"])
    return cleaned


def model_capabilities(
    interface_type: str,
    model_id: str = "",
    overrides: dict[str, Any] | str | None = None,
    reference_image_enabled: bool | None = None,
) -> dict[str, Any]:
    """Resolve effective model capabilities: protocol defaults + model heuristics + explicit overrides."""
    lowered = (model_id or "").lower()
    caps: dict[str, Any] = {
        "sizes": ["1024x1024", "1536x1024", "1024x1536"],
        "qualities": ["auto", "low", "medium", "high"],
        "reference": True,
        "reference_transport": "multipart",
        "max_reference_images": 1,
        "reference_field": "image",
        "edit_endpoint": "/images/edits",
        "negative": False,
        "seed": False,
        "size_label": "尺寸",
        "quality_label": "质量",
        "format": True,
        "counts": [1, 2, 4, 8],
        "custom_size": True,
        "extra_body": {},
    }
    if lowered.startswith("gpt-image-2.5"):
        caps["qualities"] = [*caps["qualities"], "xhigh", "max"]

    if interface_type in ("gemini", "gemini_generate_content"):
        caps.update(
            sizes=list(ASPECT_RATIOS),
            qualities=["1K"] if lowered == "gemini-3.1-flash-lite-image" else ["1K", "2K", "4K"],
            reference=True,
            reference_transport="base64_json",
            max_reference_images=4,
            size_label="画幅",
            quality_label="分辨率",
            format=False,
            counts=[1],
            custom_size=False,
        )
    elif interface_type == "openai_chat_image":
        is_gemini_like = "gemini" in lowered or "nano-banana" in lowered or "imagen" in lowered
        caps.update(
            sizes=list(ASPECT_RATIOS) if is_gemini_like else ["1024x1024", "1536x1024", "1024x1536", *ASPECT_RATIOS],
            qualities=["1K", "2K", "4K"] if is_gemini_like else ["auto", "standard", "hd", "high"],
            reference=True,
            reference_transport="data_uri",
            max_reference_images=4,
            size_label="画幅" if is_gemini_like else "尺寸 / 画幅",
            quality_label="分辨率" if is_gemini_like else "质量",
            negative=True,
            seed=True,
            format=False,
            counts=[1],
            custom_size=not is_gemini_like,
        )
    elif interface_type == "bfl":
        caps.update(
            qualities=["auto"],
            seed=True,
            format=False,
            reference=False,
            reference_transport="base64_json",
            counts=[1],
        )
    elif interface_type == "minimax":
        caps.update(
            sizes=list(ASPECT_RATIOS),
            qualities=["auto"],
            seed=True,
            reference=True,
            reference_transport="data_uri",
            size_label="画幅",
            format=False,
            custom_size=False,
        )
    elif interface_type == "comfyui":
        caps.update(
            sizes=["1024x1024", "1024x768", "768x1024", "1280x720", "720x1280", "512x512"],
            qualities=["default"],
            reference=True,
            reference_transport="multipart",
            max_reference_images=1,
            negative=True,
            seed=True,
            size_label="尺寸",
            quality_label="预设",
            format=False,
            counts=[1, 2, 4],
            custom_size=True,
        )
    elif interface_type == "custom" or not lowered.startswith("gpt-image-"):
        # Compatible OpenAI-images relays: allow configuring reference & extra params without hard-locking.
        is_edit_capable = any(
            token in lowered for token in ("kontext", "edit", "gpt-image", "gpt-4o", "seededit", "qwen-image", "flux")
        )
        caps.update(
            qualities=["auto", "standard", "hd", "low", "medium", "high"],
            negative=True,
            seed=True,
            reference=is_edit_capable,
            reference_transport="multipart",
            format=False,
        )

    explicit = sanitize_capabilities_override(overrides)
    if reference_image_enabled is not None and "reference" not in explicit:
        caps["reference"] = bool(reference_image_enabled)
    if explicit:
        extra_body = dict(caps.get("extra_body") or {})
        if "extra_body" in explicit:
            extra_body.update(explicit.pop("extra_body"))
        caps.update(explicit)
        caps["extra_body"] = extra_body
    return caps


def dump_capabilities_override(overrides: dict[str, Any] | str | None) -> str:
    return json.dumps(sanitize_capabilities_override(overrides), ensure_ascii=False)


def adapter_id(interface_type: str) -> str:
    return {
        "openai_images": "openai",
        "custom": "custom",
        "openai_chat_image": "openai_chat_image",
        "gemini_generate_content": "gemini_generate_content",
        "comfyui": "comfyui",
    }.get(interface_type, interface_type)
