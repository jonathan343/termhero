"""Switching to another window: the terminal says so, a song pauses, and previews go quiet."""

from __future__ import annotations

import pytest
from test_game import press
from test_pause import game, screen
from test_previews import FakePreviewPlayer, settle, song_list  # noqa: F401  (fixture)

import termhero.game as game_module
from termhero.chart import Note
from termhero.render import Canvas
from termhero.term import PRESS, Input, KeyEvent


def parse(text: str):
    inp = Input(-1)
    inp.buf = text
    return [e.key for e in inp._parse(0.0)]


def test_focus_reports_become_events():
    assert parse("\x1b[O\x1b[Ia") == ["focus_out", "focus_in", "a"]
    assert parse("\x1b[1;5D") == ["ctrl+left"]  # other CSI keys are unaffected


@pytest.fixture
def clock(monkeypatch):
    now = [5.0]
    monkeypatch.setattr(game_module.time, "perf_counter", lambda: now[0])
    return now


def focus(g, key, t):
    return g.handle(KeyEvent(key, PRESS, t))


def test_losing_focus_pauses_the_song_and_says_why(clock):
    g = game([Note(9.0, 0)])
    focus(g, "focus_out", 5.0)
    assert g.paused_at == 5.0 and g.player.paused and g.paused_away
    focus(g, "focus_in", 6.0)
    assert g.paused_at == 5.0  # coming back leaves the menu up: Esc resumes with a count-in
    c = Canvas(80, 24)
    g.draw_play(c, 5.0)
    g.draw_pause(c, 6.0)
    assert any("Paused while you were away" in r for r in screen(c))


def test_a_pause_from_esc_does_not_say_away(clock):
    g = game([Note(9.0, 0)])
    press(g, "escape", 5.0)
    assert not g.paused_away
    c = Canvas(80, 24)
    g.draw_play(c, 5.0)
    g.draw_pause(c, 5.0)
    assert not any("away" in r for r in screen(c))


def test_losing_focus_during_the_count_in_stops_it(clock):
    g = game([Note(9.0, 0)])
    press(g, "escape", 5.0)
    press(g, "enter", 5.1)
    assert g.resume_at is not None
    focus(g, "focus_out", 5.2)
    assert g.resume_at is None and g.paused_at == 5.0


def test_focus_events_are_not_keys_on_menus(clock):
    g = game([Note(9.0, 0)])
    events = iter(
        [[KeyEvent("focus_out", PRESS, 5.0)], [KeyEvent("focus_in", PRESS, 5.1)], [KeyEvent("x", PRESS, 5.2)]]
    )
    g.inp = type("Input", (), {"read": lambda self, timeout: next(events)})()
    g.term.size = (80, 24)
    keys = []
    g.menu(lambda c: None, lambda key: keys.append(key) or (True if key == "x" else None))
    assert keys == ["x"] and g.focused


def test_previews_stop_while_away_and_come_back(song_list):  # noqa: F811
    g, now = song_list
    g.tick_preview()
    settle(g, now, 0.4)
    (p,) = FakePreviewPlayer.made
    g.focused = False
    g.tick_preview()
    assert p.stops == 1
    settle(g, now, 5)
    assert p.played == ["Alpha"]
    g.focused = True
    g.tick_preview()
    settle(g, now, 0.4)
    assert p.played == ["Alpha", "Alpha"]


def test_previews_stop_after_a_long_time_without_keys(song_list):  # noqa: F811
    g, now = song_list
    g.last_input = now[0]
    g.tick_preview()
    settle(g, now, 0.4)
    (p,) = FakePreviewPlayer.made
    settle(g, now, g.PREVIEW_IDLE)
    assert p.stops == 1
    g.last_input = now[0]  # a key: it plays again
    g.tick_preview()
    settle(g, now, 0.4)
    assert p.played == ["Alpha", "Alpha"]
