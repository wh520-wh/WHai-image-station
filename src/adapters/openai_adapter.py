import asyncio
import json
import os
import time
from urllib.parse import urlsplit

import httpx

from src.adapters.errors import Category, Diagnostic, Field
from src.config import constants
from src.config.providers import RETIRED_MODELS, model_capabilities
from src.managers.image_assets import ensure_mask_png_bytes
from src.managers.upload_manager import ImageUploadService
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask

from .base import BaseAdapter, GenerationResult


class OpenAIAdapter(BaseAdapter):
    platform_id = "openai"
    platform_name = "GPT Image / OpenAI Compatible"

    def __init__(self):
        super().__init__()
        self._uploader = ImageUploadService()

    def get_params_schema(self) -> dict:
        return {
            "model": {
                "type": "input",
                "label": "模型",
                "options": ["gpt-image-2.5-flare", "gpt-image-2.5-sunburst", "gpt-image-2"],
                "default": "gpt-image-2.5-flare",
                "placeholder": "中转模型名，如 gpt-image-1",
            },
            "size": {
                "type": "select",
                "label": "尺寸",
                "options": ["1024x1024", "1792x1024", "1024x1792"],
                "default": "1024x1024",
            },
            "quality": {
                "type": "select",
                "label": "质量",
                "options": ["standard", "hd"],
                "default": "standard",
            },
            "style": {
                "type": "select",
                "label": "风格",
                "options": ["", "vivid", "natural"],
                "default": "",
            },
            "n": {
                "type": "select",
                "label": "数量",
                "options": ["1", "2", "4", "6", "8", "10"],
                "default": "1",
            },
        }

    async def validate_config(self, config: PlatformConfig) -> bool:
        if not config.api_key or not config.api_base_url:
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

    def build_generation_payload(self, task: GenerationTask, config: PlatformConfig | None = None) -> dict:
        params = task.params or {}
        payload = {
            "model": (config.model_name if config and config.model_name else "") or params.get("model"),
            "prompt": task.prompt,
            "n": int(params.get("n", 1)),
            "size": params.get("size") or "1024x1024",
        }
        if params.get("quality"):
            payload["quality"] = params["quality"]
        if params.get("style"):
            payload["style"] = params["style"]
        gpt_image = str(payload["model"] or "").startswith("gpt-image-")
        caps = (config.capabilities if config and config.capabilities else None) or model_capabilities(
            config.interface_type if config else "openai_images", str(payload["model"] or "")
        )
        if gpt_image:
            payload["quality"] = {"standard": "auto", "hd": "high"}.get(
                str(payload.get("quality") or "auto"), payload.get("quality", "auto")
            )
            payload["size"] = {"1792x1024": "1536x1024", "1024x1792": "1024x1536"}.get(payload["size"], payload["size"])
            payload.pop("style", None)
            if caps.get("format"):
                for key in ("output_format", "background"):
                    if params.get(key):
                        payload[key] = params[key]
            if payload.get("background") == "transparent" and payload.get("output_format") == "jpeg":
                raise ValueError("透明背景请选择 PNG 或 WebP 格式")
        elif caps.get("format"):
            for key in ("output_format", "background"):
                if params.get(key):
                    payload[key] = params[key]
        if caps.get("seed") and params.get("seed") is not None:
            payload["seed"] = params["seed"]
        if task.negative_prompt and caps.get("negative"):
            payload["negative_prompt"] = task.negative_prompt
        for extra in (caps.get("extra_body"), params.get("extra_body")):
            if isinstance(extra, dict):
                payload.update(extra)
        return payload

    async def generate(self, task: GenerationTask, config: PlatformConfig) -> GenerationResult:
        payload = self.build_generation_payload(task, config)
        caps = config.capabilities or model_capabilities(config.interface_type, config.model_name)
        generation_url = self.build_url(config.api_base_url, "/images/generations", config)
        headers = self.build_headers(config)
        source_info = {
            "name": config.source_name or config.name,
            "auth_preset": config.auth_preset,
            "interface_type": config.interface_type,
        }
        started_at = time.perf_counter()
        try:
            if config.model_name in RETIRED_MODELS and urlsplit(config.api_base_url).hostname == "api.openai.com":
                raise ValueError(f"官方模型 {config.model_name} 已退役，请在来源设置中选择可用的 GPT Image 模型")
            client = self.get_http_client(config)
            ref_paths = task.get_reference_paths()
            mask_path = task.mask_image_path
            if ref_paths:
                if not caps.get("reference"):
                    raise ValueError("当前模型未开启参考图编辑，请在来源的模型能力设置中启用参考图支持")
                transport = str(caps.get("reference_transport") or "multipart")
                ref_field = str(caps.get("reference_field") or "image")
                edit_endpoint = str(caps.get("edit_endpoint") or "/images/edits")
                prepared_refs = []
                for idx, ref_item in enumerate(ref_paths, start=1):
                    label = (
                        f"准备/上传参考图 ({idx}/{len(ref_paths)})"
                        if len(ref_paths) > 1
                        else "准备/上传参考图"
                    )
                    await self.report_progress(task, 2.0, 5.0, label)
                    prepared_refs.append(
                        await self._uploader.prepare_reference(
                            ref_item,
                            transport,
                            config,
                            client,
                            provider_headers=headers,
                        )
                    )
                prepared_mask = None
                if mask_path:
                    await self.report_progress(task, 2.5, 5.0, "准备局部重绘蒙版")
                    prepared_mask = await self._uploader.prepare_reference(
                        mask_path,
                        transport,
                        config,
                        client,
                        provider_headers=headers,
                    )
                await self.report_progress(
                    task,
                    3.0,
                    5.0,
                    f"正在调用 {config.source_name or config.name} / {config.model_display_name or config.model_name}",
                )
                if transport == "multipart":
                    generation_url = self.build_url(config.api_base_url, edit_endpoint, config)
                    multipart_headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
                    form_data = {
                        key: (json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list, bool)) else str(value))
                        for key, value in payload.items()
                        if value is not None
                    }
                    use_field = f"{ref_field}[]" if len(prepared_refs) > 1 and ref_field == "image" else ref_field
                    files_payload: list[tuple[str, tuple[str, bytes, str]]] = []
                    for p_ref in prepared_refs:
                        assert p_ref.data is not None
                        files_payload.append((use_field, (p_ref.filename, p_ref.data, p_ref.mime_type)))
                    if prepared_mask is not None:
                        assert prepared_mask.data is not None
                        mask_bytes = await asyncio.to_thread(ensure_mask_png_bytes, prepared_mask.data)
                        mask_name = prepared_mask.filename
                        if not mask_name.lower().endswith(".png"):
                            mask_name = f"{os.path.splitext(mask_name)[0]}.png"
                        files_payload.append(("mask", (mask_name, mask_bytes, "image/png")))
                    files_arg: object = (
                        {files_payload[0][0]: files_payload[0][1]} if len(files_payload) == 1 else files_payload
                    )
                    response = await client.post(
                        generation_url,
                        data=form_data,
                        files=files_arg,  # type: ignore[arg-type]
                        headers=multipart_headers,
                    )
                else:
                    if edit_endpoint and edit_endpoint != "/images/edits":
                        generation_url = self.build_url(config.api_base_url, edit_endpoint, config)
                    elif caps.get("edit_endpoint") and config.capabilities and "edit_endpoint" in config.capabilities:
                        generation_url = self.build_url(config.api_base_url, edit_endpoint, config)
                    json_payload = dict(payload)

                    def _encode_ref(p_item) -> str | None:
                        if transport == "url_only":
                            return p_item.url
                        if transport == "data_uri":
                            return p_item.url or p_item.data_uri
                        if transport == "base64_json":
                            return p_item.base64_data
                        raise ValueError(f"不支持的参考图传输方式: {transport}")

                    encoded_refs = [_encode_ref(p_ref) for p_ref in prepared_refs]
                    json_payload[ref_field] = encoded_refs[0] if len(encoded_refs) == 1 else encoded_refs
                    if prepared_mask is not None:
                        json_payload["mask"] = _encode_ref(prepared_mask)
                    response = await client.post(generation_url, json=json_payload, headers=headers)
            else:
                await self.report_progress(
                    task,
                    3.0,
                    5.0,
                    f"正在调用 {config.source_name or config.name} / {config.model_display_name or config.model_name}",
                )
                response = await client.post(generation_url, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
            duration_ms = int((time.perf_counter() - started_at) * 1000)

            os.makedirs(constants.GENERATIONS_DIR, exist_ok=True)
            image_refs = self._extract_image_refs(data, config.response_format)
            if not image_refs:
                polled = await self._poll_async_task_if_needed(data, client, headers, config, task=task)
                if polled is not None:
                    data = polled
                    image_refs = self._extract_image_refs(data, config.response_format)
                    duration_ms = int((time.perf_counter() - started_at) * 1000)
            if not image_refs:
                original = self.redact_secrets(
                    f"响应格式不匹配：当前使用「{config.response_format}」解析，未提取到图片。请检查设置的响应格式选项。原始响应: {str(data)[:500]}",
                    config,
                )
                diagnostic = self._build_diagnostic(
                    Category.CONTENT,
                    generation_url,
                    payload,
                    duration_ms,
                    source_info,
                    original,
                )
                return GenerationResult(
                    success=False,
                    error=original,
                    raw_response={"diagnostic": diagnostic},
                )
            await self.report_progress(task, 4.0, 5.0, f"下载并保存 {len(image_refs)} 张图片")
            image_paths = await self.save_image_refs(image_refs, task, config)

            diagnostic = self._build_diagnostic(
                Category.UNKNOWN,
                generation_url,
                payload,
                duration_ms,
                source_info,
                original=None,
            )
            return GenerationResult(
                success=True,
                image_paths=image_paths,
                raw_response={"data": data, "diagnostic": diagnostic},
            )
        except httpx.HTTPStatusError as exc:
            duration_ms = int((time.perf_counter() - started_at) * 1000)
            original = self.redact_secrets(self.format_http_status_error(exc), config)
            category = self.classify_status(exc.response.status_code)
            diagnostic = self._build_diagnostic(
                category,
                generation_url,
                payload,
                duration_ms,
                source_info,
                original,
                status_code=exc.response.status_code,
            )
            return GenerationResult(
                success=False,
                error=original,
                raw_response={"diagnostic": diagnostic},
            )
        except Exception as exc:
            duration_ms = int((time.perf_counter() - started_at) * 1000)
            original = self.redact_secrets(self.format_generation_exception(exc, generation_url, payload), config)
            category = self.classify_exception(exc)
            diagnostic = self._build_diagnostic(
                category,
                generation_url,
                payload,
                duration_ms,
                source_info,
                original,
            )
            return GenerationResult(
                success=False,
                error=original,
                raw_response={"diagnostic": diagnostic},
            )

    def _build_diagnostic(
        self,
        category: Category,
        url: str,
        payload: dict,
        duration_ms: int,
        source_info: dict,
        original: str | None,
        status_code: int | None = None,
    ) -> Diagnostic:
        fields: list[Field] = []
        fields.append(Field(name="URL", value=url, issue="请求地址"))
        if status_code is not None:
            fields.append(Field(name="HTTP status", value=str(status_code), issue="响应状态码"))
        for key, value in (payload or {}).items():
            if value in (None, ""):
                continue
            fields.append(Field(name=f"payload.{key}", value=str(value)[:200], issue="请求参数"))
        return Diagnostic(
            category=category,
            fields=tuple(fields),
            hint=self.hint_for_category(category) if original else "请求完成，图片已保存到本地。",
            original=original or "",
            platform=self.platform_id,
            source_id=source_info.get("name", ""),
        )

    def _extract_image_refs(self, data: dict, response_format: str = "openai") -> list[str]:
        """按指定的响应格式提取图片 URL/base64 列表。"""
        items = data.get("data", [])
        if response_format == "openai":
            if isinstance(items, list):
                return [
                    ref
                    for item in items
                    if isinstance(item, dict)
                    for ref in (item.get("url") or item.get("b64_json") or "",)
                    if ref
                ]
            return []
        if response_format == "minimax":
            if isinstance(items, dict) and "image_urls" in items:
                return [ref for ref in items["image_urls"] if ref]
            return []
        if response_format == "auto":
            return [ref for ref in (self._extract_auto(items) or self._extract_auto(data)) if ref]
        return []

    def _extract_async_task_id(self, data: dict) -> str:
        if not isinstance(data, dict):
            return ""
        for key in ("task_id", "taskId"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        nested = data.get("data")
        if isinstance(nested, dict):
            for key in ("task_id", "taskId", "id"):
                val = nested.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        status = str(data.get("status") or "").strip().lower()
        if status in {"pending", "queued", "running", "processing", "submitted", "in_progress"}:
            val = data.get("id")
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    async def _poll_async_task_if_needed(
        self,
        initial_data: dict,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        config: PlatformConfig,
        *,
        task: GenerationTask | None = None,
    ) -> dict | None:
        task_id = self._extract_async_task_id(initial_data)
        if not task_id:
            return None
        extra_cfg = config.extra_config if isinstance(config.extra_config, dict) else {}
        poll_template = str(extra_cfg.get("task_poll_endpoint") or "/tasks/{task_id}")
        poll_path = poll_template.replace("{task_id}", task_id)
        poll_url = self.build_url(config.api_base_url, poll_path, config)
        poll_interval = max(0.05, float(extra_cfg.get("poll_interval", 1.5)))
        timeout_sec = max(10.0, float(extra_cfg.get("timeout", constants.REQUEST_TIMEOUT)))
        deadline = time.monotonic() + timeout_sec
        poll_headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
        poll_count = 0

        while time.monotonic() < deadline:
            await asyncio.sleep(poll_interval)
            poll_count += 1
            if task is not None:
                await self.report_progress(
                    task,
                    min(3.9, 3.1 + poll_count * 0.05),
                    5.0,
                    f"轮询异步任务 {task_id[:16]}（第 {poll_count} 次）",
                )
            response = await client.get(poll_url, headers=poll_headers)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                continue
            refs = self._extract_image_refs(payload, config.response_format) or self._extract_image_refs(payload, "auto")
            if refs:
                return payload
            raw_nested = payload.get("data")
            nested = raw_nested if isinstance(raw_nested, dict) else {}
            status = str(payload.get("status") or nested.get("status") or "").strip().lower()
            if status in {"failed", "error", "cancelled", "canceled", "rejected"}:
                err_detail = payload.get("error") or payload.get("message") or nested.get("error") or status
                raise ValueError(f"异步生图任务失败（{task_id}）：{err_detail}")
            if status in {"completed", "succeeded", "success", "ready", "done"}:
                return payload
        raise httpx.ReadTimeout(f"等待异步生图任务 {task_id} 超时，请稍后在服务商处确认结果。")

    def _extract_auto(self, obj) -> list[str]:
        if not isinstance(obj, dict):
            return []
        for key in ("image_urls", "images", "urls", "output", "url", "image_url", "data", "result"):
            val = obj.get(key)
            if isinstance(val, str) and val:
                return [val]
            if isinstance(val, dict):
                nested = self._extract_auto(val)
                if nested:
                    return nested
            if isinstance(val, list) and val and isinstance(val[0], str):
                return [v for v in val if v]
            if isinstance(val, list) and val and isinstance(val[0], dict):
                refs = [
                    ref
                    for item in val
                    if isinstance(item, dict)
                    for ref in (item.get("url") or item.get("b64_json") or "",)
                    if ref
                ]
                if refs:
                    return refs
        return []

    def build_request_diagnostic(
        self,
        url: str,
        source: dict,
        model: dict,
        payload: dict,
        headers: dict,
        duration_ms: int,
        status: str,
        error: str | None = None,
        response_summary: str | None = None,
    ) -> dict:
        return {
            "request_url": url,
            "source": source,
            "model": model,
            "payload": payload,
            "headers": self.redact_headers(headers),
            "duration_ms": duration_ms,
            "status": status,
            "error": error,
            "response_summary": response_summary,
        }

    def format_http_status_error(self, exc: httpx.HTTPStatusError) -> str:
        response = exc.response
        message = response.text
        try:
            data = response.json()
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, dict):
                message = error.get("message") or message
            elif isinstance(error, str):
                message = error
        except ValueError:
            pass
        return f"HTTP错误 {response.status_code}: {message}"

    def format_generation_exception(self, exc: Exception, url: str = "", payload: dict | None = None) -> str:
        if isinstance(exc, httpx.ReadTimeout):
            message = "生成超时：中转站或模型生成图片太久没有返回结果。可以稍后重试，或换更小尺寸/更低质量。"
        elif isinstance(exc, httpx.ConnectTimeout):
            message = "连接超时：程序连不上中转站，请检查网络、代理或 Base URL。"
        elif isinstance(exc, httpx.ConnectError):
            message = "连接失败：无法连接到中转站，请检查网络、代理或 Base URL。"
        else:
            raw_message = str(exc).strip()
            message = raw_message or exc.__class__.__name__
        details = [message]
        if url:
            details.append(f"请求地址: {url}")
        if payload:
            payload_summary = {
                key: payload.get(key) for key in ("model", "size", "quality", "n") if payload.get(key) is not None
            }
            details.append("请求参数: " + ", ".join(f"{key}={value}" for key, value in payload_summary.items()))
        return "；".join(details)
