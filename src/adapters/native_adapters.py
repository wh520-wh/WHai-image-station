"""Native image APIs; provider payloads are deliberately kept separate."""

import asyncio
import re
import time
from urllib.parse import urlsplit

import httpx

from src.adapters.base import BaseAdapter, GenerationResult
from src.adapters.errors import Category, Diagnostic, Field
from src.config.providers import model_capabilities
from src.managers.upload_manager import ImageUploadService
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask

_GEMINI_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")


class NativeImageAdapter(BaseAdapter):
    def __init__(self):
        super().__init__()
        self._uploader = ImageUploadService()
    def get_params_schema(self) -> dict:
        return {}

    async def validate_config(self, config: PlatformConfig) -> bool:
        return bool(config.api_key and config.model_name and urlsplit(config.api_base_url).scheme in {"http", "https"})

    async def generate(self, task: GenerationTask, config: PlatformConfig) -> GenerationResult:
        try:
            refs = await self.request_images(task, config)
            await self.report_progress(task, 4.0, 5.0, f"下载并保存 {len(refs)} 张图片")
            paths = await self.save_image_refs(refs, task, config)
            return GenerationResult(success=True, image_paths=paths)
        except Exception as exc:
            category = (
                self.classify_status(exc.response.status_code)
                if isinstance(exc, httpx.HTTPStatusError)
                else self.classify_exception(exc)
            )
            if isinstance(exc, ValueError):
                category = Category.CONTENT
            original = str(exc)
            if isinstance(exc, httpx.HTTPStatusError):
                original = f"HTTP {exc.response.status_code}：{exc.response.text[:1000]}"
            original = self.redact_secrets(original, config)
            diagnostic = Diagnostic(
                category=category,
                fields=(Field("来源", config.name, ""), Field("模型", config.model_name, "")),
                hint=self.hint_for_category(category),
                original=original,
                platform=self.platform_id,
                source_id=config.source_id,
            )
            return GenerationResult(success=False, error=original, raw_response={"diagnostic": diagnostic})

    async def request_images(self, task: GenerationTask, config: PlatformConfig) -> list[str]:
        raise NotImplementedError


class GeminiAdapter(NativeImageAdapter):
    platform_id = "gemini"
    platform_name = "Google Gemini"

    async def validate_config(self, config: PlatformConfig) -> bool:
        if not await super().validate_config(config):
            return False
        response = await self.get_http_client(config).get(
            self.build_url(config.api_base_url, f"/models/{config.model_name}"),
            headers=self.build_headers(config),
        )
        response.raise_for_status()
        return True

    async def request_images(self, task: GenerationTask, config: PlatformConfig) -> list[str]:
        image_size = task.params.get("quality", "1K")
        if image_size not in model_capabilities("gemini", config.model_name)["qualities"]:
            raise ValueError("当前模型不支持这个分辨率，请选择可用选项。")
        prompt_text = task.prompt
        ref_paths = task.get_reference_paths()
        if task.mask_image_path:
            prompt_text = (
                f"{prompt_text}\n\n"
                "Inpainting mask instruction: The final attached image is the edit mask; "
                "only regenerate the masked/transparent regions while preserving all other areas."
            )
        parts = [{"type": "text", "text": prompt_text}]
        client = self.get_http_client(config)
        headers = self.build_headers(config)
        for idx, ref_item in enumerate(ref_paths, start=1):
            label = f"准备参考图 ({idx}/{len(ref_paths)})" if len(ref_paths) > 1 else "准备参考图"
            await self.report_progress(task, 2.0, 5.0, label)
            prepared = await self._uploader.prepare_reference(
                ref_item,
                "base64_json",
                config,
                client,
                provider_headers=headers,
            )
            parts.append({"type": "image", "data": prepared.base64_data, "mime_type": prepared.mime_type})
        if task.mask_image_path:
            await self.report_progress(task, 2.5, 5.0, "准备局部重绘蒙版")
            prepared_mask = await self._uploader.prepare_reference(
                task.mask_image_path,
                "base64_json",
                config,
                client,
                provider_headers=headers,
            )
            parts.append({"type": "image", "data": prepared_mask.base64_data, "mime_type": prepared_mask.mime_type})
        payload = {
            "model": config.model_name,
            "input": parts,
            "response_format": {
                "type": "image",
                "aspect_ratio": task.params.get("size", "1:1"),
                "image_size": image_size,
            },
        }
        for extra in (config.capabilities.get("extra_body"), (task.params or {}).get("extra_body")):
            if isinstance(extra, dict):
                payload.update(extra)
        await self.report_progress(task, 3.0, 5.0, f"正在调用 {config.source_name or config.name} / {config.model_name}")
        response = await client.post(
            self.build_url(config.api_base_url, "/interactions"),
            json=payload,
            headers=headers,
        )
        response.raise_for_status()
        data = response.json()
        refs = []
        for step in data.get("steps", []):
            if step.get("type") != "model_output":
                continue
            for block in step.get("content", []):
                if block.get("type") == "image" and block.get("data"):
                    refs.append(block["data"])
        return refs


