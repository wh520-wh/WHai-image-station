"""Cross-platform and macOS-specific compatibility tests (run on Windows, Linux, and macOS)."""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

from src.cli import repl
from src.mcp import installer


def test_macos_appdata_and_agent_config_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(installer.sys, "platform", "darwin")
    home = tmp_path / "mac_home"
    appdata = installer._default_appdata(home)
    assert appdata == home / "Library" / "Application Support"

    (appdata / "Claude").mkdir(parents=True)
    (appdata / "Code" / "User").mkdir(parents=True)
    agents = {item["id"]: item for item in installer.detect_agents(home_dir=home, appdata_dir=appdata)}
    assert agents["claude_desktop"]["detected"] is True
    assert agents["claude_desktop"]["config_path"].replace("\\", "/").endswith(
        "Library/Application Support/Claude/claude_desktop_config.json"
    )
    assert agents["vscode"]["detected"] is True
    assert agents["vscode"]["config_path"].replace("\\", "/").endswith(
        "Library/Application Support/Code/User/mcp.json"
    )


def test_macos_posix_rc_path_registration_is_idempotent(tmp_path):
    home = tmp_path / "mac_home"
    home.mkdir()
    bash_profile = home / ".bash_profile"
    bash_profile.write_text("# existing profile\n", encoding="utf-8")
    bin_dir = str(home / ".imageMaker" / "bin")

    updated = installer._ensure_posix_rc_path(home, bin_dir, platform_name="darwin")
    assert str(home / ".zshrc") in updated
    assert str(bash_profile) in updated
    assert installer._posix_rc_has_bin_dir(
        installer._posix_rc_candidates(home, platform_name="darwin"), bin_dir
    )

    # Second run must not duplicate lines.
    updated_second = installer._ensure_posix_rc_path(home, bin_dir, platform_name="darwin")
    assert updated_second == []
    zshrc_text = (home / ".zshrc").read_text(encoding="utf-8")
    assert zshrc_text.count(bin_dir) == 1


def test_macos_frozen_app_bundle_mcp_runtime_and_launcher(tmp_path, monkeypatch):
    app_bundle = tmp_path / "WHai-image-station.app"
    macos_dir = app_bundle / "Contents" / "MacOS"
    macos_dir.mkdir(parents=True)
    gui_bin = macos_dir / "WHai-image-station"
    cli_bin = macos_dir / "whai"
    gui_bin.write_bytes(b"#!/bin/sh\n")
    cli_bin.write_bytes(b"#!/bin/sh\n")

    monkeypatch.setattr(installer.sys, "platform", "darwin")
    monkeypatch.setattr(installer.sys, "frozen", True, raising=False)
    monkeypatch.setattr(installer.sys, "executable", str(gui_bin))

    runtime = installer.resolve_mcp_runtime(client_id="claude_desktop")
    assert Path(runtime["command"]).resolve() == cli_bin.resolve()
    assert runtime["args"] == ["mcp", "--client", "claude_desktop", "serve"]

    launched_cmds: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        launched_cmds.append(list(cmd))

    monkeypatch.setattr(repl.sys, "platform", "darwin")
    monkeypatch.setattr(repl.sys, "frozen", True, raising=False)
    monkeypatch.setattr(repl.sys, "executable", str(cli_bin))
    monkeypatch.setattr(repl.subprocess, "Popen", fake_popen)

    summary = repl.launch_desktop_gui()
    assert launched_cmds == [["open", "-a", str(app_bundle.resolve())]]
    assert "open -a" in summary


def test_macos_icns_asset_exists_and_is_valid():
    icns = Path(__file__).resolve().parents[1] / "src" / "ui" / "assets" / "app.icns"
    assert icns.is_file()
    with Image.open(icns) as img:
        assert img.format == "ICNS"
        assert img.width >= 64 and img.height >= 64
    assert sys.version_info >= (3, 10)
