"""Windows console input and output, through the console API (no extra dependencies).

The console reports every key as a record with a key-down flag, so press and
release are available in every Windows terminal, from the classic console to
Windows Terminal: no kitty protocol needed. Output uses the same escape codes as
other platforms once virtual terminal processing is switched on (Windows 10+).

Only `KeyTranslator` runs on other platforms, so the tests can cover it anywhere.
"""

from __future__ import annotations

import sys
import time

from .term import PRESS, RELEASE, REPEAT, KeyEvent

# dwControlKeyState
_RIGHT_ALT, _LEFT_ALT, _RIGHT_CTRL, _LEFT_CTRL = 0x1, 0x2, 0x4, 0x8
_ALT, _CTRL = _RIGHT_ALT | _LEFT_ALT, _RIGHT_CTRL | _LEFT_CTRL

_VK_NAMES = {
    0x08: "backspace",
    0x09: "tab",
    0x0D: "enter",
    0x1B: "escape",
    0x20: "space",
    0x21: "pageup",
    0x22: "pagedown",
    0x23: "end",
    0x24: "home",
    0x25: "left",
    0x26: "up",
    0x27: "right",
    0x28: "down",
    0x2D: "insert",
    0x2E: "delete",
}
# Shift, Ctrl, Alt, Caps Lock, the Windows keys, Num Lock, Scroll Lock and their left/right variants.
_MODIFIER_VKS = {0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, 0x90, 0x91, *range(0xA0, 0xA6)}

# This many typed characters in one batch of records is a paste, not typing: chords have at most six
# keys (five frets and space). Without bracketed paste, a dropped file's path arrives as keystrokes.
PASTE_MIN = 8


class KeyTranslator:
    """Turns console key records into KeyEvents named like the other input paths."""

    def __init__(self, releases: bool = True) -> None:
        self.releases = releases  # False: report like a legacy terminal, presses and auto-repeat only
        self._down: dict[int, str] = {}  # virtual key -> the name its press was reported under

    @staticmethod
    def looks_like_paste(records: list[tuple[bool, int, str, int, int]]) -> bool:
        return sum(1 for down, _vk, ch, state, _ in records if down and _typed(ch, state)) >= PASTE_MIN

    def translate(self, records: list[tuple[bool, int, str, int, int]], now: float) -> list[KeyEvent]:
        """records: (key down, virtual key code, character, control key state, repeat count)."""
        if self.looks_like_paste(records):
            text = "".join(
                ("\n" if ch == "\r" else ch) * max(1, n)
                for down, _vk, ch, state, n in records
                if down and _typed(ch, state)
            )
            return [KeyEvent("paste", PRESS, now, text)]
        events = []
        for down, vk, ch, state, _ in records:
            if ev := self._event(down, vk, ch, state, now):
                events.append(ev)
        return events

    def _event(self, down: bool, vk: int, ch: str, state: int, now: float) -> KeyEvent | None:
        if vk in _MODIFIER_VKS:
            return None
        if not down:
            name = self._down.pop(vk, None)
            if name is None or not self.releases:
                return None
            return KeyEvent(name, RELEASE, now)
        if vk in self._down:
            return KeyEvent(self._down[vk], REPEAT if self.releases else PRESS, now)
        name = _name(vk, ch, state)
        if name is None:
            return None
        if vk:  # vk 0: a character with no key behind it (IME, Alt codes): there is no release
            self._down[vk] = name
        return KeyEvent(name, PRESS, now)


def _typed(ch: str, state: int) -> bool:
    ctrl_only = state & _CTRL and not state & _ALT  # Ctrl+Alt is AltGr, which types characters
    return bool(ch) and (ch.isprintable() or ch in "\r\t") and not ctrl_only


