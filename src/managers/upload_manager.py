"""Reference image transport & pluggable upload service for relay/enterprise image APIs."""

from __future__ import annotations

import base64
import io
import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from PIL import Image

from src.config.utils import parse_headers, parse_json_dict
from src.models.platform_config import PlatformConfig

MAX_REFERENCE_BYTES = 50 * 1024 * 1024
MIME_BY_FORMAT = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
}
EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


@dataclass
class PreparedReference:
    transport: str
    url: str | None = None
    data: bytes | None = None
    mime_type: str = "image/png"
    filename: str = "reference.png"

    @property
    def base64_data(self) -> str:
        if self.data is None:
            raise ValueError("参考图缺少二进制内容")
        return base64.b64encode(self.data).decode("ascii")

    @property
    def data_uri(self) -> str:
        return f"data:{self.mime_type};base64,{self.base64_data}"


def _is_http_url(value: str) -> bool:
    parsed = urlsplit(value.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _strip_content_type(headers: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() != "content-type"}


def _is_private_or_loopback_host(hostname: str) -> bool:
    host = hostname.strip().lower().strip("[]")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
    except ValueError:
        return False


def _validate_image_bytes(data: bytes) -> str:
    if len(data) > MAX_REFERENCE_BYTES:
        raise ValueError("参考图不能超过 50 MB")
    with Image.open(io.BytesIO(data)) as img:
        if img.format not in MIME_BY_FORMAT:
            raise ValueError("参考图必须是 PNG、JPEG 或 WebP")
        mime_type = MIME_BY_FORMAT[img.format]
        img.verify()
    return mime_type


def _extract_dotted(obj: Any, path: str) -> Any:
    current = obj
    for part in (p for p in path.split(".") if p):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def extract_uploaded_reference(payload: Any, response_url_path: str = "") -> str:
    """Extract an uploaded image URL or file reference from provider/upload JSON."""
    if response_url_path:
        explicit = _extract_dotted(payload, response_url_path)
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
    if isinstance(payload, dict):
        for candidate in (
            "url",
            "image_url",
            "file_url",
            "link",
            "data.url",
            "data.image_url",
            "data.file_url",
            "data.link",
            "result.url",
            "file.url",
            "id",
            "data.id",
        ):
            val = _extract_dotted(payload, candidate)
            if isinstance(val, str) and val.strip():
                return val.strip()
    raise ValueError(f"上传接口未返回可用图片 URL 或文件标识，原始响应: {str(payload)[:300]}")


def _join_provider_upload_url(config: PlatformConfig, endpoint: str) -> str:
    if _is_http_url(endpoint):
        return endpoint
    base = config.api_base_url.rstrip("/")
    if config.interface_type == "custom":
        parsed = urlsplit(base)
        path = parsed.path
        for marker in ("/images/generations", "/images/edits", "/chat/completions"):
            if path.endswith(marker):
                path = path[: -len(marker)]
                break
        base = f"{parsed.scheme}://{parsed.netloc}{path}".rstrip("/")
    return f"{base}/{endpoint.lstrip('/')}"


class ImageUploadService:
    """Uploads a local reference image to a provider files endpoint or custom HTTP uploader."""

    async def load_reference_bytes(
        self,
        reference: str,
        client: httpx.AsyncClient,
        headers: dict[str, str] | None = None,
        *,
        allowed_origin: tuple[str, str] | None = None,
    ) -> tuple[bytes, str, str]:
        if _is_http_url(reference):
            parsed = urlsplit(reference)
            same_origin = allowed_origin is not None and (parsed.scheme, parsed.netloc) == allowed_origin
            if not same_origin and parsed.hostname and _is_private_or_loopback_host(parsed.hostname):
                raise ValueError("出于安全限制，不允许下载本机或内网地址作为远程参考图 URL。")
            if hasattr(client, "stream"):
                chunks = bytearray()
                async with client.stream("GET", reference, headers=headers or {}) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > MAX_REFERENCE_BYTES:
                            raise ValueError("参考图不能超过 50 MB")
                data = bytes(chunks)
            else:
                response = await client.get(reference, headers=headers or {})
                response.raise_for_status()
                data = response.content
            mime_type = _validate_image_bytes(data)
            basename = os.path.basename(parsed.path) or f"reference{EXT_BY_MIME[mime_type]}"
            if "." not in basename:
                basename += EXT_BY_MIME[mime_type]
            return data, mime_type, basename

        path = Path(reference)
        if not path.is_file():
            raise ValueError("参考图文件不存在，请重新选择。")
        if path.stat().st_size > MAX_REFERENCE_BYTES:
            raise ValueError("参考图不能超过 50 MB")
        data = path.read_bytes()
        mime_type = _validate_image_bytes(data)
        return data, mime_type, path.name

    async def upload_local_image(
        self,
        reference_path: str,
        config: PlatformConfig,
        client: httpx.AsyncClient,
        provider_headers: dict[str, str] | None = None,
    ) -> str:
        """Upload a local image according to `config.upload_config` and return a URL/file reference."""
        if _is_http_url(reference_path):
            return reference_path.strip()

        upload_cfg = parse_json_dict(config.upload_config)
        mode = str(upload_cfg.get("mode") or "none").strip().lower()
        if mode in {"", "none"}:
            raise ValueError(
                "当前模型配置为仅接受图片 URL（url_only），但来源未配置图片上传服务。"
                "请传入 http(s) 图片链接，或在「来源 -> 参考图上传」中配置 provider_files 或 custom_http 上传端点。"
            )

        data, mime_type, filename = await self.load_reference_bytes(reference_path, client)
        file_field = str(upload_cfg.get("file_field") or "file").strip() or "file"
        extra_fields = upload_cfg.get("extra_fields")
        form_data = {str(k): str(v) for k, v in extra_fields.items()} if isinstance(extra_fields, dict) else {}
        response_url_path = str(upload_cfg.get("response_url_path") or "").strip()

        if mode == "provider_files":
            endpoint = str(upload_cfg.get("endpoint") or "/files").strip()
            upload_url = _join_provider_upload_url(config, endpoint)
            headers = dict(provider_headers or {})
            headers.update(parse_headers(upload_cfg.get("headers")))
            headers = _strip_content_type(headers)
            if "purpose" not in form_data and upload_cfg.get("purpose", "vision"):
                form_data["purpose"] = str(upload_cfg.get("purpose", "vision"))
        elif mode == "custom_http":
            upload_url = str(upload_cfg.get("upload_url") or upload_cfg.get("endpoint") or "").strip()
            if not _is_http_url(upload_url):
                raise ValueError("自定义图片上传地址必须是有效的 HTTP 或 HTTPS URL。")
            headers = _strip_content_type(parse_headers(upload_cfg.get("headers")))
        else:
            raise ValueError(f"不支持的图片上传模式: {mode}")

        response = await client.post(
            upload_url,
            data=form_data or None,
            files={file_field: (filename, data, mime_type)},
            headers=headers,
        )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError:
            text = response.text.strip()
            if _is_http_url(text):
                return text
            raise ValueError(f"图片上传响应不是有效 JSON 或 URL: {text[:200]}") from None
        return extract_uploaded_reference(payload, response_url_path)

    async def prepare_reference(
        self,
        reference: str,
        transport: str,
        config: PlatformConfig,
        client: httpx.AsyncClient,
        provider_headers: dict[str, str] | None = None,
    ) -> PreparedReference:
        """Prepare a reference image for the target transport mode."""
        ref = reference.strip()
        if transport == "url_only":
            url = ref if _is_http_url(ref) else await self.upload_local_image(ref, config, client, provider_headers)
            return PreparedReference(transport="url_only", url=url)

        if transport == "data_uri" and _is_http_url(ref):
            return PreparedReference(transport="data_uri", url=ref)

        source_origin = urlsplit(config.api_base_url)
        target_origin = urlsplit(ref)
        origin_pair = (source_origin.scheme, source_origin.netloc)
        same_origin = _is_http_url(ref) and origin_pair == (target_origin.scheme, target_origin.netloc)
        fetch_headers = provider_headers if same_origin else None
        data, mime_type, filename = await self.load_reference_bytes(
            ref,
            client,
            headers=fetch_headers,
            allowed_origin=origin_pair,
        )
        return PreparedReference(
            transport=transport,
            url=ref if _is_http_url(ref) else None,
            data=data,
            mime_type=mime_type,
            filename=filename,
        )
