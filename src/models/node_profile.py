"""Structured versioned Node Profile schema (JSON & whai://node/v1 share code)."""

from __future__ import annotations

import base64
import json
import zlib
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from src.config.providers import INTERFACE_LABELS, sanitize_capabilities_override
from src.config.utils import parse_headers, parse_json_dict, strip_sensitive_headers

PROFILE_SCHEMA = "whai-node-profile/v1"
SHARE_PREFIX = "whai://node/v1/"
MAX_SHARE_CODE_BYTES = 1024 * 1024  # 1 MiB decompressed cap against zip bombs


@dataclass
class NodeProfileModel:
    model_id: str
    display_name: str = ""
    default_size: str = ""
    default_quality: str = ""
    default_n: int = 1
    is_active: bool = True
    capabilities: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "display_name": self.display_name or self.model_id,
            "default_size": self.default_size,
            "default_quality": self.default_quality,
            "default_n": self.default_n,
            "is_active": self.is_active,
            "capabilities": sanitize_capabilities_override(self.capabilities),
        }


@dataclass
class NodeProfileItem:
    name: str
    interface_type: str = "openai_images"
    auth_preset: str = "openai"
    api_base_url: str = ""
    response_format: str = "auto"
    proxy: str | None = None
    custom_headers: dict[str, str] = field(default_factory=dict)
    upload_config: dict[str, Any] = field(default_factory=dict)
    extra_config: dict[str, Any] = field(default_factory=dict)
    allow_agent_call: bool = True
    is_active: bool = True
    api_key_env: str = ""
    models: list[NodeProfileModel] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        upload_cfg = parse_json_dict(self.upload_config)
        if "headers" in upload_cfg:
            upload_cfg["headers"] = strip_sensitive_headers(upload_cfg.get("headers"))
        payload: dict[str, Any] = {
            "name": self.name,
            "interface_type": self.interface_type,
            "auth_preset": self.auth_preset,
            "api_base_url": self.api_base_url,
            "response_format": self.response_format,
            "proxy": self.proxy,
            "custom_headers": strip_sensitive_headers(self.custom_headers),
            "upload_config": upload_cfg,
            "extra_config": parse_json_dict(self.extra_config),
            "allow_agent_call": bool(self.allow_agent_call),
            "is_active": bool(self.is_active),
            "models": [m.to_dict() for m in self.models],
        }
        if self.api_key_env:
            payload["api_key_env"] = self.api_key_env
        return payload


