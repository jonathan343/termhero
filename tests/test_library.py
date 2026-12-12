from __future__ import annotations

import helpers
import numpy as np
import pytest

from termhero.library import bundled_songs, load, prepare, scan


@pytest.fixture(scope="module")
def demo():
    return helpers.song()


def test_scan_finds_folders_and_sng(tmp_path, demo):
    helpers.write_folder(tmp_path / "Rock" / "Folder Song", demo, stems="wav")
    helpers.write_sng_file(tmp_path / "Rock" / "packed.sng", demo)
    (tmp_path / "Rock" / "broken.sng").write_bytes(b"junk")
    (tmp_path / "not a song").mkdir()
    entries, errors = scan([tmp_path])
    assert sorted((e.kind, e.artist) for e in entries) == [("folder", "Test Band"), ("sng", "Sng Band")]
    assert len(errors) == 1 and "broken.sng" in errors[0]


@pytest.mark.parametrize("chart", ["chart", "mid"])
def test_load_folder_decodes_and_resamples(tmp_path, demo, chart):
    d = helpers.write_folder(tmp_path / "song", demo, chart=chart)  # song.ogg 44.1k + guitar.opus 48k
    (entry,), _ = scan([d])
    prepared = prepare(entry)
    assert prepared.tracks == {("guitar", "expert"): len(demo.notes)}
    song = load(prepared, "guitar", "expert")
    assert song.sample_rate == 48000  # the highest stem rate: stems are only upsampled
    assert song.lead is not None and song.lead.shape == song.backing.shape
    assert abs(len(song.backing) / 48000 - len(demo.backing) / 44100) < 0.05  # opus pre-skip/padding
    assert song.title == "Pentatonic Panic" and song.artist == "Test Band"
    assert np.abs(song.backing).max() <= 1.0


def test_load_sng(tmp_path, demo):
    (entry,), _ = scan([helpers.write_sng_file(tmp_path / "x.sng", demo)])
    song = load(prepare(entry), "guitar", "expert")
    assert len(song.notes) == len(demo.notes)
    assert np.allclose(song.backing[:44100], demo.backing[:44100], atol=1e-4)


def test_delay_shifts_notes_and_reload_is_idempotent(tmp_path, demo):
    d = helpers.write_folder(tmp_path / "s", demo, stems="wav", ini_extra="delay = 250\n")
    (entry,), _ = scan([d])
    prepared = prepare(entry)
    first = load(prepared, "guitar", "expert")
    second = load(prepared, "guitar", "expert")
    for a, b, e in zip(first.notes, second.notes, demo.notes, strict=True):
        assert a.time == pytest.approx(e.time + 0.25, abs=1e-6)
        assert b.time == pytest.approx(a.time)
    assert first.beat_lines[0][0] == pytest.approx(0.25)


def test_bass_uses_rhythm_stem_when_no_bass_stem(tmp_path, demo):
    d = tmp_path / "b"
    helpers.write_folder(d, demo, stems="wav")
    (d / "guitar.wav").rename(d / "rhythm.wav")
    (d / "notes.chart").write_text(helpers.chart_text(demo, section="ExpertDoubleBass"))
    (entry,), _ = scan([d])
    song = load(prepare(entry), "bass", "expert")
    assert song.lead is not None and np.allclose(song.lead[:1000], demo.lead[:1000], atol=1e-4)


def test_missing_audio_is_a_clear_error(tmp_path, demo):
    d = tmp_path / "noaudio"
    d.mkdir()
    (d / "notes.chart").write_text(helpers.chart_text(demo))
    (entry,), _ = scan([d])
    with pytest.raises(ValueError, match="no audio"):
        prepare(entry)  # before the track picker, not after a difficulty is chosen


def test_prepared_length_matches_the_play_screen(tmp_path, demo):
    d = helpers.write_folder(tmp_path / "song", demo, stems="wav")
    (entry,), _ = scan([d])
    prepared = prepare(entry)
    song = load(prepared, "guitar", "expert")
    assert prepared.length("guitar", "expert") == pytest.approx(song.duration, abs=0.01)
    # The bundled songs end with audio after the last note, which the picker used to leave out.
    war = prepare(bundled_songs()[0])
    last_start = war.chart.tracks[("guitar", "expert")][-1].time  # what the picker showed: 2:44
    assert war.length("guitar", "expert") == pytest.approx(174.86, abs=0.01) and last_start < 165


@pytest.mark.parametrize(
    ("chart_offset", "ini_delay", "expected"),
    [(0.25, "250", 0.25), (0.25, None, 0.25), (0.0, "-100", -0.1), (0.25, "nan", 0.25)],
)
def test_song_ini_delay_replaces_chart_offset(tmp_path, demo, chart_offset, ini_delay, expected):
    d = helpers.write_folder(
        tmp_path / "s", demo, stems="wav", ini_extra=f"delay = {ini_delay}\n" if ini_delay is not None else ""
    )
    (d / "notes.chart").write_text(helpers.chart_text(demo, offset=chart_offset))
    (entry,), _ = scan([d])
    assert prepare(entry).chart.offset == pytest.approx(expected)
