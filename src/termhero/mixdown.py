"""Decode audio stems and mix them into the backing and lead buffers, within a fixed memory budget.

Stems are decoded in blocks and resampled block by block straight into
preallocated output buffers, so memory never exceeds the two output buffers
plus one block, whatever the files claim. The output rate is capped at 48 kHz
and the length at MAX_SECONDS, which bounds those buffers too.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import soundfile as sf

from .formats.oggfix import is_ogg_opus, repair_opus_granules

MIN_RATE, MAX_RATE = 8_000, 192_000  # accepted input sample rates
MAX_OUTPUT_RATE = 48_000
MAX_SECONDS = 15 * 60
MAX_CHANNELS = 8
BLOCK = 1 << 18  # frames decoded per step


@dataclass
class Stem:
    name: str
    data: bytes
    rate: int
    frames: int
    channels: int


def open_stem(name: str, data: bytes) -> Stem:
    """Validate a stem's header (repairing bad Ogg Opus granules first) without decoding it."""
    if is_ogg_opus(data):
        data, _ = repair_opus_granules(data)  # cheap no-op for well-formed streams
    info = sf.info(io.BytesIO(data))
    if not MIN_RATE <= info.samplerate <= MAX_RATE:
        raise ValueError(f"{name}: unsupported sample rate {info.samplerate} Hz")
    if not 1 <= info.channels <= MAX_CHANNELS:
        raise ValueError(f"{name}: unsupported channel count ({info.channels})")
    if info.frames > MAX_SECONDS * info.samplerate:
        raise ValueError(f"{name}: audio is longer than {MAX_SECONDS // 60} minutes")
    return Stem(name, data, info.samplerate, info.frames, info.channels)


def output_rate(stems: list[Stem]) -> int:
    return min(stems[0].rate, MAX_OUTPUT_RATE)


def output_frames(stems: list[Stem], rate: int) -> int:
    """Buffer length: the longest stem at the output rate, plus a second of slack for estimates."""
    longest = max(int(np.ceil(s.frames * rate / s.rate)) for s in stems)
    return min(longest, MAX_SECONDS * rate) + rate


class _Resampler:
    """Streaming linear-interpolation resampler that adds its output into a buffer."""

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        self.ratio = src_rate / dst_rate
        self.prev: np.ndarray | None = None  # last input frame of the previous block
        self.consumed = 0  # input frames seen so far
        self.out = 0  # next output frame to produce

    def feed(self, block: np.ndarray, dest: np.ndarray) -> int:
        if self.prev is not None:
            buf = np.concatenate([self.prev, block])
            base = self.consumed - 1
        else:
            buf, base = block, self.consumed
        last_src = base + len(buf) - 1
        end = min(len(dest), int(last_src / self.ratio) + 1)
        if end > self.out:
            pos = np.arange(self.out, end, dtype=np.float64) * self.ratio - base
            i = pos.astype(np.int64)
            frac = (pos - i).astype(np.float32)[:, None]
            j = np.minimum(i + 1, len(buf) - 1)
            dest[self.out : end] += buf[i] * (1 - frac) + buf[j] * frac
            self.out = end
        self.consumed += len(block)
        self.prev = block[-1:].copy()
        return self.out


def add_stem(stem: Stem, dest: np.ndarray, rate: int) -> int:
    """Decode `stem` and add it into dest (frames, 2) at `rate`. Returns frames written."""
    resampler = _Resampler(stem.rate, rate) if stem.rate != rate else None
    written = 0
    with sf.SoundFile(io.BytesIO(stem.data)) as f:
        while written < len(dest):
            block = f.read(BLOCK, dtype="float32", always_2d=True)
            if not len(block):
                break
            if block.shape[1] == 1:
                block = np.repeat(block, 2, axis=1)
            elif block.shape[1] > 2:
                block = np.ascontiguousarray(block[:, :2])
            if resampler is None:
                n = min(len(block), len(dest) - written)
                dest[written : written + n] += block[:n]
                written += n
            else:
                written = resampler.feed(block, dest)
    return written


def mix(
    stems: list[Stem],
    lead_name: str | None,
    progress: Callable[[str], None] = lambda msg: None,
) -> tuple[np.ndarray, np.ndarray | None, int]:
    """Mix stems into (backing, lead or None, sample_rate), peak-normalised to 0.98."""
    rate = output_rate(stems)
    n = output_frames(stems, rate)
    backing = np.zeros((n, 2), np.float32)
    lead = np.zeros((n, 2), np.float32) if any(s.name == lead_name for s in stems) else None
    used = 0
    for i, stem in enumerate(stems, 1):
        progress(f"decoding {stem.name} ({i}/{len(stems)})")
        dest = lead if (lead is not None and stem.name == lead_name) else backing
        used = max(used, add_stem(stem, dest, rate))
    backing = backing[:used]
    lead = lead[:used] if lead is not None else None

    progress("mixing")
    peak = 0.0
    for i in range(0, used, BLOCK):
        seg = backing[i : i + BLOCK] if lead is None else backing[i : i + BLOCK] + lead[i : i + BLOCK]
        peak = max(peak, float(np.abs(seg).max(initial=0.0)))
    if peak > 0.98:
        backing *= 0.98 / peak
        if lead is not None:
            lead *= 0.98 / peak
    return backing, lead, rate
