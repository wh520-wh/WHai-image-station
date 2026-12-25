import sys


def main() -> int:
    try:
        from src.app import main as run_desktop
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("PySide6"):
            sys.stderr.write(
                '错误: 当前环境仅安装了轻量 CLI/MCP（未安装 PySide6 桌面依赖）。\n'
                '如需启动桌面端，请安装桌面扩展：pip install "whai-image-station[desktop]"\n'
            )
            return 1
        raise
    return run_desktop()


if __name__ == "__main__":
    sys.exit(main())
