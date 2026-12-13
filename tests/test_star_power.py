from __future__ import annotations

import helpers
import pytest
from test_formats import _midi, _note
from test_game import draw_play, make_game, press, release

from termhero.chart import GENERATED_FIRST, GENERATED_NOTES, GENERATED_SPACING, Note, generate_star_phrases
from termhero.formats.chartfile import parse_chart
from termhero.formats.midifile import parse_midi
from termhero.game import ACCENT, STAR, TEXT, Stats, mix
from termhero.library import load, prepare, scan
from termhero.render import Canvas

# make_game songs have no beat lines, so star power drains at 0.5 s per beat (120 BPM):
# a full meter lasts 32 beats = 16 s, half a meter 8 s.

# -- charts -----------------------------------------------------------------------


def _phrases(parsed, diff="expert"):
    return [n.phrase for n in parsed.tracks[("guitar", diff)]]


def test_midi_star_power_phrases_cover_every_difficulty():
    events = (
        _note(400, 700, 116)  # [400, 1100)
        + _note(480, 60, 96)
        + _note(960, 60, 97)
        + _note(1440, 60, 98)  # between phrases
        + _note(2000, 480, 116)
        + _note(2100, 60, 99)
        + _note(480, 60, 84)  # Hard
    )
    parsed = parse_midi(_midi(sorted(events, key=lambda e: e[0])))
    assert _phrases(parsed) == [0, 0, -1, 1]
    assert _phrases(parsed, "hard") == [0]


def test_midi_note_103_is_star_power_only_without_116():
    old = _note(400, 200, 103) + _note(480, 60, 96) + _note(960, 60, 96)
    assert _phrases(parse_midi(_midi(sorted(old, key=lambda e: e[0])))) == [0, -1]
    # With 116 present, 103 (a solo marker in Rock Band charts) is ignored.
    both = old + _note(900, 200, 116)
    assert _phrases(parse_midi(_midi(sorted(both, key=lambda e: e[0])))) == [-1, 0]


def test_chart_star_power_is_per_difficulty():
    text = (
        "[Song]\n{\n Resolution = 192\n}\n[SyncTrack]\n{\n 0 = B 120000\n}\n"
        "[ExpertSingle]\n{\n 192 = N 0 0\n 192 = S 2 384\n 384 = N 1 0\n 576 = N 2 0\n 576 = S 64 50\n}\n"
        "[HardSingle]\n{\n 192 = N 0 0\n}\n"
    )
    parsed = parse_chart(text)
    assert _phrases(parsed) == [0, 0, -1]  # a phrase ends before its end tick; S 64 isn't star power
    assert _phrases(parsed, "hard") == [-1]


def test_loaded_songs_keep_their_phrases(tmp_path):
    d = helpers.write_folder(tmp_path / "song", helpers.song(), stems="wav")
    chart = (d / "notes.chart").read_text()
    (d / "notes.chart").write_text(chart.replace("[ExpertSingle]\n{\n", "[ExpertSingle]\n{\n  0 = S 2 3000\n"))
    (entry,), _ = scan([d])
    song = load(prepare(entry), "guitar", "expert")
    marked = [n for n in song.notes if n.phrase == 0]
    assert marked and all(n.time < 3000 / 192 * 60 / helpers.BPM for n in marked)
    assert any(n.phrase == -1 for n in song.notes)


def test_generated_phrases_are_single_bars_spread_through_the_song():
    s = helpers.song()
    bars = [t for t, is_bar in s.beat_lines if is_bar]
    bar_len = bars[1] - bars[0]
    count = generate_star_phrases(s.notes, bars)
    assert count >= 3
    again = helpers.song()
    generate_star_phrases(again.notes, bars)
    assert [n.phrase for n in again.notes] == [n.phrase for n in s.notes]  # deterministic

    groups = [[n.time for n in s.notes if n.phrase == k] for k in range(count)]
    assert groups[0][0] >= s.notes[0].time + GENERATED_FIRST
    for g in groups:
        assert GENERATED_NOTES[0] <= len(g) <= GENERATED_NOTES[1]
        assert g[-1] - g[0] < bar_len
    for a, b in zip(groups, groups[1:], strict=False):
        assert b[0] - a[0] > GENERATED_SPACING - bar_len


