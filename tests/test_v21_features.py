"""Tests for v2.1 features: multi-image reference, mask inpainting, MCP progress/cancel, CLI spinner."""

from __future__ import annotations

import asyncio
import base64
import io
from pathlib import Path

import httpx
import pytest
from PIL import Image

from src.adapters.base import GenerationResult
from src.adapters.comfyui_adapter import ComfyUIAdapter
from src.adapters.native_adapters import GeminiGenerateContentAdapter
from src.adapters.openai_adapter import OpenAIAdapter
from src.adapters.openai_chat_image_adapter import OpenAIChatImageAdapter
from src.cli.local_output import parse_inline_references
from src.cli.repl import ReplState, handle_prompt_generation, handle_slash_command
from src.cli.spinner import TerminalSpinner
from src.config import constants, encryption
from src.config.generation import MAX_REFERENCE_IMAGES, generation_options
from src.managers import image_assets
from src.managers.generation_service import open_database
from src.mcp.server import McpStdioServer
from src.models.platform_config import PlatformConfig
from src.models.task import GenerationTask


def _make_png(path: Path, color: tuple[int, int, int, int] = (40, 100, 70, 255), size=(64, 64)) -> Path:
    img = Image.new("RGBA", size, color)
    img.save(path, "PNG")
    return path


def _png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGBA", (32, 32), (80, 140, 110, 255)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_generation_options_multi_ref_and_mask_validation(tmp_path):
    r1 = _make_png(tmp_path / "r1.png")
    r2 = _make_png(tmp_path / "r2.png")
    mask = _make_png(tmp_path / "mask.png")

    opts = generation_options(
        "openai_images",
        "gpt-image-2",
        {"prompt": "fusion", "references": [str(r1), str(r2), str(r1)], "mask": str(mask)},
        strict_reference=True,
    )
    assert opts["reference_image_paths"] == [str(r1), str(r2)]
    assert opts["reference_image_path"] == str(r1)
    assert opts["mask_image_path"] == str(mask)

    with pytest.raises(ValueError, match="至少提供一张参考图"):
        generation_options(
            "openai_images",
            "gpt-image-2",
            {"prompt": "mask only", "mask": str(mask)},
            strict_reference=True,
        )

    many = [str(_make_png(tmp_path / f"img_{i}.png")) for i in range(MAX_REFERENCE_IMAGES + 1)]
    with pytest.raises(ValueError, match="最多支持"):
        generation_options(
            "openai_images",
            "gpt-image-2",
            {"prompt": "too many", "references": many},
            strict_reference=True,
        )


