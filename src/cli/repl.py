"""Claude-Code-style lightweight interactive TUI/REPL for `whai`."""

from __future__ import annotations

import asyncio
import html
import importlib.util
import os
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.styles import Style

from src.cli.local_output import (
    IMAGE_EXTENSIONS,
    copy_edited_to_dir,
    copy_generated_to_dir,
    parse_inline_references,
)
from src.cli.setup_wizard import AskFn, PrintFn, run_setup_wizard
from src.cli.spinner import TerminalSpinner
from src.config import constants
from src.config.database import Database
from src.config.generation import MAX_REFERENCE_IMAGES
from src.managers.generation_service import (
    edit_local_image,
    generate_image,
    list_available_models,
    open_database,
)

SLASH_COMMANDS: tuple[tuple[str, str], ...] = (
    ("/model", "切换当前来源与模型（可带编号或名称）"),
    ("/size", "设置尺寸或画幅，如 /size 16:9 或 1536x1024"),
    ("/quality", "设置质量或分辨率，如 /quality high 或 2K"),
    ("/n", "设置每次生成张数，如 /n 2"),
    ("/format", "设置输出格式：png / jpeg / webp"),
    ("/transparent", "开关透明背景：/transparent on|off"),
    ("/ref", "管理多张参考图：/ref <路径> 添加，/ref remove <序号> 删除，/ref clear 清空"),
    ("/mask", "挂载局部重绘蒙版：/mask <路径> 或 /mask clear 清除"),
    ("/neg", "设置负向提示词，或 /neg clear 清除"),
    ("/seed", "设置随机种子整数，或 /seed clear 清除"),
    ("/out", "切换当前会话图片输出目录，或 /out reset 恢复当前目录"),
    ("/local", "开关保存到当前目录：/local on|off"),
    ("/edit", "离线零费用修图：/edit <文件> <resize|convert|compress|crop|rotate> ..."),
    ("/open", "用系统看图器打开刚生成的图片"),
    ("/nodes", "查看全部来源节点与就绪状态"),
    ("/mcp", "查看或管理 AI Agent MCP 接入（/mcp status|install|doctor）"),
    ("/stats", "查看生图统计（桌面 / CLI / MCP）"),
    ("/history", "查看最近作品库记录"),
    ("/setup", "重新运行交互式配置引导"),
    ("/ui", "在后台打开 WHai 桌面端界面"),
    ("/clear", "清空终端屏幕"),
    ("/help", "显示全部指令说明"),
    ("/exit", "退出交互模式"),
)

_SKIP_SCAN_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"}

_UI_STYLE = Style.from_dict(
    {
        "prompt": "bold #4A8B6C",
        "prompt-dir": "#8AA899",
        "bottom-toolbar": "bg:#1E2A24 #DCE8E0",
        "toolbar-key": "bold #8FE0B5",
        "toolbar-sep": "#567062",
        "completion-menu.completion": "bg:#1D2622 #DCE8E0",
        "completion-menu.completion.current": "bg:#2F5E48 #FFFFFF bold",
        "completion-menu.meta.completion": "bg:#1D2622 #9AB3A5",
        "completion-menu.meta.completion.current": "bg:#2F5E48 #E5F5EC",
    }
)


@dataclass
class ReplState:
    cwd: Path
    output_dir: Path
    save_local: bool = True
    source_id: str = ""
    source_name: str = ""
    model_config_id: str = ""
    model_id: str = ""
    model_display: str = ""
    interface_type: str = ""
    capabilities: dict[str, Any] = field(default_factory=dict)
    size: str = ""
    quality: str = ""
    n: int = 1
    output_format: str = "png"
    transparent: bool = False
    negative_prompt: str = ""
    seed: int | None = None
    reference_images: list[str] = field(default_factory=list)
    mask_image: str = ""
    last_outputs: list[str] = field(default_factory=list)
    models_cache: list[dict[str, Any]] = field(default_factory=list)

    @property
    def reference_image(self) -> str:
        return self.reference_images[0] if self.reference_images else ""

    @reference_image.setter
    def reference_image(self, value: str) -> None:
        cleaned = (value or "").strip()
        self.reference_images = [cleaned] if cleaned else []

    def apply_model(self, item: dict[str, Any]) -> None:
        self.source_id = item["source_id"]
        self.source_name = item["source_name"]
        self.model_config_id = item["model_config_id"]
        self.model_id = item["model_id"]
        self.model_display = item["display_name"]
        self.interface_type = item["interface_type"]
        self.capabilities = dict(item.get("capabilities") or {})
        defaults = item.get("defaults") or {}
        if not self.size or (self.capabilities.get("sizes") and self.size not in self.capabilities["sizes"] and not self.capabilities.get("custom_size")):
            self.size = str(defaults.get("size") or (self.capabilities.get("sizes") or ["1024x1024"])[0])
        if not self.quality or (self.capabilities.get("qualities") and self.quality not in self.capabilities["qualities"]):
            self.quality = str(defaults.get("quality") or (self.capabilities.get("qualities") or ["auto"])[0])


