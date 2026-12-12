from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from termhero.chart import HIT, MISSED, OPEN_LANE, Note, Song
from termhero.game import Game, Stats
from termhero.term import PRESS, RELEASE, KeyEvent


class FakePlayer:
    started = True
    lead_target = 1.0
    user_offset = 0.0

    def song_time(self, t=None):
        return t


def make_game(notes, kitty=True):
    song = Song(
        title="t", artist="a", notes=notes, beat_lines=[], sample_rate=44100,
        backing=np.zeros((10, 2), np.float32), lead=None,
    )  # fmt: skip
    g = Game(SimpleNamespace(input=None, kitty=kitty), entries=[], demo=lambda: song, song_dirs=[])
    g.song = song
    g.stats = Stats()
    g.first_pending = 0
    g.sustains = []
    g.held = set()
    g.last_press = [-1.0] * 6
    g.last_hit = [-1.0] * 6
    g.judgment = None
    g.prev_now = -1e9
    g.player = FakePlayer()
    return g


def press(g, key, t):
    g.handle(KeyEvent(key, PRESS, t))


def release(g, key, t):
    g.handle(KeyEvent(key, RELEASE, t))


def test_judging_sustains_misses_and_ghosts():
    notes = [Note(1.0, 0), Note(2.0, 1, dur=1.0), Note(4.0, 2, dur=1.0), Note(6.0, 3), Note(7.0, 4)]
    g = make_game(notes)
    press(g, "a", 1.02)
    release(g, "a", 1.1)
    press(g, "s", 1.95)
    g.update(2.5)
    release(g, "s", 2.5)  # let go halfway through the sustain
    press(g, "d", 4.06)
    g.update(4.5)
    g.update(5.01)  # sustain completes while still held
    release(g, "d", 5.2)
    g.update(6.2)  # lane 3 never pressed
    press(g, "g", 6.5)  # nothing near: ghost
    press(g, "G", 7.09)  # shifted key still counts; inside OK window
    assert [n.state for n in notes] == [HIT, HIT, HIT, MISSED, HIT]
    assert notes[1].sustain_end_state == "dropped" and notes[2].sustain_end_state == "done"
    assert g.stats.counts == {"PERFECT": 1, "GREAT": 2, "OK": 1, "MISS": 1}
    assert g.stats.ghosts == 1


def test_open_notes_use_space():
    notes = [Note(1.0, OPEN_LANE), Note(2.0, 0)]
    g = make_game(notes)
    press(g, "a", 1.0)  # wrong key for an open note
    press(g, "space", 1.01)
    press(g, "space", 2.0)  # wrong key for a green note
    g.update(2.5)
    assert [n.state for n in notes] == [HIT, MISSED]
    assert g.stats.ghosts == 2


def test_legacy_debounce_and_auto_sustain():
    notes = [Note(1.0, 0, dur=0.5), Note(1.03, 0)]
    g = make_game(notes, kitty=False)
    press(g, "a", 1.0)
    press(g, "a", 1.03)  # looks like OS auto-repeat: ignored
    g.update(1.6)
    assert notes[0].sustain_end_state == "done"
    assert notes[1].state == MISSED


def test_calibrate_applies_mean_error():
    notes = [Note(float(i), 0) for i in range(1, 9)]
    g = make_game(notes)
    for i in range(1, 9):
        press(g, "a", i + 0.025)
        release(g, "a", i + 0.1)
    press(g, "c", 9.0)
    assert g.user_offset == pytest.approx(0.025)


def test_persist_saves_only_changes():
    saved = []
    g = make_game([Note(1.0, 0)])
    g.save_settings = saved.append
    g.persist()
    assert saved == []  # nothing changed
    g.set_offset(0.042)
    g.lookahead = 2.0
    g.last_track = ("keys", "medium")
    g.persist()
    assert len(saved) == 1
    assert (saved[0].offset_ms, saved[0].speed, saved[0].instrument, saved[0].difficulty) == (42.0, 2.0, "keys", "medium")
    g.persist()
    assert len(saved) == 1


def test_persist_reports_save_errors():
    def fail(_):
        raise OSError("read-only file system")

    g = make_game([Note(1.0, 0)])
    g.save_settings = fail
    g.set_offset(0.01)
    g.persist()
    assert "read-only" in g.message[0]
