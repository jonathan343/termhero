"""Pausing a song: nothing moves or gets judged while paused, and it resumes after a count-in."""

from __future__ import annotations

import numpy as np
import pytest
from test_game import FakePlayer, make_game, press, release

import termhero.game as game_module
from termhero.audio import Player, SongClock
from termhero.chart import HIT, PENDING, Note
from termhero.game import Quit
from termhero.render import Canvas


class PausablePlayer(FakePlayer):
    def __init__(self):
        self.paused = False
        self.resumes = 0

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False
        self.resumes += 1


@pytest.fixture
def clock(monkeypatch):
    now = [1.0]
    monkeypatch.setattr(game_module.time, "perf_counter", lambda: now[0])
    return now


def game(notes, kitty=True):
    g = make_game(notes, kitty=kitty)
    g.player = PausablePlayer()
    # The per-song state play() sets up for drawing, which make_game skips.
    g.duration = g.song.duration
    g.note_times = [n.time for n in g.song.notes]
    g.max_dur = max((n.dur for n in g.song.notes), default=0)
    return g


def screen(c):
    return ["".join(row) for row in c.ch]


@pytest.mark.parametrize("key", ["escape", "p", "q"])
def test_escape_p_and_q_pause_instead_of_ending_the_song(clock, key):
    g = game([Note(2.0, 0)])
    assert press(g, key, 1.0) is None
    assert g.paused_at == 1.0 and g.player.paused and g.resume_at is None


def test_nothing_is_judged_while_paused_and_the_song_carries_on_where_it_stopped(clock):
    note = Note(2.0, 0)
    g = game([note])
    press(g, "escape", 1.0)
    clock[0] = 30.0  # a long pause, well past the note
    press(g, "a", 30.0)  # a fret press while paused is just a press
    release(g, "a", 30.1)
    assert note.state == PENDING and g.stats.ghosts == 0
    clock[0] = 30.2
    press(g, "escape", 30.2)
    assert g.resume_at == pytest.approx(30.2 + 3 * 0.5)  # three beats of the default 120 bpm
    g.resume()
    assert g.paused_at is None and g.player.resumes == 1
    press(g, "a", 2.0)  # the song picks up at 1.0, so the note is still ahead
    assert note.state == HIT


@pytest.mark.parametrize(("beat", "count"), [(0.5, 0.5), (1.5, 0.8), (0.2, 0.35)])
def test_the_count_in_follows_the_songs_beat_within_limits(clock, beat, count):
    g = game([Note(30.0, 0)])
    g.quarters = [i * beat for i in range(200)]
    press(g, "escape", 1.0)
    assert g.count_in() == pytest.approx(count)


def test_escape_during_the_count_in_stays_paused(clock):
    g = game([Note(2.0, 0)])
    press(g, "escape", 1.0)
    press(g, "enter", 1.1)
    assert g.resume_at is not None
    press(g, "escape", 1.2)
    assert g.resume_at is None and g.paused_at == 1.0


def test_quit_and_restart_from_the_pause_menu(clock):
    g = game([Note(2.0, 0)])
    press(g, "escape", 1.0)
    assert press(g, "r", 1.1) == "restart"
    assert press(g, "q", 1.2) == "quit"


def test_settings_still_change_while_paused(clock):
    g = game([Note(2.0, 0)])
    press(g, "escape", 1.0)
    speed = g.lookahead
    press(g, "up", 1.1)
    assert g.lookahead == pytest.approx(speed - 0.1)


def sustain_game(clock, kitty=True):
    note = Note(1.0, 0, dur=3.0)
    g = game([note], kitty=kitty)
    press(g, "a", 1.0)
    g.update(2.0)
    clock[0] = 2.0
    press(g, "escape", 2.0)
    return g, note


def test_a_sustain_let_go_during_the_pause_drops_on_resume(clock):
    g, note = sustain_game(clock)
    release(g, "a", 2.5)
    assert g.held_sustain_keys() == ["A"]
    g.resume()
    assert note.sustain_end_state == "dropped" and g.stats.streak == 0


