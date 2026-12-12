from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from termhero.chart import HIT, INSTRUMENTS, MISSED, OPEN_LANE, Note, Song
from termhero.game import ACCENT, LANE_COLORS, Game
from termhero.library import SongEntry
from termhero.render import Canvas
from termhero.term import PRESS, RELEASE, REPEAT, KeyEvent


class FakePlayer:
    started = True
    lead_target = 1.0
    user_offset = 0.0
    backend = "Core Audio"
    sr = 44100
    period_ms = 10.0
    latency = 0.03
    jitter_ms = 0.03

    def song_time(self, t=None):
        return t


def make_game(notes, kitty=True):
    song = Song(
        title="t", artist="a", notes=notes, beat_lines=[], sample_rate=44100,
        backing=np.zeros((10, 2), np.float32), lead=None,
    )  # fmt: skip
    g = Game(SimpleNamespace(input=None, kitty=kitty), entries=[], demo=lambda: song, song_dirs=[])
    g.song = song
    g.beat_times = [t for t, _ in song.beat_lines]
    g.reset_play_state()
    g.player = FakePlayer()
    return g


def press(g, key, t):
    return g.handle(KeyEvent(key, PRESS, t))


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
    assert (saved[0].offset_ms, saved[0].speed, saved[0].instrument, saved[0].difficulty) == (
        42.0,
        2.0,
        "keys",
        "medium",
    )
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


def test_older_miss_is_processed_before_a_later_hit():
    # Nine-note streak, then an unplayed note at 1.000 and a hit on another lane at 1.105.
    notes = [Note(0.1 * i, 0) for i in range(9)] + [Note(1.0, 1), Note(1.1, 2)]
    g = make_game(notes)
    for i in range(9):
        press(g, "a", 0.1 * i)
    g.update(1.099)  # the frame before the miss window closes
    press(g, "d", 1.105)
    assert notes[9].state == MISSED
    assert g.stats.streak == 1  # the miss reset the streak first, then the hit counted
    assert g.player.lead_target == 1.0  # and the hit restored the lead
    assert g.stats.score == 9 * 100 + 100  # the hit scored at x1, not x2


def test_release_inside_grace_window_gets_the_completion_bonus():
    def run(release_at, update_first):
        g = make_game([Note(1.0, 0, dur=1.0)])
        press(g, "a", 1.0)
        if update_first:
            g.update(2.01)
        release(g, "a", release_at)
        g.update(2.05)
        return g.stats

    early, late = run(2.001 - 0.05, False), run(2.001, True)
    assert early.sustains_done == late.sustains_done == 1
    assert early.score == pytest.approx(late.score, abs=40 * 0.06)  # bonus in both; only held time differs


def test_sustain_scores_only_time_actually_held():
    g = make_game([Note(1.0, 0, dur=2.0)])
    g.update(0.2)  # long gap before the press, e.g. a rendering stall
    press(g, "a", 1.0)
    g.update(1.001)
    assert g.stats.score == pytest.approx(100 + 40 * 0.001)
    g.update(3.5)  # past the end: the final stretch is scored, plus the bonus
    assert g.stats.score == pytest.approx(100 + 40 * 2.0 + 50)


def test_modifier_change_mid_hold_still_releases_the_fret():
    g = make_game([Note(1.0, 0, dur=2.0)])
    press(g, "a", 1.0)
    release(g, "ctrl+a", 1.5)  # Ctrl went down while A was held
    assert 0 not in g.held
    assert g.song.notes[0].sustain_end_state == "dropped"


def test_audio_start_failure_returns_to_song_list(monkeypatch):
    import termhero.game as game_module

    closed = []

    class BrokenPlayer:
        def __init__(self, *a, **k):
            self.user_offset = 0.0

        def start(self):
            raise RuntimeError("no output device")

        def close(self):
            closed.append(True)

    monkeypatch.setattr(game_module, "Player", BrokenPlayer)
    g = make_game([Note(1.0, 0)])
    g.player = None
    assert g.play(g.song) == "error"
    assert closed == [True] and g.player is None
    assert "no output device" in g.message[0]


def test_no_sound_device_suggests_null_audio(monkeypatch):
    import miniaudio

    import termhero.audio as audio_module

    def no_device(*a, **k):
        raise miniaudio.MiniaudioError("failed to init device")

    monkeypatch.setattr(audio_module.miniaudio, "PlaybackDevice", no_device)
    g = make_game([Note(1.0, 0)])
    g.player = None
    assert g.play(g.song) == "error"
    assert g.message[0] == "Couldn't open a sound device. Try termhero --null-audio to play silently"
    c = Canvas(80, 24)
    g.draw_song_select(c)
    assert any(g.message[0] in "".join(row) for row in c.ch)  # fits the 80-column song list


