"""Raw terminal input with kitty keyboard protocol support.

Legacy terminals only send bytes when a key is pressed (plus OS auto-repeat), so
there is no way to know when a key is released. Terminals that implement the
kitty keyboard protocol (kitty, Ghostty, WezTerm, iTerm2, Alacritty, foot, ...)
can report press / repeat / release as distinct events, which we need for
sustains and fret+strum. We probe for support and fall back to tap-only input.
On Windows the console reports releases itself: see wincon.py.
"""

from __future__ import annotations

import codecs
import errno
import os
import select
import signal
import sys
import time
from dataclasses import dataclass

from .render import printable

WINDOWS = sys.platform == "win32"
if not WINDOWS:
    import termios
    import tty

PRESS, REPEAT, RELEASE = "press", "repeat", "release"

# Kitty progressive-enhancement flags: 1 disambiguate, 2 report event types,
# 8 report all keys as escape codes (so plain letters get press/repeat/release).
KITTY_FLAGS = 1 | 2 | 8

_KITTY_NAMES = {27: "escape", 13: "enter", 9: "tab", 127: "backspace", 32: "space"}
_CSI_FINAL_NAMES = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end"}
_TILDE_NAMES = {2: "insert", 3: "delete", 5: "pageup", 6: "pagedown"}
_LEGACY_NAMES = {"\r": "enter", "\n": "enter", "\t": "tab", "\x7f": "backspace", " ": "space", "\x03": "ctrl+c"}
_EVENT_KINDS = {1: PRESS, 2: REPEAT, 3: RELEASE}


PASTE_START, PASTE_END = "\x1b[200~", "\x1b[201~"
PASTE_TIMEOUT = 1.0  # a paste whose end marker hasn't arrived by then is taken as it is


@dataclass(frozen=True)
class KeyEvent:
    key: str
    kind: str
    t: float  # perf_counter() when the bytes were read
    text: str = ""  # for key "paste": the pasted text (also what terminals send for a dropped file)


class Input:
    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.buf = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._esc_since: float | None = None
        self._paste_since: float | None = None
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
            if buf.startswith(PASTE_START, i):
                # Bracketed paste: one event, so pasted letters are never taken as keys.
                start = i + len(PASTE_START)
                end = buf.find(PASTE_END, start)
                if end < 0:
                    if self._paste_since is None:
                        self._paste_since = now
                    if now - self._paste_since <= PASTE_TIMEOUT:
                        break  # wait for the rest
                    end = n  # the end marker never came: don't hold input hostage
                self._paste_since = None
                events.append(KeyEvent("paste", PRESS, now, buf[start:end]))
                i = min(n, end + len(PASTE_END))
            elif nxt == "[":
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
        if not params and final in "IO":  # focus reporting (?1004): the window gained or lost focus
            return KeyEvent("focus_in" if final == "I" else "focus_out", PRESS, now)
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


def _write_quietly(s: str) -> None:
    try:
        _write(s)
    except (OSError, ValueError):  # terminal gone or stdout closed: keep restoring
        pass


def _exit_for(sig: int) -> BaseException:
    """The exception a deferred signal turns into: KeyboardInterrupt for SIGINT, as Python does."""
    return KeyboardInterrupt() if sig == signal.SIGINT else SystemExit(128 + sig)


