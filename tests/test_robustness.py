"""Broken or hostile song files must be skipped with an error, never crash or hang the game."""

from __future__ import annotations

import os
import struct

import pytest

import helpers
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
    with pytest.raises(SngError, match="past the end"):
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