def _name(vk: int, ch: str, state: int) -> str | None:
    ctrl = bool(state & _CTRL) and not state & _ALT
    if vk in _VK_NAMES:
        name = _VK_NAMES[vk]
    elif ch and ch.isprintable() and not ctrl:
        name = ch
    elif 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:  # with Ctrl the character is a control code
        name = chr(vk).lower()
    else:
        return None  # function keys, dead keys, ...
    return "ctrl+" + name if ctrl else name


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _KeyEventRecord(ctypes.Structure):
        _fields_ = [
            ("bKeyDown", wintypes.BOOL),
            ("wRepeatCount", wintypes.WORD),
            ("wVirtualKeyCode", wintypes.WORD),
            ("wVirtualScanCode", wintypes.WORD),
            ("UnicodeChar", wintypes.WCHAR),
            ("dwControlKeyState", wintypes.DWORD),
        ]

    class _Event(ctypes.Union):
        _fields_ = [("KeyEvent", _KeyEventRecord), ("_size", ctypes.c_byte * 16)]

    class _InputRecord(ctypes.Structure):
        _fields_ = [("EventType", wintypes.WORD), ("Event", _Event)]

    # Handles are pointer-sized: without argtypes ctypes would pass them as 32-bit ints.
    _LPDWORD = ctypes.POINTER(wintypes.DWORD)
    for _name_, _args, _res in (
        ("GetConsoleMode", (wintypes.HANDLE, _LPDWORD), wintypes.BOOL),
        ("SetConsoleMode", (wintypes.HANDLE, wintypes.DWORD), wintypes.BOOL),
        ("FlushConsoleInputBuffer", (wintypes.HANDLE,), wintypes.BOOL),
        ("WaitForSingleObject", (wintypes.HANDLE, wintypes.DWORD), wintypes.DWORD),
        ("GetNumberOfConsoleInputEvents", (wintypes.HANDLE, _LPDWORD), wintypes.BOOL),
        ("ReadConsoleInputW", (wintypes.HANDLE, ctypes.POINTER(_InputRecord), wintypes.DWORD, _LPDWORD), wintypes.BOOL),
    ):
        _fn = getattr(_kernel32, _name_)
        _fn.argtypes, _fn.restype = _args, _res

    _KEY_EVENT = 0x1
    _WAIT_OBJECT_0 = 0

    # Input modes
    _PROCESSED_INPUT, _LINE_INPUT, _ECHO_INPUT, _MOUSE_INPUT = 0x1, 0x2, 0x4, 0x10
    _QUICK_EDIT_MODE, _EXTENDED_FLAGS, _VIRTUAL_TERMINAL_INPUT = 0x40, 0x80, 0x200
    # Output modes
    _PROCESSED_OUTPUT, _VIRTUAL_TERMINAL_PROCESSING = 0x1, 0x4

    def _check(ok: int) -> None:
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    def _get_mode(handle: int) -> int:
        mode = wintypes.DWORD()
        _check(_kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
        return mode.value

    def _set_mode(handle: int, mode: int) -> None:
        _check(_kernel32.SetConsoleMode(handle, mode))

    class Console:
        """The console's input and output modes: saved on creation, switched to raw, restored."""

        def __init__(self, in_fd: int, out_fd: int) -> None:
            self.hin = msvcrt.get_osfhandle(in_fd)
            self.hout = msvcrt.get_osfhandle(out_fd)
            self.in_mode = _get_mode(self.hin)
            self.out_mode = _get_mode(self.hout)

        def set_raw(self) -> None:
            try:
                _set_mode(self.hout, self.out_mode | _PROCESSED_OUTPUT | _VIRTUAL_TERMINAL_PROCESSING)
            except OSError as e:
                raise OSError("this console can't show colors and graphics; termhero needs Windows 10 or newer") from e
            # No line editing or echo, Ctrl+C as a key, and no Quick Edit (a click would pause the game).
            off = _PROCESSED_INPUT | _LINE_INPUT | _ECHO_INPUT | _MOUSE_INPUT | _QUICK_EDIT_MODE
            _set_mode(self.hin, (self.in_mode & ~(off | _VIRTUAL_TERMINAL_INPUT)) | _EXTENDED_FLAGS)

        def restore(self) -> None:
            error = None
            _kernel32.FlushConsoleInputBuffer(self.hin)  # leftover key records don't reach the shell
            for handle, mode in ((self.hin, self.in_mode), (self.hout, self.out_mode)):
                try:
                    _set_mode(handle, mode)
                except OSError as e:
                    error = error or e
            if error:
                raise error

    class WinInput:
        """Same interface as term.Input, reading console key records."""

        kitty_flags = None

        def __init__(self, fd: int, releases: bool = True) -> None:
            self.handle = msvcrt.get_osfhandle(fd)
            self.keys = KeyTranslator(releases)
            self._buf = (_InputRecord * 256)()

        def read(self, timeout: float) -> list[KeyEvent]:
            from .term import PASTE_TIMEOUT

            records = []
            if self._wait(timeout):
                records = self._drain()
                if KeyTranslator.looks_like_paste(records):
                    # A long paste can take several batches: collect it until the input goes quiet.
                    deadline = time.perf_counter() + PASTE_TIMEOUT
                    while time.perf_counter() < deadline and self._wait(0.05):
                        records += self._drain()
            return self.keys.translate(records, time.perf_counter())

        def _wait(self, timeout: float) -> bool:
            ms = max(0, int(timeout * 1000 + 0.999))
            return _kernel32.WaitForSingleObject(self.handle, ms) == _WAIT_OBJECT_0

        def _drain(self) -> list[tuple[bool, int, str, int, int]]:
            out = []
            count = wintypes.DWORD()
            while True:
                _check(_kernel32.GetNumberOfConsoleInputEvents(self.handle, ctypes.byref(count)))
                if not count.value:
                    return out
                n = wintypes.DWORD()
                _check(_kernel32.ReadConsoleInputW(self.handle, self._buf, len(self._buf), ctypes.byref(n)))
                for rec in self._buf[: n.value]:
                    if rec.EventType == _KEY_EVENT:
                        k = rec.Event.KeyEvent
                        out.append(
                            (
                                bool(k.bKeyDown),
                                k.wVirtualKeyCode,
                                "" if k.UnicodeChar == "\0" else k.UnicodeChar,
                                k.dwControlKeyState,
                                k.wRepeatCount,
                            )
                        )