def _score_with_update_at(update_at, events):
    """Run the same events with one extra frame update at `update_at` (None = no extra frame)."""
    # 8 taps, then the sustain head is hit 9 and the note at 2.005 is hit 10 (multiplier x2).
    notes = [Note(0.1 * i, 0) for i in range(8)] + [Note(1.0, 1, dur=1.0), Note(2.005, 2)]
    g = make_game(notes)
    for i in range(8):
        press(g, "a", 0.1 * i)
    for kind, key, t in events:
        if update_at is not None and t > update_at:
            g.update(update_at)
            update_at = None
        (press if kind == "press" else release)(g, key, t)
    g.update(3.0)
    return g.stats


def test_sustain_bonus_does_not_depend_on_frame_placement():
    # Sustain ends at 2.000 while held; the tenth hit (raising the multiplier) comes at 2.005.
    events = [("press", "s", 1.0), ("press", "d", 2.005), ("release", "s", 2.3)]
    a = _score_with_update_at(2.000, events)
    b = _score_with_update_at(2.010, events)
    c = _score_with_update_at(None, events)
    assert a.score == pytest.approx(b.score) == pytest.approx(c.score)
    # Sustain completed at x1 before the multiplier rose: 8*100 + 100 + 40*1.0 + 50 + 70*2 (GREAT at x2).
    assert a.score == pytest.approx(800 + 100 + 40 + 50 + 100 * 2)


def test_release_settles_overdue_misses_first():
    notes = [Note(0.1 * i, 0) for i in range(10)] + [Note(1.0, 1, dur=1.0), Note(1.85, 3)]

    def run(update_before_release):
        g = make_game(list(Note(n.time, n.lane, n.dur) for n in notes))
        for i in range(10):
            press(g, "a", 0.1 * i)
        press(g, "s", 1.0)
        if update_before_release:
            g.update(1.99)
        release(g, "s", 2.001)  # inside the grace window; the note at 1.85 was missed at 1.95
        g.update(3.0)
        return g.stats.score

    assert run(True) == pytest.approx(run(False))


def test_key_events_never_judge_earlier_than_settled_time():
    g = make_game([Note(1.0, 0), Note(2.0, 1)])
    g.update(g.song_time(1.2))  # frame at 1.2: the note at 1.0 is missed
    g.player.song_time = lambda t=None: 1.09  # clock steps back after re-syncing
    press(g, "a", 99.0)
    assert g.song.notes[0].state == MISSED  # not resurrected as a hit
    assert g.stats.ghosts == 1


def test_duration_is_cached_after_short_sustains_become_taps(monkeypatch):
    import termhero.game as game_module

    class NullPlayer:
        started = False
        user_offset = 0.0

        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("stop after setup")

        def close(self):
            pass

    monkeypatch.setattr(game_module, "Player", NullPlayer)
    g = make_game([Note(3.0, 0, dur=0.1)])  # 0.1 s "sustain" becomes a tap
    g.player = None
    g.play(g.song)
    first = g.duration
    g.play(g.song)
    assert first == g.duration == pytest.approx(4.0)
    g.song.notes[0].dur = 4e-7  # rounds to 0 microseconds: still a tap, not a sustain
    g.play(g.song)
    assert g.song.notes[0].dur == 0.0


def test_displayed_score_rounds_float_drift():
    from termhero.game import format_score

    g = make_game([Note(1.0, 0, dur=1.0)])
    press(g, "a", 1.0)
    for k in range(1, 61):
        g.update(1.0 + k / 60)
    assert format_score(g.stats.score) == "190"
    assert format_score(189.9999999999999) == "190" and format_score(12345.4) == "12,345"


def test_settings_from_the_cli_are_saved_even_if_nothing_else_changes():
    from termhero.settings import Settings

    saved = []
    g = make_game([Note(1.0, 0)])
    g.saved_settings = Settings()
    g.save_settings = saved.append
    g.user_offset, g.lookahead = 0.035, 1.2  # what --offset 35 --speed 1.2 set up
    g.last_track = ("guitar", "expert")
    g.persist()
    assert saved == [Settings(offset_ms=35.0, speed=1.2)]
    g.persist()
    assert len(saved) == 1  # unchanged since: no second save


