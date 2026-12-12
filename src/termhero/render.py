"""Cell canvas + diffing presenter.

Each frame is drawn into a grid of (char, fg, bg) cells. Rows are encoded to
ANSI strings and only rows that changed since the last frame are written,
wrapped in synchronized-output markers so the terminal never shows a torn frame.
"""

from __future__ import annotations

import sys

Color = tuple[int, int, int] | None

# Lower eighth blocks: index k = bottom k/8 of the cell filled.
LOWER = " ▁▂▃▄▅▆▇█"
LEFT = " ▏▎▍▌▋▊▉█"

_sgr_cache: dict[tuple[Color, Color, bool], str] = {}


def _sgr(fg: Color, bg: Color, bold: bool) -> str:
    key = (fg, bg, bold)
    s = _sgr_cache.get(key)
    if s is None:
        parts = ["0"]
        if bold:
            parts.append("1")
        if fg is not None:
            parts.append(f"38;2;{fg[0]};{fg[1]};{fg[2]}")
        if bg is not None:
            parts.append(f"48;2;{bg[0]};{bg[1]};{bg[2]}")
        s = _sgr_cache[key] = "\x1b[" + ";".join(parts) + "m"
    return s


def _is_control(ch: str) -> bool:
    return ch < " " or "\x7f" <= ch < "\xa0"


def printable(text: str) -> str:
    """Replace C0/C1 control characters (ESC, BEL, CSI...) so text is safe to print to a terminal."""
    return "".join("?" if _is_control(ch) else ch for ch in text)


class Canvas:
    def __init__(self, w: int, h: int, bg: Color = None) -> None:
        self.w, self.h = w, h
        self.ch = [[" "] * w for _ in range(h)]
        self.fg: list[list[Color]] = [[None] * w for _ in range(h)]
        self.bg: list[list[Color]] = [[bg] * w for _ in range(h)]
        self.bold = [[False] * w for _ in range(h)]

    def set(self, x: int, y: int, ch: str, fg: Color = None, bg: Color | bool = False, bold: bool = False) -> None:
        """bg=False keeps the existing background."""
        if 0 <= x < self.w and 0 <= y < self.h:
            # Song titles etc. come from downloaded files: never pass C0/C1 control
            # characters (ESC, BEL, CSI...) through to the terminal.
            if _is_control(ch):
                ch = "?"
            self.ch[y][x] = ch
            self.fg[y][x] = fg
            if bg is not False:
                self.bg[y][x] = bg
            self.bold[y][x] = bold

    def text(self, x: int, y: int, s: str, fg: Color = None, bg: Color | bool = False, bold: bool = False) -> None:
        for k, c in enumerate(s):
            self.set(x + k, y, c, fg, bg, bold)

    def fill(self, x: int, y: int, w: int, h: int, bg: Color) -> None:
        for yy in range(max(0, y), min(self.h, y + h)):
            row_ch, row_bg, row_fg = self.ch[yy], self.bg[yy], self.fg[yy]
            for xx in range(max(0, x), min(self.w, x + w)):
                row_ch[xx] = " "
                row_bg[xx] = bg
                row_fg[xx] = None


class Presenter:
    def __init__(self) -> None:
        self.prev: list[str] = []
        self.size = (0, 0)

    def present(self, c: Canvas) -> None:
        if (c.w, c.h) != self.size:
            self.prev = []
            self.size = (c.w, c.h)
            sys.stdout.write("\x1b[0m\x1b[2J")
        rows: list[str] = []
        out = ["\x1b[?2026h"]
        for y in range(c.h):
            parts = []
            cur = None
            chs, fgs, bgs, bolds = c.ch[y], c.fg[y], c.bg[y], c.bold[y]
            for x in range(c.w):
                key = (fgs[x], bgs[x], bolds[x])
                if key != cur:
                    parts.append(_sgr(*key))
                    cur = key
                parts.append(chs[x])
            row = "".join(parts)
            rows.append(row)
            if y >= len(self.prev) or self.prev[y] != row:
                out.append(f"\x1b[{y + 1};1H")
                out.append(row)
        out.append("\x1b[0m\x1b[?2026l")
        self.prev = rows
        sys.stdout.write("".join(out))
        sys.stdout.flush()
