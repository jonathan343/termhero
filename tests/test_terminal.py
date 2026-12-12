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