def test_generation_without_a_tempo_map_uses_two_second_windows():
    notes = [Note(0.25 * i, i % 5) for i in range(200)]  # 50 s of eighth notes
    assert generate_star_phrases(notes, []) >= 2


def test_play_generates_phrases_only_for_tracks_without_any():
    plain = [Note(0.25 * i, i % 5) for i in range(200)]
    assert make_game(plain).stats.phrases_total >= 2
    charted = [Note(0.25 * i, i % 5, phrase=0 if i < 4 else -1) for i in range(200)]
    g = make_game(charted)
    assert g.stats.phrases_total == 1
    assert sum(n.phrase >= 0 for n in charted) == 4


# -- rules ------------------------------------------------------------------------


def test_completing_a_phrase_charges_a_quarter_and_a_miss_breaks_it():
    notes = [Note(1.0, 0, phrase=0), Note(1.5, 1, phrase=0), Note(3.0, 2, phrase=1), Note(3.5, 3, phrase=1)]
    g = make_game(notes)
    press(g, "a", 1.0)
    assert g.stats.star_meter == 0
    press(g, "s", 1.5)
    assert g.stats.star_meter == 0.25 and g.stats.phrases_done == 1
    press(g, "d", 3.0)
    g.update(3.7)  # the last note of phrase 1 was never played
    assert g.stats.star_meter == 0.25 and g.phrase_broken == {1}
    assert (g.stats.phrases_done, g.stats.phrases_total) == (1, 2)


def test_meter_caps_at_full():
    notes = [Note(1.0 + i, 0, phrase=i) for i in range(6)]
    g = make_game(notes)
    for i in range(6):
        press(g, "a", 1.0 + i)
    assert g.stats.star_meter == 1.0 and g.stats.phrases_done == 6


@pytest.mark.parametrize("kitty", [True, False])
def test_enter_activates_from_half_a_meter_and_drains_per_beat(kitty):
    g = make_game([Note(30.0, 0, phrase=0)], kitty=kitty)
    g.stats.star_meter = 0.25
    press(g, "enter", 1.0)
    assert not g.stats.star_active
    g.stats.star_meter = 0.5
    press(g, "enter", 2.0)
    assert g.stats.star_active and g.stats.activations == 1
    assert g.star_meter(2.0) == pytest.approx(0.5)
    assert g.star_meter(6.0) == pytest.approx(0.25)  # 8 beats later
    press(g, "enter", 3.0)  # pressing again changes nothing
    assert g.stats.activations == 1
    g.update(9.99)
    assert g.stats.star_active
    g.update(10.01)  # 16 beats after activation
    assert not g.stats.star_active and g.star_meter(10.01) == 0


def test_drain_follows_the_tempo_map():
    g = make_game([Note(30.0, 0, phrase=0)])
    # Beats every 0.5 s for 4 s, then every 0.25 s (the tempo doubles).
    g.quarters = [0.5 * i for i in range(9)] + [4.0 + 0.25 * i for i in range(1, 200)]
    g.stats.star_meter = 0.5
    press(g, "enter", 2.0)  # beat 4; runs out at beat 20 = 4 s + 12 beats * 0.25 s
    g.update(6.99)
    assert g.stats.star_active
    g.update(7.01)
    assert not g.stats.star_active


def test_drain_counts_quarter_notes_in_any_time_signature():
    text = (
        "[Song]\n{\n Resolution = 192\n}\n[SyncTrack]\n{\n 0 = TS 6 3\n 0 = B 120000\n}\n"
        "[ExpertSingle]\n{\n 0 = N 0 0\n 76800 = N 0 0\n}\n"
    )
    chart = parse_chart(text)
    quarters = chart.tempo.quarter_times(chart.end_tick)
    assert quarters[:3] == [0.0, 0.5, 1.0]  # 6/8 beat lines fall every eighth; quarters don't
    g = make_game([Note(300.0, 0, phrase=0)])
    g.quarters = quarters
    g.stats.star_meter = 0.5
    press(g, "enter", 2.0)
    g.update(9.99)
    assert g.stats.star_active  # 16 quarters at 120 BPM = 8 s
    g.update(10.01)
    assert not g.stats.star_active


