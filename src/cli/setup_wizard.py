"""Interactive first-run and re-run setup wizard for `whai` CLI."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from src.config import constants, encryption
from src.config.database import Database
from src.config.providers import PROVIDER_PRESETS, make_preset
from src.managers.discovery_manager import discover_models
from src.managers.generation_service import list_available_models
from src.managers.node_profile_manager import import_profile
from src.mcp.installer import (
    detect_agents,
    get_cli_path_status,
    install_cli_to_path,
    install_mcp_for_agents,
)

AskFn = Callable[[str, str, bool], str]
PrintFn = Callable[[str], None]


def _default_print(text: str) -> None:
    print(text, flush=True)


def _make_default_ask() -> AskFn:
    try:
        from prompt_toolkit import prompt as pt_prompt
    except Exception:
        pt_prompt = None

    def _ask(label: str, default: str = "", is_password: bool = False) -> str:
        suffix = f" [{default}]" if default and not is_password else ""
        prompt_text = f"{label}{suffix}: "
        if pt_prompt is not None:
            try:
                value = pt_prompt(prompt_text, is_password=is_password)
            except (EOFError, KeyboardInterrupt):
                raise
            except Exception:
                value = input(prompt_text)
        else:
            value = input(prompt_text)
        cleaned = value.strip()
        return cleaned if cleaned else default

    return _ask


async def _ask_async(ask_fn: AskFn, label: str, default: str = "", *, is_password: bool = False) -> str:
    return await asyncio.to_thread(ask_fn, label, default, is_password)


async def _save_default_model(db: Database, source_id: str, model_id: str) -> None:
    if source_id:
        await db.set_pref("last_source", source_id)
    if model_id:
        await db.set_pref("last_model", model_id)


async def _setup_relay(db: Database, ask_fn: AskFn, print_fn: PrintFn) -> dict[str, Any]:
    print_fn("\n选择中转站协议类型：")
    print_fn("  1. New-API / One-API · 标准图像接口 (/v1/images/generations & /edits)  [推荐]")
    print_fn("  2. New-API / One-API · 对话生图 (/v1/chat/completions)")
    print_fn("  3. New-API / One-API · Gemini 反代 (:generateContent)")
    proto_choice = await _ask_async(ask_fn, "请选择协议 [1-3]", "1")
    preset_key = {
        "1": "new_api_images",
        "2": "new_api_chat",
        "3": "new_api_gemini",
    }.get(proto_choice, "new_api_images")

    default_url = "https://your-relay.example.com/v1beta" if preset_key == "new_api_gemini" else "https://your-relay.example.com/v1"
    name = await _ask_async(ask_fn, "节点名称", PROVIDER_PRESETS[preset_key]["name"])
    base_url = await _ask_async(ask_fn, "接口地址 (Base URL)", default_url)
    api_key = await _ask_async(ask_fn, "API Key（输入后本地加密保存）", "", is_password=True)

    source, models = make_preset(preset_key, "src_" + uuid4().hex)
    source["name"] = name
    source["api_base_url"] = base_url.rstrip("/")
    if api_key:
        source["api_key_encrypted"] = encryption.encrypt(api_key)

    discovered_models: list[dict[str, Any]] = []
    if api_key and base_url and "example.com" not in base_url:
        try_discover = (await _ask_async(ask_fn, "是否立即只读自动发现该节点可用模型？(Y/n)", "Y")).lower()
        if try_discover in ("", "y", "yes"):
            print_fn("正在只读拉取模型列表（不产生付费生图）...")
            try:
                discovered = await discover_models(source, api_key=api_key)
                image_candidates = [m for m in discovered if m.is_image_candidate]
                shown = image_candidates[:12] if image_candidates else discovered[:12]
                if shown:
                    print_fn(f"发现 {len(discovered)} 个模型，候选图像模型 {len(image_candidates)} 个：")
                    for idx, item in enumerate(shown, start=1):
                        ref_txt = "支持参考图" if item.capabilities.get("reference") else "文生图"
                        print_fn(f"  {idx}. {item.model_id}  ({ref_txt})")
                    pick = await _ask_async(ask_fn, "输入默认模型编号，或回车全部写入并选第 1 个", "1")
                    for idx, item in enumerate(shown, start=1):
                        discovered_models.append(
                            {
                                "id": "mdl_" + uuid4().hex,
                                "source_id": source["id"],
                                "display_name": item.display_name,
                                "model_id": item.model_id,
                                "is_active": 1,
                                "sort_order": idx,
                                "capabilities_json": item.capabilities,
                                "reference_image_enabled": 1 if item.capabilities.get("reference") else 0,
                            }
                        )
                    if pick.isdigit() and 1 <= int(pick) <= len(discovered_models):
                        chosen_idx = int(pick) - 1
                        discovered_models.insert(0, discovered_models.pop(chosen_idx))
                else:
                    print_fn("未从远端接口发现候选模型，将保留默认模型模板。")
            except Exception as exc:
                print_fn(f"自动发现失败（{exc}），将改用手动填写模型 ID。")

    if discovered_models:
        models = discovered_models
    else:
        custom_mid = await _ask_async(ask_fn, "默认模型 ID（留空使用预设）", models[0]["model_id"] if models else "gpt-image-1")
        if custom_mid and (not models or models[0]["model_id"] != custom_mid):
            models = [
                {
                    "id": "mdl_" + uuid4().hex,
                    "source_id": source["id"],
                    "display_name": custom_mid,
                    "model_id": custom_mid,
                    "is_active": 1,
                    "sort_order": 1,
                    "reference_image_enabled": 1,
                }
            ]

    async with db.transaction():
        await db.save_source(source)
        for m in models:
            await db.save_source_model(m)

    default_model_id = models[0]["id"] if models else ""
    await _save_default_model(db, source["id"], default_model_id)
    print_fn(f"✓ 已保存节点「{source['name']}」（{len(models)} 个模型），并设为默认。")
    return {"configured": True, "source_id": source["id"], "model_id": default_model_id}


async def _setup_profile(db: Database, ask_fn: AskFn, print_fn: PrintFn) -> dict[str, Any]:
    raw = await _ask_async(ask_fn, "粘贴 Node Profile 分享码 (whai://node/v1/...) 或 JSON 文件路径", "")
    if not raw:
        print_fn("未输入内容，已跳过导入。")
        return {"configured": False}
    result = await import_profile(db, raw, conflict_mode="rename")
    print_fn(f"✓ 导入成功：{result['imported_nodes']} 个节点，{result['imported_models']} 个模型。")
    for node_name in result.get("nodes_needing_key") or []:
        key = await _ask_async(ask_fn, f"为「{node_name}」填写 API Key（回车稍后设置）", "", is_password=True)
        if key:
            src = next((s for s in await db.get_sources() if s["name"] == node_name), None)
            if src:
                src["api_key_encrypted"] = encryption.encrypt(key)
                await db.save_source(src)
                print_fn(f"✓ 已加密保存「{node_name}」的 API Key。")
    node_ids = result.get("node_ids") or []
    if node_ids:
        sid = node_ids[0]
        s_models = await db.get_source_models(source_id=sid, active_only=True)
        await _save_default_model(db, sid, s_models[0]["id"] if s_models else "")
    return {"configured": True, "imported_nodes": result["imported_nodes"]}


async def _setup_official(db: Database, ask_fn: AskFn, print_fn: PrintFn) -> dict[str, Any]:
    print_fn("\n选择官方服务商：")
    print_fn("  1. OpenAI (GPT Image)")
    print_fn("  2. Google Gemini (Nano Banana)")
    print_fn("  3. Black Forest Labs (FLUX.2)")
    print_fn("  4. MiniMax (Image-01)")
    choice = await _ask_async(ask_fn, "请选择 [1-4]", "1")
    preset_key = {"1": "openai", "2": "gemini", "3": "bfl", "4": "minimax"}.get(choice, "openai")
    api_key = await _ask_async(ask_fn, f"输入 {PROVIDER_PRESETS[preset_key]['name']} API Key", "", is_password=True)
    if not api_key:
        print_fn("未填写 API Key，已取消添加。")
        return {"configured": False}

    # Reuse existing preset source if already present without key.
    existing = next(
        (
            s
            for s in await db.get_sources()
            if s["interface_type"] == PROVIDER_PRESETS[preset_key]["interface_type"]
            and s["api_base_url"].rstrip("/") == PROVIDER_PRESETS[preset_key]["api_base_url"].rstrip("/")
        ),
        None,
    )
    if existing:
        existing["api_key_encrypted"] = encryption.encrypt(api_key)
        existing["is_active"] = 1
        await db.save_source(existing)
        models = await db.get_source_models(source_id=existing["id"], active_only=True)
        default_mid = models[0]["id"] if models else ""
        await _save_default_model(db, existing["id"], default_mid)
        print_fn(f"✓ 已更新官方来源「{existing['name']}」密钥并设为默认。")
        return {"configured": True, "source_id": existing["id"], "model_id": default_mid}

    source, models = make_preset(preset_key, "src_" + uuid4().hex)
    source["api_key_encrypted"] = encryption.encrypt(api_key)
    async with db.transaction():
        await db.save_source(source)
        for m in models:
            await db.save_source_model(m)
    default_mid = models[0]["id"] if models else ""
    await _save_default_model(db, source["id"], default_mid)
    print_fn(f"✓ 已添加官方来源「{source['name']}」（{len(models)} 个模型）并设为默认。")
    return {"configured": True, "source_id": source["id"], "model_id": default_mid}


async def _setup_comfyui(db: Database, ask_fn: AskFn, print_fn: PrintFn) -> dict[str, Any]:
    url = await _ask_async(ask_fn, "本地或局域网 ComfyUI 地址", "http://127.0.0.1:8188")
    name = await _ask_async(ask_fn, "节点名称", "本地 ComfyUI")
    source, models = make_preset("comfyui", "src_" + uuid4().hex)
    source["name"] = name
    source["api_base_url"] = url.rstrip("/")

    print_fn("正在探测本地 ComfyUI 检查点模型...")
    try:
        discovered = await discover_models(source)
        if discovered:
            models = [
                {
                    "id": "mdl_" + uuid4().hex,
                    "source_id": source["id"],
                    "display_name": item.display_name,
                    "model_id": item.model_id,
                    "is_active": 1,
                    "sort_order": idx,
                    "capabilities_json": item.capabilities,
                    "reference_image_enabled": 1,
                }
                for idx, item in enumerate(discovered[:10], start=1)
            ]
            print_fn(f"✓ 自动发现 {len(discovered)} 个 ComfyUI Checkpoint，已导入前 {len(models)} 个。")
    except Exception as exc:
        print_fn(f"暂未连上 ComfyUI（{exc}），已先保存节点模板，启动 ComfyUI 后即可直接使用。")

    async with db.transaction():
        await db.save_source(source)
        for m in models:
            await db.save_source_model(m)
    default_mid = models[0]["id"] if models else ""
    await _save_default_model(db, source["id"], default_mid)
    print_fn(f"✓ 已保存「{source['name']}」并设为默认。")
    return {"configured": True, "source_id": source["id"], "model_id": default_mid}


async def run_setup_wizard(
    db: Database,
    *,
    ask_fn: AskFn | None = None,
    print_fn: PrintFn | None = None,
    check_integrations: bool = True,
) -> dict[str, Any]:
    """Run the guided CLI onboarding wizard."""
    ask = ask_fn or _make_default_ask()
    out = print_fn or _default_print

    out(f"\n╭─ WHai Image Station v{constants.APP_VERSION} · 配置引导 ─╮")
    out("│ 支持桌面端 / CLI / MCP 共享同一份节点与作品库        │")
    out("╰──────────────────────────────────────────────────────╯")
    out("\n请选择接入图像生成节点的方式：")
    out("  1. 添加中转站（New-API / One-API，支持自动发现模型）  [推荐]")
    out("  2. 导入 Node Profile（whai://node/v1/... 分享码或 JSON）")
    out("  3. 添加官方服务商（OpenAI / Gemini / FLUX.2 / MiniMax）")
    out("  4. 连接本地 ComfyUI（无需 API Key）")
    out("  5. 暂不配置（仅使用离线本地图片处理或稍后再配）")

    choice = await _ask_async(ask, "\n请选择 [1-5]", "1")
    summary: dict[str, Any] = {"choice": choice, "configured": False, "mcp_installed": False, "path_installed": False}

    try:
        if choice == "1":
            summary.update(await _setup_relay(db, ask, out))
        elif choice == "2":
            summary.update(await _setup_profile(db, ask, out))
        elif choice == "3":
            summary.update(await _setup_official(db, ask, out))
        elif choice == "4":
            summary.update(await _setup_comfyui(db, ask, out))
        else:
            out("已跳过节点配置。你随时可以运行 `whai setup` 或 `/setup` 重新配置。")
    except Exception as exc:
        out(f"配置过程出错：{exc}")

    if check_integrations:
        try:
            agents = detect_agents()
            pending = [a for a in agents if a.get("detected") and not a.get("mcp_installed")]
            if pending:
                names = "、".join(a["name"] for a in pending[:5]) + (" 等" if len(pending) > 5 else "")
                ans = (
                    await _ask_async(
                        ask,
                        f"\n检测到 {len(pending)} 款尚未接入的 AI Agent（{names}），是否一键接入 MCP + 配套 Skill？(Y/n)",
                        "Y",
                    )
                ).lower()
                if ans in ("", "y", "yes"):
                    res = install_mcp_for_agents(all_detected=True, include_skill=True)
                    ok_count = sum(1 for r in res["results"] if r["success"])
                    out(f"✓ 已为 {ok_count} 款 AI Agent 接入 MCP 与配套 Skill。")
                    summary["mcp_installed"] = True
        except Exception as exc:
            out(f"跳过 Agent 检测：{exc}")

        try:
            path_status = get_cli_path_status()
            if not path_status["in_path"]:
                ans = (
                    await _ask_async(
                        ask,
                        "\n是否将 `whai` 注册到用户环境变量 PATH（方便在任意目录直接输入 whai）？(Y/n)",
                        "Y",
                    )
                ).lower()
                if ans in ("", "y", "yes"):
                    p_res = install_cli_to_path()
                    out(f"✓ {p_res['message']}")
                    summary["path_installed"] = bool(p_res["success"])
        except Exception as exc:
            out(f"跳过 PATH 检查：{exc}")

    ready_models = await list_available_models(db, configured_only=True)
    summary["ready_model_count"] = len(ready_models)
    out("\n配置引导完成！输入画面描述即可开始生图，生成结果会自动保存到当前目录并同步至桌面作品库。\n")
    return summary
