from __future__ import annotations

import mido
import numpy as np
import pytest

import helpers
from termhero.chart import OPEN_LANE, TempoMap
from termhero.formats.chartfile import parse_chart
from termhero.formats.ini import parse_ini
from termhero.formats.midifile import parse_midi
from termhero.formats.sng import SngError, SngPackage, write_sng


@pytest.fixture(scope="module")
def demo():
    return helpers.song()


def assert_same_notes(parsed, expected, tol=1e-6):
    assert len(parsed) == len(expected)
    for p, e in zip(parsed, sorted(expected, key=lambda n: (n.time, n.lane))):
        assert p.lane == e.lane
        assert p.time == pytest.approx(e.time, abs=tol)
        assert p.dur == pytest.approx(e.dur, abs=tol)


def test_chart_roundtrip(demo):
    parsed = parse_chart(helpers.chart_text(demo))
    assert set(parsed.tracks) == {("guitar", "expert")}
    assert parsed.metadata["name"] == "Pentatonic Panic"
    assert_same_notes(parsed.tracks[("guitar", "expert")], demo.notes)


def test_midi_roundtrip(demo):
    parsed = parse_midi(helpers.midi_bytes(demo))
    assert ("guitar", "expert") in parsed.tracks
    # MIDI tempo is whole microseconds per beat, so allow a little drift.
    assert_same_notes(parsed.tracks[("guitar", "expert")], demo.notes, tol=1e-4)


def test_chart_sections_map_to_instruments(demo):
    parsed = parse_chart(helpers.chart_text(demo, section="HardDoubleBass"))
    assert set(parsed.tracks) == {("bass", "hard")}


def test_tempo_changes_and_time_signatures():
    text = """[Song]\n{\n Resolution = 192\n}\n[SyncTrack]\n{\n 0 = TS 4\n 0 = B 120000\n 768 = B 240000\n 768 = TS 7 3\n}
[ExpertSingle]\n{\n 768 = N 0 0\n 960 = N 1 192\n}\n"""
    parsed = parse_chart(text)
    notes = parsed.tracks[("guitar", "expert")]
    assert notes[0].time == pytest.approx(2.0)  # 4 beats at 120 BPM
    assert notes[1].time == pytest.approx(2.25)  # +1 beat at 240 BPM
    assert notes[1].dur == pytest.approx(0.25)
    lines = parsed.tempo.beat_lines(1152)
    # 4/4 for the first 768 ticks (4 beats), then 7/8: eighth-note beats of 96 ticks.
    assert [bar for _, bar in lines[:5]] == [True, False, False, False, True]
    assert lines[5][0] - lines[4][0] == pytest.approx(0.125)


def test_chart_open_notes_and_modifiers_skipped():
    text = "[Song]\n{\n Resolution = 192\n}\n[ExpertSingle]\n{\n 0 = N 7 0\n 192 = N 2 0\n 192 = N 5 0\n 192 = N 6 0\n}\n"
    notes = parse_chart(text).tracks[("guitar", "expert")]
    assert [(n.lane, round(n.time, 3)) for n in notes] == [(OPEN_LANE, 0.0), (2, 0.5)]


def _midi(track_events, res=480):
    mid = mido.MidiFile(type=1, ticks_per_beat=res)
    t0 = mido.MidiTrack()
    t0.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    mid.tracks.append(t0)
    tr = mido.MidiTrack()
    tr.append(mido.MetaMessage("track_name", name="PART GUITAR", time=0))
    last = 0
    for tick, msg in track_events:
        tr.append(msg.copy(time=tick - last))
        last = tick
    mid.tracks.append(tr)
    import io

    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


def _note(tick, length, pitch):
    return [(tick, mido.Message("note_on", note=pitch, velocity=100)), (tick + length, mido.Message("note_off", note=pitch))]


def test_midi_enhanced_opens():
    events = [(0, mido.MetaMessage("text", text="[ENHANCED_OPENS]"))] + _note(480, 60, 95) + _note(960, 60, 96)
    notes = parse_midi(_midi(sorted(events, key=lambda e: e[0])))
    assert [n.lane for n in notes.tracks[("guitar", "expert")]] == [OPEN_LANE, 0]


def test_midi_note_95_without_enhanced_opens_is_ignored():
    notes = parse_midi(_midi(_note(480, 60, 95) + _note(960, 60, 96)))
    assert [n.lane for n in notes.tracks[("guitar", "expert")]] == [0]


def test_midi_sysex_open_phrase():
    start = mido.Message("sysex", data=[0x50, 0x53, 0, 0, 3, 1, 1])
    end = mido.Message("sysex", data=[0x50, 0x53, 0, 0, 3, 1, 0])
    events = [(470, start)] + _note(480, 60, 96) + [(600, end)] + _note(960, 60, 96) + _note(480, 60, 84)
    parsed = parse_midi(_midi(sorted(events, key=lambda e: e[0])))
    assert [n.lane for n in parsed.tracks[("guitar", "expert")]] == [OPEN_LANE, 0]
    assert [n.lane for n in parsed.tracks[("guitar", "hard")]] == [0]  # phrase was Expert-only


def test_midi_sustain_cutoff():
    events = _note(0, 100, 96) + _note(480, 200, 97)  # cutoff at res/3 = 160 ticks
    notes = parse_midi(_midi(events)).tracks[("guitar", "expert")]
    assert notes[0].dur == 0 and notes[1].dur == pytest.approx(200 / 480 * 0.5)
    notes = parse_midi(_midi(events), sustain_cutoff=250).tracks[("guitar", "expert")]
    assert notes[1].dur == 0


def test_ini_parsing():
    meta = parse_ini(
        b"\xef\xbb\xbf; comment\n[Song]\nName = <color=#f00>Hi</color>\nartist=A = B\nDELAY = -50\n[other]\nname = no\n"
    )
    assert meta == {"name": "<color=#f00>Hi</color>", "artist": "A = B", "delay": "-50"}
    assert parse_ini("[song]\nname=x\n".encode("latin-1"))["name"] == "x"


def test_sng_roundtrip(tmp_path):
    files = {"notes.chart": b"[Song]\n{\n}\n", "song.ogg": bytes(range(256)) * 5, "album.png": b"\x00" * 3}
    path = tmp_path / "x.sng"
    write_sng(path, {"name": "Song", "artist": "Band", "empty": ""}, files, mask=bytes(range(100, 116)))
    pkg = SngPackage(path)
    assert pkg.metadata == {"name": "Song", "artist": "Band"}
    for name, data in files.items():
        assert pkg.read(name) == data
    # Bytes on disk really are masked.
    assert files["song.ogg"] not in path.read_bytes()


def test_sng_rejects_garbage(tmp_path):
    p = tmp_path / "bad.sng"
    p.write_bytes(b"NOTSNG" + b"\x00" * 40)
    with pytest.raises(SngError):
        SngPackage(p)


def test_tempo_map_default_is_120bpm():
    tm = TempoMap(480, [])
    assert tm.seconds(960) == pytest.approx(1.0)
    assert np.isclose(tm.beat_lines(1920)[1][0], 0.5)
