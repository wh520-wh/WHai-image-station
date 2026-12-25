"""Build the portable desktop + CLI bundle (Windows .exe / macOS .app) using the single maintained spec."""

import os
import subprocess
import sys
from pathlib import Path


def build_exe():
    root = Path(__file__).resolve().parent
    environment = os.environ.copy()
    if os.name == "nt":
        # Prefer the interpreter and Windows DLLs over unrelated tools on PATH.
        system = Path(environment.get("SystemRoot", "C:/Windows")) / "System32"
        environment["PATH"] = os.pathsep.join(
            [str(Path(sys.executable).parent), str(Path(sys.base_prefix)), str(system), environment.get("PATH", "")]
        )
    elif sys.platform == "darwin":
        icns = root / "src" / "ui" / "assets" / "app.icns"
        if not icns.is_file():
            subprocess.run([sys.executable, str(root / "tools" / "prepare_icon.py")], cwd=root, check=True)

    result = subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "WHai-image-station.spec"],
        cwd=root,
        env=environment,
    )
    if result.returncode:
        raise SystemExit(result.returncode)
    name = "WHai-image-station-debug" if environment.get("WHAI_CONSOLE_BUILD") == "1" else "WHai-image-station"
    if sys.platform == "darwin":
        print(f"Ready: dist/{name}.app (CLI: dist/{name}.app/Contents/MacOS/whai)")
    elif os.name == "nt":
        print(f"Ready: dist/{name}/{name}.exe")
    else:
        print(f"Ready: dist/{name}/{name}")


if __name__ == "__main__":
    build_exe()
