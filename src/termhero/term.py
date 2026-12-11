"""Raw terminal input with kitty keyboard protocol support.

Legacy terminals only send bytes when a key is pressed (plus OS auto-repeat), so
there is no way to know when a key is released. Terminals that implement the
kitty keyboard protocol (kitty, Ghostty, WezTerm, iTerm2, Alacritty, foot, ...)
can report press / repeat / release as distinct events, which we need for
sustains and fret+strum. We probe for support and fall back to tap-only input.
"""

from __future__ import annotations

import codecs
import os
import select
import sys
import termios
import time
import tty
from dataclasses import dataclass

PRESS, REPEAT, RELEASE = "press", "repeat", "release"

# Kitty progressive-enhancement flags: 1 disambiguate, 2 report event types,
# 8 report all keys as escape codes (so plain letters get press/repeat/release).
KITTY_FLAGS = 1 | 2 | 8

_KITTY_NAMES = {27: "escape", 13: "enter", 9: "tab", 127: "backspace", 32: "space"}
_CSI_FINAL_NAMES = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end"}
_TILDE_NAMES = {2: "insert", 3: "delete", 5: "pageup", 6: "pagedown"}
_LEGACY_NAMES = {"\r": "enter", "\n": "enter", "\t": "tab", "\x7f": "backspace", " ": "space", "\x03": "ctrl+c"}
_EVENT_KINDS = {1: PRESS, 2: REPEAT, 3: RELEASE}


@dataclass(frozen=True)
class KeyEvent:
    key: str
    kind: str
    t: float  # perf_counter() when the bytes were read


class Input:
    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.buf = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._esc_since: float | None = None
        self.kitty_flags: int | None = None  # set when the terminal answers CSI ? u
        self.da_seen = False

    def read(self, timeout: float) -> list[KeyEvent]:
        r, _, _ = select.select([self.fd], [], [], max(0.0, timeout))
        now = time.perf_counter()
        if r:
            data = os.read(self.fd, 4096)
            self.buf += self._decoder.decode(data)
        return self._parse(now)

    def _parse(self, now: float) -> list[KeyEvent]:
        events: list[KeyEvent] = []
        buf, i, n = self.buf, 0, len(self.buf)
        while i < n:
            c = buf[i]
            if c != "\x1b":
                events.append(KeyEvent(_LEGACY_NAMES.get(c, c), PRESS, now))
                i += 1
                continue
            if i + 1 >= n:
                # Lone ESC: either the Escape key or the start of a split sequence.
                if self._esc_since is None:
                    self._esc_since = now
                if now - self._esc_since > 0.04:
                    events.append(KeyEvent("escape", PRESS, now))
                    i += 1
                    self._esc_since = None
                break
            self._esc_since = None
            nxt = buf[i + 1]
            if nxt == "[":
                j = i + 2
                while j < n and "0" <= buf[j] <= "?":
                    j += 1
                while j < n and " " <= buf[j] <= "/":
                    j += 1
                if j >= n:
                    break  # incomplete; wait for more bytes
                try:
                    ev = self._csi(buf[i + 2 : j], buf[j], now)
                except ValueError:
                    ev = None
                if ev:
                    events.append(ev)
                i = j + 1
            elif nxt == "O":
                if i + 2 >= n:
                    break
                name = _CSI_FINAL_NAMES.get(buf[i + 2])
                if name:
                    events.append(KeyEvent(name, PRESS, now))
                i += 3
            else:
                events.append(KeyEvent("alt+" + nxt, PRESS, now))
                i += 2
        self.buf = buf[i:]
        return events

    def _csi(self, params: str, final: str, now: float) -> KeyEvent | None:
        if params.startswith("?"):
            if final == "u":
                self.kitty_flags = int(params[1:] or 0)
            elif final == "c":
                self.da_seen = True
            return None
        fields = params.split(";")
        code_s = fields[0].split(":")[0]
        mods, kind = 0, PRESS
        if len(fields) > 1 and fields[1]:
            m = fields[1].split(":")
            mods = int(m[0] or 1) - 1
            if len(m) > 1 and m[1]:
                kind = _EVENT_KINDS.get(int(m[1]), PRESS)
        if final == "u":
            code = int(code_s or 0)
            if 57441 <= code <= 57452:  # bare modifier keys
                return None
            name = _KITTY_NAMES.get(code) or (chr(code) if code < 57344 else f"key{code}")
        elif final == "~":
            name = _TILDE_NAMES.get(int(code_s or 0))
            if name is None:
                return None
        else:
            name = _CSI_FINAL_NAMES.get(final)
            if name is None:
                return None
        if mods & 4:
            name = "ctrl+" + name
        return KeyEvent(name, kind, now)

    def probe_kitty(self, timeout: float = 0.5) -> bool:
        """Ask for kitty flags, then primary device attributes (which every terminal answers)."""
        _write("\x1b[?u\x1b[c")
        deadline = time.perf_counter() + timeout
        while not self.da_seen and time.perf_counter() < deadline:
            self.read(deadline - time.perf_counter())
        return self.kitty_flags is not None


def _write(s: str) -> None:
    sys.stdout.write(s)
    sys.stdout.flush()


class Terminal:
    """Context manager: raw mode, optional alternate screen, kitty keyboard push/pop."""

    def __init__(self, alt_screen: bool = True, use_kitty: bool = True) -> None:
        self.fd = sys.stdin.fileno()
        self.alt_screen = alt_screen
        self.use_kitty = use_kitty
        self.kitty = False
        self.input = Input(self.fd)

    def __enter__(self) -> Terminal:
        self._saved = termios.tcgetattr(self.fd)
        tty.setraw(self.fd)
        if self.alt_screen:
            _write("\x1b[?1049h\x1b[?25l\x1b[2J")
        # The kitty flag stack is per-screen, so probe/push after switching screens.
        if self.input.probe_kitty() and self.use_kitty:
            _write(f"\x1b[>{KITTY_FLAGS}u")
            self.kitty = True
        return self

    def __exit__(self, *exc) -> None:
        if self.kitty:
            _write("\x1b[<u")
        if self.alt_screen:
            _write("\x1b[0m\x1b[?25h\x1b[?1049l")
        termios.tcsetattr(self.fd, termios.TCSAFLUSH, self._saved)

    @property
    def size(self) -> tuple[int, int]:
        s = os.get_terminal_size(sys.stdout.fileno())
        return s.columns, s.lines


def keytest(use_kitty: bool = True) -> None:
    """Print raw key events so you can see what your terminal reports."""
    with Terminal(alt_screen=False, use_kitty=use_kitty) as term:
        supported = term.input.kitty_flags is not None
        mode = "kitty protocol: press/repeat/release" if term.kitty else "legacy: presses only"
        out = [
            f"terminal: {os.environ.get('TERM_PROGRAM', '?')}  TERM={os.environ.get('TERM', '?')}",
            f"kitty keyboard protocol supported: {'yes' if supported else 'no'}",
            f"input mode: {mode}",
            "Press keys (try holding A, and pressing A+S together). Press q or Ctrl+C to exit.",
            "",
        ]
        _write("\r\n".join(out) + "\r\n")
        last = time.perf_counter()
        while True:
            for ev in term.input.read(0.5):
                dt = (ev.t - last) * 1000
                last = ev.t
                _write(f"  {ev.kind:<8} {ev.key!r:<12} +{dt:7.1f} ms\r\n")
                if ev.kind == PRESS and ev.key in ("q", "ctrl+c"):
                    return
