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
from collections import Counter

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


def repair_opus_granules(data: bytes) -> tuple[bytes, int]:
    """Return (repaired stream, number of pages changed)."""
    out = bytearray(data)
    pages: list[tuple[int, int, int, int]] = []  # (offset, size, stored granule, computed granule)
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
        pages.append((pos, size, granule, total))
        pos += size

    # A valid stream's granules sit at a constant offset from the packet-derived sample
    # count: zero normally, nonzero for a stream cropped from a longer one (RFC 7845 4.5).
    # The last page may be smaller (end trimming). Only pages that disagree with the most
    # common offset are bad; a consistent stream is returned untouched.
    usable = [(k, stored - computed) for k, (_, _, stored, computed) in enumerate(pages)
              if stored != -1 and computed != 0 and k != len(pages) - 1]  # fmt: skip
    if not usable:
        return data, 0
    offsets = Counter(off for _, off in usable)
    base = offsets.most_common(1)[0][0]
    if len(offsets) == 1:
        return data, 0
    changed = 0
    for k, off in usable:
        if off == base:
            continue
        offset, size, _, computed = pages[k]
        struct.pack_into("<q", out, offset + 6, computed + base)
        struct.pack_into("<I", out, offset + 22, 0)
        struct.pack_into("<I", out, offset + 22, _ogg_crc(bytes(out[offset : offset + size])))
        changed += 1
    return bytes(out), changed