def test_mask_rendering_and_png_normalization(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "generations"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumbnails"))
    base = _make_png(tmp_path / "base.png", color=(20, 30, 40, 255), size=(100, 80))

    mask_path = image_assets.render_mask_from_strokes(
        str(base),
        [
            {"points": [[0.5, 0.5], [0.6, 0.5]], "radius": 0.1, "erase": False},
            {"points": [[0.6, 0.5]], "radius": 0.05, "erase": True},
        ],
    )
    with Image.open(mask_path) as mask_img:
        assert mask_img.format == "PNG"
        assert mask_img.mode == "RGBA"
        assert mask_img.size == (100, 80)
        # Corner untouched -> opaque (alpha 255)
        assert mask_img.getpixel((2, 2))[3] == 255
        # Painted point -> transparent (alpha 0)
        assert mask_img.getpixel((50, 40))[3] == 0
        # Erased point -> restored opaque (alpha 255)
        assert mask_img.getpixel((60, 40))[3] == 255

    # RGB JPEG input gets converted to RGBA PNG
    jpg_buf = io.BytesIO()
    Image.new("RGB", (32, 32), (255, 255, 255)).save(jpg_buf, "JPEG")
    converted = image_assets.ensure_mask_png_bytes(jpg_buf.getvalue())
    with Image.open(io.BytesIO(converted)) as out:
        assert out.format == "PNG"
        assert out.mode == "RGBA"


@pytest.mark.asyncio
async def test_openai_adapter_multipart_multi_ref_and_mask(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "generations"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumbnails"))
    r1 = _make_png(tmp_path / "r1.png")
    r2 = _make_png(tmp_path / "r2.png")
    mask = _make_png(tmp_path / "mask.png")

    captured: dict = {}

    class FakeClient:
        async def post(self, url, **kwargs):
            captured["url"] = url
            captured["files"] = kwargs.get("files")
            captured["data"] = kwargs.get("data")
            return httpx.Response(
                200,
                json={"data": [{"b64_json": _png_b64()}]},
                request=httpx.Request("POST", url),
            )

    progress_events: list[tuple[float, float, str]] = []
    adapter = OpenAIAdapter()
    monkeypatch.setattr(adapter, "get_http_client", lambda config: FakeClient())
    task = GenerationTask(
        platform_id="openai",
        prompt="fuse two images and inpaint",
        params={"size": "1024x1024", "quality": "auto", "n": 1},
        reference_image_paths=[str(r1), str(r2)],
        mask_image_path=str(mask),
        _progress_callback=lambda c, t, m: progress_events.append((c, t, m)),
    )
    config = PlatformConfig(
        id="openai",
        name="Relay",
        api_base_url="https://api.example.com/v1",
        api_key="sk-test",
        model_name="gpt-image-2.6",
        interface_type="openai_images",
        capabilities={"reference": True, "reference_transport": "multipart"},
    )
    res = await adapter.generate(task, config)
    assert res.success is True
    assert captured["url"] == "https://api.example.com/v1/images/edits"
    assert isinstance(captured["files"], list)
    fields = [item[0] for item in captured["files"]]
    assert fields == ["image[]", "image[]", "mask"]
    assert captured["files"][2][1][2] == "image/png"
    assert any("参考图" in msg for _, _, msg in progress_events)


@pytest.mark.asyncio
async def test_chat_and_gemini_adapters_multi_ref_and_mask(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "generations"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumbnails"))
    r1 = _make_png(tmp_path / "r1.png")
    r2 = _make_png(tmp_path / "r2.png")
    mask = _make_png(tmp_path / "mask.png")

    chat_adapter = OpenAIChatImageAdapter()
    chat_task = GenerationTask(
        platform_id="openai_chat_image",
        prompt="blend them",
        reference_image_paths=[str(r1), str(r2)],
        mask_image_path=str(mask),
    )
    chat_cfg = PlatformConfig(
        id="openai_chat_image",
        name="ChatRelay",
        api_base_url="https://api.example.com/v1",
        api_key="sk-test",
        model_name="gpt-4o-image",
        interface_type="openai_chat_image",
        capabilities={"reference": True, "reference_transport": "data_uri"},
    )
    chat_payload = await chat_adapter.build_chat_payload(chat_task, chat_cfg, {"Authorization": "Bearer sk-test"})
    parts = chat_payload["messages"][0]["content"]
    assert parts[0]["type"] == "text"
    assert "mask" in parts[0]["text"].lower()
    assert [p["type"] for p in parts[1:]] == ["image_url", "image_url", "image_url"]

    # Gemini generateContent
    gemini_captured: dict = {}

    class FakeGeminiClient:
        async def post(self, url, **kwargs):
            gemini_captured["json"] = kwargs.get("json")
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": _png_b64()}}]}}]},
                request=httpx.Request("POST", url),
            )

    gem_adapter = GeminiGenerateContentAdapter()
    monkeypatch.setattr(gem_adapter, "get_http_client", lambda config: FakeGeminiClient())
    gem_task = GenerationTask(
        platform_id="gemini_generate_content",
        prompt="edit with 2 refs",
        reference_image_paths=[str(r1), str(r2)],
        mask_image_path=str(mask),
    )
    gem_cfg = PlatformConfig(
        id="gemini_generate_content",
        name="GeminiRelay",
        api_base_url="https://api.example.com/v1beta",
        api_key="sk-gem",
        model_name="gemini-2.5-flash-image",
        interface_type="gemini_generate_content",
        capabilities={"reference": True, "sizes": ["1:1"], "qualities": ["1K"]},
    )
    res = await gem_adapter.generate(gem_task, gem_cfg)
    assert res.success is True
    gem_parts = gemini_captured["json"]["contents"][0]["parts"]
    assert len(gem_parts) == 4  # 1 text + 2 refs + 1 mask
    assert all("inlineData" in p for p in gem_parts[1:])


def test_comfyui_multi_ref_and_mask_workflow_variables():
    adapter = ComfyUIAdapter()
    template = {
        "1": {"class_type": "LoadImage", "inputs": {"image": "{{reference_image_1}}"}},
        "2": {"class_type": "LoadImage", "inputs": {"image": "{{reference_image_2}}"}},
        "3": {"class_type": "LoadImageMask", "inputs": {"image": "{{mask_image}}"}},
    }
    task = GenerationTask(prompt="test", params={"size": "512x512", "n": 1, "seed": 7})
    cfg = PlatformConfig(
        id="comfyui",
        name="Local ComfyUI",
        api_base_url="http://127.0.0.1:8188",
        model_name="sdxl.safetensors",
        interface_type="comfyui",
        extra_config={"workflow_json": template},
    )
    resolved = adapter._resolve_workflow(
        task,
        cfg,
        uploaded_references=["ref_a.png", "ref_b.png"],
        uploaded_mask="mask_a.png",
    )
    assert resolved["1"]["inputs"]["image"] == "ref_a.png"
    assert resolved["2"]["inputs"]["image"] == "ref_b.png"
    assert resolved["3"]["inputs"]["image"] == "mask_a.png"


@pytest.mark.asyncio
async def test_mcp_progress_heartbeat_and_cancelled_notification(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "generations"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumbnails"))
    db_path = str(tmp_path / "mcp.db")
    db = await open_database(db_path)
    try:
        await db.save_source(
            {
                "id": "src_slow",
                "name": "SlowNode",
                "api_base_url": "https://api.example.com/v1",
                "api_key_encrypted": encryption.encrypt("sk-slow"),
                "interface_type": "openai_images",
                "auth_preset": "openai",
                "response_format": "openai",
                "is_active": 1,
                "allow_agent_call": 1,
            }
        )
        await db.save_source_model(
            {
                "id": "mdl_slow",
                "source_id": "src_slow",
                "display_name": "gpt-image-2",
                "model_id": "gpt-image-2",
                "default_size": "1024x1024",
                "default_quality": "auto",
                "default_n": 1,
                "is_active": 1,
                "reference_image_enabled": True,
            }
        )
    finally:
        await db.close()

    # 1. Slow successful generation should emit stage + heartbeat notifications/progress
    started_event = asyncio.Event()

    class SlowAdapter:
        async def generate(self, task, config):
            started_event.set()
            await asyncio.sleep(0.28)
            out = tmp_path / "generations" / "ok.png"
            out.parent.mkdir(parents=True, exist_ok=True)
            _make_png(out)
            return GenerationResult(success=True, image_paths=[str(out)])

    monkeypatch.setattr("src.managers.generation_service.get_adapter", lambda _: SlowAdapter())

    notifications: list[dict] = []

    async def collect_note(payload: dict):
        notifications.append(payload)

    server = McpStdioServer(db_path=db_path, send_notification=collect_note, heartbeat_interval=0.08)
    tools_resp = await server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert tools_resp is not None
    gen_schema = next(t for t in tools_resp["result"]["tools"] if t["name"] == "generate_image")["inputSchema"]["properties"]
    assert "reference_images" in gen_schema
    assert "mask_image" in gen_schema

    resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "generate_image",
                "arguments": {"prompt": "heartbeat test", "source": "src_slow", "model": "mdl_slow"},
                "_meta": {"progressToken": "tok-1"},
            },
        }
    )
    assert resp is not None
    assert resp["result"]["isError"] is False
    prog_notes = [n for n in notifications if n.get("method") == "notifications/progress"]
    assert len(prog_notes) >= 3
    assert all(n["params"]["progressToken"] == "tok-1" for n in prog_notes)
    assert any("已耗时" in n["params"]["message"] for n in prog_notes)

    # 2. notifications/cancelled must abort an in-flight call and suppress response
    cancel_started = asyncio.Event()

    class HangingAdapter:
        async def generate(self, task, config):
            cancel_started.set()
            await asyncio.sleep(10)
            return GenerationResult(success=True, image_paths=[])

    monkeypatch.setattr("src.managers.generation_service.get_adapter", lambda _: HangingAdapter())

    call_task = asyncio.create_task(
        server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": "req-cancel-1",
                "method": "tools/call",
                "params": {
                    "name": "generate_image",
                    "arguments": {"prompt": "will cancel", "source": "src_slow", "model": "mdl_slow"},
                },
            }
        )
    )
    server.register_inflight("req-cancel-1", call_task)
    await asyncio.wait_for(cancel_started.wait(), timeout=2.0)

    cancel_resp = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": "req-cancel-1", "reason": "user stopped"},
        }
    )
    assert cancel_resp is None
    result_after_cancel = await asyncio.wait_for(call_task, timeout=2.0)
    assert result_after_cancel is None

    # DB should record CANCELLED
    check_db = await open_database(db_path)
    try:
        rows, _ = await check_db.search_history(query="will cancel")
        assert rows and rows[0]["status"] == "CANCELLED"
    finally:
        await check_db.close()


