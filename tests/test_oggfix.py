from __future__ import annotations

import io
import struct

import numpy as np
import pytest
import soundfile as sf

import helpers
from termhero.formats.oggfix import _ogg_crc, opus_packet_samples, repair_opus_granules
from termhero.mixdown import add_stem, open_stem


def _pages(data: bytes) -> list[tuple[int, int]]:
    out, pos = [], 0
    while pos < len(data):
        nseg = data[pos + 26]
        size = 27 + nseg + sum(data[pos + 27 : pos + 27 + nseg])
        out.append((pos, size))
        pos += size
    return out


def _bump_granule(data: bytes, page_index: int, delta: int) -> bytes:
    d = bytearray(data)
    off, size = _pages(data)[page_index]
    (g,) = struct.unpack_from("<q", d, off + 6)
    struct.pack_into("<q", d, off + 6, g + delta)
    struct.pack_into("<I", d, off + 22, 0)
    struct.pack_into("<I", d, off + 22, _ogg_crc(bytes(d[off : off + size])))
    return bytes(d)


@pytest.fixture(scope="module")
def opus():
    audio = np.random.default_rng(1).uniform(-0.3, 0.3, (48000 * 20, 2)).astype(np.float32)
    return helpers.wav_bytes(audio, 48000, "OGG", "OPUS")


def test_crc_matches_encoder(opus):
    off, size = _pages(opus)[0]
    page = bytearray(opus[off : off + size])
    (stored,) = struct.unpack_from("<I", page, 22)
    struct.pack_into("<I", page, 22, 0)
    assert _ogg_crc(bytes(page)) == stored


def test_clean_stream_is_untouched(opus):
    assert repair_opus_granules(opus) == (opus, 0)


def test_bad_granules_are_repaired_exactly(opus):
    # Mimics real chart audio: mid-stream pages stamped 488 samples ahead.
    n = len(_pages(opus))
    broken = _bump_granule(_bump_granule(opus, n // 3, 488), 2 * n // 3, 488)
    with pytest.raises(sf.LibsndfileError):
        sf.read(io.BytesIO(broken))
    fixed, changed = repair_opus_granules(broken)
    assert changed == 2
    assert fixed == opus


def test_loader_recovers_from_bad_granules(opus):
    broken = _bump_granule(opus, len(_pages(opus)) // 2, 488)
    stem = open_stem("song.opus", broken)
    dest = np.zeros((48000 * 21, 2), np.float32)
    assert stem.rate == 48000
    assert add_stem(stem, dest, 48000) == 48000 * 20


def test_packet_durations():
    assert opus_packet_samples(bytes([(31 << 3) | 0])) == 960  # CELT 20 ms, one frame
    assert opus_packet_samples(bytes([(1 << 3) | 1])) == 1920  # SILK 20 ms, two frames
    assert opus_packet_samples(bytes([(16 << 3) | 3, 6])) == 720  # CELT 2.5 ms, six frames


def _shift_all_granules(data: bytes, delta: int) -> bytes:
    for k, (off, _) in enumerate(_pages(data)):
        (g,) = struct.unpack_from("<q", data, off + 6)
        if k >= 2 and g != -1:  # audio pages only
            data = _bump_granule(data, k, delta)
    return data


def test_cropped_stream_with_consistent_offset_is_untouched(opus):
    cropped = _shift_all_granules(opus, 48000 * 900)  # starts 15 minutes into a longer stream
    fixed, changed = repair_opus_granules(cropped)
    assert changed == 0 and fixed == cropped


def test_bad_page_in_cropped_stream_is_repaired_to_its_offset(opus):
    cropped = _shift_all_granules(opus, 48000)
    k = len(_pages(cropped)) // 2
    broken = _bump_granule(cropped, k, 488)
    fixed, changed = repair_opus_granules(broken)
    assert changed == 1 and fixed == cropped


def _encode_opus(seconds: float) -> bytes:
    audio = np.random.default_rng(2).uniform(-0.3, 0.3, (int(48000 * seconds), 2)).astype(np.float32)
    return helpers.wav_bytes(audio, 48000, "OGG", "OPUS")


def _audio_pages_with_granule(data: bytes) -> list[int]:
    out = []
    for k, (off, _) in enumerate(_pages(data)):
        (g,) = struct.unpack_from("<q", data, off + 6)
        if k >= 2 and g != -1:
            out.append(k)
    return out


def test_tie_is_broken_by_the_untouched_last_page():
    # Find a short stream with exactly two non-final audio pages, so a bad first page ties.
    for seconds in (2.0, 2.5, 3.0, 3.5, 4.0, 1.5):
        data = _encode_opus(seconds)
        pages = _audio_pages_with_granule(data)
        if len(pages) == 3:
            break
    else:
        pytest.skip("encoder paginates differently")
    broken = _bump_granule(data, pages[0], 488)
    fixed, changed = repair_opus_granules(broken)
    assert changed == 1 and fixed == data


def test_consistent_stream_is_returned_without_copying(opus):
    fixed, changed = repair_opus_granules(opus)
    assert changed == 0 and fixed is opus


def test_streams_with_absurd_page_counts_are_not_repaired(opus, monkeypatch):
    from termhero.formats import oggfix

    monkeypatch.setattr(oggfix, "MAX_PAGES", 5)
    broken = _bump_granule(opus, len(_pages(opus)) // 2, 488)
    fixed, changed = repair_opus_granules(broken)
    assert changed == 0 and fixed is broken


def test_tie_never_picks_a_negative_offset():
    for seconds in (2.0, 2.5, 3.0, 3.5, 4.0, 1.5):
        data = _encode_opus(seconds)
        pages = _audio_pages_with_granule(data)
        if len(pages) == 3:
            break
    else:
        pytest.skip("encoder paginates differently")
    broken = _bump_granule(data, pages[1], -100)  # second page moved backwards
    fixed, changed = repair_opus_granules(broken)
    assert changed == 1 and fixed == data