def encode_share_code(profile: dict[str, Any]) -> str:
    raw = json.dumps(profile, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(raw, level=9)
    token = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    return SHARE_PREFIX + token


def decode_share_code(code: str) -> dict[str, Any]:
    text = code.strip()
    if not text.startswith(SHARE_PREFIX):
        raise ValueError(f"无效的分享码，必须以 {SHARE_PREFIX} 开头。")
    encoded = text[len(SHARE_PREFIX) :].strip()
    padding = "=" * (-len(encoded) % 4)
    try:
        blob = base64.urlsafe_b64decode(encoded + padding)
    except Exception as exc:
        raise ValueError("分享码 Base64 解码失败，请确认内容完整。") from exc
    try:
        decomp = zlib.decompressobj()
        decompressed = decomp.decompress(blob, MAX_SHARE_CODE_BYTES)
        if decomp.unconsumed_tail or not decomp.eof:
            raise ValueError("分享码解压后超出安全大小限制（最大 1 MiB）。")
        raw_text = decompressed.decode("utf-8")
    except zlib.error:
        if len(blob) > MAX_SHARE_CODE_BYTES:
            raise ValueError("分享码超出安全大小限制（最大 1 MiB）。") from None
        try:
            raw_text = blob.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("分享码内容已损坏，无法解压或解析。") from exc
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError("分享码内不是有效的 JSON 配置。") from exc
    if not isinstance(parsed, dict):
        raise ValueError("分享码必须是 JSON 对象。")
    return parsed


def validate_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a whai-node-profile/v1 object (also accepts a single node dict)."""
    if not isinstance(profile, dict):
        raise ValueError("节点配置文件必须是 JSON 对象。")

    if "nodes" in profile:
        schema = str(profile.get("schema") or PROFILE_SCHEMA)
        if schema != PROFILE_SCHEMA:
            raise ValueError(f"不支持的 Node Profile 版本: {schema}")
        raw_nodes = profile.get("nodes")
        name = str(profile.get("name") or "Imported Profile").strip()
        description = str(profile.get("description") or "").strip()
    elif "api_base_url" in profile or "interface_type" in profile:
        # Shorthand single-node profile JSON
        schema = PROFILE_SCHEMA
        raw_nodes = [profile]
        name = str(profile.get("name") or "Single Node").strip()
        description = ""
    else:
        raise ValueError("配置文件缺少 nodes 字段，无法识别为有效的节点配置。")

    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise ValueError("节点配置中至少需要包含一个节点。")

    normalized_nodes: list[dict[str, Any]] = []
    warnings: list[str] = []
    requires_key_nodes: list[str] = []

    for index, raw in enumerate(raw_nodes):
        if not isinstance(raw, dict):
            raise ValueError(f"第 {index + 1} 个节点格式无效。")
        node_name = str(raw.get("name") or "").strip()
        if not node_name:
            raise ValueError(f"第 {index + 1} 个节点缺少名称（name）。")
        interface_type = str(raw.get("interface_type") or "openai_images").strip()
        if interface_type not in INTERFACE_LABELS:
            raise ValueError(f"节点「{node_name}」使用了不支持的协议类型: {interface_type}")
        api_base_url = str(raw.get("api_base_url") or "").strip()
        parsed_url = urlsplit(api_base_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ValueError(f"节点「{node_name}」的 API 地址无效: {api_base_url}")

        auth_preset = str(raw.get("auth_preset") or ("none" if interface_type == "comfyui" else "openai")).strip()
        if raw.get("api_key"):
            warnings.append(f"节点「{node_name}」包含明文 api_key 字段；为安全起见导入时已忽略，请在保存后单独填入密钥。")

        headers = parse_headers(raw.get("custom_headers"))
        upload_cfg = parse_json_dict(raw.get("upload_config") or raw.get("upload_config_json"))
        extra_cfg = parse_json_dict(raw.get("extra_config") or raw.get("extra_config_json"))
        api_key_env = str(raw.get("api_key_env") or "").strip()
        if api_key_env:
            warnings.append(
                f"节点「{node_name}」引用了环境变量 api_key_env={api_key_env}；"
                "为防密钥泄露，默认导入不会自动读取环境变量，需在 CLI 显式传入 --allow-env-keys 或导入后手动填密钥。"
            )

        raw_models = raw.get("models") or []
        if not isinstance(raw_models, list):
            raise ValueError(f"节点「{node_name}」的 models 必须是数组。")
        models: list[dict[str, Any]] = []
        for m_idx, raw_m in enumerate(raw_models):
            if isinstance(raw_m, str):
                model_id = raw_m.strip()
                display_name = model_id
                m_caps = {}
                default_size = ""
                default_quality = ""
                default_n = 1
                is_active = True
            elif isinstance(raw_m, dict):
                model_id = str(raw_m.get("model_id") or "").strip()
                display_name = str(raw_m.get("display_name") or model_id).strip()
                m_caps = sanitize_capabilities_override(raw_m.get("capabilities") or raw_m.get("capabilities_json"))
                if "reference_image_enabled" in raw_m and "reference" not in m_caps:
                    m_caps["reference"] = bool(raw_m["reference_image_enabled"])
                default_size = str(raw_m.get("default_size") or "").strip()
                default_quality = str(raw_m.get("default_quality") or "").strip()
                raw_default_n = raw_m.get("default_n")
                try:
                    default_n = max(1, int(1 if raw_default_n is None else raw_default_n))
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"节点「{node_name}」的模型 {model_id} default_n 必须为正整数。") from exc
                is_active = bool(raw_m.get("is_active", True))
            else:
                raise ValueError(f"节点「{node_name}」的第 {m_idx + 1} 个模型格式无效。")
            if not model_id:
                raise ValueError(f"节点「{node_name}」存在空的 model_id。")
            models.append(
                {
                    "model_id": model_id,
                    "display_name": display_name or model_id,
                    "default_size": default_size,
                    "default_quality": default_quality,
                    "default_n": default_n,
                    "is_active": is_active,
                    "capabilities": m_caps,
                }
            )

        if auth_preset != "none" and not headers:
            requires_key_nodes.append(node_name)

        normalized_nodes.append(
            {
                "name": node_name,
                "interface_type": interface_type,
                "auth_preset": auth_preset,
                "api_base_url": api_base_url,
                "response_format": str(raw.get("response_format") or "auto"),
                "proxy": raw.get("proxy") or None,
                "custom_headers": headers,
                "upload_config": upload_cfg,
                "extra_config": extra_cfg,
                "allow_agent_call": bool(raw.get("allow_agent_call", True)),
                "is_active": bool(raw.get("is_active", True)),
                "api_key_env": api_key_env,
                "models": models,
            }
        )

    return {
        "schema": schema,
        "name": name,
        "description": description,
        "nodes": normalized_nodes,
        "summary": {
            "node_count": len(normalized_nodes),
            "model_count": sum(len(n["models"]) for n in normalized_nodes),
            "requires_api_key_nodes": requires_key_nodes,
            "warnings": warnings,
        },
    }
