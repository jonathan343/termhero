"""The results screen's celebration: count-up, badges stamping in, fireworks and a fanfare."""

from __future__ import annotations

import re

import numpy as np
import pytest
from test_bests import finished_game, screen

import termhero.game as game_module
from termhero.bests import Best
from termhero.game import ACCENT, INK, TEXT
from termhero.render import LOWER, Canvas
from termhero.synth import SR, celebration, fanfare


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(game_module.time, "perf_counter", lambda: now[0])
    return now


class FakePlayer:
    made: list[FakePlayer] = []
    fail = False

    def __init__(self, backing, lead, sample_rate, lead_in=2.5, null_backend=False):
        if FakePlayer.fail:
            raise game_module.NoAudioDevice("failed to init device")
        self.backing, self.sr, self.lead_in, self.null = backing, sample_rate, lead_in, null_backend
        self.started = self.closed = False
        FakePlayer.made.append(self)

    def start(self):
        self.started = True

    def close(self):
        self.closed = True


@pytest.fixture
def players(monkeypatch):
    FakePlayer.made, FakePlayer.fail = [], False
    monkeypatch.setattr(game_module, "Player", FakePlayer)
    return FakePlayer


def beat_a_best(previous=600):
    g = finished_game()  # 1,234 points, a flawless run
    g.bests.record("chart", "guitar", "expert", Best(previous, 90.0, 20))
    g.record_run("done")
    return g


def draw(g, w=80, h=24):
    c = Canvas(w, h)
    g.draw_results(c)
    return c, screen(c)


def test_the_score_counts_up_and_new_best_stamps_in_as_it_passes_the_old_best(clock, players):
    g = beat_a_best(previous=600)
    g.open_results()
    stamp = g.stamp_at("NEW BEST")
    assert 0 < stamp < g.COUNT_UP
    assert g.counted_score(stamp) == pytest.approx(600, abs=1)  # the moment the count passes 600
    clock[0] = 100.0 + stamp - 0.05
    _, rows = draw(g)
    assert not any("NEW BEST" in r for r in rows)
    clock[0] = 100.0 + stamp + 0.01
    c, rows = draw(g)
    y = next(i for i, r in enumerate(rows) if "NEW BEST" in r)
    x = rows[y].index("NEW BEST")
    assert (c.fg[y][x], c.bg[y][x]) == (ACCENT, TEXT)  # flashing
    assert not any("FLAWLESS" in r or "+634" in r for r in rows)  # those land with the count
    clock[0] = 100.0 + g.COUNT_UP + g.FLASH + 0.01
    c, rows = draw(g)
    assert (c.fg[y][x], c.bg[y][x]) == (INK, ACCENT)
    assert any("FLAWLESS" in r and "+634" in r for r in rows)


def test_a_run_that_was_not_saved_is_shown_at_once(clock, players):
    g = finished_game()
    g.record_run("quit")
    g.open_results()
    _, rows = draw(g, 40, 16)
    assert any("Score   1,234" in r for r in rows)
    assert not players.made


@pytest.mark.parametrize("size", [(80, 24), (40, 16)])
def test_fireworks_only_fill_empty_cells(clock, players, size):
    g = beat_a_best()
    g.open_results()
    started, g.results_at = g.results_at, None
    _, plain = draw(g, *size)  # the still screen
    g.results_at = started
    clock[0] = 100.0 + g.COUNT_UP + 0.4
    _, rows = draw(g, *size)
    sparks = 0
    for before, after in zip(plain, rows, strict=True):
        for a, b in zip(before, after, strict=True):
            if a != b and b in "*+·":
                assert a == " "
                sparks += 1
            elif a != b:  # the masthead's spectrum dances
                assert {a, b} <= set(" " + LOWER)
    assert sparks > 20


def test_new_bests_first_runs_and_first_full_combos_are_celebrated(clock, players):
    g = finished_game(misses=3)
    g.record_run("done")  # a first clear: the screen says NEW BEST, so it celebrates
    assert g.celebrating
    g.open_results()
    assert len(players.made) == 1
    g.record_run("done")  # the same again: no new best
    assert not g.celebrating
    g = finished_game()
    g.record_run("done")  # a first full combo
    assert g.celebrating
    assert beat_a_best().celebrating
    g = finished_game(misses=3)
    g.stats.micro_score = 0
    g.record_run("done")  # a first run that scored nothing: nothing to celebrate
    assert not g.celebrating


