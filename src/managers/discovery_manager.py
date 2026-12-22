"""Read-only model discovery and heuristic capability inference for relays and ComfyUI."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from src.adapters.base import AUTH_PRESETS
from src.config import constants
from src.config.providers import ASPECT_RATIOS, model_capabilities
from src.config.utils import parse_headers

_IMAGE_KEYWORDS = (
    "image",
    "gpt-image",
    "gpt-4o-image",
    "dall-e",
    "dalle",
    "flux",
    "imagen",
    "nano-banana",
    "midjourney",
    "mj-",
    "mj_",
    "stable-diffusion",
    "sdxl",
    "sd3",
    "sd-3",
    "sd1.5",
    "sd-1.5",
    "ideogram",
    "seedream",
    "seededit",
    "jimeng",
    "kolors",
    "wanx",
    "recraft",
    "cogview",
    "playground-v",
    "kandinsky",
    "pixart",
    "hidream",
    "qwen-image",
    "hunyuan-image",
)

_NON_IMAGE_KEYWORDS = (
    "embedding",
    "embed-",
    "whisper",
    "tts",
    "rerank",
    "moderation",
    "transcribe",
    "realtime",
    "audio",
    "speech",
    "babbage",
    "davinci",
    "text-search",
    "text-similarity",
)


@dataclass
class DiscoveredModel:
    model_id: str
    display_name: str
    is_image_candidate: bool
    suggested_interface_type: str
    capabilities: dict[str, Any]
    default_size: str
    default_quality: str
    inferred_reason: str
    confidence: str = "medium"
    already_configured: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _pretty_model_name(model_id: str) -> str:
    clean = model_id.rsplit("/", 1)[-1]
    if clean.endswith((".safetensors", ".ckpt")):
        clean = clean.rsplit(".", 1)[0]
    return clean


def infer_model_capabilities(
    model_id: str,
    interface_type: str = "openai_images",
    *,
    already_configured: bool = False,
) -> DiscoveredModel:
    """Heuristically classify whether a model is an image model and infer its capabilities."""
    lowered = model_id.strip().lower()
    display_name = _pretty_model_name(model_id)

    if interface_type == "comfyui" or lowered.endswith((".safetensors", ".ckpt")):
        caps = model_capabilities("comfyui", model_id)
        return DiscoveredModel(
            model_id=model_id,
            display_name=display_name,
            is_image_candidate=True,
            suggested_interface_type="comfyui",
            capabilities=caps,
            default_size=caps["sizes"][0],
            default_quality=caps["qualities"][0],
            inferred_reason="ComfyUI 本地 Checkpoint 模型（支持文生图与图生图）",
            confidence="high",
            already_configured=already_configured,
        )

    is_non_image = any(token in lowered for token in _NON_IMAGE_KEYWORDS) and "image" not in lowered
    is_image = (not is_non_image) and any(token in lowered for token in _IMAGE_KEYWORDS)

    suggested_iface = interface_type
    reason = "非典型图像模型名称（如确定可生图仍可手动勾选）"
    confidence = "low"
    overrides: dict[str, Any] = {}

    if "gpt-4o-image" in lowered or "chatgpt-4o-image" in lowered or "sora_image" in lowered:
        is_image = True
        suggested_iface = "openai_chat_image"
        overrides = {"reference": True, "reference_transport": "data_uri"}
        reason = "匹配对话生图模型特征（推荐走 OpenAI 对话生图协议，支持参考图）"
        confidence = "high"
    elif "gpt-image-" in lowered:
        is_image = True
        suggested_iface = "openai_images" if interface_type != "openai_chat_image" else "openai_chat_image"
        overrides = {
            "reference": True,
            "reference_transport": "data_uri" if suggested_iface == "openai_chat_image" else "multipart",
            "format": suggested_iface == "openai_images",
        }
        reason = "匹配 GPT Image 系列（支持参考图编辑与透明底）"
        confidence = "high"
    elif "nano-banana" in lowered or ("gemini" in lowered and "image" in lowered):
        is_image = True
        if interface_type == "openai_chat_image":
            suggested_iface = "openai_chat_image"
            overrides = {
                "reference": True,
                "reference_transport": "data_uri",
                "sizes": list(ASPECT_RATIOS),
                "qualities": ["1K", "2K", "4K"],
                "custom_size": False,
            }
            reason = "匹配 Gemini / Nano Banana 对话生图模型（支持画幅、高分辨率与参考图）"
        else:
            suggested_iface = "gemini" if interface_type == "gemini" else "gemini_generate_content"
            overrides = {"reference": True, "reference_transport": "base64_json"}
            reason = "匹配 Gemini / Nano Banana 原生图像模型（支持画幅与参考图）"
        confidence = "high"
    elif any(tok in lowered for tok in ("kontext", "seededit", "qwen-image-edit")) or (
        "flux" in lowered and "edit" in lowered
    ):
        is_image = True
        overrides = {"reference": True, "reference_transport": "multipart" if interface_type == "openai_images" else "data_uri"}
        reason = "匹配图像编辑 / Kontext 模型（默认开启参考图支持）"
        confidence = "high"
    elif "flux" in lowered:
        is_image = True
        overrides = {"reference": False, "seed": True, "negative": True}
        reason = "匹配 FLUX 系列图像模型（支持自定义尺寸与随机种子）"
        confidence = "high"
    elif any(tok in lowered for tok in ("seedream", "jimeng", "ideogram", "recraft", "kolors", "wanx", "imagen", "sdxl", "sd3", "dall-e", "midjourney", "image-01", "qwen-image", "cogview")):
        is_image = True
        overrides = {"reference": "edit" in lowered or "i2i" in lowered or "image-01" in lowered}
        reason = "匹配常见商业/开源生图模型特征"
        confidence = "medium"
    elif is_image:
        reason = "模型 ID 含图像关键词"
        confidence = "medium"

    caps = model_capabilities(suggested_iface, model_id, overrides=overrides)
    return DiscoveredModel(
        model_id=model_id,
        display_name=display_name,
        is_image_candidate=is_image,
        suggested_interface_type=suggested_iface,
        capabilities=caps,
        default_size=caps["sizes"][0],
        default_quality=caps["qualities"][0],
        inferred_reason=reason,
        confidence=confidence,
        already_configured=already_configured,
    )


def _build_discovery_headers(source: dict[str, Any], api_key: str) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    auth_preset = str(source.get("auth_preset") or "openai")
    if api_key and auth_preset != "none":
        header_name, template = AUTH_PRESETS.get(auth_preset, AUTH_PRESETS["openai"])
        headers[header_name] = template.format(key=api_key)
    headers.update(parse_headers(source.get("custom_headers")))
    return headers


def _extract_model_ids(interface_type: str, payload: Any) -> list[str]:
    ids: list[str] = []
    if interface_type == "comfyui":
        node_info = payload.get("CheckpointLoaderSimple") if isinstance(payload, dict) else None
        required = (node_info or {}).get("input", {}).get("required", {}) if isinstance(node_info, dict) else {}
        ckpt_field = required.get("ckpt_name")
        if isinstance(ckpt_field, list) and ckpt_field and isinstance(ckpt_field[0], list):
            for name in ckpt_field[0]:
                if isinstance(name, str) and name.strip():
                    ids.append(name.strip())
        return ids

    if isinstance(payload, dict):
        items = payload.get("data") or payload.get("models") or []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []

    for item in items:
        raw_id = ""
        if isinstance(item, str):
            raw_id = item
        elif isinstance(item, dict):
            raw_id = str(item.get("id") or item.get("name") or "")
        raw_id = raw_id.strip()
        if raw_id.startswith("models/"):
            raw_id = raw_id.removeprefix("models/")
        if raw_id and raw_id not in ids:
            ids.append(raw_id)
    return ids


async def discover_models(
    source: dict[str, Any],
    *,
    api_key: str = "",
    client: httpx.AsyncClient | None = None,
    existing_model_ids: set[str] | None = None,
) -> list[DiscoveredModel]:
    """Discover available models from a relay, official endpoint, or local ComfyUI without paid generation calls."""
    base_url = str(source.get("api_base_url") or "").strip().rstrip("/")
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("请先填写有效的 HTTP 或 HTTPS API 地址再执行模型发现。")

    interface_type = str(source.get("interface_type") or "openai_images")
    if interface_type == "comfyui":
        discovery_url = f"{base_url}/object_info/CheckpointLoaderSimple"
    else:
        discovery_url = f"{base_url}/models"

    headers = _build_discovery_headers(source, api_key)
    proxy = source.get("proxy") or None
    owned_client = client is None
    http_client = client or httpx.AsyncClient(
        proxy=proxy,
        timeout=httpx.Timeout(min(constants.REQUEST_TIMEOUT, 30.0), connect=10.0),
    )
    try:
        response = await http_client.get(discovery_url, headers=headers)
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as exc:
        msg = exc.response.text[:400]
        if api_key:
            msg = msg.replace(api_key, "***")
        raise ValueError(f"模型发现失败（HTTP {exc.response.status_code}）: {msg}") from exc
    except Exception as exc:
        msg = str(exc) or exc.__class__.__name__
        if api_key:
            msg = msg.replace(api_key, "***")
        raise ValueError(f"模型发现连接失败: {msg}") from exc
    finally:
        if owned_client:
            await http_client.aclose()

    existing = existing_model_ids or set()
    raw_ids = _extract_model_ids(interface_type, payload)
    discovered = [
        infer_model_capabilities(
            model_id,
            interface_type,
            already_configured=model_id in existing,
        )
        for model_id in raw_ids
    ]
    confidence_rank = {"high": 0, "medium": 1, "low": 2}
    discovered.sort(
        key=lambda item: (
            0 if item.is_image_candidate else 1,
            confidence_rank.get(item.confidence, 2),
            item.model_id.lower(),
        )
    )
    return discovered
