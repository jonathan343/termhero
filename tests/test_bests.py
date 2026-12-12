"""Personal bests: what counts, how songs are identified, storage, and where bests are shown."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import helpers
import pytest
from test_game import make_game

from termhero.bests import Best, Bests, bests_path, chart_id
from termhero.chart import Note
from termhero.game import ACCENT, LILAC, MICRO, PINK
from termhero.library import SongEntry, bundled_songs, prepare
from termhero.render import Canvas
from termhero.synth import demo_song

RUN = Best(300_000, 97.5, 200)


def screen(c: Canvas) -> list[str]:
    return ["".join(row) for row in c.ch]


# -- what counts as a best ------------------------------------------------------------


def test_first_run_is_the_best():
    b = Bests()
    o = b.record("c", "guitar", "expert", RUN)
    assert o.first_play and o.previous is None and o.best == RUN
    assert not (o.new_score or o.new_accuracy or o.new_streak or o.first_full_combo)


def test_score_is_the_headline_and_each_stat_is_its_own_best():
    b = Bests()
    b.record("c", "guitar", "expert", RUN)
    o = b.record("c", "guitar", "expert", Best(280_000, 98.0, 150))  # lower score, better accuracy
    assert not o.new_score and o.new_accuracy and not o.new_streak
    assert o.best == Best(300_000, 98.0, 200, plays=2)
    o = b.record("c", "guitar", "expert", Best(300_000, 98.0, 200))  # a tie isn't a new best
    assert not (o.new_score or o.new_accuracy or o.new_streak)
    assert b.get("c", "guitar", "expert").plays == 3


def test_a_full_combo_stays():
    b = Bests()
    assert b.record("c", "guitar", "expert", Best(1, 100.0, 10, full_combo=True)).first_full_combo
    o = b.record("c", "guitar", "expert", Best(2, 90.0, 5))
    assert not o.first_full_combo and o.best.full_combo


def test_bests_are_per_instrument_and_difficulty():
    b = Bests()
    b.record("c", "guitar", "expert", RUN)
    assert b.get("c", "guitar", "hard") is None and b.get("c", "bass", "expert") is None


def finished_game(misses=0, ghost_break=False):
    g = make_game([Note(1.0, 0), Note(2.0, 1)])
    g.song.chart_id = "chart"
    s = g.stats
    s.micro_score = 1234 * MICRO
    s.counts.update(PERFECT=98, GREAT=2, OK=0, MISS=misses)
    s.best_streak = 50 if ghost_break or misses else 100
    return g


def test_a_completed_run_is_recorded():
    g = finished_game()
    g.record_run("done")
    assert g.outcome.run == Best(1234, 100.0, 100, full_combo=True)
    assert g.bests.get("chart", "guitar", "expert") == g.outcome.run


def test_accuracy_and_full_combo_come_from_the_run():
    g = finished_game(misses=3)
    g.record_run("done")
    assert g.outcome.run.accuracy == 97.1 and not g.outcome.run.full_combo
    g = finished_game(ghost_break=True)  # no misses, but a ghost press broke the streak
    g.record_run("done")
    assert g.outcome.run.accuracy == 100.0 and not g.outcome.run.full_combo


@pytest.mark.parametrize(("result", "autoplay"), [("quit", False), ("done", True)])
def test_ending_early_or_autoplay_never_records(result, autoplay):
    g = finished_game()
    g.autoplay = autoplay
    g.record_run(result)
    assert g.outcome is None and not g.bests.records and not g.bests.dirty
    assert g.ended_early == (result == "quit")


def test_a_song_without_an_identity_isnt_recorded():
    g = finished_game()
    g.song.chart_id = ""
    g.record_run("done")
    assert g.outcome is None and not g.bests.records


# -- song identity --------------------------------------------------------------------


def test_folder_and_sng_copies_share_a_chart_and_edits_dont(tmp_path):
    s = helpers.song()
    folder = helpers.write_folder(tmp_path / "Song", s, stems="wav")
    (folder / "notes.chart").write_bytes(helpers.chart_text(s).encode())  # the bytes the .sng holds
    sng = helpers.write_sng_file(tmp_path / "song.sng", s)
    a = prepare(SongEntry(folder, "folder", "Song"))
    b = prepare(SongEntry(sng, "sng", "Song"))
    assert a.chart_id and a.chart_id == b.chart_id
    s.notes = s.notes[:-1]  # the chart was edited
    edited = prepare(SongEntry(helpers.write_folder(tmp_path / "Edited", s, stems="wav"), "folder", "Song"))
    assert edited.chart_id != a.chart_id


def test_line_endings_dont_change_a_chart_but_the_sustain_cutoff_does(tmp_path):
    s = helpers.song()
    unix = helpers.write_folder(tmp_path / "Unix", s, stems="wav")
    (unix / "notes.chart").write_bytes(helpers.chart_text(s).replace("\r\n", "\n").encode())
    windows = helpers.write_folder(tmp_path / "Windows", s, stems="wav")
    (windows / "notes.chart").write_bytes(helpers.chart_text(s).replace("\r\n", "\n").replace("\n", "\r\n").encode())
    assert prepare(SongEntry(unix, "folder", "S")).chart_id == prepare(SongEntry(windows, "folder", "S")).chart_id
    plain = prepare(SongEntry(helpers.write_folder(tmp_path / "Mid", s, chart="mid", stems="wav"), "folder", "S"))
    cut = helpers.write_folder(
        tmp_path / "Cut", s, chart="mid", ini_extra="sustain_cutoff_threshold = 240\n", stems="wav"
    )
    assert prepare(SongEntry(cut, "folder", "S")).chart_id != plain.chart_id


def test_moving_a_song_keeps_its_best_once_it_is_opened(tmp_path):
    b = Bests()
    old, new = SongEntry(tmp_path / "old", "folder", "Song"), SongEntry(tmp_path / "new", "folder", "Song")
    b.remember(old, "chart")
    b.record("chart", "guitar", "expert", RUN)
    assert b.for_entry(new, "guitar", "expert") is None  # the song list hasn't seen the new path yet
    b.remember(new, "chart")  # opening it reads the chart
    assert b.for_entry(new, "guitar", "expert") == RUN


def test_built_in_songs_go_by_folder_name_and_the_demo_by_its_notes():
    entry = bundled_songs()[0]
    assert Bests.song_key(entry) == f"builtin:{entry.path.name}"  # not the install path, which changes
    assert Bests.song_key(SongEntry(None, "demo", "Pentatonic Panic")) == "demo"
    assert demo_song().chart_id == demo_song().chart_id
    assert demo_song().chart_id != demo_song(seed=8).chart_id


def test_opening_a_song_remembers_its_chart():
    entry = bundled_songs()[0]
    g = make_game([])
    g.busy = lambda entry, msg, fn: fn()
    g.track_select = lambda prepared: None  # back out of the track picker
    g.open_song(entry)
    assert g.bests.songs[Bests.song_key(entry)] == prepare(entry).chart_id


# -- storage --------------------------------------------------------------------------


def test_bests_live_next_to_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("TERMHERO_HOME", str(tmp_path))
    assert bests_path() == tmp_path / "bests.json"


def test_round_trip(tmp_path):
    path = tmp_path / "bests.json"
    b = Bests(path)
    b.remember(SongEntry(tmp_path / "s", "folder", "S"), "chart")
    b.record("chart", "guitar", "expert", Best(1, 50.0, 2, full_combo=True))
    b.save()
    loaded, error = Bests.load(path)
    assert error is None and loaded.records == b.records and loaded.songs == b.songs
    assert not list(tmp_path.glob(".bests.json.*"))  # no temp files left behind


def test_nothing_is_written_until_something_changes(tmp_path):
    b = Bests(tmp_path / "bests.json")
    b.save()
    assert not (tmp_path / "bests.json").exists()


def test_a_missing_file_is_a_fresh_start(tmp_path):
    b, error = Bests.load(tmp_path / "bests.json")
    assert error is None and not b.records and b.path == tmp_path / "bests.json"


@pytest.mark.parametrize("content", [b"{not json", b"[1, 2]", b'{"bests": []}', b"\xff\xfe garbage"])
def test_a_damaged_file_is_kept_aside_not_overwritten(tmp_path, content):
    path = tmp_path / "bests.json"
    path.write_bytes(content)
    b, error = Bests.load(path)
    assert error and "kept it as bests.unreadable-" in error
    (aside,) = tmp_path.glob("bests.unreadable-*.json")
    assert aside.read_bytes() == content
    b.record("c", "guitar", "expert", RUN)
    b.save()  # a fresh file; the damaged one is still there
    assert Bests.load(path)[0].records and aside.exists()


def test_bad_entries_are_skipped_one_by_one(tmp_path):
    path = tmp_path / "bests.json"
    good = RUN.to_json()
    path.write_text(
        json.dumps(
            {
                "bests": {
                    "a/guitar/expert": good,
                    "b/guitar/expert": {**good, "score": -1},
                    "c/guitar/expert": {**good, "accuracy": 101},
                    "d/guitar/expert": {**good, "streak": "10"},
                    "no-slashes": good,
                    "e/guitar/expert": "nope",
                },
                "songs": {"x": "a", "y": 3},
            }
        )
    )
    b, error = Bests.load(path)
    assert error is None and list(b.records) == ["a/guitar/expert"] and b.songs == {"x": "a"}


def test_an_unreadable_file_is_left_alone(tmp_path):
    path = tmp_path / "bests.json"
    path.mkdir()  # reading a directory fails
    b, error = Bests.load(path)
    assert error and b.path is None
    b.record("c", "guitar", "expert", RUN)
    b.save()  # no-op: never write over what couldn't be read
    assert path.is_dir()


def test_save_merges_with_another_termhero_saving_meanwhile(tmp_path):
    path = tmp_path / "bests.json"
    one, two = Bests(path), Bests(path)
    one.record("a", "guitar", "expert", Best(100, 90.0, 10))
    one.save()
    two.record("a", "guitar", "expert", Best(50, 95.0, 5))
    two.record("b", "guitar", "expert", RUN)
    two.save()
    records = Bests.load(path)[0].records
    assert records["a/guitar/expert"] == Best(100, 95.0, 10)
    assert records["b/guitar/expert"] == RUN


def test_a_failed_save_keeps_the_old_file_and_cleans_up(tmp_path, monkeypatch):
    path = tmp_path / "bests.json"
    b = Bests(path)
    b.record("a", "guitar", "expert", RUN)
    b.save()
    before = path.read_text()
    b.record("b", "guitar", "expert", RUN)

    def fail(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        b.save()
    assert path.read_text() == before
    assert not list(tmp_path.glob(".bests.json.*"))
    assert b.dirty  # tried again at the next save


def test_a_failed_save_is_shown_on_the_song_list(tmp_path):
    g = finished_game()
    (tmp_path / "blocked").write_text("a file where a folder should be")
    g.bests.path = tmp_path / "blocked" / "bests.json"
    g.record_run("done")
    g.persist()
    assert g.save_error.startswith("could not save personal bests")
    assert g.message[0] == g.save_error


def test_saving_thousands_of_bests_is_quick(tmp_path):
    import time

    b = Bests(tmp_path / "bests.json")
    for i in range(5000):
        b.record(f"{i:024x}", "guitar", "expert", RUN)
        b.songs[f"/songs/{i}"] = f"{i:024x}"
    start = time.perf_counter()
    b.save()
    b.record("x", "guitar", "expert", RUN)
    b.save()  # merges with the file on disk
    assert time.perf_counter() - start < 1.0


# -- where bests appear ---------------------------------------------------------------


def results(g, w=80, h=24) -> list[str]:
    c = Canvas(w, h)
    g.draw_results(c)
    return screen(c)


def test_results_celebrate_a_new_best():
    g = finished_game(misses=3)
    g.bests.record("chart", "guitar", "expert", Best(1000, 95.0, 40))
    g.record_run("done")
    c = Canvas(80, 24)
    g.draw_results(c)
    rows = screen(c)
    score_row = next(i for i, r in enumerate(rows) if r.startswith("  SCORE"))
    row = rows[score_row]
    assert row.split()[:4] == ["SCORE", "NEW", "BEST", "+234"]
    assert row.split()[-3:] == ["Previous", "best", "1,000"]
    assert c.bg[score_row][row.index("NEW") - 1] == ACCENT
    assert rows[score_row + 2].rstrip().endswith("new best")  # accuracy 97.1% beats 95.0%
    assert rows[score_row + 4].rstrip().endswith("new best")  # streak 50 beats 40
    assert "FLAWLESS" not in row


def test_results_show_a_full_combo_and_the_best_to_beat():
    g = finished_game()
    g.bests.record("chart", "guitar", "expert", Best(5000, 100.0, 100, full_combo=True))
    g.record_run("done")
    c = Canvas(80, 24)
    g.draw_results(c)
    rows = screen(c)
    i = next(i for i, r in enumerate(rows) if r.startswith("  SCORE"))
    assert rows[i].split()[:2] == ["SCORE", "FLAWLESS"]
    assert c.bg[i][rows[i].index("FLAWLESS") - 1] == PINK
    assert rows[i].split()[-2:] == ["Best", "5,000"]
    assert "new best" not in "".join(rows)


@pytest.mark.parametrize(("result", "autoplay", "note"), [("quit", False, "Ended early"), ("done", True, "Autoplay")])
def test_results_say_why_a_run_wasnt_saved(result, autoplay, note):
    g = finished_game()
    g.autoplay = autoplay
    g.record_run(result)
    assert any(r.rstrip().endswith(f"{note} · not saved") for r in results(g))


def test_compact_results_fit_the_badges():
    g = finished_game()
    g.bests.record("chart", "guitar", "expert", Best(1000, 100.0, 100))
    g.record_run("done")
    rows = results(g, 40, 16)
    assert any(r.strip() == "NEW BEST    FLAWLESS   +234" for r in rows)
    g.record_run("done")  # same score again: the best to beat instead
    assert any(r.strip() == "FLAWLESS" for r in results(g, 40, 16))


def library_game(w, h):
    g = make_game([])
    g.term.size = (w, h)
    g.entries = [
        SongEntry(Path("/lib/a"), "folder", "Alpha", "Band", "Charter", 200_000),
        SongEntry(Path("/lib/b"), "folder", "Beta", "Band", "Charter", 200_000),
        SongEntry(Path("/lib/c"), "folder", "Gamma", "Band", "Charter", 200_000),
    ]
    for entry, best in zip(g.entries, [Best(1, 98.24, 3), None, Best(2, 100.0, 9, full_combo=True)], strict=True):
        g.bests.remember(entry, entry.name)
        if best:
            g.bests.record(entry.name, "guitar", "expert", best)
    c = Canvas(w, h)
    g.draw_song_select(c)
    return g, screen(c)


def test_song_list_shows_bests_in_a_column():
    _, rows = library_game(80, 24)
    assert any(r.rstrip().endswith("3 songs · bests on Guitar Expert") for r in rows)
    alpha, beta, gamma = (next(r for r in rows if name in r) for name in ("Alpha", "Beta", "Gamma"))
    assert alpha.index("98.2%") + 5 == gamma.index("✓") + 1  # right-aligned in one column
    assert alpha.index("Band") == beta.index("Band") == gamma.index("Band")  # artists stay aligned
    assert "%" not in beta and "✓" not in beta


def test_song_list_shows_bests_for_the_current_track_only():
    g, _ = library_game(80, 24)
    g.last_track = ("guitar", "hard")
    c = Canvas(80, 24)
    g.draw_song_select(c)
    rows = screen(c)
    assert not any("bests on" in r or "Alpha" in r and "98.2%" in r for r in rows)  # no column
    assert any(r.strip().endswith("·   Guitar Expert") for r in rows)  # the footer names the track it shows


def test_narrow_song_list_puts_the_best_in_place_of_the_charter():
    _, rows = library_game(40, 16)
    alpha, beta, gamma = (next(r for r in rows if name in r) for name in ("Alpha", "Beta", "Gamma"))
    assert alpha.rstrip().endswith("98.2%") and gamma.rstrip().endswith("✓")
    assert beta.rstrip().endswith("3:20")


@pytest.mark.parametrize(("width", "height"), [(80, 24), (40, 16)])
def test_track_picker_shows_the_best_for_the_selected_track(width, height):
    g = make_game([])
    notes = {("guitar", "expert"): [Note(1.0, 0)], ("guitar", "hard"): [Note(1.0, 0)]}
    prepared = SimpleNamespace(
        entry=SongEntry(None, "folder", "Track"),
        chart_id="chart",
        tracks={key: len(track) for key, track in notes.items()},
        chart=SimpleNamespace(tracks=notes),
        length=lambda instrument, difficulty: 100.0,
    )
    g.bests.record("chart", "guitar", "expert", Best(312_450, 98.2, 214, full_combo=True))
    g.bests.record("chart", "guitar", "hard", Best(100_000, 99.94, 50))
    c = Canvas(width, height)
    g.menu = lambda draw, on_key: draw(c)
    g.track_select(prepared)
    rows = screen(c)
    best_row = next(i for i, r in enumerate(rows) if r.strip().startswith("BEST"))
    assert rows[best_row].split() == ["BEST", "✓", "99.9%", "·", "·"]
    assert c.fg[best_row][rows[best_row].index("✓")] == ACCENT  # the selected difficulty
    assert any(r.strip() == "Best 312,450   ·   streak 214" for r in rows)
    if width >= 60:
        assert any("A      S      D      F      G" in r for r in rows)  # the fret preview still fits


def test_track_picker_has_no_best_row_before_a_first_clear():
    g = make_game([])
    notes = {("guitar", "expert"): [Note(1.0, 0)]}
    prepared = SimpleNamespace(
        entry=SongEntry(None, "folder", "Track"),
        chart_id="chart",
        tracks={key: len(track) for key, track in notes.items()},
        chart=SimpleNamespace(tracks=notes),
        length=lambda instrument, difficulty: 100.0,
    )
    c = Canvas(80, 24)
    g.menu = lambda draw, on_key: draw(c)
    g.track_select(prepared)
    assert not any(r.strip().startswith(("BEST", "Best")) for r in screen(c))


def test_bests_are_saved_after_each_song(tmp_path):
    g = finished_game()
    g.bests = Bests(tmp_path / "bests.json")
    g.record_run("done")
    g.persist()
    assert Bests.load(tmp_path / "bests.json")[0].records
    assert chart_id(b"x") == chart_id(b"x") != chart_id(b"y")


def test_song_list_footer_shows_the_highlighted_songs_best():
    g, rows = library_game(80, 24)
    assert any(r.strip() == "Best 1   ·   98.2%   ·   streak 3   ·   Guitar Expert" for r in rows)
    g.sel = 2
    c = Canvas(80, 24)
    g.draw_song_select(c)
    rows = screen(c)
    i = next(i for i, r in enumerate(rows) if r.strip().startswith("Best 2"))
    assert rows[i].strip() == "Best 2   ·   flawless   ·   streak 9   ·   Guitar Expert"
    assert c.fg[i][rows[i].index("Best")] == LILAC
    g.sel = 1  # never played: no footer
    c = Canvas(80, 24)
    g.draw_song_select(c)
    assert not any(r.strip().startswith("Best") for r in screen(c))


def test_song_list_footer_falls_back_to_another_track_and_shortens():
    g, _ = library_game(40, 16)
    g.last_track = ("bass", "hard")  # not played on bass: the guitar best still shows, named
    c = Canvas(40, 16)
    g.draw_song_select(c)
    assert any(r.strip() == "Best 98.2% · Guitar Expert" for r in screen(c))


@pytest.mark.parametrize("width", [80, 40])
def test_song_list_shows_built_in_and_demo_lengths(width):
    g = make_game([])
    g.term.size = (width, 24)
    g.entries = [
        SongEntry(Path("/songs/war"), "folder", "War of Freedom", "Sectoid", "Sectoid", 174_857, builtin=True),
        SongEntry(None, "demo", "Pentatonic Panic", "termhero (generated demo)", length_ms=62_714),
    ]
    g.sel = 1  # the tag shows in lilac on rows that aren't highlighted
    c = Canvas(width, 24)
    g.draw_song_select(c)
    rows = screen(c)
    war = next(i for i, r in enumerate(rows) if "War of Freedom" in r)
    demo = next(r for r in rows if "Pentatonic Panic" in r)
    if width >= 60:
        assert rows[war].rstrip().endswith("BUILT-IN  2:54") and demo.rstrip().endswith("DEMO  1:02")
        assert c.fg[war][rows[war].index("BUILT-IN")] == LILAC
    else:  # a narrow screen keeps just the length, leaving the title room
        assert rows[war].split()[-4:] == ["War", "of", "Freedom", "2:54"] and demo.split()[-1] == "1:02"
        assert "BUILT-IN" not in rows[war]


def test_compact_footer_names_a_flawless_best():
    g, _ = library_game(40, 16)
    g.sel = 2
    c = Canvas(40, 16)
    g.draw_song_select(c)
    assert any(r.strip() == "Flawless · Guitar Expert" for r in screen(c))
