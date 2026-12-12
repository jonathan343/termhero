"""Broken or hostile song files must be skipped with an error, never crash or hang the game."""

from __future__ import annotations

import os
import struct

import helpers
import pytest

from termhero.formats.sng import SngError, SngPackage, write_sng
from termhero.library import scan

HEADER = b"SNGPKG" + struct.pack("<I", 1) + bytes(16)


def _meta(length: int, count: int, body: bytes = b"") -> bytes:
    return struct.pack("<QQ", length, count) + body


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(HEADER, id="truncated after header"),
        pytest.param(HEADER + b"\x01\x02", id="truncated metadata header"),
        pytest.param(HEADER + _meta(8 + 10**12, 1), id="huge metadata length"),
        pytest.param(HEADER + _meta(8 + 8, 10**12, b"\xff\xff\xff\xff" + bytes(4)), id="huge count"),
        pytest.param(HEADER + _meta(8 + 8, 1, struct.pack("<i", -4) + bytes(4)), id="negative key length"),
        pytest.param(HEADER + _meta(8 + 8, 1, struct.pack("<i", 100) + bytes(4)), id="key past section"),
        pytest.param(HEADER + _meta(0, 0), id="length smaller than count field"),
    ],
)
def test_malformed_sng_is_rejected(tmp_path, data):
    p = tmp_path / "bad.sng"
    p.write_bytes(data)
    with pytest.raises(SngError):
        SngPackage(p)


def test_sng_file_entry_past_end_is_rejected(tmp_path):
    p = tmp_path / "x.sng"
    write_sng(p, {"name": "n"}, {"notes.chart": b"abc"})
    data = bytearray(p.read_bytes())
    # Corrupt the single file entry's size (u64 before the offset at the end of the index).
    i = data.index(b"notes.chart") + len("notes.chart")
    struct.pack_into("<Q", data, i, 10**9)
    p.write_bytes(bytes(data))
    with pytest.raises(SngError, match="outside the file data section"):
        SngPackage(p)


def test_scan_survives_broken_songs(tmp_path):
    s = helpers.song()
    helpers.write_folder(tmp_path / "good", s, stems="wav")
    (tmp_path / "partial.sng").write_bytes(HEADER)
    for name, ini in {
        "utf16": b"\xff\xfe[\x00s\x00o\x00n\x00g\x00]\x00\n\x00n",  # odd byte count: truncated UTF-16
        "nan": b"[song]\nname = Nan\nsong_length = nan\n",
        "inf": b"[song]\nname = Inf\nsong_length = 1e999\n",
    }.items():
        d = tmp_path / name
        d.mkdir()
        (d / "notes.chart").write_text(helpers.chart_text(s))
        (d / "song.ini").write_bytes(ini)
    entries, errors = scan([tmp_path])
    assert sorted(e.name for e in entries) == ["Inf", "Nan", "Pentatonic Panic", "utf16"]
    assert all(e.length_ms == 0 for e in entries if e.name in ("Nan", "Inf"))
    assert any("partial.sng" in e for e in errors)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_scan_skips_fifos(tmp_path):
    d = tmp_path / "song"
    d.mkdir()
    (d / "notes.chart").write_text(helpers.chart_text(helpers.song()))
    os.mkfifo(d / "song.ini")  # reading this would block forever
    os.mkfifo(tmp_path / "pipe.sng")
    entries, errors = scan([tmp_path])
    assert [e.kind for e in entries] == ["folder"]
    assert len(errors) == 2


def test_oversized_song_ini_is_skipped(tmp_path):
    d = tmp_path / "song"
    d.mkdir()
    (d / "notes.chart").write_text(helpers.chart_text(helpers.song()))
    (d / "song.ini").write_bytes(b"[song]\nname = big\n" + b";" * (2 << 20))
    entries, errors = scan([tmp_path])
    assert entries[0].name == "song" and "too large" in errors[0]


# -- resource limits when loading -------------------------------------------------

import numpy as np  # noqa: E402

from termhero import library, mixdown  # noqa: E402
from termhero.chart import MAX_BEAT_LINES, MAX_CHART_SECONDS, TempoMap  # noqa: E402
from termhero.formats.chartfile import parse_chart  # noqa: E402


@pytest.mark.parametrize("res", ["-192", "0", "999999999"])
def test_invalid_resolution_is_rejected(res):
    with pytest.raises(ValueError, match="resolution"):
        parse_chart(f"[Song]\n{{\n Resolution = {res}\n}}\n[ExpertSingle]\n{{\n 192 = N 0 0\n}}\n")


def test_junk_time_signature_is_ignored():
    tm = TempoMap(192, [], [(0, 4, 32), (0, -3, 2)])
    assert tm.time_sigs == [(0, 4, 2)]
    assert len(tm.beat_lines(192 * 8)) == 8


