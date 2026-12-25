"""Multi-agent MCP one-click installer, fixed shim launcher, companion Skill installer, and live doctor."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[import-not-found]

from src.config import constants
from src.mcp.skill_template import SKILL_NAME, render_companion_skill

SERVER_NAME = "whai-image-station"


@dataclass(frozen=True)
class AgentSpec:
    id: str
    name: str
    format: str  # "json" | "toml"
    config_relpath: str  # relative to home or appdata
    root_kind: str  # "home" | "appdata"
    container_key: str  # "mcpServers" | "servers" | "mcp_servers"
    detect_paths: tuple[str, ...]  # relative paths under home or appdata ("appdata:...")
    skill_relpath: str = ""  # relative to home
    include_stdio_type: bool = False
    supports_mcp: bool = True


AGENT_SPECS: tuple[AgentSpec, ...] = (
    AgentSpec(
        id="antigravity",
        name="Antigravity",
        format="json",
        config_relpath=".gemini/config/mcp_config.json",
        root_kind="home",
        container_key="mcpServers",
        detect_paths=(".gemini/antigravity", ".gemini/config"),
        skill_relpath=".gemini/config/skills",
    ),
    AgentSpec(
        id="claude_code",
        name="Claude Code",
        format="json",
        config_relpath=".claude.json",
        root_kind="home",
        container_key="mcpServers",
        detect_paths=(".claude", ".claude.json"),
        skill_relpath=".claude/skills",
    ),
    AgentSpec(
        id="claude_desktop",
        name="Claude Desktop",
        format="json",
        config_relpath="Claude/claude_desktop_config.json",
        root_kind="appdata",
        container_key="mcpServers",
        detect_paths=("appdata:Claude",),
    ),
    AgentSpec(
        id="codex",
        name="Codex CLI",
        format="toml",
        config_relpath=".codex/config.toml",
        root_kind="home",
        container_key="mcp_servers",
        detect_paths=(".codex",),
        skill_relpath=".codex/skills",
    ),
    AgentSpec(
        id="cursor",
        name="Cursor",
        format="json",
        config_relpath=".cursor/mcp.json",
        root_kind="home",
        container_key="mcpServers",
        detect_paths=(".cursor",),
        skill_relpath=".cursor/skills",
    ),
    AgentSpec(
        id="windsurf",
        name="Windsurf",
        format="json",
        config_relpath=".codeium/windsurf/mcp_config.json",
        root_kind="home",
        container_key="mcpServers",
        detect_paths=(".codeium/windsurf",),
        skill_relpath=".codeium/windsurf/skills",
    ),
    AgentSpec(
        id="vscode",
        name="VS Code (Copilot)",
        format="json",
        config_relpath="Code/User/mcp.json",
        root_kind="appdata",
        container_key="servers",
        detect_paths=("appdata:Code/User",),
        include_stdio_type=True,
    ),
    AgentSpec(
        id="gemini_cli",
        name="Gemini CLI",
        format="json",
        config_relpath=".gemini/settings.json",
        root_kind="home",
        container_key="mcpServers",
        detect_paths=(".gemini/settings.json",),
    ),
    AgentSpec(
        id="kiro",
        name="Kiro",
        format="json",
        config_relpath=".kiro/settings/mcp.json",
        root_kind="home",
        container_key="mcpServers",
        detect_paths=(".kiro",),
        skill_relpath=".kiro/skills",
    ),
    AgentSpec(
        id="kimi",
        name="Kimi CLI",
        format="json",
        config_relpath=".kimi/mcp.json",
        root_kind="home",
        container_key="mcpServers",
        detect_paths=(".kimi",),
        skill_relpath=".kimi/skills",
    ),
    AgentSpec(
        id="qoder",
        name="Qoder",
        format="json",
        config_relpath=".qoder/settings.json",
        root_kind="home",
        container_key="mcpServers",
        detect_paths=(".qoder",),
    ),
)


def _default_home() -> Path:
    return Path.home()


def _default_appdata(home: Path) -> Path:
    if sys.platform == "darwin":
        return home / "Library" / "Application Support"
    if os.name == "nt":
        env = os.environ.get("APPDATA")
        if env:
            return Path(env)
        return home / "AppData" / "Roaming"
    return Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))


def _resolve_root(spec_path: str, home: Path, appdata: Path) -> Path:
    if spec_path.startswith("appdata:"):
        return appdata / spec_path.removeprefix("appdata:")
    return home / spec_path


def _agent_config_path(spec: AgentSpec, home: Path, appdata: Path) -> Path:
    return (appdata if spec.root_kind == "appdata" else home) / spec.config_relpath


def resolve_mcp_runtime(*, client_id: str = "", db_path: str | None = None) -> dict[str, Any]:
    """Resolve a direct native executable (PE .exe on Windows, binary on POSIX) for stdio MCP hosts."""
    project_root = Path(__file__).resolve().parents[2]
    env: dict[str, str] = {"PYTHONUTF8": "1"}
    extra_args: list[str] = []
    if db_path:
        extra_args.extend(["--db", str(db_path)])
    extra_args.extend(["mcp"])
    if client_id:
        extra_args.extend(["--client", client_id])
    extra_args.append("serve")

    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        cli_name = "whai.exe" if (os.name == "nt" and sys.platform != "darwin") else "whai"
        candidates = [exe_dir / cli_name]
        # Inside a macOS .app bundle (Contents/MacOS/WHai-image-station), also check sibling next to .app.
        if sys.platform == "darwin" and len(exe_dir.parents) >= 3 and exe_dir.parent.parent.suffix == ".app":
            candidates.append(exe_dir.parents[2] / cli_name)
        cli_exe = next((c for c in candidates if c.is_file()), candidates[0])
        if not cli_exe.is_file():
            raise FileNotFoundError(
                f"未找到控制台入口 {cli_exe.name}（{cli_exe}）。"
                "MCP stdio 不能直接指向无控制台的 GUI 程序，请重新打包或保持整个分发目录完整。"
            )
        return {"command": str(cli_exe), "args": extra_args, "env": env}

    # Source / venv execution: invoke real Python executable directly so CreateProcess never chokes on .cmd/.ps1.
    env["PYTHONPATH"] = str(project_root)
    return {
        "command": str(Path(sys.executable).resolve()),
        "args": ["-m", "src.cli.main", *extra_args],
        "env": env,
    }


def _atomic_write_text(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _escape_cmd_value(value: str) -> str:
    return value.replace("%", "%%")


def ensure_cli_shim(*, home_dir: Path | None = None) -> str:
    """Create a fixed CLI shim under ~/.imageMaker/bin/ for convenient terminal invocation."""
    home = home_dir or _default_home()
    bin_dir = home / ".imageMaker" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    runtime = resolve_mcp_runtime()
    cmd = runtime["command"]
    project_root = Path(__file__).resolve().parents[2]

    if os.name == "nt":
        shim = bin_dir / "whai.cmd"
        cmd_escaped = _escape_cmd_value(cmd)
        root_escaped = _escape_cmd_value(str(project_root))
        if getattr(sys, "frozen", False):
            content = f'@echo off\r\nchcp 65001 >nul\r\nset "PYTHONUTF8=1"\r\n"{cmd_escaped}" %*\r\n'
            sh_content = f'#!/usr/bin/env sh\nexport PYTHONUTF8=1\nexec "{cmd.replace(chr(92), "/")}" "$@"\n'
        else:
            content = (
                "@echo off\r\n"
                "chcp 65001 >nul\r\n"
                'set "PYTHONUTF8=1"\r\n'
                f'set "PYTHONPATH={root_escaped}"\r\n'
                f'"{cmd_escaped}" -m src.cli.main %*\r\n'
            )
            cmd_posix = cmd.replace("\\", "/")
            root_posix = str(project_root).replace("\\", "/")
            sh_content = (
                "#!/usr/bin/env sh\n"
                "export PYTHONUTF8=1\n"
                f'export PYTHONPATH="{root_posix}"\n'
                f'exec "{cmd_posix}" -m src.cli.main "$@"\n'
            )
        _atomic_write_text(shim, content)
        # Also write a POSIX wrapper so Git Bash / MSYS2 users can invoke `whai` directly.
        _atomic_write_text(bin_dir / "whai", sh_content)
        return str(shim)

    shim = bin_dir / "whai"
    if getattr(sys, "frozen", False):
        content = f'#!/usr/bin/env sh\nexport PYTHONUTF8=1\nexec "{cmd}" "$@"\n'
    else:
        content = (
            f'#!/usr/bin/env sh\nexport PYTHONUTF8=1\nexport PYTHONPATH="{project_root}"\n'
            f'exec "{cmd}" -m src.cli.main "$@"\n'
        )
    _atomic_write_text(shim, content)
    try:
        shim.chmod(0o755)
    except OSError:
        pass
    return str(shim)


def _normalize_path_entry(entry: str) -> str:
    cleaned = entry.strip().strip('"').rstrip("\\/")
    return cleaned.lower() if os.name == "nt" else cleaned


def _read_windows_user_path() -> str:
    if os.name != "nt":
        return ""
    import winreg  # type: ignore[import-not-found]

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "Path")
            return str(val or "")
    except FileNotFoundError:
        return ""


def _write_windows_user_path(new_path: str) -> None:
    if os.name != "nt":
        return
    import ctypes
    import winreg  # type: ignore[import-not-found]

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Path", 0, winreg.REG_EXPAND_SZ, new_path)
    try:
        # Notify Windows shell so newly opened CMD / PowerShell windows see `whai` immediately.
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 2000, None)
    except Exception:
        pass


_POSIX_PATH_MARKER = "# WHai Image Station CLI"


def _posix_rc_candidates(home: Path, *, platform_name: str | None = None) -> list[Path]:
    plat = platform_name or sys.platform
    if plat == "darwin":
        # macOS defaults to zsh since Catalina; also update existing bash profile if present.
        candidates = [home / ".zshrc"]
        for extra in (home / ".zprofile", home / ".bash_profile", home / ".bashrc"):
            if extra.is_file():
                candidates.append(extra)
        return candidates
    candidates = []
    for rc in (home / ".zshrc", home / ".bashrc", home / ".profile"):
        if rc.is_file():
            candidates.append(rc)
    return candidates or [home / ".bashrc"]


def _posix_rc_has_bin_dir(rc_paths: list[Path], bin_dir: str) -> bool:
    for rc in rc_paths:
        if not rc.is_file():
            continue
        try:
            text = rc.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if bin_dir in text or "$HOME/.imageMaker/bin" in text:
            return True
    return False


def _ensure_posix_rc_path(home: Path, bin_dir: str, *, platform_name: str | None = None) -> list[str]:
    export_line = f'export PATH="{bin_dir}:$PATH"'
    rc_paths = _posix_rc_candidates(home, platform_name=platform_name)
    updated: list[str] = []
    for rc in rc_paths:
        existing = ""
        if rc.is_file():
            try:
                existing = rc.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if bin_dir in existing or "$HOME/.imageMaker/bin" in existing:
                continue
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        block = f"{prefix}\n{_POSIX_PATH_MARKER}\n{export_line}\n"
        try:
            _atomic_write_text(rc, existing + block)
            updated.append(str(rc))
        except OSError:
            continue
    return updated


def get_cli_path_status(*, home_dir: Path | None = None) -> dict[str, Any]:
    """Check whether `~/.imageMaker/bin` shim exists and is registered on PATH."""
    home = home_dir or _default_home()
    bin_dir = home / ".imageMaker" / "bin"
    shim = bin_dir / ("whai.cmd" if os.name == "nt" else "whai")
    target_norm = _normalize_path_entry(str(bin_dir))

    process_entries = [_normalize_path_entry(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p.strip()]
    user_entries = (
        [_normalize_path_entry(p) for p in _read_windows_user_path().split(";") if p.strip()]
        if os.name == "nt" and home_dir is None
        else []
    )
    rc_registered = (
        _posix_rc_has_bin_dir(_posix_rc_candidates(home), str(bin_dir)) if os.name != "nt" else False
    )
    in_path = target_norm in process_entries or target_norm in user_entries or rc_registered
    return {
        "bin_dir": str(bin_dir),
        "shim_path": str(shim),
        "shim_exists": shim.is_file(),
        "in_path": in_path,
    }


def install_cli_to_path(*, home_dir: Path | None = None, update_env: bool = True) -> dict[str, Any]:
    """Generate the `whai` CLI shim and register `~/.imageMaker/bin` on User PATH."""
    home = home_dir or _default_home()
    shim_path = ensure_cli_shim(home_dir=home)
    bin_dir = str(Path(shim_path).parent)
    target_norm = _normalize_path_entry(bin_dir)

    if os.name == "nt":
        if not update_env:
            return {
                "success": True,
                "shim_path": shim_path,
                "bin_dir": bin_dir,
                "already_in_path": False,
                "message": f"已生成启动器 {shim_path}（未修改系统注册表）。",
            }
        raw_user_path = _read_windows_user_path()
        parts = [p.strip() for p in raw_user_path.split(";") if p.strip()]
        if any(_normalize_path_entry(p) == target_norm for p in parts):
            return {
                "success": True,
                "shim_path": shim_path,
                "bin_dir": bin_dir,
                "already_in_path": True,
                "message": f"启动器已刷新，{bin_dir} 已在用户 PATH 中，任意目录可直接运行 `whai`。",
            }
        parts.append(bin_dir)
        _write_windows_user_path(";".join(parts))
        return {
            "success": True,
            "shim_path": shim_path,
            "bin_dir": bin_dir,
            "already_in_path": False,
            "message": f"已将 {bin_dir} 注册到用户 PATH！新开 CMD / PowerShell 在任意目录输入 `whai` 即可使用。",
        }

    # POSIX (macOS / Linux): generate executable shim and optionally append export to shell rc files.
    export_line = f'export PATH="{bin_dir}:$PATH"'
    rc_candidates = _posix_rc_candidates(home)
    already = target_norm in [
        _normalize_path_entry(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p.strip()
    ] or _posix_rc_has_bin_dir(rc_candidates, bin_dir)
    updated_files: list[str] = []
    if update_env and not already:
        updated_files = _ensure_posix_rc_path(home, bin_dir)
    if updated_files:
        joined = ", ".join(updated_files)
        msg = f"已生成启动器 {shim_path} 并写入 PATH 到 {joined}。新开终端（或执行 `source {updated_files[0]}`）即可在任意目录运行 `whai`。"
    elif already:
        msg = f"启动器已刷新，{bin_dir} 已在 PATH 中，任意目录可直接运行 `whai`。"
    else:
        msg = f"已生成启动器 {shim_path}。若尚未加入 PATH，请将 `{export_line}` 加入 ~/.zshrc 或 ~/.bashrc。"
    return {
        "success": True,
        "shim_path": shim_path,
        "bin_dir": bin_dir,
        "already_in_path": already,
        "updated_rc_files": updated_files,
        "export_line": export_line,
        "message": msg,
    }


def _backup_file(path: Path, *, home: Path, agent_id: str) -> str | None:
    if not path.is_file():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = home / ".imageMaker" / "backups" / "agent-configs"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / f"{agent_id}_{path.name}.{stamp}.bak"
    shutil.copy2(path, backup)
    return str(backup)


def _strip_jsonc(text: str) -> str:
    """Strip // line comments, /* block comments */, and trailing commas outside string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escaped = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    no_comments = "".join(out)
    # Remove trailing commas before closing } or ] outside strings.
    result: list[str] = []
    i = 0
    m = len(no_comments)
    in_string = False
    escaped = False
    while i < m:
        ch = no_comments[i]
        if in_string:
            result.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            result.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < m and no_comments[j] in " \t\r\n":
                j += 1
            if j < m and no_comments[j] in "}]":
                i += 1
                continue
        result.append(ch)
        i += 1
    return "".join(result)


