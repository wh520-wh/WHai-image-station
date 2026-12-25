"""Local / LAN ComfyUI native workflow adapter."""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from copy import deepcopy
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import httpx

from src.adapters.base import BaseAdapter, GenerationResult
from src.adapters.errors import Category, Diagnostic, Field
from src.config import constants
from src.config.utils import parse_json_dict
from src.managers.upload_manager import ImageUploadService
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask


def build_default_txt2img_workflow(
    *,
    prompt: str,
    negative_prompt: str,
    width: int,
    height: int,
    seed: int,
    batch_size: int,
    checkpoint: str,
    steps: int = 20,
    cfg: float = 7.0,
    sampler_name: str = "euler",
    scheduler: str = "normal",
) -> dict[str, Any]:
    return {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": sampler_name,
                "scheduler": scheduler,
                "denoise": 1.0,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0],
            },
        },
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
        "5": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": width, "height": height, "batch_size": batch_size},
        },
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": negative_prompt, "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "WHai", "images": ["8", 0]}},
    }


def build_default_img2img_workflow(
    *,
    prompt: str,
    negative_prompt: str,
    seed: int,
    checkpoint: str,
    reference_image: str,
    batch_size: int = 1,
    denoise: float = 0.65,
    steps: int = 20,
    cfg: float = 7.0,
    sampler_name: str = "euler",
    scheduler: str = "normal",
) -> dict[str, Any]:
    latent_ref = ["12", 0] if batch_size > 1 else ["11", 0]
    workflow: dict[str, Any] = {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": sampler_name,
                "scheduler": scheduler,
                "denoise": denoise,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": latent_ref,
            },
        },
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": negative_prompt, "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "WHai_i2i", "images": ["8", 0]}},
        "10": {"class_type": "LoadImage", "inputs": {"image": reference_image}},
        "11": {"class_type": "VAEEncode", "inputs": {"pixels": ["10", 0], "vae": ["4", 2]}},
    }
    if batch_size > 1:
        workflow["12"] = {
            "class_type": "RepeatLatentBatch",
            "inputs": {"samples": ["11", 0], "amount": batch_size},
        }
    return workflow


