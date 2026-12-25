"""Lightweight zero-dependency async terminal spinner with stage text and live elapsed time."""

from __future__ import annotations

import asyncio
import sys
import time
from typing import TextIO

_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_ASCII_FRAMES = ("|", "/", "-", "\\")


class TerminalSpinner:
    """Renders an inline animated stage + elapsed-time indicator on interactive TTY streams."""

    def __init__(
        self,
        initial_message: str = "准备中…",
        *,
        stream: TextIO | None = None,
        enabled: bool | None = None,
        interval: float = 0.1,
    ):
        self._stream: TextIO = stream or sys.stderr
        if enabled is None:
            try:
                enabled = bool(self._stream.isatty())
            except Exception:
                enabled = False
        self.enabled = enabled
        self._interval = max(0.05, interval)
        self._message = initial_message
        self._started = 0.0
        self._task: asyncio.Task[None] | None = None
        self._frame_idx = 0
        self._last_len = 0
        encoding = (getattr(self._stream, "encoding", None) or "utf-8").lower()
        self._frames = _FRAMES if "utf" in encoding else _ASCII_FRAMES

    @property
    def elapsed(self) -> float:
        return max(0.0, time.perf_counter() - self._started) if self._started else 0.0

    def update(self, current: float, total: float, message: str) -> None:
        if message:
            self._message = message.strip()
        if self.enabled and self._started:
            self._render_once()

    async def __aenter__(self) -> TerminalSpinner:
        self._started = time.perf_counter()
        if self.enabled:
            self._render_once()
            self._task = asyncio.create_task(self._loop())
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self.enabled:
            self._clear_line()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            self._frame_idx = (self._frame_idx + 1) % len(self._frames)
            self._render_once()

    def _render_once(self) -> None:
        frame = self._frames[self._frame_idx]
        elapsed = self.elapsed
        elapsed_txt = f"{elapsed:.1f}s" if elapsed < 60 else f"{int(elapsed // 60)}m{elapsed % 60:04.1f}s"
        line = f"{frame} {self._message}  ·  {elapsed_txt}"
        pad = max(0, self._last_len - len(line))
        self._last_len = len(line)
        try:
            self._stream.write(f"\r{line}{' ' * pad}")
            self._stream.flush()
        except OSError:
            pass

    def _clear_line(self) -> None:
        if self._last_len <= 0:
            return
        try:
            self._stream.write(f"\r{' ' * (self._last_len + 4)}\r")
            self._stream.flush()
        except OSError:
            pass
        self._last_len = 0