def _scan_local_images(cwd: Path, *, limit: int = 40) -> list[str]:
    results: list[str] = []
    try:
        for entry in sorted(cwd.iterdir(), key=lambda p: (not p.is_file(), p.name.lower())):
            if entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS:
                results.append(f"./{entry.name}")
                if len(results) >= limit:
                    return results
        # One level of subdirectories for project assets (e.g. ./assets/logo.png).
        for entry in sorted(cwd.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir() or entry.name in _SKIP_SCAN_DIRS or entry.name.startswith("."):
                continue
            try:
                for child in sorted(entry.iterdir(), key=lambda p: p.name.lower()):
                    if child.is_file() and child.suffix.lower() in IMAGE_EXTENSIONS:
                        results.append(f"./{entry.name}/{child.name}")
                        if len(results) >= limit:
                            return results
            except OSError:
                continue
    except OSError:
        pass
    return results


class WhaiCompleter(Completer):
    """Context-aware completer for `/` slash commands, model/size args, and `@` / `/ref` local images."""

    def __init__(self, state: ReplState):
        self.state = state

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        stripped = text.lstrip()

        # 1. Inline `@` / `@mask:` image path completion anywhere in prompt
        at_pos = text.rfind("@")
        if at_pos >= 0 and (at_pos == 0 or text[at_pos - 1].isspace()):
            frag = text[at_pos + 1 :]
            if " " not in frag:
                is_mask_prefix = frag.lower().startswith("mask:")
                search_frag = frag[5:] if is_mask_prefix else frag
                low = search_frag.lower()
                if not is_mask_prefix and "mask:".startswith(frag.lower()) and frag:
                    yield Completion("mask:", start_position=-len(frag), display_meta="局部重绘蒙版")
                for rel in _scan_local_images(self.state.cwd):
                    if not low or low in rel.lower():
                        completion_text = f"mask:{rel}" if is_mask_prefix else rel
                        yield Completion(
                            completion_text,
                            start_position=-len(frag),
                            display_meta="蒙版图片" if is_mask_prefix else "本地图片",
                        )
                return

        if not stripped.startswith("/"):
            return

        parts = stripped.split()
        has_trailing_space = text.endswith(" ")

        # 2. Completing the slash command itself
        if len(parts) == 1 and not has_trailing_space:
            prefix = parts[0].lower()
            for cmd, desc in SLASH_COMMANDS:
                if cmd.startswith(prefix):
                    yield Completion(cmd, start_position=-len(parts[0]), display_meta=desc)
            return

        cmd = parts[0].lower()
        arg = "" if has_trailing_space else parts[-1]
        arg_low = arg.lower()

        # 3. Sub-argument completion
        if cmd == "/model":
            for idx, m in enumerate(self.state.models_cache, start=1):
                label = m["model_id"]
                meta = f"{m['source_name']} · {m['display_name']}"
                if not arg_low or arg_low in label.lower() or arg_low in meta.lower() or arg_low == str(idx):
                    yield Completion(label, start_position=-len(arg), display=f"{idx}. {label}", display_meta=meta)
        elif cmd == "/size":
            for sz in self.state.capabilities.get("sizes") or ["1024x1024", "1536x1024", "1024x1536", "16:9", "9:16"]:
                if not arg_low or arg_low in sz.lower():
                    yield Completion(sz, start_position=-len(arg), display_meta="尺寸/画幅")
        elif cmd == "/quality":
            for q in self.state.capabilities.get("qualities") or ["auto", "high", "medium", "1K", "2K", "4K"]:
                if not arg_low or arg_low in q.lower():
                    yield Completion(q, start_position=-len(arg), display_meta="质量/分辨率")
        elif cmd == "/format":
            for fmt in ("png", "jpeg", "webp"):
                if fmt.startswith(arg_low):
                    yield Completion(fmt, start_position=-len(arg), display_meta="输出格式")
        elif cmd in ("/transparent", "/local"):
            for opt in ("on", "off"):
                if opt.startswith(arg_low):
                    yield Completion(opt, start_position=-len(arg))
        elif cmd == "/mcp":
            for sub, desc in (("status", "扫描 Agent 状态"), ("install", "一键接入已检测 Agent"), ("doctor", "运行握手自检")):
                if sub.startswith(arg_low):
                    yield Completion(sub, start_position=-len(arg), display_meta=desc)
        elif cmd in ("/ref", "/mask", "/edit"):
            if cmd in ("/ref", "/mask") and "clear".startswith(arg_low):
                yield Completion("clear", start_position=-len(arg), display_meta="清除" + ("全部参考图" if cmd == "/ref" else "当前蒙版"))
            if cmd == "/ref" and "remove".startswith(arg_low):
                yield Completion("remove", start_position=-len(arg), display_meta="按序号移除参考图")
            if len(parts) <= (2 if not has_trailing_space else 1):
                for rel in _scan_local_images(self.state.cwd):
                    if not arg_low or arg_low in rel.lower():
                        yield Completion(rel, start_position=-len(arg), display_meta="当前目录图片")
            elif cmd == "/edit" and len(parts) == (3 if not has_trailing_space else 2):
                for op, desc in (
                    ("resize", "等比缩放 (如 resize 1280 webp)"),
                    ("convert", "格式转换 (如 convert webp)"),
                    ("compress", "压缩品质 (如 compress 80 jpg)"),
                    ("rotate", "顺时针旋转 (90 / 180 / 270)"),
                    ("crop", "相对裁切 (left,top,right,bottom)"),
                ):
                    if op.startswith(arg_low):
                        yield Completion(op, start_position=-len(arg), display_meta=desc)


async def refresh_state_models(db: Database, state: ReplState) -> None:
    """Reload configured models from DB and sync active selection."""
    models = await list_available_models(db, configured_only=True)
    state.models_cache = models
    if not models:
        state.source_id = ""
        state.source_name = ""
        state.model_config_id = ""
        state.model_id = ""
        state.model_display = ""
        state.capabilities = {}
        return
    # Keep current selection if still valid
    if state.model_config_id:
        match = next((m for m in models if m["model_config_id"] == state.model_config_id), None)
        if match:
            state.apply_model(match)
            return
    # Otherwise pick DB default or first ready model
    default_item = next((m for m in models if m.get("is_default")), models[0])
    state.apply_model(default_item)


def _format_rel_or_abs(path_str: str, base: Path) -> str:
    try:
        rel = Path(path_str).resolve().relative_to(base.resolve())
        return f"./{rel.as_posix()}"
    except Exception:
        return path_str


def _open_path_in_os(path_str: str) -> None:
    if os.name == "nt":
        os.startfile(path_str)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path_str])
    else:
        subprocess.Popen(["xdg-open", path_str])


