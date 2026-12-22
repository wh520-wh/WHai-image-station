"""Tests for interactive whai TUI/REPL, setup wizard, keyword+timestamp CWD saving, shortcuts, and PATH installer."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from src.adapters import get_adapter, init_adapters
from src.adapters.base import GenerationResult
from src.cli.local_output import (
    allocate_unique_path,
    build_local_filename,
    copy_edited_to_dir,
    copy_generated_to_dir,
    extract_keyword_slug,
    parse_inline_reference,
)
from src.cli.main import _rewrite_shortcut_argv
from src.cli.main import main as cli_main
from src.cli.repl import (
    ReplState,
    WhaiCompleter,
    handle_prompt_generation,
    handle_slash_command,
    refresh_state_models,
)
from src.cli.setup_wizard import run_setup_wizard
from src.config import constants, encryption
from src.config.database import Database
from src.mcp.installer import get_cli_path_status, install_cli_to_path


def _make_png(path: Path, color: str = "teal") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path, format="PNG")
    return path


async def _seed_source(db: Database) -> tuple[str, str]:
    await db.save_source(
        {
            "id": "src_cli",
            "name": "MyRelay",
            "interface_type": "openai_images",
            "auth_preset": "openai",
            "api_base_url": "https://relay.example.test/v1",
            "api_key_encrypted": encryption.encrypt("test-relay-token"),
            "allow_agent_call": 1,
        }
    )
    await db.save_source_model(
        {
            "id": "mdl_cli",
            "source_id": "src_cli",
            "display_name": "GPT Image 2",
            "model_id": "gpt-image-2",
            "default_size": "1024x1024",
            "default_quality": "high",
            "reference_image_enabled": True,
        }
    )
    return "src_cli", "mdl_cli"


def test_keyword_slug_and_local_filename_generation(tmp_path):
    ts = datetime(2026, 12, 22, 17, 35, 9)

    assert extract_keyword_slug("极简北欧风咖啡杯产品摄影，柔和自然光") == "极简北欧风咖啡杯产品摄影_柔和自然光"
    assert extract_keyword_slug("Minimalist Nordic coffee cup product photo") == "minimalist_nordic_coffee"
    assert extract_keyword_slug("画一张橘猫晒太阳") == "橘猫晒太阳"
    assert extract_keyword_slug("CON") == "img_con"
    assert extract_keyword_slug("!!! ???") == ""
    assert extract_keyword_slug('x/b:c*d?"e<f>g|h') == "x_b_c_d_e_f_g_h"

    fname = build_local_filename("极简咖啡杯", "png", timestamp=ts)
    assert fname == "whai_极简咖啡杯_20261222_173509.png"
    assert build_local_filename("!!!", "webp", timestamp=ts) == "whai_20261222_173509.webp"

    # Collision-free allocation never overwrites existing files.
    p1 = allocate_unique_path(tmp_path, fname)
    assert p1.name == fname
    p1.write_bytes(b"first")
    p2 = allocate_unique_path(tmp_path, fname)
    assert p2.name == "whai_极简咖啡杯_20261222_173509_2.png"


def test_parse_inline_reference_only_consumes_existing_files_or_urls(tmp_path):
    img = _make_png(tmp_path / "sketch.png")
    spaced = _make_png(tmp_path / "my hero.png")

    prompt, ref = parse_inline_reference("@./sketch.png 把背景换成雪山", cwd=tmp_path)
    assert prompt == "把背景换成雪山"
    assert Path(ref) == img.resolve()

    prompt2, ref2 = parse_inline_reference('换成赛博风格 @"my hero.png"', cwd=tmp_path)
    assert prompt2 == "换成赛博风格"
    assert Path(ref2) == spaced.resolve()

    prompt3, ref3 = parse_inline_reference("@https://example.com/a.png 夜景", cwd=tmp_path)
    assert prompt3 == "夜景"
    assert ref3 == "https://example.com/a.png"

    # Normal email address or non-existent @mention must NOT be stripped.
    prompt4, ref4 = parse_inline_reference("logo with contact@example.com and @nobody", cwd=tmp_path)
    assert prompt4 == "logo with contact@example.com and @nobody"
    assert ref4 == ""


def test_rewrite_shortcut_argv():
    assert _rewrite_shortcut_argv([]) == []
    assert _rewrite_shortcut_argv(["--help"]) == ["--help"]
    assert _rewrite_shortcut_argv(["models"]) == ["models"]
    assert _rewrite_shortcut_argv(["--json", "stats"]) == ["--json", "stats"]
    assert _rewrite_shortcut_argv(["一只橘猫"]) == ["gen", "一只橘猫"]
    assert _rewrite_shortcut_argv(["--json", "一只橘猫"]) == ["--json", "gen", "一只橘猫"]
    assert _rewrite_shortcut_argv(["--db", "a.db", "-r", "./a.png", "换成夜景"]) == [
        "--db",
        "a.db",
        "gen",
        "-r",
        "./a.png",
        "换成夜景",
    ]
    assert _rewrite_shortcut_argv(["--size", "16:9", "城市夜景"]) == ["gen", "--size", "16:9", "城市夜景"]
    assert _rewrite_shortcut_argv(["--unknown-flag"]) == ["--unknown-flag"]


def test_cli_shortcut_and_cwd_keyword_timestamp_output(tmp_path, capsys, monkeypatch):
    work_dir = tmp_path / "my_project"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gallery_gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "gallery_thumb"))

    db_path = str(tmp_path / "cli.db")
    import asyncio

    async def _prep():
        db = Database(db_path)
        await db.connect()
        await _seed_source(db)
        await db.close()

    asyncio.run(_prep())

    init_adapters()
    adapter = get_adapter("openai")
    assert adapter is not None
    captured_refs: list[str] = []

    async def fake_generate(task, config):
        captured_refs.append(str(task.reference_image_path or ""))
        p = tmp_path / "gallery_gen" / f"{task.id}_1.png"
        _make_png(p, "orange")
        return GenerationResult(success=True, image_paths=[str(p)])

    monkeypatch.setattr(adapter, "generate", fake_generate)

    # 1. Shortcut `whai "极简咖啡杯"` saves directly into CWD with keyword+timestamp name AND archives to gallery.
    rc = cli_main(["--db", db_path, "--json", "极简咖啡杯"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["success"] is True
    assert len(payload["local_output_paths"]) == 1
    local_file = Path(payload["local_output_paths"][0])
    assert local_file.parent == work_dir
    assert local_file.name.startswith("whai_极简咖啡杯_") and local_file.suffix == ".png"
    assert local_file.is_file()
    assert Path(payload["output_paths"][0]).is_file()

    # 2. Inline @ref in shortcut mode passes reference image automatically.
    rc2 = cli_main(["--db", db_path, "--json", f"@./{local_file.name} 换成夜景"])
    assert rc2 == 0
    _ = json.loads(capsys.readouterr().out)
    assert captured_refs[-1] != ""

    # 3. --no-local skips writing a new copy into CWD.
    before_files = set(work_dir.iterdir())
    rc3 = cli_main(["--db", db_path, "--json", "--no-local", "不落盘测试"])
    assert rc3 == 0
    payload3 = json.loads(capsys.readouterr().out)
    assert "local_output_paths" not in payload3
    assert set(work_dir.iterdir()) == before_files

    # 4. `whai edit` without -o also drops an offline-processed copy into CWD.
    rc4 = cli_main(["--db", db_path, "--json", "edit", str(local_file), "--op", "rotate", "--rotation", "90"])
    assert rc4 == 0
    edit_payload = json.loads(capsys.readouterr().out)
    edited_local = Path(edit_payload["local_output_path"])
    assert edited_local.parent == work_dir
    assert "_rotate_" in edited_local.name
    assert edited_local.is_file()


def test_copy_helpers_multi_image_and_edit(tmp_path):
    ts = datetime(2026, 12, 22, 18, 0, 0)
    src1 = _make_png(tmp_path / "g1.png", "red")
    src2 = _make_png(tmp_path / "g2.png", "blue")
    out_dir = tmp_path / "out"

    copied, warn = copy_generated_to_dir([str(src1), str(src2)], out_dir, "sunset mountains", timestamp=ts)
    assert warn == ""
    assert len(copied) == 2
    assert Path(copied[0]).name == "whai_sunset_mountains_20261222_180000_1.png"
    assert Path(copied[1]).name == "whai_sunset_mountains_20261222_180000_2.png"

    ed_path, ed_warn = copy_edited_to_dir(str(src1), out_dir, "Hero Banner.png", "resize", timestamp=ts)
    assert ed_warn == ""
    assert Path(ed_path).name == "whai_hero_banner_resize_20261222_180000.png"


@pytest.mark.asyncio
async def test_repl_completer_slash_commands_and_prompt_generation(tmp_path, monkeypatch):
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    ref_img = _make_png(work_dir / "ref_cat.png", "yellow")
    monkeypatch.setattr(constants, "GENERATIONS_DIR", str(tmp_path / "gen"))
    monkeypatch.setattr(constants, "THUMBNAILS_DIR", str(tmp_path / "thumb"))

    db = Database(str(tmp_path / "repl.db"))
    await db.connect()
    try:
        await _seed_source(db)
        state = ReplState(cwd=work_dir, output_dir=work_dir)
        await refresh_state_models(db, state)
        assert state.model_id == "gpt-image-2"

        # Completer tests
        completer = WhaiCompleter(state)
        slash_items = [c.text for c in completer.get_completions(Document("/"), CompleteEvent())]
        assert "/model" in slash_items and "/size" in slash_items and "/ref" in slash_items and "/exit" in slash_items

        model_items = [c.text for c in completer.get_completions(Document("/model "), CompleteEvent())]
        assert "gpt-image-2" in model_items

        ref_items = [c.text for c in completer.get_completions(Document("@"), CompleteEvent())]
        assert "./ref_cat.png" in ref_items

        # Slash command tests
        logs: list[str] = []
        assert await handle_slash_command(db, state, "/size 1536x1024", print_fn=logs.append) is True
        assert state.size == "1536x1024"
        assert await handle_slash_command(db, state, "/n 2", print_fn=logs.append) is True
        assert state.n == 2
        assert await handle_slash_command(db, state, "/ref ./ref_cat.png", print_fn=logs.append) is True
        assert Path(state.reference_image) == ref_img.resolve()
        assert await handle_slash_command(db, state, "/ref clear", print_fn=logs.append) is True
        assert state.reference_image == ""
        assert await handle_slash_command(db, state, "/out ./assets", print_fn=logs.append) is True
        assert state.output_dir == (work_dir / "assets").resolve()
        assert await handle_slash_command(db, state, "/out reset", print_fn=logs.append) is True
        assert state.output_dir == work_dir

        # Mocked prompt generation inside REPL
        init_adapters()
        adapter = get_adapter("openai")
        assert adapter is not None

        async def fake_gen(task, config):
            p = tmp_path / "gen" / f"{task.id}_1.png"
            _make_png(p, "purple")
            return GenerationResult(success=True, image_paths=[str(p)])

        monkeypatch.setattr(adapter, "generate", fake_gen)
        state.n = 1
        ok = await handle_prompt_generation(db, state, "@./ref_cat.png 赛博朋克猫", print_fn=logs.append)
        assert ok is True
        assert len(state.last_outputs) == 1
        out_p = Path(state.last_outputs[0])
        assert out_p.parent == work_dir
        assert out_p.name.startswith("whai_赛博朋克猫_")
        assert out_p.is_file()

        # Offline /edit inside REPL
        assert await handle_slash_command(db, state, f"/edit ./{out_p.name} convert webp", print_fn=logs.append) is True
        assert Path(state.last_outputs[0]).suffix == ".webp"

        assert await handle_slash_command(db, state, "/exit", print_fn=logs.append) is False
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_setup_wizard_relay_flow_offline(tmp_path):
    db = Database(str(tmp_path / "wizard.db"))
    await db.connect()
    try:
        # Answers: choice=1 (relay), proto=1 (images), name="DemoRelay", url="https://example.com/v1",
        # api_key="test-key", custom_mid="gpt-image-2.6"
        answers = iter(["1", "1", "DemoRelay", "https://example.com/v1", "test-key", "gpt-image-2.6"])
        logs: list[str] = []

        def fake_ask(label: str, default: str = "", is_password: bool = False) -> str:
            return next(answers, default)

        summary = await run_setup_wizard(db, ask_fn=fake_ask, print_fn=logs.append, check_integrations=False)
        assert summary["configured"] is True
        assert summary["ready_model_count"] >= 1
        sources = await db.get_sources()
        assert any(s["name"] == "DemoRelay" for s in sources)
        models = await db.get_source_models()
        assert any(m["model_id"] == "gpt-image-2.6" for m in models)
    finally:
        await db.close()


def test_cli_path_installer_isolated(tmp_path):
    home = tmp_path / "fake_home"
    home.mkdir()
    res = install_cli_to_path(home_dir=home, update_env=False)
    assert res["success"] is True
    shim = Path(res["shim_path"])
    assert shim.is_file()
    if os.name == "nt":
        assert (shim.parent / "whai.cmd").is_file()
        assert (shim.parent / "whai").is_file()
    status = get_cli_path_status(home_dir=home)
    assert status["shim_exists"] is True
