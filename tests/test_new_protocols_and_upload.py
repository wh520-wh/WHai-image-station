"""Tests for New-API/One-API protocols, reference transports, and pluggable upload service."""

from __future__ import annotations

import base64
import io

import httpx
import pytest
from PIL import Image

from src.adapters.native_adapters import GeminiGenerateContentAdapter
from src.adapters.openai_adapter import OpenAIAdapter
from src.adapters.openai_chat_image_adapter import OpenAIChatImageAdapter
from src.config import constants
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask


def _png_bytes(color: str = "blue") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color).save(buf, format="PNG")
    return buf.getvalue()


def _png_b64(color: str = "blue") -> str:
    return base64.b64encode(_png_bytes(color)).decode("ascii")


class FakeResponse:
    def __init__(self, status_code: int = 200, json_data=None, content: bytes = b"", text: str = ""):
        self.status_code = status_code
        self._json_data = json_data
        self.content = content
        self.text = text or (str(json_data) if json_data is not None else "")

    def raise_for_status(self):
        if self.status_code >= 400:
            req = httpx.Request("POST", "https://relay.test")
            resp = httpx.Response(self.status_code, text=self.text, request=req)
            raise httpx.HTTPStatusError("http error", request=req, response=resp)

    def json(self):
        if self._json_data is None:
            raise ValueError("not json")
        return self._json_data


@pytest.mark.asyncio
async def test_openai_chat_image_adapter_t2i_and_reference_data_uri(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))
    ref_file = tmp_path / "ref.png"
    ref_file.write_bytes(_png_bytes("red"))

    captured = {}

    class Client:
        async def post(self, url, json=None, headers=None, **kwargs):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": f"Here is your image:\n![result](data:image/png;base64,{_png_b64('green')})"
                            }
                        }
                    ]
                },
            )

    adapter = OpenAIChatImageAdapter()
    monkeypatch.setattr(adapter, "get_http_client", lambda cfg: Client())
    config = PlatformConfig(
        id="openai_chat_image",
        name="New-API Chat",
        api_base_url="https://relay.example.com/v1",
        api_key="sk-secret-key",
        model_name="gpt-4o-image",
        interface_type="openai_chat_image",
        capabilities={"reference": True, "reference_transport": "data_uri", "extra_body": {"watermark": False}},
    )
    task = GenerationTask(
        prompt="turn this into watercolor",
        reference_image_path=str(ref_file),
        params={"size": "16:9", "quality": "2K", "n": 1},
    )

    result = await adapter.generate(task, config)
    assert result.success is True
    assert result.image_paths and len(result.image_paths) == 1
    assert captured["url"] == "https://relay.example.com/v1/chat/completions"
    assert captured["json"]["watermark"] is False
    user_content = captured["json"]["messages"][0]["content"]
    assert isinstance(user_content, list)
    assert user_content[1]["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_gemini_generate_content_adapter_handles_inline_data_and_reference(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))
    ref_file = tmp_path / "ref.png"
    ref_file.write_bytes(_png_bytes("yellow"))

    captured = {}

    class Client:
        async def post(self, url, json=None, headers=None, **kwargs):
            captured["url"] = url
            captured["json"] = json
            return FakeResponse(
                200,
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"inline_data": {"mime_type": "image/png", "data": _png_b64("purple")}}
                                ]
                            }
                        }
                    ]
                },
            )

    adapter = GeminiGenerateContentAdapter()
    monkeypatch.setattr(adapter, "get_http_client", lambda cfg: Client())
    config = PlatformConfig(
        id="gemini_generate_content",
        name="New-API Gemini",
        api_base_url="https://relay.example.com/v1beta",
        api_key="AIza-relay-secret",
        auth_preset="gemini",
        model_name="gemini-2.5-flash-image",
        interface_type="gemini_generate_content",
    )
    task = GenerationTask(
        prompt="studio product shot",
        reference_image_path=str(ref_file),
        params={"size": "16:9", "quality": "2K", "n": 1},
    )

    result = await adapter.generate(task, config)
    assert result.success is True
    assert result.image_paths and len(result.image_paths) == 1
    assert captured["url"] == "https://relay.example.com/v1beta/models/gemini-2.5-flash-image:generateContent"
    parts = captured["json"]["contents"][0]["parts"]
    assert len(parts) == 2 and "inlineData" in parts[1]
    assert captured["json"]["generationConfig"]["imageConfig"] == {"aspectRatio": "16:9", "imageSize": "2K"}