def test_save_failure_is_kept_for_after_quitting():
    from termhero.settings import Settings

    def fail(s):
        raise PermissionError("read-only")

    g = make_game([Note(1.0, 0)])
    g.saved_settings = Settings()
    g.save_settings = fail
    g.user_offset, g.lookahead, g.last_track = 0.05, 1.6, ("guitar", "expert")
    g.persist()
    assert g.save_error and "read-only" in g.save_error


def test_offset_adjustments_stay_finite_and_in_range():
    g = make_game([Note(1.0, 0)])
    g.set_offset(5.0)
    assert g.user_offset == 1.0
    g.set_offset(float("nan"))
    assert g.user_offset == 1.0


def test_autoplay_settles_sustain_ends_before_later_hits():
    def run(update_times):
        notes = [Note(0.1 * i, 0) for i in range(8)] + [Note(1.0, 1, dur=1.0), Note(2.005, 2)]
        g = make_game(notes)
        g.autoplay = True
        for t in [0.1 * i for i in range(8)] + [1.0, *update_times, 3.0]:
            g.update(t)
        return g.stats.score

    assert run([2.000, 2.005]) == pytest.approx(run([2.005])) == pytest.approx(800 + 100 + 40 + 50 + 200)


def test_sustain_is_cut_at_the_next_note_in_its_lane(monkeypatch):
    import termhero.game as game_module

    class NullPlayer:
        started = False
        user_offset = 0.0

        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("stop after setup")

        def close(self):
            pass

    monkeypatch.setattr(game_module, "Player", NullPlayer)
    notes = [Note(1.0, 0, dur=5.0), Note(1.0, 1, dur=5.0), Note(1.1, 1, dur=1.0), Note(2.0, 0)]
    g = make_game(notes)
    g.player = None
    g.play(g.song)
    # Lane 0 cut to 1 s; lane 1's first cut to 0.1 s, which is then a tap.
    assert [round(n.dur, 9) for n in g.song.notes] == [1.0, 0.0, 1.0, 0.0]


def test_score_is_exact_at_half_points_regardless_of_frame_rate():
    from termhero.game import format_score

    def held(fps):
        g = make_game([Note(1.0, 0, dur=0.3125)])
        press(g, "a", 1.0)
        k = 1
        while 1.0 + k / fps < 1.3125:
            g.update(1.0 + k / fps)
            k += 1
        release(g, "a", 1.3125)
        return g.stats.score

    assert held(30) == held(60) == held(144) == 100 + 40 * 0.3125 + 50
    assert format_score(held(30)) == "163"


def test_exact_150ms_sustains_survive_float_subtraction(monkeypatch):
    import termhero.game as game_module

    class NullPlayer:
        started = False
        user_offset = 0.0

        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("stop after setup")

        def close(self):
            pass

    monkeypatch.setattr(game_module, "Player", NullPlayer)
    from termhero.formats.chartfile import parse_chart

    # 100 BPM, resolution 480: notes every 120 ticks = exactly 150 ms, each held into the next.
    text = "[Song]\n{\n Resolution = 480\n}\n[SyncTrack]\n{\n 0 = B 100000\n}\n[ExpertSingle]\n{\n"
    text += "".join(f" {120 * i} = N 0 240\n" for i in range(40)) + "}\n"
    notes = parse_chart(text).tracks[("guitar", "expert")]
    g = make_game(notes)
    g.player = None
    g.play(g.song)
    assert all(n.dur > 0 for n in g.song.notes[:-1])


def draw_play(g, width=80, height=24):
    # The per-song state play() sets up, which make_game skips.
    g.duration = g.song.duration
    g.note_times = [n.time for n in g.song.notes]
    g.max_dur = max((n.dur for n in g.song.notes), default=0)
    g.beat_times = [t for t, _ in g.song.beat_lines]
    c = Canvas(width, height)
    g.draw_play(c, 0.5)
    return ["".join(row).rstrip() for row in c.ch]