class MiniMaxAdapter(NativeImageAdapter):
    platform_id = "minimax"
    platform_name = "MiniMax"

    async def request_images(self, task: GenerationTask, config: PlatformConfig) -> list[str]:
        payload = {
            "model": config.model_name,
            "prompt": task.prompt,
            "aspect_ratio": task.params.get("size", "1:1"),
            "n": int(task.params.get("n", 1)),
            "response_format": "url",
        }
        if len(task.prompt) > 1500:
            raise ValueError("MiniMax 提示词不能超过 1500 字符")
        if task.params.get("seed") not in (None, ""):
            payload["seed"] = int(task.params["seed"])
        ref_paths = task.get_reference_paths()
        if task.mask_image_path:
            raise ValueError("MiniMax 接口暂不支持局部重绘蒙版（mask），请改用 OpenAI / Gemini 节点。")
        if ref_paths:
            subjects = []
            client = self.get_http_client(config)
            headers = self.build_headers(config)
            for idx, ref_item in enumerate(ref_paths, start=1):
                await self.report_progress(task, 2.0, 5.0, f"准备参考图 ({idx}/{len(ref_paths)})")
                prepared = await self._uploader.prepare_reference(
                    ref_item,
                    "data_uri",
                    config,
                    client,
                    provider_headers=headers,
                )
                subjects.append({"type": "character", "image_file": prepared.url or prepared.data_uri})
            payload["subject_reference"] = subjects
        await self.report_progress(task, 3.0, 5.0, f"正在调用 {config.source_name or config.name} / {config.model_name}")
        response = await self.get_http_client(config).post(
            self.build_url(config.api_base_url, "/image_generation"),
            json=payload,
            headers=self.build_headers(config),
        )
        response.raise_for_status()
        data = response.json()
        if data.get("base_resp", {}).get("status_code", 0) != 0:
            raise ValueError(data["base_resp"].get("status_msg", "MiniMax 生成失败"))
        return data.get("data", {}).get("image_urls", [])


class FluxAdapter(NativeImageAdapter):
    platform_id = "bfl"
    platform_name = "Black Forest Labs"

    async def request_images(self, task: GenerationTask, config: PlatformConfig) -> list[str]:
        width, height = (int(value) for value in task.params.get("size", "1024x1024").split("x"))
        if width % 16 or height % 16 or not (256 <= width <= 2048 and 256 <= height <= 2048):
            raise ValueError("FLUX 尺寸须为 16 的倍数，宽高需在 256–2048 之间")
        payload = {"prompt": task.prompt, "width": width, "height": height}
        if task.params.get("seed") not in (None, ""):
            payload["seed"] = int(task.params["seed"])
        if task.reference_image_path:
            raise ValueError("当前 FLUX 预设支持文生图，请选择 OpenAI 或 Gemini 进行参考图编辑")
        client = self.get_http_client(config)
        headers = self.build_headers(config)
        response = await client.post(
            self.build_url(config.api_base_url, f"/{config.model_name}"), json=payload, headers=headers
        )
        response.raise_for_status()
        polling_url = response.json().get("polling_url")
        if not polling_url:
            raise ValueError("FLUX 未返回任务查询地址")
        origin = urlsplit(config.api_base_url)
        target = urlsplit(polling_url)
        trusted = target.hostname and (target.hostname == origin.hostname or target.hostname.endswith(".bfl.ai"))
        if target.scheme != "https" or not trusted:
            raise ValueError("FLUX 返回了不受信任的任务查询地址")
        deadline = time.monotonic() + 300
        poll_count = 0
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            poll_count += 1
            await self.report_progress(task, min(3.9, 3.1 + poll_count * 0.04), 5.0, f"轮询 FLUX 任务（第 {poll_count} 次）")
            response = await client.get(polling_url, headers=headers)
            response.raise_for_status()
            result = response.json()
            if result.get("status") == "Ready":
                return [result.get("result", {}).get("sample", "")]
            if result.get("status") in {"Error", "Failed", "Request Moderated", "Content Moderated"}:
                raise ValueError(f"FLUX 任务未完成：{result.get('status')}")
        raise httpx.ReadTimeout("FLUX 等待结果超过 5 分钟，请先在服务商处查询任务结果")