class Terminal:
    """Context manager: raw mode, optional alternate screen, kitty keyboard push/pop.

    Restoring the terminal must survive anything: an error halfway through
    setup, a failing write during teardown (e.g. the terminal went away), or
    SIGTERM/SIGHUP, which are turned into SystemExit so cleanup still runs.
    During setup and restoration those signals are deferred until the step
    is complete, so the terminal is never left half set up or half restored.
    After SIGHUP there is no terminal left to restore: see _hang_up.
    """

    # Windows has no SIGHUP; Ctrl+Break raises SIGBREAK there.
    _EXIT_SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, name))

    def __init__(self, alt_screen: bool = True, use_kitty: bool = True, fd: int | None = None) -> None:
        self.fd = sys.stdin.fileno() if fd is None else fd
        self.alt_screen = alt_screen
        self.use_kitty = use_kitty
        self.kitty = False
        self._alt_active = False
        self._paste_active = False
        self._focus_active = False
        self._saved = None
        self._old_handlers: dict[int, object] = {}
        self._defer = False  # the signal handler records instead of raising
        self._deferred_signal: int | None = None
        self.hung_up = False
        self.restore_error: str | None = None
        if WINDOWS:
            from . import wincon

            self.input = wincon.WinInput(self.fd, releases=use_kitty)
        else:
            self.input = Input(self.fd)

    @property
    def input_name(self) -> str:
        """How keys are read, for the details panel and keytest."""
        if WINDOWS:
            return "Windows" if self.kitty else "Legacy"
        return "Kitty" if self.kitty else "Legacy"

    def __enter__(self) -> Terminal:
        if WINDOWS:
            from . import wincon

            self._saved = wincon.Console(self.fd, sys.stdout.fileno())
        else:
            self._saved = termios.tcgetattr(self.fd)
        self._deferred_signal = None
        self._defer = True  # a signal during setup is handled once setup is complete
        try:
            self._install_signal_handlers()
            if WINDOWS:
                self._saved.set_raw()
            else:
                tty.setraw(self.fd)
            # Flags are set only after each write, so restoring never undoes something that
            # wasn't done (an unmatched pop or ?1049l would disturb the caller's terminal).
            if self.alt_screen:
                _write("\x1b[?1049h\x1b[?25l\x1b[2J")
                self._alt_active = True
            if WINDOWS:
                # Key records carry releases already, and pastes arrive as keystrokes (see wincon).
                self.kitty = self.use_kitty
            else:
                # The kitty flag stack is per-screen, so probe/push after switching screens.
                if self.input.probe_kitty() and self.use_kitty:
                    _write(f"\x1b[>{KITTY_FLAGS}u")
                    self.kitty = True
                _write("\x1b[?2004h")  # bracketed paste
                self._paste_active = True
                _write("\x1b[?1004h")  # focus reporting: pause when the window loses focus
                self._focus_active = True
            self._defer = False
            if self._deferred_signal is not None:  # no call in between: the handler can't run here
                raise _exit_for(self._deferred_signal)
        except BaseException as e:
            if (sig := self._restore()) is not None:
                raise _exit_for(sig) from e
            raise
        return self

    def __exit__(self, *exc) -> None:
        try:
            sig = self._restore()
        except SystemExit:
            # A signal landed in the instant before _restore could defer it, before it
            # changed anything; restore again (now deferring) and then exit.
            self._restore()
            raise
        if sig is not None:
            raise _exit_for(sig)

    def _restore(self) -> int | None:
        """Undo everything __enter__ did. Returns a signal that arrived meanwhile, if any."""
        self._defer = True  # from here the signal handler defers instead of raising
        blocked = self._block_signals()
        try:
            try:
                if self._focus_active:
                    self._focus_active = False
                    _write_quietly("\x1b[?1004l")
                if self._paste_active:
                    self._paste_active = False
                    _write_quietly("\x1b[?2004l")
                if self.kitty:
                    self.kitty = False
                    if not WINDOWS:
                        _write_quietly("\x1b[<u")
                if self._alt_active:
                    self._alt_active = False
                    _write_quietly("\x1b[0m\x1b[?25h\x1b[?1049l")
            finally:
                self._restore_mode()  # whatever happened above, leave raw mode
        finally:
            try:
                if blocked is not None:
                    # Unblock while our handlers are still installed: a signal that arrived meanwhile is
                    # delivered to them before this returns, and they defer it. Signals the caller was
                    # already blocking stay blocked and pending for the caller.
                    signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
            finally:
                self._restore_signal_handlers()
                self._defer = False
        if self.restore_error:
            sys.stderr.write(f"termhero: {self.restore_error}\n")
        sig, self._deferred_signal = self._deferred_signal, None
        return sig

    def _restore_mode(self) -> None:
        if self._saved is None or self.hung_up:
            return
        if WINDOWS:
            try:
                self._saved.restore()
                self.restore_error = None
            except OSError as e:
                self.restore_error = f"couldn't restore console settings ({e}); open a new window if input looks wrong"
            return
        for _ in range(5):
            try:
                termios.tcsetattr(self.fd, termios.TCSAFLUSH, self._saved)
                self.restore_error = None
                return
            except InterruptedError:
                continue
            except termios.error as e:
                if e.args and e.args[0] == errno.EINTR:
                    continue
                self.restore_error = f"couldn't restore terminal settings ({e}); run `reset` if input looks wrong"
                return
            except OSError as e:
                self.restore_error = f"couldn't restore terminal settings ({e}); run `reset` if input looks wrong"
                return
        self.restore_error = "couldn't restore terminal settings (interrupted); run `reset` if input looks wrong"

    def _block_signals(self):
        """Block SIGTERM/SIGHUP/SIGINT in this thread while restoring, so they can't interrupt the
        terminal calls; returns the previous mask. In a process with other threads (the audio
        thread, numpy's) a signal may instead go to one of them, and the handler defers it then. If
        that thread hasn't run the handler by the time the old handlers are back, CPython drops the
        signal with a warning: at that point the terminal is already restored."""
        try:
            return signal.pthread_sigmask(signal.SIG_BLOCK, {*self._EXIT_SIGNALS, signal.SIGINT})
        except (AttributeError, ValueError, OSError):
            return None

    def _install_signal_handlers(self) -> None:
        def exit_cleanly(signum, frame):
            if signum == getattr(signal, "SIGHUP", None):
                self._hang_up()
            if self._defer:
                self._deferred_signal = self._deferred_signal or signum  # exit after setup/cleanup
                return
            raise _exit_for(signum)

        # Only take over signals still at Python's defaults: don't override a host app's handler.
        defaults = {sig: signal.SIG_DFL for sig in self._EXIT_SIGNALS}
        defaults[signal.SIGINT] = signal.default_int_handler
        for sig, default in defaults.items():
            try:
                if signal.getsignal(sig) == default:
                    self._old_handlers[sig] = signal.signal(sig, exit_cleanly)
            except (ValueError, OSError):  # not the main thread, or unsupported
                pass

    def _hang_up(self) -> None:
        """The terminal hung up. A closing window can keep the pty open without reading it, and
        then a write, or tcsetattr waiting for output to drain, blocks for good while the audio
        thread plays on. So send what is still to be written to /dev/null, and don't restore."""
        if self.hung_up:
            return
        self.hung_up = True
        try:
            null = os.open(os.devnull, os.O_WRONLY)
        except OSError:
            return
        try:
            for stream in (sys.stdout, sys.stderr):
                try:
                    fd = stream.fileno()
                    if os.isatty(fd):
                        os.dup2(null, fd)
                except (AttributeError, OSError, ValueError):  # replaced or closed stream
                    pass
        finally:
            os.close(null)

    def _restore_signal_handlers(self) -> None:
        for sig, handler in self._old_handlers.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
        self._old_handlers.clear()

    @property
    def size(self) -> tuple[int, int]:
        s = os.get_terminal_size(sys.stdout.fileno())
        return s.columns, s.lines


