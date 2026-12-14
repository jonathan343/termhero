"""The terminal must be restored on every path out of the Terminal context manager."""

from __future__ import annotations

import os
import signal
import sys
import threading
import time

import pytest

if sys.platform == "win32":
    pytest.skip("pseudo-terminals are POSIX only", allow_module_level=True)

import termios  # noqa: E402

from termhero import term  # noqa: E402


@pytest.fixture
def pty(monkeypatch):
    master, slave = os.openpty()
    written: list[str] = []
    monkeypatch.setattr(term, "_write", written.append)
    # Nothing answers the kitty/DA probe on a bare pty; don't wait for it.
    monkeypatch.setattr(term.Input, "probe_kitty", lambda self, timeout=0.5: False)
    yield slave, written
    os.close(master)
    os.close(slave)


def attrs(fd):
    return termios.tcgetattr(fd)


def test_normal_exit_restores(pty):
    fd, written = pty
    before = attrs(fd)
    with term.Terminal(fd=fd):
        assert attrs(fd) != before  # raw mode on
    assert attrs(fd) == before
    assert written[-1].endswith("\x1b[?1049l")


def test_error_during_setup_restores(pty, monkeypatch):
    fd, written = pty
    before = attrs(fd)

    def boom(self, timeout=0.5):
        raise RuntimeError("probe failed")

    monkeypatch.setattr(term.Input, "probe_kitty", boom)
    with pytest.raises(RuntimeError):
        with term.Terminal(fd=fd):
            pass
    assert attrs(fd) == before
    assert any("\x1b[?1049l" in w for w in written)  # alternate screen left again


def test_failing_writes_during_teardown_still_restore(pty, monkeypatch):
    fd, _ = pty
    before = attrs(fd)
    t = term.Terminal(fd=fd)
    t.__enter__()
    t.kitty = True

    def broken(s):
        raise OSError("terminal went away")

    monkeypatch.setattr(term, "_write", broken)
    t.__exit__(None, None, None)
    assert attrs(fd) == before


def test_sigterm_unwinds_and_restores(pty):
    fd, _ = pty
    before = attrs(fd)
    original = signal.getsignal(signal.SIGTERM)
    with pytest.raises(SystemExit) as exc:
        with term.Terminal(fd=fd):
            signal.raise_signal(signal.SIGTERM)  # the handler raises SystemExit right here
    assert exc.value.code == 128 + signal.SIGTERM
    assert attrs(fd) == before
    assert signal.getsignal(signal.SIGTERM) == original


def test_sigterm_during_restore_is_deferred_until_restored(pty, monkeypatch):
    fd, written = pty
    before = attrs(fd)
    real_write = written.append

    def write_and_signal(s):
        real_write(s)
        if s == "\x1b[<u":  # mid-restore: right after the kitty pop
            signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(term, "_write", write_and_signal)
    t = term.Terminal(fd=fd)
    t.__enter__()
    t.kitty = True
    with pytest.raises(SystemExit) as exc:
        t.__exit__(None, None, None)
    assert exc.value.code == 128 + signal.SIGTERM
    assert attrs(fd) == before  # raw mode undone
    assert written[-1].endswith("\x1b[?1049l")  # alternate screen left too
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


def test_sigterm_just_before_tcsetattr_still_restores(pty, monkeypatch):
    fd, _ = pty
    before = attrs(fd)
    real = termios.tcsetattr
    sent = []

    def signal_then_set(*a):
        if not sent:
            sent.append(1)
            signal.raise_signal(signal.SIGTERM)
        return real(*a)

    t = term.Terminal(fd=fd)
    t.__enter__()
    monkeypatch.setattr(termios, "tcsetattr", signal_then_set)
    with pytest.raises(SystemExit):
        t.__exit__(None, None, None)
    assert attrs(fd) == before


def test_interrupted_tcsetattr_is_retried(pty, monkeypatch):
    import errno

    fd, _ = pty
    before = attrs(fd)
    real = termios.tcsetattr
    calls = []

    def flaky(*a):
        calls.append(1)
        if len(calls) == 1:
            raise termios.error(errno.EINTR, "Interrupted system call")
        return real(*a)

    t = term.Terminal(fd=fd)
    t.__enter__()
    monkeypatch.setattr(termios, "tcsetattr", flaky)
    t.__exit__(None, None, None)
    assert len(calls) == 2 and attrs(fd) == before and t.restore_error is None