class GeminiGenerateContentAdapter(NativeImageAdapter):
    """Classic Gemini :generateContent image endpoint (widely used by New-API / One-API relays)."""

    platform_id = "gemini_generate_content"
    platform_name = "Google Gemini · generateContent"

    async def validate_config(self, config: PlatformConfig) -> bool:
        if not await super().validate_config(config):
            return False
        try:
            client = self.get_http_client(config)
            headers = self.build_headers(config)
            model_path = config.model_name if config.model_name.startswith("models/") else f"models/{config.model_name}"
            response = await client.get(self.build_url(config.api_base_url, f"/{model_path}"), headers=headers)
            if 200 <= response.status_code < 300:
                return True
            fallback = await client.get(self.build_url(config.api_base_url, "/models"), headers=headers)
            return 200 <= fallback.status_code < 300
        except Exception:
            return False

    async def request_images(self, task: GenerationTask, config: PlatformConfig) -> list[str]:
        caps = config.capabilities or model_capabilities("gemini_generate_content", config.model_name)
        params = task.params or {}
        image_size = str(params.get("quality") or caps["qualities"][0])
        aspect_ratio = str(params.get("size") or caps["sizes"][0])

        prompt_text = task.prompt
        ref_paths = task.get_reference_paths()
        if task.mask_image_path:
            prompt_text = (
                f"{prompt_text}\n\n"
                "Inpainting mask instruction: The final attached image is the edit mask; "
                "only regenerate the masked/transparent regions while preserving all other areas."
            )
        parts: list[dict] = [{"text": prompt_text}]
        client = self.get_http_client(config)
        headers = self.build_headers(config)
        if ref_paths:
            if not caps.get("reference", True):
                raise ValueError("当前模型未开启参考图支持，请在来源的模型能力设置中启用参考图。")
            for idx, ref_item in enumerate(ref_paths, start=1):
                label = f"准备参考图 ({idx}/{len(ref_paths)})" if len(ref_paths) > 1 else "准备参考图"
                await self.report_progress(task, 2.0, 5.0, label)
                prepared = await self._uploader.prepare_reference(
                    ref_item,
                    "base64_json",
                    config,
                    client,
                    provider_headers=headers,
                )
                parts.append({"inlineData": {"mimeType": prepared.mime_type, "data": prepared.base64_data}})
        if task.mask_image_path:
            await self.report_progress(task, 2.5, 5.0, "准备局部重绘蒙版")
            prepared_mask = await self._uploader.prepare_reference(
                task.mask_image_path,
                "base64_json",
                config,
                client,
                provider_headers=headers,
            )
            parts.append({"inlineData": {"mimeType": prepared_mask.mime_type, "data": prepared_mask.base64_data}})

        image_config: dict[str, str] = {}
        if aspect_ratio:
            image_config["aspectRatio"] = aspect_ratio
        if image_size and image_size not in {"auto", "default"}:
            image_config["imageSize"] = image_size

        generation_config: dict = {"responseModalities": ["IMAGE", "TEXT"]}
        if image_config:
            generation_config["imageConfig"] = image_config

        payload: dict = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": generation_config,
        }
        for extra in (caps.get("extra_body"), params.get("extra_body")):
            if isinstance(extra, dict):
                payload.update(extra)

        model_path = config.model_name if config.model_name.startswith("models/") else f"models/{config.model_name}"
        await self.report_progress(task, 3.0, 5.0, f"正在调用 {config.source_name or config.name} / {config.model_name}")
        response = await client.post(
            self.build_url(config.api_base_url, f"/{model_path}:generateContent"),
            json=payload,
            headers=headers,
        )
        response.raise_for_status()
        data = response.json()

        refs: list[str] = []
        for candidate in data.get("candidates") or []:
            content = candidate.get("content") if isinstance(candidate, dict) else {}
            for part in (content or {}).get("parts") or []:
                if not isinstance(part, dict):
                    continue
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict) and inline.get("data"):
                    mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
                    refs.append(f"data:{mime};base64,{inline['data']}")
                elif isinstance(part.get("text"), str):
                    for match in _GEMINI_MD_IMG_RE.findall(part["text"]):
                        refs.append(match)
        return refs
