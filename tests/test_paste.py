"""Pasting and dropping files: bracketed paste input, path parsing, and adding songs from the song list."""

from __future__ import annotations

import os
from pathlib import Path

import helpers
import pytest
from test_game import make_game

from termhero.game import ACCENT, ERROR, LILAC
from termhero.importer import paths_from_text
from termhero.library import SongEntry
from termhero.render import Canvas
from termhero.term import PASTE_TIMEOUT, Input


def parse(*chunks: str, gap: float = 0.0) -> list[tuple[str, str]]:
    inp = Input(-1)
    events, now = [], 0.0
    for chunk in chunks:
        inp.buf += chunk
        events += inp._parse(now)
        now += gap
    return [(e.key, e.text) for e in events]


def test_a_paste_is_one_event_and_its_letters_are_not_keys():
    assert parse("x\x1b[200~quit\r\nq\x1b[201~a") == [("x", ""), ("paste", "quit\r\nq"), ("a", "")]


def test_a_paste_split_across_reads_waits_for_its_end():
    assert parse("\x1b[20", "0~/tmp/My So", "ng.sng\x1b[2", "01~") == [("paste", "/tmp/My Song.sng")]


def test_a_paste_without_an_end_marker_doesnt_block_input():
    events = parse("\x1b[200~/tmp/a.zip", "", "", gap=PASTE_TIMEOUT * 0.6)
    assert events == [("paste", "/tmp/a.zip")]
    assert parse("\x1b[200~/tmp/a.zip") == []  # still within the timeout: keep waiting


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell quoting; test_wincon covers Windows paths")
def test_paths_from_text_handles_what_terminals_send(tmp_path, monkeypatch):
    spaced = tmp_path / "My Song.zip"
    spaced.write_bytes(b"")
    monkeypatch.setenv("HOME", str(tmp_path))
    p = str(tmp_path)
    assert paths_from_text(f"{p}/My\\ Song.zip {p}/b.sng") == [spaced, tmp_path / "b.sng"]  # Terminal, iTerm2
    assert paths_from_text(f"'{p}/My Song.zip' '{p}/b.sng'") == [spaced, tmp_path / "b.sng"]  # quoted
    assert paths_from_text(f"file://{p}/My%20Song.zip\r\nfile://{p}/b.sng\n") == [spaced, tmp_path / "b.sng"]
    assert paths_from_text(f"  {p}/My Song.zip  ") == [spaced]  # typed with plain spaces
    assert paths_from_text("~/My\\ Song.zip") == [spaced]
    assert paths_from_text("'unclosed") == [Path("'unclosed")]
    assert paths_from_text(" \n ") == []


@pytest.fixture
def game(tmp_path, monkeypatch):
    monkeypatch.setenv("TERMHERO_HOME", str(tmp_path / "home"))
    g = make_game([])
    g.term.size = (80, 24)
    g.draw_busy = lambda *args, **kwargs: None
    demo = SongEntry(None, "demo", "Pentatonic Panic", "termhero (generated demo)")
    g.entries = [demo, SongEntry(Path("/x"), "folder", "Zebra", "Zed")]
    return g


def paste(g, text: str) -> None:
    g.pasted = text
    g.song_select_key("paste")


def type_keys(g, text: str) -> None:
    for ch in text:
        g.song_select_key("space" if ch == " " else ch)


def screen(g, w: int = 80, h: int = 24) -> list[str]:
    c = Canvas(w, h)
    g.draw_song_select(c)
    return ["".join(row) for row in c.ch]


