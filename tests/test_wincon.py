"""Windows console key records: names match the other input paths, releases pair with presses, pastes."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from test_game import draw_play, make_game, press

from termhero.chart import Note
from termhero.game import LANE_KEYS
from termhero.importer import paths_from_text
from termhero.term import PRESS, RELEASE, REPEAT
from termhero.wincon import PASTE_MIN, KeyTranslator

SHIFT, LEFT_CTRL, RIGHT_ALT = 0x10, 0x8, 0x1
VK_SHIFT, VK_RETURN, VK_ESCAPE, VK_SPACE, VK_UP, VK_F1 = 0x10, 0x0D, 0x1B, 0x20, 0x26, 0x70


def down(vk, ch="", state=0, repeat=1):
    return (True, vk, ch, state, repeat)


def up(vk, ch="", state=0):
    return (False, vk, ch, state, 1)


def events(*records, releases=True):
    keys = KeyTranslator(releases)
    return [(e.key, e.kind) for e in keys.translate(list(records), 0.0)]


def test_press_repeat_release():
    assert events(down(ord("A"), "a"), down(ord("A"), "a"), up(ord("A"), "a")) == [
        ("a", PRESS),
        ("a", REPEAT),
        ("a", RELEASE),
    ]


def test_a_release_uses_the_name_of_its_press():
    # Shift let go before the letter: the release still names the key that was pressed.
    recs = [down(VK_SHIFT, state=SHIFT), down(ord("A"), "A", SHIFT), up(VK_SHIFT), up(ord("A"), "a")]
    assert events(*recs) == [("A", PRESS), ("A", RELEASE)]


def test_lane_chord():
    recs = [down(ord(k.upper()), k) for k in "asdfg"] + [down(VK_SPACE, " ")]
    assert [k for k, _ in events(*recs)] == LANE_KEYS


def test_special_keys_and_ctrl():
    recs = [
        down(VK_RETURN, "\r"),
        down(VK_ESCAPE, "\x1b"),
        down(VK_UP),
        down(ord("C"), "\x03", LEFT_CTRL),
        down(VK_F1),  # no name: dropped
        down(VK_SHIFT, state=SHIFT),  # modifiers alone: dropped
    ]
    assert [k for k, _ in events(*recs)] == ["enter", "escape", "up", "ctrl+c"]


def test_altgr_types_characters():
    # AltGr is reported as Ctrl+Alt: "[" on a German keyboard is AltGr+8.
    assert events(down(ord("8"), "[", LEFT_CTRL | RIGHT_ALT)) == [("[", PRESS)]


def test_a_character_without_a_key_has_no_release():
    keys = KeyTranslator()
    assert [(e.key, e.kind) for e in keys.translate([down(0, "é"), up(0, "é")], 0.0)] == [("é", PRESS)]
    assert keys._down == {}


def test_tap_only_mode_reports_like_a_legacy_terminal():
    recs = [down(ord("A"), "a"), down(ord("A"), "a"), up(ord("A"), "a"), down(ord("A"), "a")]
    assert events(*recs, releases=False) == [("a", PRESS)] * 3


def test_many_characters_at_once_are_a_paste():
    path = r'"C:\My Songs\song.sng"'
    recs = [r for ch in path for r in (down(0x41, ch), up(0x41, ch))]
    keys = KeyTranslator()
    evs = keys.translate(recs, 1.5)
    assert [(e.key, e.kind, e.text, e.t) for e in evs] == [("paste", PRESS, path, 1.5)]
    assert keys._down == {}  # the pasted keys aren't left held down


def test_a_chord_is_not_a_paste():
    recs = [down(ord(k.upper()), k) for k in "asdfg"] + [down(VK_SPACE, " "), down(VK_RETURN, "\r")]
    assert len(recs) < PASTE_MIN
    assert all(k != "paste" for k, _ in events(*recs))


def test_details_name_the_windows_console():
    g = make_game([Note(1.0, 0)])
    g.input_name = "Windows"
    press(g, "i", 1.0)
    assert draw_play(g)[20].endswith("Windows · press + release")


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
def test_dropped_windows_paths(tmp_path):
    a, b = tmp_path / "My Songs" / "a.sng", tmp_path / "b.zip"
    a.parent.mkdir()
    a.touch()
    b.touch()
    assert paths_from_text(f'"{a}" {b}') == [a, b]
    assert paths_from_text(Path(a).as_uri()) == [a]


class FakeConsole:
    calls: list[str] = []
    fail_restore = False

    def __init__(self, in_fd, out_fd):
        self.calls.append("save")

    def set_raw(self):
        self.calls.append("raw")

    def restore(self):
        self.calls.append("restore")
        if self.fail_restore:
            raise OSError("console gone")


@pytest.fixture
def windows(monkeypatch):
    from termhero import term, wincon

    written: list[str] = []
    FakeConsole.calls = []
    FakeConsole.fail_restore = False
    monkeypatch.setattr(term, "WINDOWS", True)
    monkeypatch.setattr(term, "_write", written.append)
    monkeypatch.setattr(wincon, "Console", FakeConsole, raising=False)
    monkeypatch.setattr(wincon, "WinInput", lambda fd, releases: ("input", releases), raising=False)
    return term, written


def test_windows_terminal_setup_and_restore(windows):
    term, written = windows
    with term.Terminal(fd=0) as t:
        assert FakeConsole.calls == ["save", "raw"]
        assert t.kitty and t.input_name == "Windows"
        assert t.input == ("input", True)
    assert FakeConsole.calls == ["save", "raw", "restore"]
    # The screen is switched with escape codes; no kitty protocol or bracketed paste requests.
    assert written == ["\x1b[?1049h\x1b[?25l\x1b[2J", "\x1b[0m\x1b[?25h\x1b[?1049l"]


def test_windows_tap_only(windows):
    term, _ = windows
    with term.Terminal(fd=0, use_kitty=False) as t:
        assert not t.kitty and t.input_name == "Legacy"
        assert t.input == ("input", False)


def test_windows_restore_failure_is_reported(windows, capfd):
    term, _ = windows
    FakeConsole.fail_restore = True
    with term.Terminal(fd=0) as t:
        pass
    assert "couldn't restore console settings (console gone)" in capfd.readouterr().err
    assert t.restore_error


@pytest.mark.skipif(os.name != "nt", reason="the console API is Windows only")
def test_input_record_layout_matches_the_console_api():
    import ctypes

    from termhero import wincon

    assert ctypes.sizeof(wincon._InputRecord) == 20  # INPUT_RECORD in wincontypes.h
    assert wincon._InputRecord.Event.offset == 4


@pytest.fixture
def console():
    try:
        fd_in, fd_out = os.open("CONIN$", os.O_RDWR), os.open("CONOUT$", os.O_RDWR)
    except OSError:
        pytest.skip("no console attached")
    yield fd_in, fd_out
    os.close(fd_in)
    os.close(fd_out)


@pytest.mark.skipif(os.name != "nt", reason="the console API is Windows only")
def test_real_console_modes_and_key_records(console):
    import ctypes
    import msvcrt
    from ctypes import wintypes

    from termhero import wincon

    fd_in, fd_out = console
    con = wincon.Console(fd_in, fd_out)
    con.set_raw()
    try:
        assert wincon._get_mode(con.hout) & wincon._VIRTUAL_TERMINAL_PROCESSING
        assert not wincon._get_mode(con.hin) & wincon._LINE_INPUT
        inp = wincon.WinInput(fd_in)
        inp.read(0)  # drop anything already queued
        recs = (wincon._InputRecord * 2)()
        for i, key_down in enumerate((True, False)):
            recs[i].EventType = wincon._KEY_EVENT
            k = recs[i].Event.KeyEvent
            k.bKeyDown, k.wRepeatCount, k.wVirtualKeyCode, k.UnicodeChar = key_down, 1, ord("A"), "a"
        written = wintypes.DWORD()
        assert ctypes.windll.kernel32.WriteConsoleInputW(
            wintypes.HANDLE(msvcrt.get_osfhandle(fd_in)), recs, 2, ctypes.byref(written)
        )
        assert [(e.key, e.kind) for e in inp.read(1.0)] == [("a", PRESS), ("a", RELEASE)]
    finally:
        con.restore()
    assert wincon._get_mode(con.hin) == con.in_mode