def test_beat_lines_stop_at_the_chart_time_limit():
    lines = TempoMap(192, []).beat_lines(10**15)
    assert lines[-1][0] <= MAX_CHART_SECONDS < lines[-1][0] + 0.5 + 1e-9


def test_beat_lines_are_capped():
    # 1 ms per beat: 1.2 million beats fit in the time limit, so the count cap applies.
    assert len(TempoMap(192, [(0, 1000.0)]).beat_lines(10**15)) == MAX_BEAT_LINES


@pytest.mark.parametrize("value", ["nan", "inf", "-1e9"])
def test_non_finite_or_absurd_chart_offset_is_ignored(value):
    parsed = parse_chart(f"[Song]\n{{\n Offset = {value}\n}}\n[ExpertSingle]\n{{\n 0 = N 0 0\n}}\n")
    assert parsed.offset == 0.0


def test_non_finite_ini_delay_is_ignored(tmp_path):
    s = helpers.song()
    d = helpers.write_folder(tmp_path / "s", s, stems="wav", ini_extra="delay = nan\n")
    (entry,), _ = scan([d])
    assert library.prepare(entry).chart.offset == 0.0


def test_absurd_sample_rate_is_rejected():
    tiny = helpers.wav_bytes(np.zeros((10, 2), np.float32), 1)  # 10 frames claiming 1 Hz
    with pytest.raises(ValueError, match="sample rate"):
        mixdown.open_stem("x.wav", tiny)


def test_overlong_audio_is_rejected(monkeypatch):
    monkeypatch.setattr(mixdown, "MAX_SECONDS", 1)
    with pytest.raises(ValueError, match="longer than"):
        mixdown.open_stem("x.wav", helpers.wav_bytes(np.zeros((8000 * 2, 2), np.float32), 8000))


def test_rates_above_96k_are_refused():
    with pytest.raises(ValueError, match="sample rate"):
        mixdown.open_stem("x.wav", helpers.wav_bytes(np.zeros((1000, 2), np.float32), 192_000))


def test_output_buffers_are_bounded_whatever_the_inputs():
    # 15 minutes of 8 kHz mono next to a 96 kHz stem: too big for the buffer budget.
    stems = [mixdown.Stem("song", bytes, 96_000, 96_000 * 60, 2), mixdown.Stem("guitar", bytes, 8_000, 8_000 * 900, 1)]
    with pytest.raises(ValueError, match="too long"):
        mixdown.mix(stems, "guitar")


def test_only_one_stem_file_is_read_at_a_time(monkeypatch):
    clip = helpers.wav_bytes(np.full((4410, 2), 0.1, np.float32), 44100)
    reads = []

    def reader(name):
        def read():
            reads.append(name)
            return bytearray(clip)  # a fresh object each read

        return read

    stems = [mixdown.open_stem(n, reader(n)) for n in ("song", "bass", "drums")]
    assert all(not hasattr(s, "contents") for s in stems)  # nothing retained after validation
    backing, _, _ = mixdown.mix(stems, None)
    assert reads == ["song", "bass", "drums"] * 2  # once to validate, once to decode
    assert np.allclose(backing, 0.3, atol=1e-4)


def test_empty_audio_is_rejected():
    stem = mixdown.open_stem("song.wav", helpers.wav_bytes(np.zeros((0, 2), np.float32), 44100))
    with pytest.raises(ValueError, match="no sound"):
        mixdown.mix([stem], None)


def test_backing_stays_below_full_scale_when_the_lead_is_muted():
    c = lambda v: helpers.wav_bytes(np.full((4410, 2), v, np.float32), 44100)  # noqa: E731
    stems = [mixdown.open_stem(n, c(v)) for n, v in [("song", 0.8), ("bass", 0.8), ("guitar", -0.8)]]
    backing, lead, _ = mixdown.mix(stems, "guitar")
    assert np.abs(backing).max() <= 0.98 + 1e-6
    assert np.abs(backing + lead).max() <= 0.98 + 1e-6


def test_high_rate_audio_is_played_at_its_own_rate():
    t = np.arange(96000) / 96000
    x = (0.8 * np.sin(2 * np.pi * 30000 * t)).astype(np.float32)[:, None].repeat(2, 1)
    backing, _, rate = mixdown.mix([mixdown.open_stem("song", helpers.wav_bytes(x, 96000))], None)
    assert rate == 96000 and np.allclose(backing, x, atol=1e-4)  # no downsampling, so no aliasing


@pytest.mark.parametrize(("src", "dst"), [(8000, 48000), (44100, 48000), (22050, 44100)])
def test_resampling_keeps_the_full_duration(src, dst):
    stems = [mixdown.open_stem("song", helpers.wav_bytes(np.full((dst, 2), 0.1, np.float32), dst)),
             mixdown.open_stem("bass", helpers.wav_bytes(np.full((src, 2), 0.1, np.float32), src))]  # fmt: skip
    backing, _, rate = mixdown.mix(stems, None)
    assert rate == dst and len(backing) == dst
    assert np.allclose(backing[-5:], 0.2, atol=1e-4)  # the tail of the resampled stem is there


