"""OpenAI Chat Completions image adapter for New-API / One-API relays."""

from __future__ import annotations

import os
import re
import time
from typing import Any

import httpx

from src.adapters.base import BaseAdapter, GenerationResult
from src.adapters.errors import Category, Diagnostic, Field
from src.config import constants
from src.config.providers import model_capabilities
from src.managers.upload_manager import ImageUploadService
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask

_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_DATA_URI_RE = re.compile(r"data:image/(?:png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=]+")
_HTTP_IMAGE_URL_RE = re.compile(r"https?://[^\s)\"'<>]+")


class OpenAIChatImageAdapter(BaseAdapter):
    """Generates images through /v1/chat/completions (New-API / One-API standard relay pattern)."""

    platform_id = "openai_chat_image"
    platform_name = "OpenAI Chat Image (New-API / One-API)"

    def __init__(self):
        super().__init__()
        self._uploader = ImageUploadService()

    def get_params_schema(self) -> dict:
        return {}

    async def validate_config(self, config: PlatformConfig) -> bool:
        if not config.api_base_url:
            return False
        if not config.api_key and config.auth_preset != "none" and not config.custom_headers:
            return False
        try:
            client = self.get_http_client(config)
            response = await client.get(
                self.build_url(config.api_base_url, "/models", config),
                headers=self.build_headers(config),
            )
            return 200 <= response.status_code < 300
        except Exception:
            return False

    def _effective_caps(self, config: PlatformConfig) -> dict[str, Any]:
        return config.capabilities or model_capabilities(config.interface_type, config.model_name)

    def _build_prompt_text(self, task: GenerationTask, caps: dict[str, Any]) -> str:
        text = task.prompt.strip()
        hints: list[str] = []
        params = task.params or {}
        merged_extra: dict[str, Any] = {}
        for extra in (caps.get("extra_body"), params.get("extra_body")):
            if isinstance(extra, dict):
                merged_extra.update(extra)
        size = str(params.get("size") or "").strip()
        if size and size != "1024x1024" and not ({"size", "aspect_ratio"} & merged_extra.keys()):
            hints.append(f"aspect ratio / size: {size}")
        quality = str(params.get("quality") or "").strip()
        if quality and quality not in {"auto", "standard", "default"} and not ({"quality", "image_size"} & merged_extra.keys()):
            hints.append(f"quality / resolution: {quality}")
        if task.negative_prompt and caps.get("negative") and "negative_prompt" not in merged_extra:
            hints.append(f"avoid: {task.negative_prompt.strip()}")
        if hints:
            return f"{text}\n\nGeneration preferences: {'; '.join(hints)}."
        return text

    async def build_chat_payload(
        self,
        task: GenerationTask,
        config: PlatformConfig,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        caps = self._effective_caps(config)
        params = task.params or {}
        model_name = config.model_name or str(params.get("model") or "")
        prompt_text = self._build_prompt_text(task, caps)

        ref_paths = task.get_reference_paths()
        mask_path = task.mask_image_path
        if ref_paths:
            if not caps.get("reference", True):
                raise ValueError("当前模型未开启参考图支持，请在来源设置中开启参考图能力。")
            transport = str(caps.get("reference_transport") or "data_uri")
            if transport == "multipart":
                transport = "data_uri"
            client = self.get_http_client(config)
            if mask_path:
                prompt_text = (
                    f"{prompt_text}\n\n"
                    "Inpainting mask instruction: The final attached image is the edit mask; "
                    "only regenerate the masked/transparent regions while preserving all other areas."
                )
            content_parts: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
            for idx, ref_item in enumerate(ref_paths, start=1):
                label = (
                    f"准备/上传参考图 ({idx}/{len(ref_paths)})"
                    if len(ref_paths) > 1
                    else "准备/上传参考图"
                )
                await self.report_progress(task, 2.0, 5.0, label)
                prepared = await self._uploader.prepare_reference(
                    ref_item,
                    transport,
                    config,
                    client,
                    provider_headers=headers,
                )
                image_url_value = (
                    prepared.url if prepared.url and transport in {"url_only", "data_uri"} else prepared.data_uri
                )
                content_parts.append({"type": "image_url", "image_url": {"url": image_url_value}})
            if mask_path:
                await self.report_progress(task, 2.5, 5.0, "准备局部重绘蒙版")
                prepared_mask = await self._uploader.prepare_reference(
                    mask_path,
                    transport,
                    config,
                    client,
                    provider_headers=headers,
                )
                mask_url_value = (
                    prepared_mask.url
                    if prepared_mask.url and transport in {"url_only", "data_uri"}
                    else prepared_mask.data_uri
                )
                content_parts.append({"type": "image_url", "image_url": {"url": mask_url_value}})
            content: Any = content_parts
        else:
            content = prompt_text

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": [{"role": "user", "content": content}],
            "stream": False,
        }
        if caps.get("seed") and params.get("seed") is not None:
            payload["seed"] = params["seed"]
        for source_extra in (caps.get("extra_body"), params.get("extra_body")):
            if isinstance(source_extra, dict):
                payload.update(source_extra)
        return payload

    def extract_image_refs(self, data: dict[str, Any]) -> list[str]:
        """Extract generated image URLs or data URIs from diverse New-API / One-API chat responses."""
        refs: list[str] = []

        def _add(ref: str | None):
            cleaned = (ref or "").strip()
            if cleaned and cleaned not in refs:
                refs.append(cleaned)

        def _extract_from_text(text: str):
            found_in_block = False
            for match in _MD_IMAGE_RE.findall(text):
                _add(match)
                found_in_block = True
            if found_in_block:
                return
            for match in _DATA_URI_RE.findall(text):
                _add(match)
                found_in_block = True
            if found_in_block:
                return
            for match in _HTTP_IMAGE_URL_RE.findall(text):
                lowered = match.lower()
                if any(ext in lowered for ext in (".png", ".jpg", ".jpeg", ".webp", "/image", "oaidalle", "googleusercontent")):
                    _add(match)

        def _extract_from_item(item: Any):
            if isinstance(item, str):
                _extract_from_text(item)
                return
            if not isinstance(item, dict):
                return
            if item.get("b64_json"):
                _add(str(item["b64_json"]))
            if isinstance(item.get("url"), str):
                _add(item["url"])
            image_url = item.get("image_url")
            if isinstance(image_url, str):
                _add(image_url)
            elif isinstance(image_url, dict) and isinstance(image_url.get("url"), str):
                _add(image_url["url"])
            inline = item.get("inline_data") or item.get("inlineData")
            if isinstance(inline, dict) and inline.get("data"):
                mime = inline.get("mime_type") or inline.get("mimeType") or "image/png"
                _add(f"data:{mime};base64,{inline['data']}")
            if item.get("type") == "image" and item.get("data"):
                mime = item.get("mime_type") or "image/png"
                _add(f"data:{mime};base64,{item['data']}")
            if isinstance(item.get("text"), str):
                _extract_from_text(item["text"])

        choices = data.get("choices")
        if isinstance(choices, list):
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                message = choice.get("message") or choice.get("delta") or {}
                if not isinstance(message, dict):
                    continue
                for img_item in message.get("images") or []:
                    _extract_from_item(img_item)
                content = message.get("content")
                if isinstance(content, list):
                    for part in content:
                        _extract_from_item(part)
                elif isinstance(content, str):
                    _extract_from_text(content)

        if not refs:
            for key in ("images", "data"):
                val = data.get(key)
                if isinstance(val, list):
                    for item in val:
                        _extract_from_item(item)
        return refs

    async def generate(self, task: GenerationTask, config: PlatformConfig) -> GenerationResult:
        url = self.build_url(config.api_base_url, "/chat/completions", config)
        headers = self.build_headers(config)
        started_at = time.perf_counter()
        payload: dict[str, Any] = {}
        try:
            payload = await self.build_chat_payload(task, config, headers)
            await self.report_progress(
                task,
                3.0,
                5.0,
                f"正在调用 {config.source_name or config.name} / {config.model_display_name or config.model_name}",
            )
            client = self.get_http_client(config)
            response = await client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
            duration_ms = int((time.perf_counter() - started_at) * 1000)

            refs = self.extract_image_refs(data)
            if not refs:
                preview = self.redact_secrets(str(data)[:500], config)
                original = f"对话生图未在响应中解析到图片，请确认该模型支持对话生图。原始响应: {preview}"
                diagnostic = self._build_diagnostic(Category.CONTENT, url, payload, duration_ms, config, original)
                return GenerationResult(success=False, error=original, raw_response={"diagnostic": diagnostic})

            os.makedirs(constants.GENERATIONS_DIR, exist_ok=True)
            await self.report_progress(task, 4.0, 5.0, f"下载并保存 {len(refs)} 张图片")
            image_paths = await self.save_image_refs(refs, task, config)
            diagnostic = self._build_diagnostic(Category.UNKNOWN, url, payload, duration_ms, config, None)
            return GenerationResult(
                success=True,
                image_paths=image_paths,
                raw_response={"data": data, "diagnostic": diagnostic},
            )
        except httpx.HTTPStatusError as exc:
            duration_ms = int((time.perf_counter() - started_at) * 1000)
            original = self.redact_secrets(f"HTTP错误 {exc.response.status_code}: {exc.response.text[:1000]}", config)
            category = self.classify_status(exc.response.status_code)
            diagnostic = self._build_diagnostic(
                category, url, payload, duration_ms, config, original, status_code=exc.response.status_code
            )
            return GenerationResult(success=False, error=original, raw_response={"diagnostic": diagnostic})
        except Exception as exc:
            duration_ms = int((time.perf_counter() - started_at) * 1000)
            original = self.redact_secrets(str(exc) or exc.__class__.__name__, config)
            category = Category.CONTENT if isinstance(exc, ValueError) else self.classify_exception(exc)
            diagnostic = self._build_diagnostic(category, url, payload, duration_ms, config, original)
            return GenerationResult(success=False, error=original, raw_response={"diagnostic": diagnostic})

    def _build_diagnostic(
        self,
        category: Category,
        url: str,
        payload: dict[str, Any],
        duration_ms: int,
        config: PlatformConfig,
        original: str | None,
        status_code: int | None = None,
    ) -> Diagnostic:
        fields = [
            Field("URL", url, "请求地址"),
            Field("模型", config.model_name, "模型"),
            Field("耗时", f"{duration_ms}ms", "请求耗时"),
        ]
        if status_code is not None:
            fields.append(Field("HTTP status", str(status_code), "响应状态码"))
        if payload.get("model"):
            fields.append(Field("payload.model", str(payload["model"]), "请求参数"))
        return Diagnostic(
            category=category,
            fields=tuple(fields),
            hint=self.hint_for_category(category) if original else "请求完成，图片已保存到本地。",
            original=original or "",
            platform=self.platform_id,
            source_id=config.source_name or config.name,
        )