def keytest(use_kitty: bool = True) -> None:
    """Print raw key events so you can see what your terminal reports."""
    with Terminal(alt_screen=False, use_kitty=use_kitty) as term:
        if WINDOWS:
            terminal = "Windows Terminal" if os.environ.get("WT_SESSION") else "Windows console"
            out = [f"terminal: {terminal}"]
        else:
            supported = term.input.kitty_flags is not None
            out = [
                f"terminal: {os.environ.get('TERM_PROGRAM', '?')}  TERM={os.environ.get('TERM', '?')}",
                f"kitty keyboard protocol supported: {'yes' if supported else 'no'}",
            ]
        mode = "press/repeat/release" if term.kitty else "presses only"
        out += [
            f"input mode: {term.input_name.lower()}: {mode}",
            "Press keys (try holding A, and pressing A+S together). Press q or Ctrl+C to exit.",
            "",
        ]
        _write("\r\n".join(out) + "\r\n")
        last = time.perf_counter()
        while True:
            for ev in term.input.read(0.5):
                dt = (ev.t - last) * 1000
                last = ev.t
                text = f"  {printable(ev.text)[:60]!r}" if ev.key == "paste" else ""
                _write(f"  {ev.kind:<8} {ev.key!r:<12} +{dt:7.1f} ms{text}\r\n")
                if ev.kind == PRESS and ev.key in ("q", "ctrl+c"):
                    return