def _parse_json_or_jsonc(raw_text: str) -> Any:
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        return json.loads(_strip_jsonc(raw_text))


def _build_json_entry(spec: AgentSpec, *, db_path: str | None = None) -> dict[str, Any]:
    runtime = resolve_mcp_runtime(client_id=spec.id, db_path=db_path)
    entry: dict[str, Any] = {
        "command": runtime["command"],
        "args": runtime["args"],
        "env": runtime["env"],
    }
    if spec.include_stdio_type:
        entry["type"] = "stdio"
    return entry


def _read_json_mcp_entry(path: Path, container_key: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = _parse_json_or_jsonc(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    container = data.get(container_key)
    if isinstance(container, dict) and isinstance(container.get(SERVER_NAME), dict):
        return container[SERVER_NAME]
    return None


def _read_toml_mcp_entry(path: Path, container_key: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    container = data.get(container_key)
    if isinstance(container, dict) and isinstance(container.get(SERVER_NAME), dict):
        return container[SERVER_NAME]
    return None


def _entry_needs_repair(entry: dict[str, Any] | None, expected: dict[str, Any]) -> bool:
    if not entry:
        return False
    cmd = str(entry.get("command") or "")
    if not cmd or not Path(cmd).exists():
        return True
    if os.path.normcase(cmd) != os.path.normcase(str(expected["command"])):
        return True
    if list(entry.get("args") or []) != list(expected.get("args") or []):
        return True
    expected_pp = (expected.get("env") or {}).get("PYTHONPATH", "")
    actual_pp = (entry.get("env") or {}).get("PYTHONPATH", "") if isinstance(entry.get("env"), dict) else ""
    if expected_pp and (not actual_pp or not Path(actual_pp).exists() or os.path.normcase(actual_pp) != os.path.normcase(expected_pp)):
        return True
    return False


def _write_json_mcp(
    path: Path, spec: AgentSpec, *, home: Path, db_path: str | None = None
) -> tuple[bool, str, str | None]:
    data: dict[str, Any] = {}
    if path.is_file():
        raw_text = path.read_text(encoding="utf-8").strip()
        if raw_text:
            try:
                parsed = _parse_json_or_jsonc(raw_text)
            except json.JSONDecodeError as exc:
                return False, f"配置文件解析失败（已跳过写入，未改动原文件）：{exc}", None
            if not isinstance(parsed, dict):
                return False, "配置文件顶层不是 JSON 对象，已跳过写入。", None
            data = parsed
    container = data.get(spec.container_key)
    if not isinstance(container, dict):
        container = {}
        data[spec.container_key] = container
    new_entry = _build_json_entry(spec, db_path=db_path)
    if container.get(SERVER_NAME) == new_entry:
        return True, f"配置已是最新（{path}）", None
    container[SERVER_NAME] = new_entry
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    backup = _backup_file(path, home=home, agent_id=spec.id)
    _atomic_write_text(path, rendered)
    return True, f"已写入 {path}", backup


def _remove_json_mcp(path: Path, spec: AgentSpec, *, home: Path) -> tuple[bool, str]:
    if not path.is_file():
        return True, "配置文件不存在，无需移除"
    try:
        data = _parse_json_or_jsonc(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return False, f"配置文件解析失败：{exc}"
    container = data.get(spec.container_key) if isinstance(data, dict) else None
    if not isinstance(container, dict) or SERVER_NAME not in container:
        return True, "未找到已注册条目"
    del container[SERVER_NAME]
    _backup_file(path, home=home, agent_id=spec.id)
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return True, f"已从 {path} 移除"


def _strip_toml_server_sections(text: str, container_key: str, server_name: str) -> str:
    """Remove [mcp_servers.whai-image-station], dotted subtables, and inline entries under [mcp_servers].

    Preserves all other tables AND [[array_of_tables]] sections intact.
    """
    lines = text.splitlines(keepends=True)
    header_re = re.compile(r"^\s*\[\[?([^\]]+)\]\]?\s*(?:#.*)?$")
    inline_key_re = re.compile(
        rf'^\s*(?:"{re.escape(server_name)}"|\'{re.escape(server_name)}\'|{re.escape(server_name)})\s*='
    )
    target_prefixes = (
        f"{container_key}.{server_name}",
        f'{container_key}."{server_name}"',
        f"{container_key}.'{server_name}'",
    )
    out: list[str] = []
    skipping_section = False
    in_container_table = False
    skipping_inline_braces = 0

    for line in lines:
        if skipping_inline_braces > 0:
            skipping_inline_braces += line.count("{") - line.count("}")
            if skipping_inline_braces < 0:
                skipping_inline_braces = 0
            continue
        m = header_re.match(line)
        if m:
            section = m.group(1).strip()
            is_array = line.lstrip().startswith("[[")
            skipping_section = (not is_array) and any(
                section == p or section.startswith(p + ".") for p in target_prefixes
            )
            in_container_table = (not is_array) and section in {
                container_key,
                f'"{container_key}"',
                f"'{container_key}'",
            }
            if not skipping_section:
                out.append(line)
            continue
        if skipping_section:
            continue
        if in_container_table and inline_key_re.match(line):
            depth = line.count("{") - line.count("}")
            if depth > 0:
                skipping_inline_braces = depth
            continue
        out.append(line)
    return "".join(out)


def _format_toml_server_block(spec: AgentSpec, *, db_path: str | None = None) -> str:
    runtime = resolve_mcp_runtime(client_id=spec.id, db_path=db_path)
    args_toml = ", ".join(json.dumps(a, ensure_ascii=False) for a in runtime["args"])
    lines = [
        f'[{spec.container_key}."{SERVER_NAME}"]',
        f'command = {json.dumps(runtime["command"], ensure_ascii=False)}',
        f"args = [{args_toml}]",
    ]
    if runtime["env"]:
        lines.append(f'[{spec.container_key}."{SERVER_NAME}".env]')
        for k, v in runtime["env"].items():
            lines.append(f"{k} = {json.dumps(v, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def _write_toml_mcp(
    path: Path, spec: AgentSpec, *, home: Path, db_path: str | None = None
) -> tuple[bool, str, str | None]:
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    if existing.strip():
        try:
            tomllib.loads(existing)
        except tomllib.TOMLDecodeError as exc:
            return False, f"TOML 配置文件已有语法错误，已跳过写入（未改动原文件）：{exc}", None
    cleaned = _strip_toml_server_sections(existing, spec.container_key, SERVER_NAME).rstrip()
    block = _format_toml_server_block(spec, db_path=db_path)
    merged = (cleaned + "\n\n" + block) if cleaned else block
    try:
        tomllib.loads(merged)
    except tomllib.TOMLDecodeError as exc:
        return False, f"合并后的 TOML 校验失败，已中止写入（原文件未改动）：{exc}", None
    if existing == merged:
        return True, f"配置已是最新（{path}）", None
    backup = _backup_file(path, home=home, agent_id=spec.id)
    _atomic_write_text(path, merged)
    return True, f"已写入 {path}", backup


def _remove_toml_mcp(path: Path, spec: AgentSpec, *, home: Path) -> tuple[bool, str]:
    if not path.is_file():
        return True, "配置文件不存在，无需移除"
    existing = path.read_text(encoding="utf-8")
    cleaned = _strip_toml_server_sections(existing, spec.container_key, SERVER_NAME)
    if cleaned == existing:
        return True, "未找到已注册条目"
    rendered = (cleaned.rstrip() + "\n") if cleaned.strip() else ""
    try:
        tomllib.loads(rendered)
    except tomllib.TOMLDecodeError as exc:
        return False, f"移除后 TOML 校验失败，已中止写入：{exc}"
    _backup_file(path, home=home, agent_id=spec.id)
    _atomic_write_text(path, rendered)
    return True, f"已从 {path} 移除"


def list_skill_targets(*, home_dir: Path | None = None) -> list[dict[str, Any]]:
    home = home_dir or _default_home()
    candidates: list[tuple[str, str, Path, bool]] = [
        ("agents_universal", "通用 Agent Skills (~/.agents/skills)", home / ".agents" / "skills", (home / ".agents").exists()),
    ]
    for spec in AGENT_SPECS:
        if not spec.skill_relpath:
            continue
        skill_dir = home / spec.skill_relpath
        detected = any(_resolve_root(p, home, _default_appdata(home)).exists() for p in spec.detect_paths)
        candidates.append((spec.id, f"{spec.name} Skills", skill_dir, detected))

    items: list[dict[str, Any]] = []
    for target_id, label, root_dir, detected in candidates:
        skill_file = root_dir / SKILL_NAME / "SKILL.md"
        items.append(
            {
                "id": target_id,
                "name": label,
                "root_dir": str(root_dir),
                "path": str(skill_file),
                "detected": detected,
                "installed": skill_file.is_file(),
            }
        )
    return items


def install_companion_skill(
    *,
    targets: list[str] | None = None,
    all_detected: bool = True,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    all_targets = list_skill_targets(home_dir=home_dir)
    by_id = {t["id"]: t for t in all_targets}
    if targets:
        chosen = [by_id[t] for t in targets if t in by_id]
        missing = [t for t in targets if t not in by_id]
        if missing:
            raise ValueError(f"未知 Skill 目标: {', '.join(missing)}")
    elif all_detected:
        chosen = [t for t in all_targets if t["detected"] or t["id"] == "agents_universal"]
    else:
        chosen = [by_id["agents_universal"]]

    content = render_companion_skill()
    results = []
    for target in chosen:
        skill_path = Path(target["path"])
        try:
            _atomic_write_text(skill_path, content)
            results.append({"id": target["id"], "name": target["name"], "success": True, "path": str(skill_path)})
        except OSError as exc:
            results.append(
                {"id": target["id"], "name": target["name"], "success": False, "path": str(skill_path), "error": str(exc)}
            )
    return {"skill_name": SKILL_NAME, "results": results}


def detect_agents(
    *,
    home_dir: Path | None = None,
    appdata_dir: Path | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Scan local machine for installed AI agents and inspect MCP + Skill status."""
    home = home_dir or _default_home()
    appdata = appdata_dir or _default_appdata(home)
    items: list[dict[str, Any]] = []
    for spec in AGENT_SPECS:
        cfg_path = _agent_config_path(spec, home, appdata)
        detected = any(_resolve_root(p, home, appdata).exists() for p in spec.detect_paths)
        entry = (
            _read_toml_mcp_entry(cfg_path, spec.container_key)
            if spec.format == "toml"
            else _read_json_mcp_entry(cfg_path, spec.container_key)
        )
        expected = _build_json_entry(spec, db_path=db_path)
        skill_path = (home / spec.skill_relpath / SKILL_NAME / "SKILL.md") if spec.skill_relpath else None
        items.append(
            {
                "id": spec.id,
                "name": spec.name,
                "format": spec.format,
                "config_path": str(cfg_path),
                "detected": detected,
                "mcp_installed": entry is not None,
                "needs_repair": _entry_needs_repair(entry, expected),
                "skill_supported": bool(spec.skill_relpath),
                "skill_path": str(skill_path) if skill_path else "",
                "skill_installed": bool(skill_path and skill_path.is_file()),
                "snippet": _format_toml_server_block(spec, db_path=db_path)
                if spec.format == "toml"
                else json.dumps({spec.container_key: {SERVER_NAME: expected}}, ensure_ascii=False, indent=2),
            }
        )
    return items


def install_mcp_for_agents(
    *,
    targets: list[str] | None = None,
    include_skill: bool = True,
    all_detected: bool = False,
    home_dir: Path | None = None,
    appdata_dir: Path | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """One-click install MCP (and optionally companion Skill) for selected or all detected agents."""
    home = home_dir or _default_home()
    appdata = appdata_dir or _default_appdata(home)
    shim_path = ensure_cli_shim(home_dir=home)
    specs_by_id = {s.id: s for s in AGENT_SPECS}

    if targets:
        unknown = [t for t in targets if t not in specs_by_id]
        if unknown:
            raise ValueError(f"不支持的客户端 ID: {', '.join(unknown)}，可选: {', '.join(specs_by_id)}")
        chosen_specs = [specs_by_id[t] for t in targets]
    else:
        detected_ids = {a["id"] for a in detect_agents(home_dir=home, appdata_dir=appdata, db_path=db_path) if a["detected"]}
        chosen_specs = [s for s in AGENT_SPECS if s.id in detected_ids] if (all_detected or detected_ids) else []
        if not chosen_specs:
            raise ValueError("本机未自动检测到已安装的受支持 AI Agent，可显式指定客户端 ID 或复制手动配置片段。")

    results = []
    skill_targets_to_install: list[str] = ["agents_universal"]
    for spec in chosen_specs:
        cfg_path = _agent_config_path(spec, home, appdata)
        if spec.format == "toml":
            ok, msg, backup = _write_toml_mcp(cfg_path, spec, home=home, db_path=db_path)
        else:
            ok, msg, backup = _write_json_mcp(cfg_path, spec, home=home, db_path=db_path)
        results.append(
            {
                "id": spec.id,
                "name": spec.name,
                "success": ok,
                "message": msg,
                "config_path": str(cfg_path),
                "backup_path": backup,
            }
        )
        if spec.skill_relpath:
            skill_targets_to_install.append(spec.id)

    skill_result = None
    if include_skill:
        skill_result = install_companion_skill(targets=skill_targets_to_install, home_dir=home)

    return {
        "shim_path": shim_path,
        "results": results,
        "skill": skill_result,
    }


def uninstall_mcp_for_agents(
    *,
    targets: list[str] | None = None,
    home_dir: Path | None = None,
    appdata_dir: Path | None = None,
) -> dict[str, Any]:
    home = home_dir or _default_home()
    appdata = appdata_dir or _default_appdata(home)
    specs_by_id = {s.id: s for s in AGENT_SPECS}
    if targets:
        unknown = [t for t in targets if t not in specs_by_id]
        if unknown:
            raise ValueError(f"不支持的客户端 ID: {', '.join(unknown)}")
        chosen = [specs_by_id[t] for t in targets]
    else:
        installed_ids = {a["id"] for a in detect_agents(home_dir=home, appdata_dir=appdata) if a["mcp_installed"]}
        chosen = [s for s in AGENT_SPECS if s.id in installed_ids]

    results = []
    for spec in chosen:
        cfg_path = _agent_config_path(spec, home, appdata)
        ok, msg = (
            _remove_toml_mcp(cfg_path, spec, home=home)
            if spec.format == "toml"
            else _remove_json_mcp(cfg_path, spec, home=home)
        )
        results.append({"id": spec.id, "name": spec.name, "success": ok, "message": msg, "config_path": str(cfg_path)})
    return {"results": results}


async def doctor_mcp(*, db_path: str | None = None, timeout: float = 15.0) -> dict[str, Any]:
    """Spawn the actual MCP stdio command and verify real JSON-RPC initialize + tools/list + ping handshake."""
    runtime = resolve_mcp_runtime(client_id="doctor", db_path=db_path)
    env = os.environ.copy()
    env.update(runtime["env"])
    extra_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        extra_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    proc = await asyncio.create_subprocess_exec(
        runtime["command"],
        *runtime["args"],
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        **extra_kwargs,
    )
    stdin = proc.stdin
    stdout = proc.stdout
    stderr = proc.stderr
    assert stdin is not None and stdout is not None and stderr is not None
    try:

        async def _rpc(req: dict[str, Any]) -> dict[str, Any]:
            stdin.write((json.dumps(req) + "\n").encode("utf-8"))
            await stdin.drain()
            line = await asyncio.wait_for(stdout.readline(), timeout=timeout)
            if not line:
                err_out = (await stderr.read()).decode("utf-8", errors="replace")
                raise RuntimeError(f"MCP 进程提前退出，stderr: {err_out[:500]}")
            return json.loads(line.decode("utf-8"))

        init_resp = await _rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "whai-doctor", "version": constants.APP_VERSION},
                },
            }
        )
        if "error" in init_resp:
            return {"ok": False, "error": str(init_resp["error"])}
        stdin.write((json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode("utf-8"))
        await stdin.drain()

        ping_resp = await _rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        if "error" in ping_resp:
            return {"ok": False, "error": str(ping_resp["error"])}

        tools_resp = await _rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        if "error" in tools_resp:
            return {"ok": False, "error": str(tools_resp["error"])}
        tools = [t["name"] for t in tools_resp.get("result", {}).get("tools", [])]
        return {
            "ok": True,
            "command": runtime["command"],
            "args": runtime["args"],
            "protocol_version": init_resp.get("result", {}).get("protocolVersion", ""),
            "server_info": init_resp.get("result", {}).get("serverInfo", {}),
            "tools": tools,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc) or exc.__class__.__name__, "command": runtime["command"]}
    finally:
        try:
            stdin.close()
        except Exception:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:
            proc.kill()
            await proc.wait()
