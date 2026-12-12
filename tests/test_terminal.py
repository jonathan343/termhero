"""The terminal must be restored on every path out of the Terminal context manager."""

from __future__ import annotations

import os
import signal
import termios

import pytest

from termhero import term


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
            os.kill(os.getpid(), signal.SIGTERM)  # the handler raises SystemExit right here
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
            os.kill(os.getpid(), signal.SIGTERM)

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
            os.kill(os.getpid(), signal.SIGTERM)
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
