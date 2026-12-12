"""Repair Ogg Opus streams whose page granule positions disagree with their packets.

Some community chart audio has pages whose granule position (the running
sample count stamped on each Ogg page) is ahead of the audio the page actually
contains, e.g. after the stream was spliced. Lenient decoders ignore this;
libsndfile rejects the file as malformed partway through. We recompute every
page's granule from the Opus packet durations (read from each packet's TOC
byte) and fix the page CRC. The final page keeps its original granule, since
that is how Opus legitimately trims padding off the end of the stream.
"""

from __future__ import annotations

import struct
from array import array

import numpy as np

_CRC_TABLE = []
for _i in range(256):
    _r = _i << 24
    for _ in range(8):
        _r = ((_r << 1) ^ 0x04C11DB7) if _r & 0x80000000 else (_r << 1)
    _CRC_TABLE.append(_r & 0xFFFFFFFF)


def _ogg_crc(page: bytes) -> int:
    crc = 0
    for b in page:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) & 0xFF) ^ b]
    return crc


def opus_packet_samples(packet: bytes) -> int:
    """Duration of one Opus packet in 48 kHz samples (RFC 6716 section 3.1)."""
    if not packet:
        return 0
    toc = packet[0]
    cfg = toc >> 3
    if cfg < 12:
        frame = (480, 960, 1920, 2880)[cfg % 4]  # SILK: 10/20/40/60 ms
    elif cfg < 16:
        frame = (480, 960)[cfg % 2]  # hybrid: 10/20 ms
    else:
        frame = (120, 240, 480, 960)[cfg % 4]  # CELT: 2.5/5/10/20 ms
    code = toc & 3
    if code == 0:
        count = 1
    elif code in (1, 2):
        count = 2
    else:
        count = packet[1] & 0x3F if len(packet) > 1 else 0
    return frame * count


def is_ogg_opus(data: bytes) -> bool:
    return data[:4] == b"OggS" and b"OpusHead" in data[:512]


MAX_PAGES = 1 << 20  # ~1M pages; real songs have a few thousand. Beyond this, don't repair.


def repair_opus_granules(data: bytes) -> tuple[bytes, int]:
    """Return (repaired stream, number of pages changed).

    A valid stream's granules sit at a constant offset from the packet-derived
    sample count: zero normally, nonzero for a stream cropped from a longer one
    (RFC 7845 4.5). Pages that disagree with the stream's common offset are
    rewritten; a consistent stream is returned untouched, without copying.
    Bookkeeping is a few compact arrays, and the copy is made only if needed.
    """
    offsets = array("q")  # page start
    sizes = array("q")
    stored = array("q")  # granule as written
    computed = array("q")  # samples counted from packet TOCs up to the end of the page
    pos = 0
    packet_index = 0
    packet_len = 0  # bytes of the current packet seen so far (packets can span pages)
    head = b""  # first two bytes of the current packet: enough to know its duration
    total = 0
    while pos + 27 <= len(data):
        if data[pos : pos + 4] != b"OggS":
            nxt = data.find(b"OggS", pos + 1)
            if nxt < 0:
                break
            pos = nxt
            continue
        if len(offsets) >= MAX_PAGES:
            return data, 0
        nseg = data[pos + 26]
        lacing = data[pos + 27 : pos + 27 + nseg]
        size = 27 + nseg + sum(lacing)
        (granule,) = struct.unpack_from("<q", data, pos + 6)
        off = pos + 27 + nseg
        for seg in lacing:
            if packet_len == 0:
                head = data[off : off + 2]
            packet_len += seg
            off += seg
            if seg < 255:  # packet ends here
                if packet_index >= 2:  # skip the OpusHead and OpusTags header packets
                    total += opus_packet_samples(head)
                packet_index += 1
                packet_len = 0
        offsets.append(pos)
        sizes.append(size)
        stored.append(granule)
        computed.append(total)
        pos += size

    if not offsets:
        return data, 0
    st = np.frombuffer(stored, dtype=np.int64)
    co = np.frombuffer(computed, dtype=np.int64)
    # Pages that carry a granule, excluding the last (end trimming makes it legitimately smaller).
    ok = (st != -1) & (co != 0)
    ok[-1] = False
    usable = np.flatnonzero(ok)
    if not len(usable):
        return data, 0
    diffs = st[usable] - co[usable]
    values, counts = np.unique(diffs, return_counts=True)
    if len(values) == 1:
        return data, 0
    base = _pick_base(values[counts == counts.max()], stored[-1], computed[-1])

    out = bytearray(data)
    changed = 0
    for k in usable[diffs != base].tolist():
        offset, size = offsets[k], sizes[k]
        struct.pack_into("<q", out, offset + 6, computed[k] + base)
        struct.pack_into("<I", out, offset + 22, 0)
        struct.pack_into("<I", out, offset + 22, _ogg_crc(bytes(out[offset : offset + size])))
        changed += 1
    return bytes(out), changed


def _pick_base(candidates: np.ndarray, last_stored: int, last_computed: int) -> int:
    """Choose among equally common offsets. Offsets can't be negative (a granule can't count
    fewer samples than precede it; cropping only adds). The last page is never rewritten
    and may only be trimmed (granule <= its computed position), so prefer the offset that
    explains it with the least trimming; failing that, the smallest offset."""
    candidates = candidates[candidates >= 0]
    if not len(candidates):
        return 0
    trims = last_computed + candidates - last_stored
    valid = trims >= 0
    if valid.any():
        return int(candidates[valid][np.argmin(trims[valid])])
    return int(candidates.min())
