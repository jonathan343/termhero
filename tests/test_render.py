from __future__ import annotations

import contextlib
import io

from termhero.render import Canvas, Presenter


def test_control_characters_never_reach_the_terminal():
    c = Canvas(30, 1)
    c.text(0, 0, "Song\x1b[2J\x07\x9b31m\x7fé ✓")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        Presenter().present(c)
    out = buf.getvalue()
    # The presenter emits its own sequences (including a first-frame clear); the title's must be neutralised.
    assert "Song\x1b" not in out
    assert "\x07" not in out and "\x9b" not in out and "\x7f" not in out
    assert "Song?[2J??31m?é ✓" in out


def test_printable_strips_terminal_controls():
    from termhero.render import printable

    assert printable("song\x1b[2J.sng\x07\x9b") == "song?[2J.sng??"
    assert printable("Ode To The Mets ✓") == "Ode To The Mets ✓"