def test_phrases_extend_active_star_power_up_to_a_full_meter():
    notes = [Note(3.0 + i, 0, phrase=i) for i in range(4)]
    g = make_game(notes)
    g.stats.star_meter = 0.5
    press(g, "enter", 2.0)  # beat 4, runs to beat 20
    press(g, "a", 3.0)  # +8 beats: runs to beat 28
    assert g.star_meter(3.0) == pytest.approx((28 - 6) / 32)
    for t in (4.0, 5.0, 6.0):
        press(g, "a", t)
    assert g.star_meter(6.0) == pytest.approx(1.0)  # capped: 32 beats from now
    assert g.stats.star_meter == 0  # the stored meter is only used while inactive


def test_star_power_doubles_every_multiplier():
    s = Stats()
    s.star_active = True
    assert s.multiplier == 2
    s.streak = 35
    assert s.multiplier == 8 and s.base_multiplier == 4
    s.star_active = False
    assert s.multiplier == 4

    g = make_game([Note(1.0, 0), Note(30.0, 1, phrase=0)])
    g.stats.streak = 30
    g.stats.star_meter = 0.5
    press(g, "enter", 0.5)
    press(g, "a", 1.0)
    assert g.stats.score == 800  # PERFECT 100 x 8


def test_held_sustain_scores_double_only_until_star_power_runs_out():
    g = make_game([Note(1.0, 0, dur=4.0), Note(30.0, 1, phrase=0)])
    g.stats.star_meter = 0.5
    press(g, "enter", -5.0)  # 16 beats: runs out at 3.0 s, mid-sustain
    press(g, "a", 1.0)  # 100 x 2
    g.update(2.0)
    g.update(4.0)
    release(g, "a", 5.0)
    # Held 1-3 s at 40/s x 2, 3-5 s at 40/s x 1, then 50 for finishing.
    assert g.stats.score == pytest.approx(200 + 160 + 80 + 50)
    assert not g.stats.star_active