def render_workflow_template(template: dict[str, Any], variables: dict[str, Any]) -> dict[str, Any]:
    """Recursively substitute {{var}} placeholders while preserving numeric types."""

    def _substitute(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: _substitute(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_substitute(item) for item in value]
        if isinstance(value, str):
            stripped = value.strip()
            for key, replacement in variables.items():
                token = f"{{{{{key}}}}}"
                if stripped == token:
                    return replacement
            result = value
            for key, replacement in variables.items():
                token = f"{{{{{key}}}}}"
                if token in result:
                    result = result.replace(token, str(replacement))
            return result
        return value

    return _substitute(deepcopy(template))


class ComfyUIAdapter(BaseAdapter):
    platform_id = "comfyui"
    platform_name = "Local ComfyUI"

    def __init__(self):
        super().__init__()
        self._uploader = ImageUploadService()

    def get_params_schema(self) -> dict:
        return {}

    async def validate_config(self, config: PlatformConfig) -> bool:
        if not config.api_base_url:
            return False
        try:
            response = await self.get_http_client(config).get(
                self.build_url(config.api_base_url, "/system_stats", config),
                headers=self.build_headers(config),
            )
            return 200 <= response.status_code < 300
        except Exception:
            return False

    async def upload_reference_image(
        self,
        reference: str,
        config: PlatformConfig,
        client: httpx.AsyncClient,
        headers: dict[str, str],
    ) -> str:
        data, mime_type, filename = await self._uploader.load_reference_bytes(reference, client)
        upload_headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
        response = await client.post(
            self.build_url(config.api_base_url, "/upload/image", config),
            data={"type": "input", "overwrite": "true"},
            files={"image": (filename, data, mime_type)},
            headers=upload_headers,
        )
        response.raise_for_status()
        payload = response.json()
        name = str(payload.get("name") or "").strip()
        subfolder = str(payload.get("subfolder") or "").strip()
        if not name:
            raise ValueError(f"ComfyUI 上传参考图未返回文件名: {payload}")
        return f"{subfolder}/{name}" if subfolder else name

    def _resolve_workflow(
        self,
        task: GenerationTask,
        config: PlatformConfig,
        uploaded_references: list[str] | None = None,
        uploaded_mask: str = "",
    ) -> dict[str, Any]:
        uploaded_refs = list(uploaded_references or [])
        uploaded_reference = uploaded_refs[0] if uploaded_refs else ""
        params = task.params or {}
        size = str(params.get("size") or "1024x1024").lower().replace("×", "x")
        parts = size.split("x")
        width = int(parts[0]) if len(parts) == 2 and parts[0].isdigit() else 1024
        height = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else 1024
        batch_size = max(1, int(params.get("n", 1)))
        raw_seed = params.get("seed")
        seed = int(raw_seed) if raw_seed not in (None, "") else random.randint(0, 2**31 - 1)

        extra_cfg = parse_json_dict(config.extra_config)
        extra_body = {}
        if isinstance(config.capabilities.get("extra_body"), dict):
            extra_body.update(config.capabilities["extra_body"])
        if isinstance(params.get("extra_body"), dict):
            extra_body.update(params["extra_body"])

        steps = int(extra_body.get("steps", extra_cfg.get("steps", 20)))
        cfg = float(extra_body.get("cfg", extra_cfg.get("cfg", 7.0)))
        denoise = float(extra_body.get("denoise", extra_cfg.get("denoise", 0.65 if uploaded_reference else 1.0)))
        sampler_name = str(extra_body.get("sampler_name", extra_cfg.get("sampler_name", "euler")))
        scheduler = str(extra_body.get("scheduler", extra_cfg.get("scheduler", "normal")))
        checkpoint = config.model_name or str(extra_cfg.get("checkpoint") or "v1-5-pruned-emaonly.safetensors")

        custom_workflow = extra_body.get("workflow_json") or extra_cfg.get("workflow_json")
        if isinstance(custom_workflow, str) and custom_workflow.strip():
            custom_workflow = json.loads(custom_workflow)
        if isinstance(custom_workflow, dict) and custom_workflow:
            variables: dict[str, Any] = {
                "prompt": task.prompt,
                "negative_prompt": task.negative_prompt or "",
                "width": width,
                "height": height,
                "seed": seed,
                "batch_size": batch_size,
                "checkpoint": checkpoint,
                "reference_image": uploaded_reference,
                "reference_images": uploaded_refs,
                "mask_image": uploaded_mask,
                "denoise": denoise,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": sampler_name,
                "scheduler": scheduler,
            }
            for idx, ref_name in enumerate(uploaded_refs, start=1):
                variables[f"reference_image_{idx}"] = ref_name
            return render_workflow_template(custom_workflow, variables)

        if uploaded_reference:
            return build_default_img2img_workflow(
                prompt=task.prompt,
                negative_prompt=task.negative_prompt or "",
                seed=seed,
                checkpoint=checkpoint,
                reference_image=uploaded_reference,
                batch_size=batch_size,
                denoise=denoise,
                steps=steps,
                cfg=cfg,
                sampler_name=sampler_name,
                scheduler=scheduler,
            )
        return build_default_txt2img_workflow(
            prompt=task.prompt,
            negative_prompt=task.negative_prompt or "",
            width=width,
            height=height,
            seed=seed,
            batch_size=batch_size,
            checkpoint=checkpoint,
            steps=steps,
            cfg=cfg,
            sampler_name=sampler_name,
            scheduler=scheduler,
        )

    async def generate(self, task: GenerationTask, config: PlatformConfig) -> GenerationResult:
        prompt_url = self.build_url(config.api_base_url, "/prompt", config)
        headers = self.build_headers(config)
        started_at = time.perf_counter()
        try:
            client = self.get_http_client(config)
            uploaded_refs: list[str] = []
            ref_paths = task.get_reference_paths()
            for idx, ref_item in enumerate(ref_paths, start=1):
                label = f"上传参考图到 ComfyUI ({idx}/{len(ref_paths)})" if len(ref_paths) > 1 else "上传参考图到 ComfyUI"
                await self.report_progress(task, 2.0, 5.0, label)
                uploaded_refs.append(await self.upload_reference_image(ref_item, config, client, headers))
            uploaded_mask = ""
            if task.mask_image_path:
                await self.report_progress(task, 2.5, 5.0, "上传蒙版到 ComfyUI")
                uploaded_mask = await self.upload_reference_image(task.mask_image_path, config, client, headers)

            workflow = self._resolve_workflow(
                task,
                config,
                uploaded_references=uploaded_refs,
                uploaded_mask=uploaded_mask,
            )
            await self.report_progress(task, 3.0, 5.0, f"提交 ComfyUI 工作流 ({config.model_name})")
            client_id = f"whai-{uuid4().hex[:12]}"
            submit_resp = await client.post(
                prompt_url,
                json={"prompt": workflow, "client_id": client_id},
                headers=headers,
            )
            submit_resp.raise_for_status()
            submit_data = submit_resp.json()
            if submit_data.get("error"):
                raise ValueError(f"ComfyUI 工作流校验失败: {submit_data['error']}")
            prompt_id = str(submit_data.get("prompt_id") or "").strip()
            if not prompt_id:
                raise ValueError(f"ComfyUI 未返回 prompt_id: {submit_data}")

            history_url = self.build_url(config.api_base_url, f"/history/{prompt_id}", config)
            extra_cfg = parse_json_dict(config.extra_config)
            poll_interval = max(0.05, float(extra_cfg.get("poll_interval", 1.0)))
            timeout_sec = max(10.0, float(extra_cfg.get("timeout", constants.REQUEST_TIMEOUT)))
            deadline = time.monotonic() + timeout_sec
            entry: dict[str, Any] | None = None
            poll_count = 0

            while time.monotonic() < deadline:
                poll_count += 1
                await self.report_progress(
                    task,
                    min(3.9, 3.1 + poll_count * 0.05),
                    5.0,
                    f"等待 ComfyUI 出图（第 {poll_count} 次轮询）",
                )
                poll_resp = await client.get(history_url, headers=headers)
                poll_resp.raise_for_status()
                history_data = poll_resp.json()
                if isinstance(history_data, dict) and prompt_id in history_data:
                    candidate = history_data[prompt_id]
                    status_info = candidate.get("status") if isinstance(candidate, dict) else {}
                    if isinstance(status_info, dict) and status_info.get("status_str") == "error":
                        messages = status_info.get("messages") or []
                        raise ValueError(f"ComfyUI 执行失败: {messages}")
                    outputs = candidate.get("outputs") if isinstance(candidate, dict) else None
                    if outputs or (isinstance(status_info, dict) and status_info.get("completed")):
                        entry = candidate
                        break
                await asyncio.sleep(poll_interval)

            if not entry:
                raise TimeoutError("等待 ComfyUI 出图超时，请检查 ComfyUI 队列状态。")

            image_urls: list[str] = []
            for node_out in (entry.get("outputs") or {}).values():
                if not isinstance(node_out, dict):
                    continue
                for img in node_out.get("images") or []:
                    if not isinstance(img, dict) or not img.get("filename"):
                        continue
                    query = urlencode(
                        {
                            "filename": img["filename"],
                            "subfolder": img.get("subfolder", ""),
                            "type": img.get("type", "output"),
                        }
                    )
                    image_urls.append(f"{self.build_url(config.api_base_url, '/view', config)}?{query}")

            if not image_urls:
                raise ValueError("ComfyUI 工作流已结束，但未产生任何输出图片（请确认包含 SaveImage 节点）。")

            os.makedirs(constants.GENERATIONS_DIR, exist_ok=True)
            await self.report_progress(task, 4.0, 5.0, f"下载并保存 {len(image_urls)} 张图片")
            paths = await self.save_image_refs(image_urls, task, config)
            duration_ms = int((time.perf_counter() - started_at) * 1000)
            diagnostic = Diagnostic(
                category=Category.UNKNOWN,
                fields=(
                    Field("URL", prompt_url, "请求地址"),
                    Field("模型", config.model_name, "Checkpoint"),
                    Field("prompt_id", prompt_id, "ComfyUI 任务 ID"),
                    Field("耗时", f"{duration_ms}ms", "请求耗时"),
                ),
                hint="ComfyUI 生成完成，图片已保存到本地。",
                original="",
                platform=self.platform_id,
                source_id=config.source_name or config.name,
            )
            return GenerationResult(
                success=True,
                image_paths=paths,
                raw_response={"prompt_id": prompt_id, "diagnostic": diagnostic},
            )
        except httpx.HTTPStatusError as exc:
            category = self.classify_status(exc.response.status_code)
            original = self.redact_secrets(
                f"ComfyUI HTTP {exc.response.status_code}: {exc.response.text[:1000]}",
                config,
            )
            diagnostic = Diagnostic(
                category=category,
                fields=(Field("URL", prompt_url, "请求地址"), Field("HTTP status", str(exc.response.status_code), "状态码")),
                hint="请确认本地 ComfyUI 已启动且地址、端口与 Checkpoint 名称正确。",
                original=original,
                platform=self.platform_id,
                source_id=config.source_name or config.name,
            )
            return GenerationResult(success=False, error=original, raw_response={"diagnostic": diagnostic})
        except Exception as exc:
            category = Category.CONTENT if isinstance(exc, (ValueError, json.JSONDecodeError)) else self.classify_exception(exc)
            original = self.redact_secrets(str(exc) or exc.__class__.__name__, config)
            diagnostic = Diagnostic(
                category=category,
                fields=(Field("URL", prompt_url, "请求地址"), Field("模型", config.model_name, "Checkpoint")),
                hint="请确认 ComfyUI 服务运行正常，自定义工作流包含有效节点。",
                original=original,
                platform=self.platform_id,
                source_id=config.source_name or config.name,
            )
            return GenerationResult(success=False, error=original, raw_response={"diagnostic": diagnostic})