def test_a_first_run_stamps_new_best_as_the_count_lands(clock, players):
    g = finished_game(misses=3)
    g.record_run("done")
    g.open_results()
    assert g.stamp_at("NEW BEST") == g.COUNT_UP
    g.results_at = None  # the still screen, without sparks
    text = "\n".join(draw(g)[1])
    assert "NEW BEST" in text and not re.search(r"\+\d", text)  # no gain over nothing


def test_the_fanfare_lands_with_the_count_and_stops_with_the_results(clock, players):
    g = beat_a_best()
    g.null_audio = True
    g.open_results()
    (p,) = players.made
    assert p.started and p.lead_in == g.COUNT_UP and p.null and p.sr == SR
    g.stop_fanfare()
    assert p.closed and g.fanfare is None


def test_no_sound_device_means_a_silent_celebration(clock, players):
    players.fail = True
    g = beat_a_best()
    g.open_results()  # no exception, no message
    assert g.fanfare is None and g.message is None


def test_the_sound_is_a_fanfare_per_volley_and_a_pop_for_every_burst():
    g = game_module.Game
    audio = g.celebration_sound()
    assert audio.shape[1] == 2 and audio.dtype == np.float32
    assert 0.05 < abs(audio).max() <= 0.5
    assert len(fanfare()) == pytest.approx(g.VOLLEY_GAP * SR, abs=1)  # back to back, one per volley
    for v in range(g.FANFARES):  # the opening run plays again with each volley
        start = int(v * g.VOLLEY_GAP * SR)
        assert abs(audio[start : start + int(0.07 * SR)]).max() > 0.1
    fanfares = tuple(v * g.VOLLEY_GAP for v in range(g.FANFARES))
    pops = [v * g.VOLLEY_GAP + d for v in range(g.VOLLEYS) for d, _, _ in g.BURSTS]
    plain = celebration(fanfares, ())
    for t in pops:  # every burst adds its pop
        a, b = int(t * SR), int((t + 0.1) * SR)
        assert abs(audio[a:b, 0] - plain[a:b, 0]).max() > 0.01
    assert abs(audio[-int(0.05 * SR) :]).max() < 0.01  # and it ends faded out, not cut off


def test_after_the_fireworks_the_badges_shine_and_sparks_twinkle_while_the_results_are_up(clock, players):
    g = beat_a_best()
    g.open_results()
    started, g.results_at = g.results_at, None
    plain_canvas, plain = draw(g)
    g.results_at = started
    y = next(i for i, r in enumerate(plain) if "NEW BEST" in r)
    x = plain[y].index("NEW BEST")
    shone = twinkled = 0
    for frame in range(30 * 6):  # six seconds, a minute after the results opened
        clock[0] = 160.0 + frame / 30
        c, rows = draw(g)
        shone += any(c.bg[y][x + k] not in (ACCENT, None) for k in range(8))
        cells = zip("".join(plain), "".join(rows), strict=True)
        twinkled += any(a == " " and b in "*+·" for a, b in cells)
    assert 0 < shone < 30 * 6 / 2  # a sweep every couple of seconds, resting in between
    assert twinkled > 30 * 6 * 0.8  # nearly always a spark somewhere


def test_the_results_redraw_smoothly_only_while_the_celebration_moves(clock, players):
    g = beat_a_best()
    g.open_results()
    assert g.results_frame() == 1 / 60
    clock[0] += g.COUNT_UP + g.FIREWORKS - 0.5
    assert g.results_frame() == 1 / 60
    clock[0] += 1
    assert g.results_frame() == 1 / 30  # twinkles and a shine don't need more


def test_fireworks_go_off_in_every_volley(clock, players):
    g = beat_a_best()
    g.open_results()
    started, g.results_at = g.results_at, None
    _, plain = draw(g)
    g.results_at = started

    def sparks(t):
        clock[0] = 100.0 + g.COUNT_UP + t
        _, rows = draw(g)
        return sum(a == " " and b in "*+" for a, b in zip("".join(plain), "".join(rows), strict=True))

    gap = g.VOLLEY_GAP
    assert all(sparks(v * gap + 0.6) > 20 for v in range(g.VOLLEYS))
    assert sparks(g.FIREWORKS + 0.5) < 6  # then only twinkles