def test_autoplay_spends_a_charged_meter_when_notes_are_coming():
    notes = [Note(1.0 + 0.25 * i, i % 5, phrase=i // 4) for i in range(8)]
    notes += [Note(3.0 + 0.25 * i, i % 5) for i in range(8)]
    g = make_game(notes)
    g.autoplay = True
    g.update(2.8)
    assert g.stats.star_active and g.stats.activations == 1


# -- drawing ----------------------------------------------------------------------


def _screen(g, w, h, now=0.5):
    g.duration = g.song.duration
    g.note_times = [n.time for n in g.song.notes]
    g.max_dur = max((n.dur for n in g.song.notes), default=0)
    c = Canvas(w, h)
    g.draw_play(c, now)
    return c


def test_hud_shows_the_meter_and_when_to_press_enter():
    g = make_game([Note(1.0, 0, phrase=0), Note(30.0, 1, phrase=1)])
    rows = draw_play(g)
    assert rows[14][41:].split() == ["STAR", "POWER", "··········"]
    g.stats.star_meter = 0.5
    rows = draw_play(g)
    assert rows[14][41:].split() == ["STAR", "POWER", "█████·····", "ENTER"]
    press(g, "enter", 0.5)
    c = _screen(g, 80, 24)
    rows = ["".join(r).rstrip() for r in c.ch]
    assert "ENTER" not in rows[14] and rows[12].endswith("×2")  # streak 0: x1, doubled
    x = rows[12].index("×2")
    assert c.bg[12][x] == STAR


def test_star_gems_and_active_highway_are_coloured():
    g = make_game([Note(1.0, 0, phrase=0), Note(1.0, 1)])
    c = _screen(g, 80, 24)
    cells = [(c.ch[y][x], c.fg[y][x]) for y in range(1, 19) for x in range(1, 37)]
    assert any(fg == mix(STAR, TEXT, 0.45) for _, fg in cells)  # lane 0 gem has an electric face
    rail = "".join(c.ch[5]).index("│")  # the highway's left edge
    assert STAR not in {c.fg[y][rail] for y in range(2, 18)}
    g.stats.star_meter = 0.5
    press(g, "enter", 0.5)
    c = _screen(g, 80, 24)
    assert {c.fg[y][rail] for y in range(2, 18)} == {STAR}  # the outer rail lights up


def test_compact_layout_shows_the_meter_and_cue():
    g = make_game([Note(1.0, 0, phrase=0), Note(30.0, 1, phrase=1)])
    g.stats.star_meter = 0.25
    c = _screen(g, 40, 16)
    rows = ["".join(r).rstrip() for r in c.ch]
    assert rows[15].split()[:3] == ["STREAK", "0", "✶█···"]
    assert "I details" in rows[14]
    g.stats.star_meter = 0.5
    rows = ["".join(r).rstrip() for r in _screen(g, 40, 16).ch]
    assert rows[15].split()[2] == "✶██··" and "ENTER ✶" in rows[14]
    press(g, "enter", 0.5)
    c = _screen(g, 40, 16)
    badge = "".join(c.ch[15]).index("×2")
    assert c.bg[15][badge] == STAR and c.bg[15][badge] != ACCENT


@pytest.mark.parametrize(("width", "height"), [(40, 16), (80, 24)])
def test_results_report_star_power(width, height):
    g = make_game([Note(1.0, 0, phrase=0), Note(2.0, 0, phrase=1), Note(3.0, 0, phrase=2)])
    press(g, "a", 1.0)
    press(g, "a", 2.0)
    press(g, "enter", 2.5)
    g.update(3.2)
    c = Canvas(width, height)
    g.draw_results(c)
    screen = "\n".join("".join(r) for r in c.ch)
    assert "Star power   2 of 3 phrases   used 1×" in screen


def _rows(g, w=80, h=24):
    return ["".join(r) for r in _screen(g, w, h).ch]


@pytest.fixture
def perf(monkeypatch):
    import termhero.game as game_module

    now = [50.0]
    monkeypatch.setattr(game_module.time, "perf_counter", lambda: now[0])
    return now


def test_the_highway_says_which_key_once_star_power_is_ready(perf):
    notes = [Note(1.0 + i, 0, phrase=i) for i in range(3)] + [Note(30.0, 1)]
    g = make_game(notes)
    press(g, "a", 1.0)  # a quarter: not ready yet
    assert not any("STAR POWER" in r[:38] for r in _rows(g))
    press(g, "a", 2.0)  # half: ready
    rows = _rows(g)
    assert "ENTER · STAR POWER" in rows[4][:38]  # over the highway, where the eyes are
    perf[0] += 1.0
    assert "ENTER · STAR POWER" in _rows(g)[4]
    perf[0] += 1.1
    assert "ENTER · STAR POWER" not in _rows(g)[4]  # gone after two seconds
    press(g, "a", 3.0)  # another phrase while still unspent: a reminder
    assert "ENTER · STAR POWER" in _rows(g)[4]
    press(g, "enter", 3.1)
    assert "ENTER · STAR POWER" not in _rows(g)[4]  # spent


def test_no_star_power_cue_in_autoplay_or_while_paused(perf):
    notes = [Note(1.0 + i, 0, phrase=i) for i in range(2)] + [Note(30.0, 1)]
    g = make_game(notes)
    g.autoplay = True
    g.complete_phrase(1.0)
    g.complete_phrase(2.0)
    assert g.star_cue < 0
    g.autoplay = False
    g.stats.star_meter = 0.25
    g.complete_phrase(2.5)
    g.paused_at = 2.5
    assert "ENTER · STAR POWER" not in _rows(g)[4]


def test_the_compact_layout_shows_the_cue_too(perf):
    g = make_game([Note(30.0, 1)])
    g.stats.star_meter = 0.25
    g.complete_phrase(1.0)
    row = _rows(g, 40, 16)[4]
    assert "ENTER · STAR POWER" in row[1:39]  # inside the highway
