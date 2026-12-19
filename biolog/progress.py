"""Progress reporting for long reads: hashing and copying big datasets.

The core takes a `Progress` and calls it; it never prints. The CLI passes a
`TerminalProgress` when stderr is a terminal and the silent `NullProgress`
otherwise (pipes, cron, the API, tests), so scripted output stays clean.
"""

from __future__ import annotations

import shutil
import sys
import time
from typing import TextIO


class NullProgress:
    """Does nothing. The default everywhere."""

    def start(self, label: str, total_bytes: int, total_files: int = 0) -> None: ...
    def file(self, name: str) -> None: ...
    def advance(self, nbytes: int) -> None: ...
    def finish(self) -> None: ...


class TerminalProgress(NullProgress):
    """One self-overwriting status line on a terminal:

        hashing  3/12 files  12.3 GiB / 45.6 GiB  27%  310.2 MiB/s  SRR1234567_2.fastq.gz

    Redraws at most every `interval` seconds and clears the line when a phase
    finishes, so the normal output that follows isn't interleaved with it.
    """

    def __init__(self, stream: TextIO | None = None, interval: float = 0.25) -> None:
        self.stream = stream or sys.stderr
        self.interval = interval
        self._reset("", 0, 0)

    def _reset(self, label: str, total_bytes: int, total_files: int) -> None:
        self.label, self.total, self.total_files = label, total_bytes, total_files
        self.done = self.files_done = 0
        self.current = ""
        self.started = self._last = time.monotonic()
        self._drawn = False

    def start(self, label: str, total_bytes: int, total_files: int = 0) -> None:
        self._reset(label, total_bytes, total_files)

    def file(self, name: str) -> None:
        if self.current:
            self.files_done += 1
        self.current = name
        self._draw(force=True)

    def advance(self, nbytes: int) -> None:
        self.done += nbytes
        self._draw()

    def finish(self) -> None:
        if self._drawn:
            width = shutil.get_terminal_size((100, 20)).columns
            self.stream.write("\r" + " " * (width - 1) + "\r")
            self.stream.flush()
        self._reset("", 0, 0)

    def line(self) -> str:
        elapsed = max(time.monotonic() - self.started, 1e-6)
        parts = [self.label]
        if self.total_files:
            parts.append(f"{min(self.files_done + 1, self.total_files)}/{self.total_files} files")
        if self.total:
            pct = min(100, int(self.done * 100 / self.total))
            parts.append(f"{human_size(self.done)} / {human_size(self.total)}  {pct}%")
        else:
            parts.append(human_size(self.done))
        parts.append(f"{human_size(int(self.done / elapsed))}/s")
        if self.current:
            parts.append(self.current)
        return "  ".join(parts)

    def _draw(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last < self.interval:
            return
        self._last = now
        width = shutil.get_terminal_size((100, 20)).columns
        text = self.line()
        if len(text) > width - 1:
            text = text[: width - 2] + "…"
        self.stream.write("\r" + text.ljust(width - 1))
        self.stream.flush()
        self._drawn = True


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def for_terminal(stream: TextIO | None = None) -> NullProgress:
    """A `TerminalProgress` if `stream` (default stderr) is a terminal, else silence."""
    stream = stream or sys.stderr
    try:
        tty = stream.isatty()
    except (AttributeError, ValueError):
        tty = False
    return TerminalProgress(stream) if tty else NullProgress()