@pytest.mark.asyncio
async def test_openai_adapter_non_gpt_relay_supports_url_only_upload_and_extra_body(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))
    ref_file = tmp_path / "ref.png"
    ref_file.write_bytes(_png_bytes("orange"))

    calls = []

    class Client:
        async def post(self, url, json=None, data=None, files=None, headers=None, **kwargs):
            calls.append({"url": url, "json": json, "data": data, "files": files, "headers": headers})
            if url.endswith("/upload"):
                return FakeResponse(200, {"data": {"url": "https://cdn.enterprise.test/u/abc.png"}})
            return FakeResponse(200, {"data": [{"b64_json": _png_b64("cyan")}]})

    adapter = OpenAIAdapter()
    monkeypatch.setattr(adapter, "get_http_client", lambda cfg: Client())
    config = PlatformConfig(
        id="openai",
        name="Enterprise Image API",
        api_base_url="https://biz.example.com/v1",
        api_key="sk-biz",
        model_name="flux-kontext-pro",
        interface_type="openai_images",
        response_format="openai",
        capabilities={
            "reference": True,
            "reference_transport": "url_only",
            "reference_field": "image_url",
            "extra_body": {"guidance_scale": 3.5},
        },
        upload_config={
            "mode": "custom_http",
            "upload_url": "https://files.enterprise.test/upload",
            "file_field": "image",
            "response_url_path": "data.url",
        },
    )
    task = GenerationTask(
        prompt="keep subject, snowy forest background",
        reference_image_path=str(ref_file),
        params={"size": "1024x1024", "quality": "high", "n": 1},
    )

    result = await adapter.generate(task, config)
    assert result.success is True
    assert len(calls) == 2
    assert calls[0]["url"] == "https://files.enterprise.test/upload"
    assert "image" in calls[0]["files"]
    assert calls[1]["url"] == "https://biz.example.com/v1/images/generations"
    assert calls[1]["json"]["image_url"] == "https://cdn.enterprise.test/u/abc.png"
    assert calls[1]["json"]["guidance_scale"] == 3.5


@pytest.mark.asyncio
async def test_openai_adapter_provider_files_upload_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))
    ref_file = tmp_path / "ref.png"
    ref_file.write_bytes(_png_bytes("teal"))

    calls = []

    class Client:
        async def post(self, url, json=None, data=None, files=None, headers=None, **kwargs):
            calls.append({"url": url, "json": json, "data": data, "files": files, "headers": headers})
            if url.endswith("/files"):
                return FakeResponse(200, {"url": "https://relay.example.com/files/f-123.png"})
            return FakeResponse(200, {"data": [{"b64_json": _png_b64("lime")}]})

    adapter = OpenAIAdapter()
    monkeypatch.setattr(adapter, "get_http_client", lambda cfg: Client())
    config = PlatformConfig(
        id="openai",
        name="Relay Files",
        api_base_url="https://relay.example.com/v1",
        api_key="sk-relay",
        model_name="seededit-3.0",
        interface_type="openai_images",
        capabilities={"reference": True, "reference_transport": "url_only", "reference_field": "image"},
        upload_config={"mode": "provider_files", "endpoint": "/files"},
    )
    task = GenerationTask(prompt="enhance lighting", reference_image_path=str(ref_file), params={"size": "1024x1024"})

    result = await adapter.generate(task, config)
    assert result.success is True
    assert calls[0]["url"] == "https://relay.example.com/v1/files"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-relay"
    assert calls[1]["json"]["image"] == "https://relay.example.com/files/f-123.png"


@pytest.mark.asyncio
async def test_openai_adapter_polls_async_tasks_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))

    poll_count = 0

    class Client:
        async def post(self, url, json=None, headers=None, **kwargs):
            return FakeResponse(200, {"task_id": "tsk-42", "status": "pending"})

        async def get(self, url, headers=None, **kwargs):
            nonlocal poll_count
            poll_count += 1
            assert url == "https://api.site/v1/tasks/tsk-42"
            if poll_count == 1:
                return FakeResponse(200, {"task_id": "tsk-42", "status": "processing"})
            return FakeResponse(200, {"task_id": "tsk-42", "status": "completed", "data": [{"b64_json": _png_b64("green")}]})

    adapter = OpenAIAdapter()
    monkeypatch.setattr(adapter, "get_http_client", lambda cfg: Client())
    config = PlatformConfig(
        id="openai",
        name="ApiSite Async",
        api_base_url="https://api.site/v1",
        api_key="sk-test",
        model_name="gpt-image-2.6",
        interface_type="openai_images",
        response_format="auto",
        extra_config={"poll_interval": 0.05},
    )
    res = await adapter.generate(GenerationTask(prompt="tea cup", params={"size": "1024x1024", "n": 1}), config)
    assert res.success is True
    assert poll_count == 2
    assert res.image_paths and len(res.image_paths) == 1