@pytest.mark.parametrize(("src", "dst", "block"), [(44100, 48000, 1000), (48000, 44100, 777), (8000, 48000, 64)])
def test_streaming_resampler_matches_whole_array_interp(src, dst, block):
    x = np.random.default_rng(3).uniform(-1, 1, (src // 2, 2)).astype(np.float32)
    n = int(len(x) * dst / src)
    expected = np.stack([np.interp(np.arange(n) * src / dst, np.arange(len(x)), x[:, c]) for c in range(2)], axis=1)
    out = np.zeros((n, 2), np.float32)
    r = mixdown._Resampler(src, dst)
    for i in range(0, len(x), block):
        r.feed(x[i : i + block], out)
    produced = r.out
    assert np.allclose(out[:produced], expected[:produced], atol=1e-5)
    assert r.finish(out) == n


def test_mix_of_stems_at_different_rates(tmp_path):
    s = helpers.song()
    a = mixdown.open_stem("song", helpers.wav_bytes(s.backing[: 44100 * 5], 44100))
    b = mixdown.open_stem("guitar", helpers.wav_bytes(helpers.resample(s.lead[: 44100 * 5], 44100, 48000), 48000))
    backing, lead, rate = mixdown.mix([a, b], "guitar")
    assert rate == 48000 and lead is not None  # the higher rate: only upsampling
    assert len(backing) == 48000 * 5
    ref_backing = helpers.resample(s.backing[: 44100 * 5], 44100, 48000)
    ref_lead = helpers.resample(s.lead[: 44100 * 5], 44100, 48000)
    assert np.allclose(backing[1000:2000], ref_backing[1000:2000], atol=1e-3)
    assert np.allclose(lead[1000:2000], ref_lead[1000:2000], atol=1e-4)


def test_notes_at_absurd_ticks_are_dropped():
    text = (
        "[Song]\n{\n Resolution = 192\n}\n[ExpertSingle]\n{\n 0 = N 0 0\n 1"
        + "0" * 304
        + " = N 1 0\n 192 = N 2 1"
        + "0" * 30
        + "\n}\n"
    )
    notes = parse_chart(text).tracks[("guitar", "expert")]
    assert [n.lane for n in notes] == [0, 2]
    assert all(np.isfinite(n.time) and np.isfinite(n.dur) for n in notes)
    assert notes[1].time + notes[1].dur <= 20 * 60


def test_tag_stripping_is_linear():
    import time

    from termhero.formats import strip_tags

    t = time.perf_counter()
    assert strip_tags("<" * 200_000) == "<" * 200_000
    assert time.perf_counter() - t < 0.5
    assert strip_tags("<color=#f00>Qw</color>erty") == "Qwerty"


def test_long_midi_variable_length_number_is_rejected_quickly():
    import time

    from termhero.formats.midifile import parse_midi

    header = b"MThd" + struct.pack(">IHHH", 6, 1, 1, 480)
    body = b"\x80" * 2_000_000 + b"\x00"  # an absurdly long delta time
    data = header + b"MTrk" + struct.pack(">I", len(body)) + body
    t = time.perf_counter()
    with pytest.raises(ValueError, match="variable-length"):
        parse_midi(data)
    assert time.perf_counter() - t < 0.5


def test_midi_framing_check_accepts_real_files():
    from termhero.formats.midifile import check_structure

    check_structure(helpers.midi_bytes(helpers.song()))  # running status, meta events, note on/off


def test_sng_entry_pointing_into_its_own_header_is_rejected(tmp_path):
    p = tmp_path / "x.sng"
    write_sng(p, {"name": "n"}, {"notes.chart": b"abc"})
    data = bytearray(p.read_bytes())
    i = data.index(b"notes.chart") + len("notes.chart")
    struct.pack_into("<Q", data, i + 8, 0)  # offset 0: the header
    p.write_bytes(bytes(data))
    with pytest.raises(SngError, match="outside the file data"):
        SngPackage(p)


def test_sng_without_data_section_is_rejected(tmp_path):
    p = tmp_path / "x.sng"
    write_sng(p, {"name": "n"}, {"notes.chart": b"abc"})
    data = p.read_bytes()
    p.write_bytes(data[: -(8 + 3)])  # drop the data length field and contents
    with pytest.raises(SngError):
        SngPackage(p)


def test_stem_that_changes_between_reads_is_rejected():
    versions = iter([helpers.wav_bytes(np.zeros((44100, 2), np.float32), 44100),
                     helpers.wav_bytes(np.zeros((96000, 2), np.float32), 96000)])  # fmt: skip
    stem = mixdown.open_stem("song.wav", lambda: next(versions))
    with pytest.raises(ValueError, match="changed while"):
        mixdown.mix([stem], None)