def test_default_hud_has_one_judgment_and_no_diagnostics(monkeypatch):
    monkeypatch.setattr("termhero.game.time.perf_counter", lambda: 10.0)
    g = make_game([Note(0.2, 0), Note(0.475, 1), Note(1.0, 2)])
    press(g, "s", 0.5)
    rows = draw_play(g)
    screen = "\n".join(rows)
    assert rows[0].startswith("  0:00 ") and "╸" in rows[0] and "0:02" in rows[0]
    assert "SCORE" in rows[6] and rows[6].endswith("50.0% accuracy")
    assert rows[7][41:] == "▄█  █▀█ █▀█"  # 100 in the block type
    assert rows[12][41:].split() == ["STREAK", "1", "▐" * 10, "×1"]
    assert rows[17].index("◆") > rows[17].index("┼")
    assert rows[22].split() == ["PERFECT", "25", "ms", "late", "I", "details", "Esc", "pause"]
    assert screen.count("PERFECT") == 1
    for label in (
        "SYSTEM",
        "FPS",
        "Kitty",
        "Audio",
        "Clock",
        "Mean",
        "SD",
        "Offset",
        "Speed",
        "Notes",
        "Best streak",
        "GREAT",
        "MISS",
        "GHOST",
        "Ctrl+C",
    ):
        assert label not in screen


def test_details_fit_an_80x24_terminal_and_only_toggle_on_press():
    g = make_game([Note(1.0, 0)])
    g.user_offset = -1.0  # the widest offset
    g.stats.recent_errors.extend([0.01, 0.03])
    g.stats.ghosts = 4
    before = draw_play(g)
    press(g, "i", 1.0)
    g.handle(KeyEvent("i", REPEAT, 1.1))
    release(g, "i", 1.2)
    rows = draw_play(g)
    assert [r[:38].rstrip() for r in rows] == [r[:38].rstrip() for r in before]
    assert rows[9][41:].split() == ["STAR", "POWER", "··········"]
    assert rows[10][41:].split()[:2] == ["Notes", "0/1"]
    assert rows[11][41:].split() == ["PERFECT", "GREAT", "OK", "MISS", "GHOST"]
    assert rows[12][41:].split() == ["0", "0", "0", "0", "4"]
    assert rows[15][41:] == "Mean +20.0 ms  SD 10.0 ms         n=2"
    assert rows[16][41:] == "Offset -1000 ms   - = adjust   C auto"
    assert rows[17][41:].startswith("Speed  1.6 s on screen")
    assert "SYSTEM" in rows[19] and "FPS" in rows[19]
    assert rows[20].endswith("Kitty · press + release")
    assert rows[21][41:] == "Audio   Core Audio · 44.1 kHz · 10 ms"
    assert rows[22][41:] == "Clock  ≈30 ms latency  0.03 ms jitter"
    assert rows[23].endswith("I hide details")
    press(g, "i", 1.3)
    assert draw_play(g) == before
    assert g.stats.ghosts == 4 and g.first_pending == 0 and not g.held


@pytest.mark.parametrize(("width", "height"), [(40, 16), (78, 20), (80, 24), (200, 50)])
def test_adjustments_are_temporary_and_do_not_cover_judgment(monkeypatch, width, height):
    now = 100.0
    monkeypatch.setattr("termhero.game.time.perf_counter", lambda: now)
    g = make_game([Note(0.52, 0)])
    press(g, "a", 0.5)

    def screen():
        return "\n".join(draw_play(g, width, height))

    press(g, "-", 0.6)
    assert "Offset -5 ms" in screen() and "PERFECT  20 ms early" in screen()
    press(g, "c", 0.7)
    assert "Need 5 hits" in screen() and g.user_offset == -0.005
    g.stats.recent_errors.extend([-0.02] * 4)
    press(g, "c", 0.8)
    assert "Offset -25 ms" in screen() and not g.stats.recent_errors
    now += 3
    assert "Offset" not in screen() and "PERFECT" not in screen()
    for key, speed in [("up", "1.5"), ("down", "1.6"), ("]", "1.7"), ("[", "1.6")]:
        press(g, key, 1.0)
        assert f"Speed  {speed} s on screen" in screen()
    now += 3
    assert "Speed" not in screen()


def test_compact_hud_and_details_keep_the_entire_highway():
    g = make_game([Note(0.8, OPEN_LANE, dur=0.4)], kitty=False)
    g.song.title = "War of Freedom"
    g.stats.recent_errors.extend([-0.020, -0.040])
    g.user_offset = -1
    rows = draw_play(g, 40, 16)
    assert rows[0].startswith("  War of Freedom ") and "╸" in rows[0]
    assert rows[14].split() == ["SCORE", "0", "100.0%", "I", "details"]
    press(g, "i", 1.0)
    details = draw_play(g, 40, 16)
    assert details[1:13] == rows[1:13]
    assert details[0].strip() == "Core Audio  44.1 kHz  10 ms   0 FPS"
    assert details[13].strip() == "Legacy  ≈30 ms latency  0.03 ms jitter"
    assert details[14].strip() == "Mean -30  SD 10 ms  n=2   Ghost 0"
    assert details[15].strip() == "Offset -1000 ms  Speed 1.6 s  I hide"
    press(g, "i", 1.2)
    assert draw_play(g, 40, 16) == rows