def test_failed_tcsetattr_is_reported(pty, monkeypatch, capsys):
    fd, _ = pty
    t = term.Terminal(fd=fd)
    t.__enter__()
    real = termios.tcsetattr

    def fail(*a):
        raise termios.error(5, "Input/output error")

    monkeypatch.setattr(termios, "tcsetattr", fail)
    t.__exit__(None, None, None)
    monkeypatch.setattr(termios, "tcsetattr", real)
    real(fd, termios.TCSAFLUSH, t._saved)
    assert "reset" in capsys.readouterr().err


def test_failed_kitty_push_is_not_popped(pty, monkeypatch):
    fd, written = pty
    monkeypatch.setattr(term.Input, "probe_kitty", lambda self, timeout=0.5: True)
    failed = []

    def write(s):
        if s.startswith("\x1b[>") and not failed:
            failed.append(s)
            raise OSError("write failed")
        written.append(s)

    monkeypatch.setattr(term, "_write", write)
    with pytest.raises(OSError):
        with term.Terminal(fd=fd, alt_screen=False):
            pass
    assert "\x1b[<u" not in written


def test_sigint_during_restore_still_leaves_raw_mode(pty, monkeypatch):
    fd, written = pty
    before = attrs(fd)

    def write_and_interrupt(s):
        written.append(s)
        if s == "\x1b[<u":
            signal.raise_signal(signal.SIGINT)

    monkeypatch.setattr(term, "_write", write_and_interrupt)
    t = term.Terminal(fd=fd)
    t.__enter__()
    t.kitty = True
    with pytest.raises(KeyboardInterrupt):  # delivered once restoring is done
        t.__exit__(None, None, None)
    assert attrs(fd) == before
    assert written[-1].endswith("\x1b[?1049l")


def test_unexpected_error_in_restore_writes_still_leaves_raw_mode(pty, monkeypatch):
    fd, _ = pty
    before = attrs(fd)
    t = term.Terminal(fd=fd)
    t.__enter__()

    def broken(s):
        raise RuntimeError("stdout wrapper exploded")

    monkeypatch.setattr(term, "_write", broken)
    with pytest.raises(RuntimeError):
        t.__exit__(None, None, None)
    assert attrs(fd) == before


def test_signal_during_setup_finishes_setup_then_restores(pty, monkeypatch):
    fd, written = pty
    before = attrs(fd)

    def probe_and_signal(self, timeout=0.5):
        signal.raise_signal(signal.SIGTERM)  # arrives mid-setup
        return True

    monkeypatch.setattr(term.Input, "probe_kitty", probe_and_signal)
    with pytest.raises(SystemExit) as exc:
        with term.Terminal(fd=fd):
            pytest.fail("the body must not run")
    assert exc.value.code == 128 + signal.SIGTERM
    assert attrs(fd) == before
    assert f"\x1b[>{term.KITTY_FLAGS}u" in written and "\x1b[<u" in written  # push matched by pop
    assert written[-1].endswith("\x1b[?1049l")


def test_callers_blocked_pending_signal_is_left_alone(pty):
    fd, _ = pty
    seen = []
    old = signal.signal(signal.SIGTERM, lambda s, f: seen.append(s))  # the caller's handler
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        # Aimed at this thread so it stays pending here rather than going to another thread.
        signal.raise_signal(signal.SIGTERM)
        with term.Terminal(fd=fd):
            pass
        assert signal.SIGTERM in signal.sigpending()  # still the caller's to handle
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)  # delivers it to the caller's handler
        signal.signal(signal.SIGTERM, old)
    assert seen == [signal.SIGTERM]


def test_failed_alt_screen_switch_is_not_undone(pty, monkeypatch):
    fd, written = pty

    def write(s):
        if s.startswith("\x1b[?1049h"):
            raise OSError("write failed")
        written.append(s)

    monkeypatch.setattr(term, "_write", write)
    with pytest.raises(OSError):
        with term.Terminal(fd=fd):
            pass
    assert not any("?1049l" in w for w in written)


def test_usage_errors_strip_control_characters(monkeypatch, capsys):
    import termhero

    monkeypatch.setattr("sys.argv", ["termhero", "-song\x1b[2J.sng"])
    with pytest.raises(SystemExit):
        termhero.main()
    err = capsys.readouterr().err
    assert "\x1b" not in err and "-song?[2J.sng" in err