def test_parse_inline_references_multi_and_mask(tmp_path):
    a = _make_png(tmp_path / "a.png")
    b = _make_png(tmp_path / "b.png")
    m = _make_png(tmp_path / "m.png")

    prompt, refs, mask = parse_inline_references(
        f"@./{a.name} @./{b.name} @mask:./{m.name} 把人物放到街景里，联系 user@example.com",
        cwd=tmp_path,
    )
    assert prompt == "把人物放到街景里，联系 user@example.com"
    assert refs == [str(a.resolve()), str(b.resolve())]
    assert mask == str(m.resolve())


@pytest.mark.asyncio
async def test_cli_spinner_and_repl_multi_ref_mask(tmp_path, monkeypatch):
    buf = io.StringIO()
    async with TerminalSpinner("预检中", stream=buf, enabled=True, interval=0.05) as sp:
        sp.update(2, 5, "准备参考图")
        await asyncio.sleep(0.08)
        assert sp.elapsed > 0
    assert "准备参考图" in buf.getvalue()

    db = await open_database(str(tmp_path / "repl.db"))
    try:
        a = _make_png(tmp_path / "a.png")
        b = _make_png(tmp_path / "b.png")
        m = _make_png(tmp_path / "mask.png")
        state = ReplState(cwd=tmp_path, output_dir=tmp_path)
        logs: list[str] = []

        await handle_slash_command(db, state, f"/ref ./{a.name}", print_fn=logs.append)
        await handle_slash_command(db, state, f"/ref ./{b.name}", print_fn=logs.append)
        await handle_slash_command(db, state, f"/mask ./{m.name}", print_fn=logs.append)
        assert len(state.reference_images) == 2
        assert state.mask_image == str(m.resolve())

        await handle_slash_command(db, state, "/ref remove 1", print_fn=logs.append)
        assert state.reference_images == [str(b.resolve())]

        captured_call: dict = {}

        async def fake_gen(db_arg, **kwargs):
            captured_call.update(kwargs)
            return {"success": False, "error": "mocked stop"}

        monkeypatch.setattr("src.cli.repl.generate_image", fake_gen)
        state.source_id = "src_x"
        state.source_name = "NodeX"
        state.model_config_id = "mdl_x"
        state.model_id = "gpt-image-2"
        state.model_display = "gpt-image-2"
        await handle_prompt_generation(db, state, "局部修改背景", print_fn=logs.append)
        assert captured_call["reference_images"] == [str(b.resolve())]
        assert captured_call["mask_image"] == str(m.resolve())
    finally:
        await db.close()