def test_dropping_a_file_on_the_song_list_adds_it(tmp_path, game):
    song = helpers.write_folder(tmp_path / "Downloads" / "My Song", helpers.song(), stems="wav")
    # macOS and Linux terminals escape spaces in a dropped path; Windows Terminal quotes it.
    dropped = f'"{song}"' if os.name == "nt" else str(song).replace(" ", "\\ ")
    paste(game, dropped)
    assert game.adding
    assert any("+ " in r and dropped[-8:] + "▏" in r and "ADD SONGS" in r for r in screen(game))
    game.song_select_key("enter")
    assert not game.adding
    assert [e.name for e in game.entries] == ["Pentatonic Panic", "Pentatonic Panic", "Zebra"]
    assert game.entries[game.sel].artist == "Test Band"
    assert game.message[:2] == ("Added 1 song", ACCENT)
    assert (tmp_path / "home" / "songs" / "Test Band - Pentatonic Panic").is_dir()
    assert any("~" in d or "home" in d for d in game.song_dirs)

    paste(game, str(song))
    game.song_select_key("enter")
    assert game.message[:2] == ("Pentatonic Panic: already in your library", LILAC)
    assert len(game.entries) == 3


def test_a_key_opens_a_prompt_for_typing_a_path(tmp_path, game):
    game.song_select_key("a")
    rows = screen(game)
    assert any("drop a .sng, .zip or song folder here" in r and "ADD SONGS" in r for r in rows)
    assert "Enter add" in rows[-2] and "Esc cancel" in rows[-2]
    type_keys(game, "/nowhere/q.zip")  # q and / are text here, not quit and search
    game.song_select_key("backspace")
    assert game.add_text == "/nowhere/q.zi"
    game.song_select_key("enter")
    assert game.message[:2] == (f"{Path('/nowhere/q.zi')}: not found", ERROR)
    game.song_select_key("a")
    type_keys(game, "~/q.zip")
    game.song_select_key("enter")
    assert game.message[0] == f"{Path('~/q.zip')}: not found"

    game.song_select_key("a")
    type_keys(game, "abc")
    game.song_select_key("escape")
    assert not game.adding and game.add_text == "" and game.message[1] == ERROR  # nothing new happened


def test_a_paste_while_searching_goes_into_the_query(game):
    game.song_select_key("/")
    paste(game, "Zeb\x1b[31m\nra")
    assert not game.adding and game.query == "Zeb?[31m ra"
    game.query = "Ze"
    paste(game, "bra")
    assert game.query == "Zebra" and [e.name for e in game.filtered] == ["Zebra"]


def test_add_hint_and_empty_library_tip_fit_every_width(game):
    game.entries = game.entries[:1]
    for width, height, footer in [(80, 24, -2), (40, 16, -1)]:
        rows = screen(game, width, height)
        mute = ["M", "mute"] if width >= 64 else []  # song previews, where there's room
        assert rows[footer].split() == ["Enter", "play", "/", "search", "A", "add", *mute, "Q", "quit"]
        assert rows[-4].strip() == "Drop a .sng, .zip or song folder here"
    game.adding, game.add_text = True, "/a/very/long/path/" * 10
    assert any(r.rstrip().endswith("ADD SONGS") and "path/▏" in r for r in screen(game, 40, 16))


def test_song_list_settings_are_temporary_and_leave_errors_visible(game, monkeypatch):
    now = 10.0
    monkeypatch.setattr("termhero.game.time.perf_counter", lambda: now)
    rows = screen(game)
    assert rows[-2].strip() == "Enter play    / search    A add    M mute    Q quit"
    assert all("input" not in row and "Offset" not in row and "Speed" not in row for row in rows)
    game.song_select_key("=")
    assert screen(game)[-4].strip() == "Offset +5 ms"
    game.song_select_key("]")
    assert screen(game)[-4].strip() == "Speed  1.7 s on screen"
    game.message = ("Could not load chart", ERROR, now)
    assert screen(game)[-4].strip() == "Could not load chart"
    now += 9
    assert screen(game) == rows


@pytest.mark.parametrize(("width", "height", "text"), [(80, 24, "Tap-only input: held notes finish on their own"),
                                                       (40, 16, "Tap-only input")])  # fmt: skip
def test_song_list_warns_when_held_notes_cant_be_played(game, width, height, text):
    assert not any("Tap-only" in row for row in screen(game, width, height))  # kitty input: nothing to say
    game.kitty = False
    rows = screen(game, width, height)
    [row] = [r for r in rows if "Tap-only" in r]
    assert row.strip() == text