def test_wide_lanes_keep_sustain_and_key_centred():
    g = make_game([Note(1.0, 2, dur=1.0)])
    rows = draw_play(g, 200, 50)
    assert rows[45].split("»")[1].split("«")[0] == "┼".join(["━" * 12] * 5)
    assert rows[46].split() == list("ASDFG")
    assert rows[20].index("██") == rows[46].index("D")
    assert "100.0% accuracy" in rows[12]


def test_hud_marks_values_cut_off_at_the_edge():
    g = make_game([Note(1.0, 0)])
    g.player = None
    g.song.title = "A Song With A Title Far Too Long For The HUD"
    rows = draw_play(g)
    assert rows[0][41:] == "▂▅█▃▆  A Song With A Title Far Too L…"
    assert len(rows[0]) == 78


@pytest.mark.parametrize(("width", "height"), [(80, 24), (40, 16)])
def test_picker_shows_all_instruments_and_open_note_hint(width, height):
    g = make_game([])
    notes = {(inst, "expert"): [Note(1.0, OPEN_LANE)] for inst in INSTRUMENTS}
    prepared = SimpleNamespace(
        entry=SongEntry(None, "folder", "Track"),
        tracks={key: len(track) for key, track in notes.items()},
        chart=SimpleNamespace(tracks=notes),
        length=lambda instrument, difficulty: 174.9,
    )
    c = Canvas(width, height)
    g.menu = lambda draw, on_key: draw(c)
    g.track_select(prepared)
    rows = ["".join(row) for row in c.ch]
    for label, *_ in INSTRUMENTS.values():
        assert any(row.strip().startswith(label) and row.split()[-4:] == ["1", "─", "─", "─"] for row in rows)
    assert any("1 open note on Space" in row for row in rows)
    assert any("1 note   ·   2:54" in row for row in rows)
    assert any("Enter play" in row and "Esc back" in row for row in rows)


def test_search_keeps_cursor_and_count_visible_on_long_queries():
    g = make_game([])
    g.entries = [SongEntry(None, "demo", "Test")]
    g.searching = True
    g.query = "long" * 30
    c = Canvas(40, 16)
    g.draw_song_select(c)
    rows = ["".join(row) for row in c.ch]
    assert any("long▏" in row and row.endswith("0 of 1 songs ") for row in rows)
    assert any("No matching songs" in row for row in rows)
    assert "Esc clear" in rows[-1]


def test_minimum_highway_keeps_key_feedback_and_multiplier():
    g = make_game([Note(1.0, 0)])
    g.player = None
    draw_play(g)
    g.held.add(0)
    g.stats.streak = 12
    c = Canvas(40, 16)
    g.draw_play(c, 0.5)
    assert "".join(c.ch[12]).split() == list("ASDFG")
    assert c.bg[12][c.ch[12].index("A")] == LANE_COLORS[0]
    assert "".join(c.ch[15]).split() == ["STREAK", "12", "✶····", "▐" * 10, "×2"]
    assert c.fg[15].count(ACCENT) == 2


@pytest.mark.parametrize(("width", "height"), [(40, 16), (80, 24)])
def test_results_show_full_song_timing_and_offset_advice(width, height):
    g = make_game([Note(float(i), 0) for i in range(5)])
    for i in range(5):
        press(g, "a", i + 0.025)
    press(g, "g", 5.0)
    g.stats.recent_errors.clear()  # results still use the whole song
    c = Canvas(width, height)
    g.draw_results(c)
    rows = ["".join(row).strip() for row in c.ch]
    counts = next(i for i, row in enumerate(rows) if row.startswith("PERFECT"))
    assert rows[counts].split() == ["PERFECT", "GREAT", "OK", "MISS", "GHOST"]
    assert rows[counts + 1].split() == ["5", "0", "0", "0", "1"]
    assert "Mean +25.0 ms  SD 0.0 ms  5 hits" in rows
    assert "You hit late. Press = to raise offset" in rows
    assert "Offset +0 ms" in rows
    assert not any("Sustains" in row for row in rows)
