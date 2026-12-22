"""Console entry point for PyInstaller `whai.exe` (never imports PySide6)."""

import sys

from src.cli.main import main

if __name__ == "__main__":
    sys.exit(main())
