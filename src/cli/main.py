"""`whai` command-line interface for humans, scripts, and AI agents (zero Qt dependency)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from src.cli.local_output import copy_edited_to_dir, copy_generated_to_dir, parse_inline_references
from src.cli.spinner import TerminalSpinner
from src.config import constants, encryption
from src.config.providers import INTERFACE_LABELS, PROVIDER_PRESETS, make_preset, model_capabilities
from src.config.utils import parse_json_dict
from src.managers.discovery_manager import discover_models, probe_source_health
from src.managers.generation_service import (
    edit_local_image,
    generate_image,
    is_source_configured,
    list_available_models,
    open_database,
)
from src.managers.node_profile_manager import (
    export_profile,
    export_share_code,
    import_profile,
    preview_profile,
)


def _configure_stdio_utf8():
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _print_result(data: Any, as_json: bool, human_formatter=None):
    if as_json:
        sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    elif human_formatter:
        sys.stdout.write(human_formatter(data).rstrip() + "\n")
    else:
        sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _print_error(message: str, as_json: bool) -> int:
    if as_json:
        sys.stdout.write(json.dumps({"success": False, "error": message}, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stderr.write(f"错误: {message}\n")
    return 1


async def _find_source(db, identifier: str) -> dict[str, Any]:
    needle = identifier.strip().lower()
    for s in await db.get_sources():
        if s["id"].lower() == needle or s["name"].strip().lower() == needle:
            return s
    raise ValueError(f"未找到来源节点: {identifier}")


async def _cmd_node_list(args) -> int:
    db = await open_database(args.db)
    try:
        sources = await db.get_sources()
        models = await db.get_source_models()
        result = []
        for s in sources:
            s_models = [m for m in models if m["source_id"] == s["id"]]
            result.append(
                {
                    "id": s["id"],
                    "name": s["name"],
                    "interface_type": s["interface_type"],
                    "interface_label": INTERFACE_LABELS.get(s["interface_type"], s["interface_type"]),
                    "api_base_url": s["api_base_url"],
                    "auth_preset": s["auth_preset"],
                    "configured": is_source_configured(s),
                    "is_active": bool(s["is_active"]),
                    "allow_agent_call": bool(s.get("allow_agent_call", 1)),
                    "health_status": s.get("health_status") or "unverified",
                    "last_checked_at": s.get("last_checked_at") or "",
                    "last_error": s.get("last_error") or "",
                    "model_count": len(s_models),
                    "upload_mode": parse_json_dict(s.get("upload_config_json")).get("mode", "none"),
                }
            )
        health_labels = {
            "healthy": "健康",
            "unverified": "未验证",
            "auth_failed": "密钥异常",
            "endpoint_error": "地址异常",
        }
        _print_result(
            result,
            args.json,
            lambda items: "\n".join(
                f"- {item['name']} [{item['interface_type']}] | "
                f"{'已就绪' if item['configured'] else '待填密钥'}({health_labels.get(item['health_status'], item['health_status'])}) | "
                f"{'启用' if item['is_active'] else '停用'} | "
                f"AI:{'允许' if item['allow_agent_call'] else '禁止'} | "
                f"{item['model_count']} 个模型 | {item['api_base_url']}"
                for item in items
            )
            or "暂无来源节点。",
        )
        return 0
    finally:
        await db.close()


async def _cmd_node_add_preset(args) -> int:
    from uuid import uuid4

    if args.preset not in PROVIDER_PRESETS:
        raise ValueError(f"未知预置模板: {args.preset}，可选: {', '.join(PROVIDER_PRESETS)}")
    db = await open_database(args.db)
    try:
        source, models = make_preset(args.preset, "src_" + uuid4().hex)
        if args.name:
            source["name"] = args.name
        if args.base_url:
            source["api_base_url"] = args.base_url
        if args.api_key:
            source["api_key_encrypted"] = encryption.encrypt(args.api_key)
        async with db.transaction():
            await db.save_source(source)
            for m in models:
                await db.save_source_model(m)
        payload = {"success": True, "source_id": source["id"], "name": source["name"], "model_count": len(models)}
        _print_result(payload, args.json, lambda d: f"已添加预置节点「{d['name']}」(ID: {d['source_id']}，{d['model_count']} 个模型)")
        return 0
    finally:
        await db.close()


async def _cmd_node_set_key(args) -> int:
    db = await open_database(args.db)
    try:
        source = await _find_source(db, args.node)
        source["api_key_encrypted"] = encryption.encrypt(args.api_key.strip())
        await db.save_source(source)
        payload = {"success": True, "source_id": source["id"], "name": source["name"]}
        _print_result(payload, args.json, lambda d: f"已加密保存节点「{d['name']}」的 API Key。")
        return 0
    finally:
        await db.close()


async def _cmd_node_import(args) -> int:
    if args.dry_run:
        preview = preview_profile(args.source)
        _print_result(
            preview,
            args.json,
            lambda p: f"校验通过：{p['summary']['node_count']} 个节点，{p['summary']['model_count']} 个模型"
            + (
                f"；待填密钥: {', '.join(p['summary']['requires_api_key_nodes'])}"
                if p["summary"]["requires_api_key_nodes"]
                else ""
            ),
        )
        return 0
    db = await open_database(args.db)
    try:
        result = await import_profile(
            db,
            args.source,
            conflict_mode=args.conflict,
            allow_env_keys=bool(getattr(args, "allow_env_keys", False)),
        )
        _print_result(
            {"success": True, **result},
            args.json,
            lambda r: f"导入完成：新增 {r['imported_nodes']} 个节点、更新 {r['updated_nodes']} 个、跳过 {r['skipped_nodes']} 个，共导入 {r['imported_models']} 个模型。"
            + (f"\n待填密钥节点: {', '.join(r['nodes_needing_key'])}" if r["nodes_needing_key"] else ""),
        )
        return 0
    finally:
        await db.close()


async def _cmd_node_export(args) -> int:
    db = await open_database(args.db)
    try:
        source_ids = None
        if args.nodes:
            source_ids = [(await _find_source(db, name))["id"] for name in args.nodes]
        if args.share_code:
            code = await export_share_code(db, source_ids=source_ids, name=args.name)
            _print_result({"share_code": code}, args.json, lambda d: d["share_code"])
        else:
            profile = await export_profile(db, source_ids=source_ids, name=args.name)
            if args.output:
                out = Path(args.output)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
                _print_result({"success": True, "output": str(out.resolve())}, args.json, lambda d: f"已导出到: {d['output']}")
            else:
                _print_result(profile, True)
        return 0
    finally:
        await db.close()


async def _cmd_node_discover(args) -> int:
    from uuid import uuid4

    db = await open_database(args.db)
    try:
        source = await _find_source(db, args.node)
        api_key = args.api_key or (
            encryption.decrypt(source["api_key_encrypted"]) if source.get("api_key_encrypted") else ""
        )
        existing_models = await db.get_source_models(source["id"])
        existing_ids = {m["model_id"] for m in existing_models}
        discovered = await discover_models(source, api_key=api_key, existing_model_ids=existing_ids)
        filtered = discovered if args.all else [m for m in discovered if m.is_image_candidate]

        added = 0
        protocol_mismatches: list[str] = []
        if args.apply:
            next_order = len(existing_models)
            async with db.transaction():
                for item in filtered:
                    if item.already_configured:
                        continue
                    same_protocol = item.suggested_interface_type == source["interface_type"]
                    if not same_protocol:
                        protocol_mismatches.append(f"{item.model_id} (建议协议: {item.suggested_interface_type})")
                    minimal_overrides: dict[str, Any] = {"reference": bool(item.capabilities.get("reference"))}
                    if same_protocol and item.capabilities.get("reference_transport"):
                        minimal_overrides["reference_transport"] = item.capabilities["reference_transport"]
                    caps = model_capabilities(source["interface_type"], item.model_id, overrides=minimal_overrides)
                    await db.save_source_model(
                        {
                            "id": "mdl_" + uuid4().hex,
                            "source_id": source["id"],
                            "display_name": item.display_name,
                            "model_id": item.model_id,
                            "default_size": caps["sizes"][0],
                            "default_quality": caps["qualities"][0],
                            "default_n": 1,
                            "sort_order": next_order,
                            "is_active": 1,
                            "reference_image_enabled": bool(caps["reference"]),
                            "capabilities_json": json.dumps(minimal_overrides, ensure_ascii=False),
                        }
                    )
                    next_order += 1
                    added += 1

        payload = {
            "source_id": source["id"],
            "source_name": source["name"],
            "total_discovered": len(discovered),
            "shown": len(filtered),
            "added": added,
            "protocol_mismatches": protocol_mismatches,
            "models": [m.to_dict() for m in filtered],
        }
        _print_result(
            payload,
            args.json,
            lambda d: f"来源「{d['source_name']}」共发现 {d['total_discovered']} 个模型（显示 {d['shown']} 个候选图像模型"
            + (f"，已写入 {d['added']} 个新模型" if args.apply else "")
            + "）：\n"
            + "\n".join(
                f"  - {m['model_id']} | 推荐协议:{m['suggested_interface_type']} | "
                f"参考图:{'支持' if m['capabilities'].get('reference') else '否'} | {m['inferred_reason']}"
                for m in d["models"]
            ),
        )
        return 0
    finally:
        await db.close()


async def _cmd_node_test(args) -> int:
    db = await open_database(args.db)
    try:
        if args.node:
            targets = [await _find_source(db, args.node)]
        else:
            targets = await db.get_sources(active_only=True)
        if not targets:
            raise ValueError("没有可测试的激活来源节点。")

        results: list[dict[str, Any]] = []
        any_failed = False
        for src in targets:
            api_key = args.api_key or (
                encryption.decrypt(src["api_key_encrypted"]) if src.get("api_key_encrypted") else ""
            )
            probe = await probe_source_health(src, api_key=api_key)
            err = "" if probe["ok"] else probe["message"]
            await db.update_source_health(src["id"], probe["health_status"], err)
            if not probe["ok"]:
                any_failed = True
            results.append(
                {
                    "source_id": src["id"],
                    "name": src["name"],
                    "interface_type": src["interface_type"],
                    **probe,
                }
            )
        _print_result(
            results,
            args.json,
            lambda items: "\n".join(
                f"- {r['name']} [{r['health_status']}]: {r['message']}" for r in items
            ),
        )
        return 1 if any_failed else 0
    finally:
        await db.close()


async def _cmd_models(args) -> int:
    db = await open_database(args.db)
    try:
        items = await list_available_models(db, agent_only=args.agent_only, configured_only=args.configured_only)
        health_labels = {
            "healthy": "健康",
            "unverified": "未验证",
            "auth_failed": "密钥异常",
            "endpoint_error": "地址异常",
        }
        _print_result(
            items,
            args.json,
            lambda rows: "\n".join(
                f"- {r['source_name']} / {r['display_name']} ({r['model_id']}) | "
                f"协议:{r['interface_type']} | {'就绪' if r['configured'] else '缺密钥'}({health_labels.get(r['health_status'], r['health_status'])}) | "
                f"参考图:{'是' if r['capabilities']['reference'] else '否'}({r['capabilities']['reference_transport']}) | "
                f"默认:{r['defaults']['size']}"
                for r in rows
            )
            or "暂无可用模型。",
        )
        return 0
    finally:
        await db.close()


async def _cmd_gen(args) -> int:
    extra_body = None
    if args.extra_body:
        try:
            parsed_extra = json.loads(args.extra_body)
        except json.JSONDecodeError as exc:
            raise ValueError(f"--extra-body 不是有效的 JSON 对象: {exc}") from exc
        if not isinstance(parsed_extra, dict):
            raise ValueError("--extra-body 必须是 JSON 对象（例如 '{\"watermark\": false}'）。")
        extra_body = parsed_extra

    cwd = Path.cwd()
    prompt_text = args.prompt
    explicit_refs: list[str] = [str(r).strip() for r in (args.reference or []) if str(r or "").strip()]
    mask_image = str(getattr(args, "mask", "") or "").strip()
    prompt_text, inline_refs, inline_mask = parse_inline_references(prompt_text, cwd=cwd)
    merged_refs: list[str] = []
    for item in (*explicit_refs, *inline_refs):
        if item and item not in merged_refs:
            merged_refs.append(item)
    if not mask_image and inline_mask:
        mask_image = inline_mask
    if not prompt_text.strip():
        raise ValueError("提示词不能为空。")

    db = await open_database(args.db)
    try:
        use_spinner = (not args.json) and sys.stderr.isatty()
        async with TerminalSpinner("预检来源与模型配置…", enabled=use_spinner) as spinner:
            result = await generate_image(
                db,
                prompt=prompt_text,
                source=args.source or "",
                model=args.model or "",
                size=args.size or "",
                quality=args.quality or "",
                n=args.n,
                seed=args.seed,
                negative_prompt=args.negative_prompt or "",
                reference_images=merged_refs,
                mask_image=mask_image,
                output_format=args.output_format,
                transparent=args.transparent,
                extra_body=extra_body,
                output_path=args.output or "",
                origin="cli",
                progress_callback=spinner.update if use_spinner else None,
            )
        local_paths: list[str] = []
        local_warn = ""
        if result["success"] and not args.output and not args.no_local:
            target_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else cwd
            local_paths, local_warn = copy_generated_to_dir(
                result["output_paths"],
                target_dir,
                prompt_text,
                fallback_ext=args.output_format,
            )
            result["local_output_paths"] = local_paths
            if local_warn:
                result["local_warning"] = local_warn

        def _fmt_gen(r: dict[str, Any]) -> str:
            if not r["success"]:
                return f"生成失败：{r['error']}"
            shown = r.get("local_output_paths") or r["output_paths"]
            lines = [
                f"生成成功！共 {r['count']} 张 | 节点: {r['source_name']} / {r['model_display_name']} | 耗时: {r['duration_ms']}ms"
            ]
            for p in shown:
                try:
                    rel = Path(p).resolve().relative_to(cwd.resolve())
                    lines.append(f"  -> ./{rel.as_posix()}")
                except Exception:
                    lines.append(f"  -> {p}")
            if r.get("local_output_paths"):
                lines.append("  （已同步归档至桌面作品库）")
            if r.get("local_warning"):
                lines.append(f"  提示：{r['local_warning']}")
            return "\n".join(lines)

        _print_result(result, args.json, _fmt_gen)
        return 0 if result["success"] else 1
    finally:
        from src.adapters import get_all_adapters

        for adapter in get_all_adapters():
            await adapter.close()
        await db.close()


async def _cmd_edit(args) -> int:
    crop = None
    if args.crop:
        parts = [float(x.strip()) for x in args.crop.split(",")]
        if len(parts) != 4:
            raise ValueError("--crop 需要 4 个 0..1 浮点数，例如 0.1,0.1,0.9,0.9")
        crop = parts
    cwd = Path.cwd()
    db = await open_database(args.db)
    try:
        result = await edit_local_image(
            db,
            input_path=args.input,
            operation=args.operation,
            output_format=args.format,
            edge=args.edge,
            quality=args.quality,
            crop=crop,
            rotation=args.rotation,
            output_path=args.output or "",
            origin="cli",
        )
        local_path = ""
        local_warn = ""
        if not args.output and not args.no_local:
            target_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else cwd
            local_path, local_warn = copy_edited_to_dir(
                result["output_path"], target_dir, args.input, args.operation
            )
            if local_path:
                result["local_output_path"] = local_path
            if local_warn:
                result["local_warning"] = local_warn

        def _fmt_edit(r: dict[str, Any]) -> str:
            shown = r.get("local_output_path") or r["output_path"]
            try:
                shown_disp = f"./{Path(shown).resolve().relative_to(cwd.resolve()).as_posix()}"
            except Exception:
                shown_disp = shown
            lines = [
                f"处理完成（{r['operation']}）: {r['width']}x{r['height']} {r['format']} ({r['size_text']})",
                f"  -> {shown_disp}",
            ]
            if r.get("local_output_path"):
                lines.append("  （已同步归档至桌面作品库）")
            if r.get("local_warning"):
                lines.append(f"  提示：{r['local_warning']}")
            return "\n".join(lines)

        _print_result(result, args.json, _fmt_edit)
        return 0
    finally:
        await db.close()


async def _cmd_gallery(args) -> int:
    db = await open_database(args.db)
    try:
        rows, total = await db.search_history(
            query=args.query or "",
            status=args.status or "",
            limit=args.limit,
            offset=args.offset,
            origin=args.origin or "",
        )
        payload = {"total": total, "count": len(rows), "items": rows}
        _print_result(
            payload,
            args.json,
            lambda p: f"共 {p['total']} 条历史记录（当前显示 {p['count']} 条）：\n"
            + "\n".join(
                f"- [{r.get('origin', 'desktop')}] {r['status']} | {(r.get('created_at') or '')[:19]} | "
                f"{(r.get('prompt') or '')[:60]} | {r.get('image_path') or '-'}"
                for r in p["items"]
            ),
        )
        return 0
    finally:
        await db.close()


async def _cmd_stats(args) -> int:
    db = await open_database(args.db)
    try:
        stats = await db.get_generation_stats()
        _print_result(
            stats,
            args.json,
            lambda s: (
                f"累计任务: {s['total_tasks']}（成功 {s['completed_tasks']} / 失败 {s['failed_tasks']}）| 累计生成图片: {s['total_images']} 张\n"
                f"今日任务: {s['today_tasks']} | 今日生成图片: {s['today_images']} 张\n"
                "按来源统计：\n"
                + "\n".join(
                    f"  - {origin}: {bucket['tasks']} 次任务, {bucket['images']} 张图片 (成功 {bucket['completed']}, 失败 {bucket['failed']})"
                    for origin, bucket in s["by_origin"].items()
                )
            ),
        )
        return 0
    finally:
        await db.close()


async def _cmd_mcp(args) -> int:
    from src.mcp.installer import (
        detect_agents,
        doctor_mcp,
        install_mcp_for_agents,
        uninstall_mcp_for_agents,
    )
    from src.mcp.server import run_stdio_server

    action = args.mcp_action or "serve"
    if action == "serve":
        await run_stdio_server(db_path=args.db, client_label=args.client or "")
        return 0
    if action == "status":
        agents = detect_agents()
        _print_result(
            agents,
            args.json,
            lambda items: "\n".join(
                f"- {a['name']} ({a['id']}): "
                f"{'已安装客户端' if a['detected'] else '未检测到'} | "
                f"MCP: {'已接入' if a['mcp_installed'] else '未接入'}"
                + (" (路径待修复)" if a.get("needs_repair") else "")
                + f" | Skill: {'已安装' if a.get('skill_installed') else '未安装'}"
                for a in items
            ),
        )
        return 0
    if action == "install":
        targets = args.targets or None
        results = install_mcp_for_agents(targets=targets, include_skill=not args.no_skill, all_detected=args.all)
        _print_result(
            results,
            args.json,
            lambda r: f"Shim 启动器: {r['shim_path']}\n"
            + "\n".join(
                f"  - {item['name']}: {'成功' if item['success'] else '失败'} ({item['message']})"
                for item in r["results"]
            ),
        )
        return 0
    if action == "uninstall":
        results = uninstall_mcp_for_agents(targets=args.targets or None)
        _print_result(
            results,
            args.json,
            lambda r: "\n".join(
                f"  - {item['name']}: {'已移除' if item['success'] else '跳过/失败'} ({item['message']})"
                for item in r["results"]
            ),
        )
        return 0
    if action == "doctor":
        report = await doctor_mcp(db_path=args.db)
        _print_result(
            report,
            args.json,
            lambda r: (
                f"MCP 自检通过！协议版本: {r['protocol_version']} | 工具数: {len(r['tools'])} ({', '.join(r['tools'])})"
                if r["ok"]
                else f"MCP 自检失败：{r['error']}"
            ),
        )
        return 0 if report["ok"] else 1
    raise ValueError(f"未知 mcp 子命令: {action}")


async def _cmd_skill(args) -> int:
    from src.mcp.installer import install_companion_skill, list_skill_targets
    from src.mcp.skill_template import render_companion_skill

    action = args.skill_action
    if action == "show":
        sys.stdout.write(render_companion_skill())
        return 0
    if action == "status":
        targets = list_skill_targets()
        _print_result(
            targets,
            args.json,
            lambda items: "\n".join(
                f"- {t['name']} ({t['path']}): {'已安装' if t['installed'] else '未安装'}" for t in items
            ),
        )
        return 0
    if action == "install":
        result = install_companion_skill(targets=args.targets or None, all_detected=True)
        _print_result(
            result,
            args.json,
            lambda r: "\n".join(
                f"  - {item['name']}: {'成功' if item['success'] else '失败'} -> {item['path']}"
                for item in r["results"]
            ),
        )
        return 0
    raise ValueError(f"未知 skill 子命令: {action}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whai",
        description=f"WHai Image Station CLI & MCP ({constants.APP_VERSION})",
    )
    parser.add_argument("--db", default=None, help="自定义 SQLite 数据库路径（默认与桌面端共享 ~/.imageMaker/data.db）")
    parser.add_argument("--json", action="store_true", help="输出严格 JSON（便于脚本和 AI 调用）")
    sub = parser.add_subparsers(dest="command")

    # node
    node_p = sub.add_parser("node", help="管理图像生成来源节点、预置模板、自动发现与导入导出")
    node_sub = node_p.add_subparsers(dest="node_action", required=True)
    node_sub.add_parser("list", help="列出所有来源节点")
    p_preset = node_sub.add_parser("add-preset", help="添加一个预置模板（如 new_api_images / new_api_chat / new_api_gemini / comfyui）")
    p_preset.add_argument("preset", choices=list(PROVIDER_PRESETS.keys()))
    p_preset.add_argument("--name", default="")
    p_preset.add_argument("--base-url", default="")
    p_preset.add_argument("--api-key", default="")

    p_key = node_sub.add_parser("set-key", help="为指定节点加密设置 API Key")
    p_key.add_argument("node", help="节点 ID 或名称")
    p_key.add_argument("api_key", help="API Key")

    p_imp = node_sub.add_parser("import", help="导入结构化 Node Profile（JSON 文件、JSON 字符串或 whai://node/v1/... 分享码）")
    p_imp.add_argument("source", help="JSON 文件路径、JSON 内容或分享码")
    p_imp.add_argument("--conflict", choices=["rename", "overwrite", "skip"], default="rename")
    p_imp.add_argument("--dry-run", action="store_true", help="仅校验并预览，不写入数据库")
    p_imp.add_argument("--allow-env-keys", action="store_true", help="显式允许读取 Profile 中声明的 api_key_env 环境变量（默认关闭以防密钥泄露）")

    p_exp = node_sub.add_parser("export", help="导出脱敏后的 Node Profile（JSON 或分享码）")
    p_exp.add_argument("--nodes", nargs="*", help="指定节点名称或 ID（默认导出全部）")
    p_exp.add_argument("--name", default="WHai Node Profile")
    p_exp.add_argument("-o", "--output", default="", help="输出 JSON 文件路径")
    p_exp.add_argument("--share-code", action="store_true", help="输出单行 whai://node/v1/... 分享码")

    p_disc = node_sub.add_parser("discover", help="从节点自动发现模型并推测能力（不发送付费生图请求）")
    p_disc.add_argument("node", help="节点 ID 或名称")
    p_disc.add_argument("--api-key", default="", help="可选临时 API Key")
    p_disc.add_argument("--all", action="store_true", help="显示全部模型（默认仅显示候选图像模型）")
    p_disc.add_argument("--apply", action="store_true", help="将新发现的候选模型直接写入该节点")

    p_test = node_sub.add_parser("test", help="免费只读检测节点连通性与密钥有效性并更新健康状态")
    p_test.add_argument("node", nargs="?", default="", help="指定节点 ID 或名称（留空则检测全部启用节点）")
    p_test.add_argument("--api-key", default="", help="可选临时 API Key")

    # models
    p_models = sub.add_parser("models", help="列出可用模型与能力声明")
    p_models.add_argument("--agent-only", action="store_true", help="仅显示允许 AI 调用的模型")
    p_models.add_argument("--configured-only", action="store_true", help="仅显示已配置就绪的模型")

    # gen
    p_gen = sub.add_parser("gen", help="文生图 / 参考图编辑（默认落盘到当前文件夹并同步桌面作品库；也可直接运行 whai \"提示词\"）")
    p_gen.add_argument("prompt", help="画面描述提示词（支持行内 @./图片.png 引用参考图）")
    p_gen.add_argument("-s", "--source", default="", help="来源 ID 或名称")
    p_gen.add_argument("-m", "--model", default="", help="模型 ID 或显示名称")
    p_gen.add_argument("--size", default="", help="尺寸或画幅，如 1024x1024 或 16:9")
    p_gen.add_argument("--quality", default="", help="质量或分辨率，如 high / 2K")
    p_gen.add_argument("-n", type=int, default=1, help="生成数量")
    p_gen.add_argument("--seed", type=int, default=None, help="随机种子")
    p_gen.add_argument("--negative-prompt", default="", help="负向提示词")
    p_gen.add_argument("-r", "--reference", action="append", default=[], help="参考图本地路径或 HTTP(S) URL（可多次指定实现多图融合）")
    p_gen.add_argument("--mask", default="", help="局部重绘蒙版图片路径或 URL（透明区域表示需要重绘的区域）")
    p_gen.add_argument("--format", dest="output_format", default="png", choices=["png", "jpeg", "webp"])
    p_gen.add_argument("--transparent", action="store_true", help="透明背景（支持 PNG/WebP）")
    p_gen.add_argument("--extra-body", default="", help="额外透传给中转站的 JSON 对象")
    p_gen.add_argument("-o", "--output", default="", help="指定完整输出文件路径（不再生成默认关键词时间戳文件）")
    p_gen.add_argument("--out-dir", default="", help="指定本地输出文件夹（默认当前工作目录）")
    p_gen.add_argument("--no-local", action="store_true", help="仅归档到作品库，不额外复制到当前目录")

    # edit
    p_edit = sub.add_parser("edit", help="离线本地图片处理（格式转换/缩放/压缩/裁切/旋转，零 API 费用）")
    p_edit.add_argument("input", help="输入图片路径")
    p_edit.add_argument("--op", dest="operation", default="convert", choices=["convert", "resize", "compress", "crop", "rotate"])
    p_edit.add_argument("--format", default="PNG", choices=["PNG", "JPEG", "JPG", "WEBP", "png", "jpeg", "jpg", "webp"])
    p_edit.add_argument("--edge", type=int, default=2048, help="resize 最长边像素（64-8192）")
    p_edit.add_argument("--quality", type=int, default=85, help="压缩品质（1-100）")
    p_edit.add_argument("--crop", default="", help="裁切相对坐标 left,top,right,bottom（0..1）")
    p_edit.add_argument("--rotation", type=int, default=90, choices=[90, 180, 270], help="顺时针旋转角度")
    p_edit.add_argument("-o", "--output", default="", help="指定完整输出文件路径")
    p_edit.add_argument("--out-dir", default="", help="指定本地输出文件夹（默认当前工作目录）")
    p_edit.add_argument("--no-local", action="store_true", help="仅归档到作品库，不额外复制到当前目录")

    # gallery
    p_gal = sub.add_parser("gallery", help="检索作品库历史记录")
    p_gal.add_argument("-q", "--query", default="", help="提示词/分类/标签关键词")
    p_gal.add_argument("--status", default="", help="状态过滤：COMPLETED / FAILED")
    p_gal.add_argument("--origin", default="", help="来源过滤：desktop / cli / mcp")
    p_gal.add_argument("--limit", type=int, default=20)
    p_gal.add_argument("--offset", type=int, default=0)

    # stats
    sub.add_parser("stats", help="查看生图与编辑统计（总量、今日、分桌面/CLI/MCP）")

    # mcp
    p_mcp = sub.add_parser("mcp", help="运行 MCP stdio 服务或一键接入本机常用 AI Agent")
    p_mcp.add_argument("--client", default="", help="运行 serve 时标记调用客户端来源")
    mcp_sub = p_mcp.add_subparsers(dest="mcp_action")
    mcp_sub.add_parser("serve", help="启动标准 MCP stdio 服务器（默认子命令）")
    mcp_sub.add_parser("status", help="扫描本机已安装的 AI Agent 及其 MCP / Skill 接入状态")
    p_mcp_inst = mcp_sub.add_parser("install", help="一键为已检测或指定的 AI Agent 接入 MCP 与配套 Skill")
    p_mcp_inst.add_argument("targets", nargs="*", help="指定客户端 ID（留空时需搭配 --all 或默认安装所有已检测客户端）")
    p_mcp_inst.add_argument("--all", action="store_true", help="接入所有本机已检测到的 AI Agent")
    p_mcp_inst.add_argument("--no-skill", action="store_true", help="仅接入 MCP，不安装配套 Skill")
    p_mcp_uninst = mcp_sub.add_parser("uninstall", help="从指定或全部已接入的 AI Agent 移除 MCP 配置")
    p_mcp_uninst.add_argument("targets", nargs="*", help="指定客户端 ID（留空则清理全部已接入客户端）")
    mcp_sub.add_parser("doctor", help="真实拉起 MCP 子进程执行 initialize + tools/list 握手自检")

    # skill
    p_skill = sub.add_parser("skill", help="管理主动触发的配套 AI Agent Skill")
    skill_sub = p_skill.add_subparsers(dest="skill_action", required=True)
    skill_sub.add_parser("show", help="打印配套 SKILL.md 内容")
    skill_sub.add_parser("status", help="检查各 Agent Skill 目录安装状态")
    p_sk_inst = skill_sub.add_parser("install", help="一键安装配套 Skill 到本机已检测的 Agent Skill 目录")
    p_sk_inst.add_argument("targets", nargs="*", help="指定 Skill 目标 ID（留空则安装到所有已检测目录）")

    # setup / install-cli / ui
    sub.add_parser("setup", help="运行交互式配置引导（节点 / 自动发现 / MCP / 全局 PATH）")
    p_inst_cli = sub.add_parser("install-cli", help="将 whai 注册到用户 PATH，在任意目录直接输入 whai 即可运行")
    p_inst_cli.add_argument("--status", action="store_true", help="仅查看当前全局命令注册状态")
    sub.add_parser("ui", help="在后台启动 WHai 桌面端界面")

    return parser


KNOWN_SUBCOMMANDS = frozenset(
    {"node", "models", "gen", "edit", "gallery", "stats", "mcp", "skill", "setup", "install-cli", "ui"}
)

_GEN_SHORTCUT_FLAGS = frozenset(
    {
        "-s",
        "--source",
        "-m",
        "--model",
        "--size",
        "--quality",
        "-n",
        "--seed",
        "--negative-prompt",
        "-r",
        "--reference",
        "--mask",
        "--format",
        "--transparent",
        "--extra-body",
        "-o",
        "--output",
        "--out-dir",
        "--no-local",
    }
)


def _rewrite_shortcut_argv(raw_argv: list[str]) -> list[str]:
    """Allow `whai \"prompt\"` and `whai -r ./a.png \"prompt\"` without explicitly typing `gen`."""
    idx = 0
    while idx < len(raw_argv):
        tok = raw_argv[idx]
        if tok == "--json":
            idx += 1
            continue
        if tok == "--db":
            idx += 2
            continue
        if tok.startswith("--db="):
            idx += 1
            continue
        break

    if idx >= len(raw_argv):
        return raw_argv

    first = raw_argv[idx]
    if first in ("-h", "--help") or first in KNOWN_SUBCOMMANDS:
        return raw_argv

    flag_name = first.split("=", 1)[0]
    if not first.startswith("-") or flag_name in _GEN_SHORTCUT_FLAGS:
        return [*raw_argv[:idx], "gen", *raw_argv[idx:]]
    return raw_argv


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    rewritten = _rewrite_shortcut_argv(raw_argv)
    args = parser.parse_args(rewritten)

    if not args.command:
        # Interactive TTY -> enter Claude-Code-style TUI/REPL (with first-run Setup Wizard).
        if not args.json and sys.stdin.isatty() and sys.stdout.isatty():
            from src.cli.repl import run_interactive_cli

            try:
                return asyncio.run(run_interactive_cli(db_path=args.db))
            except KeyboardInterrupt:
                return 130

        # Non-TTY piped stdin -> allow `echo "prompt" | whai`
        if argv is None and not sys.stdin.isatty():
            try:
                piped = sys.stdin.read().strip()
            except OSError:
                piped = ""
            if piped:
                piped_args = parser.parse_args([*raw_argv, "gen", piped])
                try:
                    return asyncio.run(_cmd_gen(piped_args))
                except Exception as exc:
                    return _print_error(str(exc) or exc.__class__.__name__, getattr(piped_args, "json", False))

        parser.print_help()
        return 0

    try:
        if args.command == "setup":
            from src.cli.repl import run_interactive_cli

            return asyncio.run(run_interactive_cli(db_path=args.db, force_setup=True))
        if args.command == "install-cli":
            from src.mcp.installer import get_cli_path_status, install_cli_to_path

            if args.status:
                status = get_cli_path_status()
                _print_result(
                    status,
                    args.json,
                    lambda s: (
                        f"启动器: {s['shim_path']} ({'存在' if s['shim_exists'] else '未生成'})\n"
                        f"PATH 状态: {'已注册，可在任意目录直接运行 whai' if s['in_path'] else '尚未注册，运行 `whai install-cli` 一键注册'}"
                    ),
                )
                return 0
            res = install_cli_to_path()
            _print_result(res, args.json, lambda r: str(r["message"]))
            return 0 if res.get("success") else 1
        if args.command == "ui":
            from src.cli.repl import launch_desktop_gui

            launched = launch_desktop_gui()
            _print_result({"success": True, "command": launched}, args.json, lambda r: f"已启动桌面端：{r['command']}")
            return 0
        if args.command == "node":
            handlers = {
                "list": _cmd_node_list,
                "add-preset": _cmd_node_add_preset,
                "set-key": _cmd_node_set_key,
                "import": _cmd_node_import,
                "export": _cmd_node_export,
                "discover": _cmd_node_discover,
                "test": _cmd_node_test,
            }
            return asyncio.run(handlers[args.node_action](args))
        if args.command == "models":
            return asyncio.run(_cmd_models(args))
        if args.command == "gen":
            return asyncio.run(_cmd_gen(args))
        if args.command == "edit":
            return asyncio.run(_cmd_edit(args))
        if args.command == "gallery":
            return asyncio.run(_cmd_gallery(args))
        if args.command == "stats":
            return asyncio.run(_cmd_stats(args))
        if args.command == "mcp":
            return asyncio.run(_cmd_mcp(args))
        if args.command == "skill":
            return asyncio.run(_cmd_skill(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        return _print_error(str(exc) or exc.__class__.__name__, getattr(args, "json", False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