def launch_desktop_gui() -> str:
    """Launch WHai desktop GUI detached in background."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if sys.platform == "darwin":
            # Prefer launching the enclosing or sibling macOS .app bundle via `open -a`.
            app_bundle: Path | None = None
            if len(exe_dir.parents) >= 2 and exe_dir.parent.parent.suffix == ".app":
                app_bundle = exe_dir.parent.parent
            elif (exe_dir / "WHai-image-station.app").is_dir():
                app_bundle = exe_dir / "WHai-image-station.app"
            if app_bundle is not None:
                cmd = ["open", "-a", str(app_bundle)]
            else:
                gui_exe = exe_dir / "WHai-image-station"
                if not gui_exe.is_file():
                    raise FileNotFoundError(f"未找到桌面端程序：{gui_exe}")
                cmd = [str(gui_exe)]
        else:
            gui_exe = exe_dir / ("WHai-image-station.exe" if os.name == "nt" else "WHai-image-station")
            if not gui_exe.is_file():
                raise FileNotFoundError(f"未找到桌面端程序：{gui_exe}")
            cmd = [str(gui_exe)]
    else:
        if importlib.util.find_spec("PySide6") is None:
            raise RuntimeError(
                '当前环境仅安装了轻量 CLI/MCP（未安装 PySide6 桌面依赖）。'
                '如需启动桌面端，请安装桌面扩展：pip install "whai-image-station[desktop]"'
            )
        cmd = [sys.executable, "-m", "src.main"]

    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)
    return " ".join(cmd)


def _print_help(print_fn: PrintFn) -> None:
    print_fn("\n常用操作：")
    print_fn("  直接输入画面描述回车         立即生图并保存到当前目录（同时归档作品库）")
    print_fn("  @./图1.png @./图2.png 描述   单次附带单张或多张参考图融合")
    print_fn("  @./原图.png @mask:./蒙版.png 局部重绘（透明区域表示重绘区）")
    print_fn("\n斜杠指令：")
    for cmd, desc in SLASH_COMMANDS:
        print_fn(f"  {cmd:<14} {desc}")
    print_fn("")


def _print_banner(state: ReplState, print_fn: PrintFn) -> None:
    model_txt = f"{state.source_name} / {state.model_display}" if state.model_id else "未配置（输入 /setup 开始配置）"
    ref_cap = "支持" if state.capabilities.get("reference") else "未开启"
    out_txt = _format_rel_or_abs(str(state.output_dir), state.cwd) if state.save_local else "仅作品库"
    if out_txt == "./.":
        out_txt = str(state.cwd)
    print_fn(f"\n╭─ WHai Image Station v{constants.APP_VERSION} · 交互式生图工作台 ─╮")
    print_fn(f"  工作目录: {state.cwd}")
    print_fn(f"  当前模型: {model_txt}  |  参考图: {ref_cap}  |  输出: {out_txt}")
    print_fn("  直接输入提示词回车生图；输入 / 唤出指令补全；输入 @ 引用当前目录图片")
    print_fn("╰────────────────────────────────────────────────────────────╯\n")


async def handle_slash_command(
    db: Database,
    state: ReplState,
    line: str,
    *,
    print_fn: PrintFn,
    ask_fn: AskFn | None = None,
) -> bool:
    """Execute a slash command. Returns False to exit the REPL, True to continue."""
    try:
        tokens = shlex.split(line, posix=(os.name != "nt"))
    except ValueError:
        tokens = line.split()
    if not tokens:
        return True

    # Strip wrapping quotes on Windows non-posix split
    tokens = [t.strip('"').strip("'") if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"') else t for t in tokens]
    cmd = tokens[0].lower()
    args = tokens[1:]

    if cmd in ("/exit", "/quit", "/q"):
        print_fn("已退出 WHai 交互模式。")
        return False

    if cmd in ("/help", "/?"):
        _print_help(print_fn)
        return True

    if cmd == "/clear":
        os.system("cls" if os.name == "nt" else "clear")
        _print_banner(state, print_fn)
        return True

    if cmd == "/model":
        await refresh_state_models(db, state)
        if not state.models_cache:
            print_fn("暂无已配置模型，请输入 /setup 配置节点。")
            return True
        if not args:
            print_fn("可用模型列表（输入 `/model 编号` 或 `/model 模型ID` 切换）：")
            for idx, m in enumerate(state.models_cache, start=1):
                mark = " *" if m["model_config_id"] == state.model_config_id else "  "
                ref = "参考图" if m["capabilities"]["reference"] else "文生图"
                print_fn(f" {mark} {idx}. {m['source_name']} / {m['display_name']} ({m['model_id']}) [{ref}]")
            return True
        query = " ".join(args).strip()
        picked: dict[str, Any] | None = None
        if query.isdigit() and 1 <= int(query) <= len(state.models_cache):
            picked = state.models_cache[int(query) - 1]
        else:
            q_low = query.lower()
            picked = next(
                (
                    m
                    for m in state.models_cache
                    if m["model_id"].lower() == q_low
                    or m["display_name"].lower() == q_low
                    or m["model_config_id"].lower() == q_low
                    or f"{m['source_name']}/{m['model_id']}".lower() == q_low
                ),
                None,
            )
            if not picked:
                picked = next(
                    (m for m in state.models_cache if q_low in m["model_id"].lower() or q_low in m["display_name"].lower()),
                    None,
                )
        if not picked:
            print_fn(f"未找到模型「{query}」，输入 `/model` 查看列表。")
            return True
        state.apply_model(picked)
        await db.set_pref("last_source", picked["source_id"])
        await db.set_pref("last_model", picked["model_config_id"])
        print_fn(f"✓ 已切换默认模型：{picked['source_name']} / {picked['display_name']} ({picked['model_id']})")
        return True

    if cmd == "/size":
        if not args:
            avail = ", ".join(state.capabilities.get("sizes") or [])
            print_fn(f"当前尺寸：{state.size or '默认'}" + (f" | 可选：{avail}" if avail else ""))
            return True
        state.size = args[0]
        print_fn(f"✓ 尺寸已设为：{state.size}")
        return True

    if cmd == "/quality":
        if not args:
            avail = ", ".join(state.capabilities.get("qualities") or [])
            print_fn(f"当前质量：{state.quality or '默认'}" + (f" | 可选：{avail}" if avail else ""))
            return True
        state.quality = args[0]
        print_fn(f"✓ 质量已设为：{state.quality}")
        return True

    if cmd == "/n":
        if not args:
            print_fn(f"当前单次生成张数：{state.n}")
            return True
        try:
            val = int(args[0])
            if not 1 <= val <= 4:
                raise ValueError
            state.n = val
            print_fn(f"✓ 生成张数已设为：{state.n}")
        except ValueError:
            print_fn("张数请填 1~4 之间的整数，例如 `/n 2`。")
        return True

    if cmd == "/format":
        if not args:
            print_fn(f"当前输出格式：{state.output_format}")
            return True
        fmt = args[0].lower()
        if fmt == "jpg":
            fmt = "jpeg"
        if fmt not in ("png", "jpeg", "webp"):
            print_fn("仅支持 png / jpeg / webp。")
            return True
        state.output_format = fmt
        print_fn(f"✓ 输出格式已设为：{state.output_format}")
        return True

    if cmd == "/transparent":
        if not args:
            state.transparent = not state.transparent
        else:
            state.transparent = args[0].lower() in ("on", "true", "1", "yes")
        print_fn(f"✓ 透明背景：{'开启' if state.transparent else '关闭'}")
        return True

    if cmd == "/neg":
        if not args:
            print_fn(f"当前负向提示词：{state.negative_prompt or '（无）'}")
            return True
        if args[0].lower() in ("clear", "none", "off"):
            state.negative_prompt = ""
            print_fn("✓ 已清除负向提示词。")
        else:
            state.negative_prompt = " ".join(args)
            print_fn(f"✓ 负向提示词已设为：{state.negative_prompt}")
        return True

    if cmd == "/seed":
        if not args:
            print_fn(f"当前随机种子：{state.seed if state.seed is not None else '随机'}")
            return True
        if args[0].lower() in ("clear", "none", "random"):
            state.seed = None
            print_fn("✓ 已恢复随机种子。")
        else:
            try:
                state.seed = int(args[0])
                print_fn(f"✓ 随机种子已设为：{state.seed}")
            except ValueError:
                print_fn("种子必须是整数，例如 `/seed 42`。")
        return True

    if cmd == "/ref":
        if not args:
            if not state.reference_images:
                print_fn("当前参考图：（无）")
            else:
                print_fn(f"当前已挂载 {len(state.reference_images)} 张参考图：")
                for idx, ref_item in enumerate(state.reference_images, start=1):
                    print_fn(f"  {idx}. {_format_rel_or_abs(ref_item, state.cwd)}")
            return True
        if args[0].lower() in ("clear", "none", "off"):
            state.reference_images = []
            print_fn("✓ 已清空全部参考图。")
            return True
        if args[0].lower() in ("remove", "rm", "del") and len(args) >= 2:
            if not args[1].isdigit() or not (1 <= int(args[1]) <= len(state.reference_images)):
                print_fn(f"请输入有效序号（1~{len(state.reference_images)}），例如 `/ref remove 1`。")
                return True
            removed = state.reference_images.pop(int(args[1]) - 1)
            print_fn(f"✓ 已移除参考图：{_format_rel_or_abs(removed, state.cwd)}")
            return True
        raw_ref = " ".join(args).strip()
        if raw_ref.lower().startswith(("http://", "https://")):
            resolved_ref = raw_ref
        else:
            p = Path(raw_ref).expanduser()
            if not p.is_absolute():
                p = (state.cwd / p).resolve()
            if not p.is_file():
                print_fn(f"未找到图片文件：{p}")
                return True
            resolved_ref = str(p)
        if resolved_ref in state.reference_images:
            print_fn("该参考图已在列表中。")
            return True
        if len(state.reference_images) >= MAX_REFERENCE_IMAGES:
            print_fn(f"最多可挂载 {MAX_REFERENCE_IMAGES} 张参考图，请先 `/ref remove <序号>` 或 `/ref clear`。")
            return True
        state.reference_images.append(resolved_ref)
        print_fn(
            f"✓ 已挂载参考图 #{len(state.reference_images)}：{_format_rel_or_abs(resolved_ref, state.cwd)}"
        )
        return True

    if cmd == "/mask":
        if not args:
            print_fn(
                f"当前蒙版：{_format_rel_or_abs(state.mask_image, state.cwd) if state.mask_image else '（无）'}"
            )
            return True
        raw_mask = " ".join(args).strip()
        if raw_mask.lower() in ("clear", "none", "off"):
            state.mask_image = ""
            print_fn("✓ 已清除局部重绘蒙版。")
            return True
        if raw_mask.lower().startswith(("http://", "https://")):
            state.mask_image = raw_mask
            print_fn(f"✓ 已挂载蒙版 URL：{raw_mask}")
            return True
        p = Path(raw_mask).expanduser()
        if not p.is_absolute():
            p = (state.cwd / p).resolve()
        if not p.is_file():
            print_fn(f"未找到蒙版文件：{p}")
            return True
        state.mask_image = str(p)
        print_fn(f"✓ 已挂载局部重绘蒙版：{_format_rel_or_abs(str(p), state.cwd)}")
        return True

    if cmd == "/out":
        if not args:
            print_fn(f"当前本地输出目录：{state.output_dir}（自动保存：{'开启' if state.save_local else '关闭'}）")
            return True
        target = " ".join(args).strip()
        if target.lower() in ("reset", "cwd", "."):
            state.output_dir = state.cwd
            print_fn(f"✓ 已恢复输出目录为当前文件夹：{state.output_dir}")
            return True
        p = Path(target).expanduser()
        if not p.is_absolute():
            p = (state.cwd / p).resolve()
        state.output_dir = p
        state.save_local = True
        print_fn(f"✓ 输出目录已设为：{state.output_dir}")
        return True

    if cmd == "/local":
        if not args:
            state.save_local = not state.save_local
        else:
            state.save_local = args[0].lower() in ("on", "true", "1", "yes")
        print_fn(f"✓ 自动保存到当前目录：{'开启' if state.save_local else '关闭（仅存作品库）'}")
        return True

    if cmd == "/edit":
        if len(args) < 2:
            print_fn("用法：/edit <图片路径> <resize|convert|compress|rotate|crop> [参数]")
            print_fn("示例：/edit ./hero.png resize 1280 webp")
            print_fn("      /edit ./hero.png rotate 90")
            return True
        in_path = Path(args[0]).expanduser()
        if not in_path.is_absolute():
            in_path = (state.cwd / in_path).resolve()
        if not in_path.is_file():
            print_fn(f"未找到输入图片：{in_path}")
            return True
        op = args[1].lower()
        if op not in ("convert", "resize", "compress", "crop", "rotate"):
            print_fn("操作仅支持：convert / resize / compress / crop / rotate")
            return True
        fmt = "PNG"
        edge = 2048
        quality = 85
        rotation = 90
        crop: list[float] | None = None
        rest = args[2:]
        try:
            if op == "convert" and rest:
                fmt = rest[0].upper()
            elif op == "resize":
                if rest:
                    edge = int(rest[0])
                if len(rest) >= 2:
                    fmt = rest[1].upper()
            elif op == "compress":
                if rest:
                    quality = int(rest[0])
                if len(rest) >= 2:
                    fmt = rest[1].upper()
            elif op == "rotate" and rest:
                rotation = int(rest[0])
            elif op == "crop" and rest:
                crop = [float(x.strip()) for x in rest[0].split(",")]
        except ValueError as exc:
            print_fn(f"参数格式有误：{exc}")
            return True
        if fmt == "JPG":
            fmt = "JPEG"
        res = await edit_local_image(
            db,
            input_path=str(in_path),
            operation=op,
            output_format=fmt,
            edge=edge,
            quality=quality,
            crop=crop,
            rotation=rotation,
            origin="cli",
        )
        local_path = ""
        warn = ""
        if state.save_local:
            local_path, warn = copy_edited_to_dir(res["output_path"], state.output_dir, str(in_path), op)
        primary = local_path or res["output_path"]
        state.last_outputs = [primary]
        print_fn(f"✓ 离线处理完成（{op}）：{res['width']}x{res['height']} {res['format']} ({res['size_text']})")
        print_fn(f"  -> {_format_rel_or_abs(primary, state.cwd)}")
        if local_path:
            print_fn("  （已同步归档至桌面作品库）")
        if warn:
            print_fn(f"  提示：{warn}")
        return True

    if cmd == "/open":
        target_path = " ".join(args).strip() if args else (state.last_outputs[0] if state.last_outputs else "")
        if not target_path:
            print_fn("当前还没有可打开的图片，先生成一张试试吧。")
            return True
        p = Path(target_path).expanduser()
        if not p.is_absolute():
            p = (state.cwd / p).resolve()
        if not p.exists():
            print_fn(f"文件不存在：{p}")
            return True
        try:
            _open_path_in_os(str(p))
            print_fn(f"✓ 已打开：{_format_rel_or_abs(str(p), state.cwd)}")
        except Exception as exc:
            print_fn(f"打开失败：{exc}")
        return True

    if cmd == "/nodes":
        sources = await db.get_sources()
        models = await db.get_source_models()
        if not sources:
            print_fn("暂无来源节点，输入 `/setup` 快速配置。")
            return True
        for s in sources:
            cnt = sum(1 for m in models if m["source_id"] == s["id"])
            status = "就绪" if (s["auth_preset"] == "none" or bool(s.get("api_key_encrypted"))) else "缺密钥"
            print_fn(f"  - {s['name']} [{s['interface_type']}] | {status} | {cnt} 个模型 | {s['api_base_url']}")
        return True

    if cmd == "/mcp":
        from src.mcp.installer import detect_agents, doctor_mcp, install_mcp_for_agents

        sub = args[0].lower() if args else "status"
        if sub == "install":
            res = install_mcp_for_agents(all_detected=True, include_skill=True)
            ok = sum(1 for r in res["results"] if r["success"])
            print_fn(f"✓ 已为 {ok} 款检测到的 AI Agent 接入 MCP 与配套 Skill。")
        elif sub == "doctor":
            print_fn("正在执行 MCP 握手自检...")
            rep = await doctor_mcp(db_path=db.db_path)
            if rep["ok"]:
                print_fn(f"✓ MCP 自检通过（协议 {rep['protocol_version']}，{len(rep['tools'])} 个工具）")
            else:
                print_fn(f"✗ MCP 自检失败：{rep['error']}")
        else:
            agents = detect_agents()
            detected = [a for a in agents if a["detected"]]
            connected = sum(1 for a in detected if a["mcp_installed"])
            print_fn(f"本机检测到 {len(detected)} 款 AI Agent，已接入 MCP：{connected} 款")
            for a in detected:
                print_fn(
                    f"  - {a['name']}: MCP={'已接入' if a['mcp_installed'] else '未接入'} | "
                    f"Skill={'已安装' if a['skill_installed'] else '未安装'}"
                )
        return True

    if cmd == "/stats":
        stats = await db.get_generation_stats()
        print_fn(
            f"累计任务：{stats['total_tasks']}（成功 {stats['completed_tasks']} / 失败 {stats['failed_tasks']}）| "
            f"累计图片：{stats['total_images']} 张 | 今日：{stats['today_images']} 张"
        )
        for origin, bucket in stats["by_origin"].items():
            print_fn(f"  - {origin}: {bucket['tasks']} 次任务, {bucket['images']} 张图片")
        return True

    if cmd == "/history":
        limit = 8
        if args and args[0].isdigit():
            limit = max(1, min(30, int(args[0])))
        rows, total = await db.search_history(limit=limit)
        print_fn(f"最近作品库记录（共 {total} 条，显示前 {len(rows)} 条）：")
        for r in rows:
            print_fn(
                f"  - [{r.get('origin', 'desktop')}] {r['status']} | {(r.get('created_at') or '')[:16]} | "
                f"{(r.get('prompt') or '')[:42]}"
            )
        return True

    if cmd == "/setup":
        await run_setup_wizard(db, ask_fn=ask_fn, print_fn=print_fn)
        await refresh_state_models(db, state)
        return True

    if cmd == "/ui":
        try:
            launched = launch_desktop_gui()
            print_fn(f"✓ 已在后台启动桌面端：{launched}")
        except Exception as exc:
            print_fn(f"启动桌面端失败：{exc}")
        return True

    print_fn(f"未知指令：{cmd}，输入 `/help` 查看全部指令。")
    return True


async def handle_prompt_generation(
    db: Database,
    state: ReplState,
    raw_prompt: str,
    *,
    print_fn: PrintFn,
    interactive_spinner: bool = False,
) -> bool:
    """Generate image(s) from a user prompt inside the REPL."""
    prompt, inline_refs, inline_mask = parse_inline_references(raw_prompt, cwd=state.cwd)
    refs = list(inline_refs) if inline_refs else list(state.reference_images)
    mask = inline_mask or state.mask_image
    if not prompt:
        print_fn("请输入画面描述内容。")
        return False

    if not state.model_id:
        await refresh_state_models(db, state)
        if not state.model_id:
            print_fn("当前没有可用模型，请先输入 `/setup` 配置节点。")
            return False

    ref_note = ""
    if len(refs) == 1:
        ref_note = f" | 参考图: {Path(refs[0]).name}"
    elif len(refs) > 1:
        ref_note = f" | 多图参考: {len(refs)} 张"
    mask_note = f" | 蒙版: {Path(mask).name}" if mask else ""
    summary_header = f"{state.source_name} / {state.model_display} · {state.size} · {state.n} 张{ref_note}{mask_note}"
    use_spinner = interactive_spinner and sys.stderr.isatty()
    if not use_spinner:
        print_fn(f"⏳ 正在生成（{summary_header}）...")

    try:
        async with TerminalSpinner(f"预检中（{summary_header}）", enabled=use_spinner) as spinner:
            result = await generate_image(
                db,
                prompt=prompt,
                source=state.source_id,
                model=state.model_config_id,
                size=state.size,
                quality=state.quality,
                n=state.n,
                seed=state.seed,
                negative_prompt=state.negative_prompt,
                reference_images=refs,
                mask_image=mask,
                output_format=state.output_format,
                transparent=state.transparent,
                origin="cli",
                progress_callback=spinner.update if use_spinner else None,
            )
    except (KeyboardInterrupt, asyncio.CancelledError):
        print_fn("⏹ 已取消当前生成任务。")
        return False
    except Exception as exc:
        print_fn(f"✗ 生成失败：{exc}")
        return False

    if not result["success"]:
        print_fn(f"✗ 生成失败：{result.get('error', '未知错误')}")
        return False

    local_paths: list[str] = []
    warn = ""
    if state.save_local:
        local_paths, warn = copy_generated_to_dir(
            result["output_paths"],
            state.output_dir,
            prompt,
            fallback_ext=state.output_format,
        )

    shown_paths = local_paths or result["output_paths"]
    state.last_outputs = list(shown_paths)
    dur_s = result["duration_ms"] / 1000.0
    print_fn(f"✓ 生成完成！共 {result['count']} 张 | 耗时 {dur_s:.1f}s")
    for p in shown_paths:
        print_fn(f"  -> {_format_rel_or_abs(p, state.cwd)}")
    if local_paths:
        print_fn("  （已同步归档至桌面作品库，输入 `/open` 可直接看图）")
    if warn:
        print_fn(f"  提示：{warn}")
    return True


def _build_toolbar(state: ReplState) -> Callable[[], HTML]:
    def _render() -> HTML:
        mdl = f"{state.source_name}/{state.model_id}" if state.model_id else "未配置"
        if len(mdl) > 28:
            mdl = mdl[:27] + "…"
        if not state.reference_images:
            ref = "无"
        elif len(state.reference_images) == 1:
            ref = Path(state.reference_images[0]).name
            if len(ref) > 14:
                ref = ref[:13] + "…"
        else:
            ref = f"{len(state.reference_images)}张"
        mask_seg = ""
        if state.mask_image:
            m_name = Path(state.mask_image).name
            if len(m_name) > 12:
                m_name = m_name[:11] + "…"
            mask_seg = f" <toolbar-sep>│</toolbar-sep> <toolbar-key>蒙版:</toolbar-key> {html.escape(m_name)}"
        out = "当前目录" if (state.save_local and state.output_dir == state.cwd) else (state.output_dir.name if state.save_local else "仅作品库")
        return HTML(
            f" <toolbar-key>模型:</toolbar-key> {html.escape(mdl)}"
            f" <toolbar-sep>│</toolbar-sep> <toolbar-key>尺寸:</toolbar-key> {html.escape(state.size or '-')}"
            f" <toolbar-sep>│</toolbar-sep> <toolbar-key>张数:</toolbar-key> {state.n}"
            f" <toolbar-sep>│</toolbar-sep> <toolbar-key>参考图:</toolbar-key> {html.escape(ref)}"
            f"{mask_seg}"
            f" <toolbar-sep>│</toolbar-sep> <toolbar-key>保存:</toolbar-key> {html.escape(out)}"
            f" <toolbar-sep>│</toolbar-sep> /help · Ctrl+D 退出 "
        )

    return _render


async def run_interactive_cli(
    *,
    db_path: str | None = None,
    cwd: Path | None = None,
    force_setup: bool = False,
) -> int:
    """Entry point for bare `whai` interactive TUI/REPL."""
    work_dir = (cwd or Path.cwd()).resolve()
    db = await open_database(db_path)
    state = ReplState(cwd=work_dir, output_dir=work_dir)

    def print_fn(text: str) -> None:
        print(text, flush=True)

    try:
        await refresh_state_models(db, state)
        if force_setup or not state.models_cache:
            await run_setup_wizard(db, print_fn=print_fn)
            await refresh_state_models(db, state)
            if force_setup:
                return 0

        _print_banner(state, print_fn)

        history_path = Path(constants.DEFAULT_DB_PATH).parent / "cli_history.txt"
        history_path.parent.mkdir(parents=True, exist_ok=True)
        session: PromptSession[str] = PromptSession(
            history=FileHistory(str(history_path)),
            completer=WhaiCompleter(state),
            complete_while_typing=True,
            bottom_toolbar=_build_toolbar(state),
            style=_UI_STYLE,
        )

        while True:
            try:
                folder_name = state.cwd.name or str(state.cwd)
                prompt_tokens = HTML(
                    f"<prompt>whai</prompt><prompt-dir>({html.escape(folder_name)})</prompt-dir><prompt>❯ </prompt>"
                )
                raw = await session.prompt_async(prompt_tokens)
            except KeyboardInterrupt:
                print_fn("^C（输入 /exit 或按 Ctrl+D 退出）")
                continue
            except EOFError:
                print_fn("\n已退出 WHai 交互模式。")
                return 0

            line = raw.strip()
            if not line:
                continue
            if line.startswith("/"):
                keep_going = await handle_slash_command(db, state, line, print_fn=print_fn)
                if not keep_going:
                    return 0
            else:
                await handle_prompt_generation(db, state, line, print_fn=print_fn, interactive_spinner=True)
    finally:
        from src.adapters import get_all_adapters

        for adapter in get_all_adapters():
            await adapter.close()
        await db.close()