def test_a_sustain_held_again_by_the_end_of_the_count_in_carries_on(clock):
    g, note = sustain_game(clock)
    release(g, "a", 2.5)
    press(g, "a", 3.0)
    assert g.held_sustain_keys() == []
    g.resume()
    g.update(4.1)
    assert note.sustain_end_state == "done" and g.stats.streak == 1


def test_tap_only_sustains_finish_on_their_own_after_a_pause(clock):
    g, note = sustain_game(clock, kitty=False)
    g.held.clear()
    assert g.held_sustain_keys() == []
    g.resume()
    assert note.holding


def test_restart_plays_again_without_recording(clock):
    g = game([Note(2.0, 0)])
    results = iter(["restart", "done"])
    played, recorded = [], []
    entries = iter([object()])
    g.song_select = lambda: next(entries)
    g.open_song = lambda entry: g.song
    g.play = lambda song: played.append(song) or next(results)
    g.record_run = recorded.append
    g.persist = lambda: None
    g.open_results = lambda: None
    g.menu = lambda draw, key, *a: "back"
    with pytest.raises(StopIteration):
        g.run()
    assert len(played) == 2 and recorded == ["done"]


@pytest.mark.parametrize("size", [(80, 24), (40, 16), (120, 40)])
def test_pause_menu_and_count_in_draw_at_every_size(clock, size):
    g, _ = sustain_game(clock)
    release(g, "a", 2.5)
    c = Canvas(*size)
    g.draw_play(c, 2.0)
    g.draw_pause(c, 2.0)
    rows = screen(c)
    assert any("PAUSED" in r and "0:02" in r for r in rows)
    assert any("Esc resume" in r for r in rows)
    clock[0] = 2.1
    press(g, "enter", 2.1)
    c = Canvas(*size)
    g.draw_play(c, 2.0)
    g.draw_pause(c, 2.1)
    rows = screen(c)
    assert any("Hold A" in r for r in rows) and not any("PAUSED" in r for r in rows)
    assert any("Esc pause" in r for r in rows) or size[0] < 60


def test_paused_audio_is_silent_and_stands_still():
    p = Player(np.ones((44100, 2), np.float32) * 0.5, None, 44100, lead_in=0.0, null_backend=True)
    try:
        gen = p._generator()
        next(gen)
        assert any(np.frombuffer(gen.send(480), np.float32))
        pos, calls = p.pos, p.clock._callbacks
        p.pause()
        for _ in range(10):
            assert not any(np.frombuffer(gen.send(480), np.float32))
        assert (p.pos, p.clock._callbacks) == (pos, calls)
        p.resume()
        assert any(np.frombuffer(gen.send(480), np.float32)) and p.pos == pos + 480
    finally:
        p.close()


def test_the_clock_picks_up_where_it_stopped_after_a_pause():
    sr, frames = 48000, 480
    c = SongClock(sr, latency=0.0)
    t, pos = 0.0, 0
    for _ in range(20):
        c.on_callback(t, pos, frames)
        t, pos = t + frames / sr, pos + frames
    stopped = c.song_time(t)
    assert c.song_time(t + 0.05) == pytest.approx(pos / sr)  # frozen at the end of the stream
    c.resync()
    t += 0.05  # resumed after a pause shorter than a stall would need to be noticed
    assert c.song_time(t + 5) == pytest.approx(pos / sr)  # still frozen until audio flows again
    c.on_callback(t, pos, frames)
    assert c.song_time(t) == pytest.approx(pos / sr) and c.song_time(t) >= stopped
    assert c.song_time(t + 0.005) == pytest.approx(pos / sr + 0.005)


def test_ctrl_c_still_quits_while_paused(clock):
    g = game([Note(2.0, 0)])
    press(g, "escape", 1.0)
    with pytest.raises(Quit):
        press(g, "ctrl+c", 1.1)
