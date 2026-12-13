"""The songs shipped with termhero must be found, playable on every difficulty, and licensed."""

from __future__ import annotations

from itertools import pairwise

import miniaudio
import pytest

from termhero.library import BUNDLED_SONGS, bundled_songs, prepare
from termhero.synth import SR, demo_length, demo_song


def test_bundled_songs_are_found_in_order():
    songs = bundled_songs()
    assert [s.name for s in songs] == ["War of Freedom", "Escape from Chaosland", "Metal Madness", "Feelings"]
    assert all(s.builtin and s.artist == "Sectoid" for s in songs)


def test_bundled_songs_have_every_guitar_difficulty():
    for song in bundled_songs():
        tracks = prepare(song).tracks
        assert {d for (i, d) in tracks if i == "guitar"} == {"easy", "medium", "hard", "expert"}, song.name


def test_easy_charts_are_three_lanes_and_sparser_than_medium():
    for song in bundled_songs():
        chart = prepare(song).chart
        easy, medium = chart.tracks[("guitar", "easy")], chart.tracks[("guitar", "medium")]
        assert {n.lane for n in easy} <= {0, 1, 2}
        assert len(easy) < len(medium)
        assert min(b.time - a.time for a, b in pairwise(easy)) >= 0.3


def test_generated_medium_charts_are_four_lanes_and_sparser_than_hard():
    # Feelings came with only Hard and Expert: Medium is one note a beat from Hard.
    (song,) = [s for s in bundled_songs() if s.name == "Feelings"]
    chart = prepare(song).chart
    medium, hard = chart.tracks[("guitar", "medium")], chart.tracks[("guitar", "hard")]
    assert {n.lane for n in medium} <= {0, 1, 2, 3} and len(medium) < len(hard)
    assert min(b.time - a.time for a, b in pairwise(medium)) >= 60 / 95 - 0.01  # a beat at 95 BPM


def test_every_bundled_song_carries_its_license():
    folders = [p for p in BUNDLED_SONGS.iterdir() if p.is_dir()]
    assert len(folders) == 4
    for folder in folders:
        text = " ".join((folder / "LICENSE").read_text().split())
        assert "Carlos Viola Iborra" in text and "Permission is hereby granted" in text


def test_bundled_songs_list_their_real_length():
    for song in bundled_songs():
        audio = miniaudio.get_file_info(str(song.path / "song.ogg")).duration
        assert song.length_ms == pytest.approx(audio * 1000, abs=500), song.name


def test_the_demo_lists_its_real_length():
    assert len(demo_song().backing) == int(demo_length() * SR)