def test_external_sigint_during_setup_is_deferred_until_restored(pty, monkeypatch):
    fd, written = pty
    before = attrs(fd)

    def probe_and_interrupt(self, timeout=0.5):
        signal.raise_signal(signal.SIGINT)  # right after the alternate screen switch
        return True

    monkeypatch.setattr(term.Input, "probe_kitty", probe_and_interrupt)
    with pytest.raises(KeyboardInterrupt):
        with term.Terminal(fd=fd):
            pytest.fail("the body must not run")
    assert attrs(fd) == before
    assert "\x1b[<u" in written and written[-1].endswith("\x1b[?1049l")
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_version_flag(monkeypatch, capsys):
    import termhero

    monkeypatch.setattr("sys.argv", ["termhero", "--version"])
    with pytest.raises(SystemExit) as exc:
        termhero.main()
    assert exc.value.code == 0
    from importlib.metadata import version

    assert capsys.readouterr().out.strip() == f"termhero {version('termhero')}"


def _restore_with_signal(fd, written, monkeypatch, send):
    """Run Terminal's teardown, calling send(terminal) right after the kitty pop."""

    def write_and_signal(s):
        written.append(s)
        if s == "\x1b[<u":
            send(t)

    monkeypatch.setattr(term, "_write", write_and_signal)
    t = term.Terminal(fd=fd)
    t.__enter__()
    t.kitty = True
    with pytest.raises(SystemExit) as exc:
        t.__exit__(None, None, None)
    return exc.value.code


def test_signal_held_pending_during_restore_exits_after_it(pty, monkeypatch):
    fd, written = pty
    before = attrs(fd)
    code = _restore_with_signal(fd, written, monkeypatch, lambda t: signal.raise_signal(signal.SIGTERM))
    assert code == 128 + signal.SIGTERM
    assert attrs(fd) == before
    assert written[-1].endswith("\x1b[?1049l")
    assert signal.SIGTERM not in signal.sigpending()
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


def test_signal_taken_by_another_thread_during_restore_exits_after_it(pty, monkeypatch):
    # The game has other threads (audio, numpy's): a signal sent to the process while this thread
    # blocks it goes to one of them. That used to hang on Linux. The other thread handles it
    # whenever it's next scheduled, so wait until termhero's handler has seen it.
    fd, written = pty
    before = attrs(fd)
    stop = threading.Event()
    other = threading.Thread(target=stop.wait, daemon=True)
    other.start()

    def send_and_wait(t):
        os.kill(os.getpid(), signal.SIGTERM)
        deadline = time.monotonic() + 5
        while t._deferred_signal is None and time.monotonic() < deadline:
            time.sleep(0.001)  # the main thread runs Python signal handlers between these sleeps
        assert t._deferred_signal == signal.SIGTERM

    try:
        code = _restore_with_signal(fd, written, monkeypatch, send_and_wait)
    finally:
        stop.set()
        other.join()
    assert code == 128 + signal.SIGTERM
    assert attrs(fd) == before
    assert written[-1].endswith("\x1b[?1049l")
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


def test_bracketed_paste_is_turned_on_and_off(pty):
    fd, written = pty
    with term.Terminal(fd=fd):
        assert "\x1b[?2004h" in written and "\x1b[?2004l" not in "".join(written)
    out = "".join(written)
    assert out.index("\x1b[?2004l") < out.index("\x1b[?1049l")  # undone before leaving the screen


def test_focus_reporting_is_turned_on_and_off(pty):
    fd, written = pty
    with term.Terminal(fd=fd):
        assert "\x1b[?1004h" in written and "\x1b[?1004l" not in "".join(written)
    out = "".join(written)
    assert out.index("\x1b[?1004l") < out.index("\x1b[?1049l")  # undone before leaving the screen


_WRITE_FOREVER = """
import sys, threading, time
from termhero import term
term.Input.probe_kitty = lambda self, timeout=0.5: False
threading.Thread(target=lambda: time.sleep(60), daemon=True).start()  # like the audio thread
with term.Terminal():
    while True:
        sys.stdout.write("x" * 4096)
        sys.stdout.flush()
"""


def test_hangup_exits_even_when_the_terminal_stops_reading():
    # A closing window can send SIGHUP but keep the pty open without reading it. Writes,
    # and restoring raw mode, then block for good, and the song played on with no window.
    import subprocess

    master, slave = os.openpty()
    proc = subprocess.Popen(
        [sys.executable, "-c", _WRITE_FOREVER], stdin=slave, stdout=slave, stderr=slave, start_new_session=True
    )
    os.close(slave)
    try:
        time.sleep(1.5)  # the pty's buffer is full and the child is blocked writing
        assert proc.poll() is None
        proc.send_signal(signal.SIGHUP)
        assert proc.wait(timeout=5) == 128 + signal.SIGHUP
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        os.close(master)
