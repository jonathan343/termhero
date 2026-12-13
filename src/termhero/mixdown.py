"""Decode audio stems and mix them into the backing and lead buffers, within a fixed memory budget.

Only one stem's file is held in memory at a time: stems are re-read when they
are decoded, block by block, and resampled straight into preallocated output
buffers. The output buffers themselves must fit MAX_BUFFER_BYTES.

Mixing plays at the highest stem rate, so stems are only ever upsampled
(linear interpolation is fine for that; downsampling would need an
anti-aliasing filter). Rates above 96 kHz are refused.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import soundfile as sf

from .formats.oggfix import is_ogg_opus, repair_opus_granules

MIN_RATE, MAX_RATE = 8_000, 96_000  # accepted input sample rates
MAX_SECONDS = 15 * 60
MAX_CHANNELS = 8
MAX_BUFFER_BYTES = 1 << 30  # backing + lead output buffers together
BLOCK = 1 << 18  # frames decoded per step


@dataclass
class Stem:
    name: str
    read: Callable[[], bytes]  # re-reads the file; nothing is kept between open and decode
    rate: int
    frames: int
    channels: int

    def data(self) -> bytes:
        return _repaired(self.read())


def _repaired(data: bytes) -> bytes:
    """Fix inconsistent Ogg Opus granule positions, which libsndfile rejects mid-stream."""
    if is_ogg_opus(data):
        data, _ = repair_opus_granules(data)  # returns consistent streams untouched
    return data


def open_stem(name: str, source: bytes | Callable[[], bytes]) -> Stem:
    """Validate a stem's header without decoding it or keeping its contents."""
    read = source if callable(source) else (lambda: source)
    info = sf.info(io.BytesIO(_repaired(read())))
    if not MIN_RATE <= info.samplerate <= MAX_RATE:
        raise ValueError(f"{name}: unsupported sample rate {info.samplerate} Hz")
    if not 1 <= info.channels <= MAX_CHANNELS:
        raise ValueError(f"{name}: unsupported channel count ({info.channels})")
    if info.frames > MAX_SECONDS * info.samplerate:
        raise ValueError(f"{name}: audio is longer than {MAX_SECONDS // 60} minutes")
    return Stem(name, read, info.samplerate, info.frames, info.channels)


def output_rate(stems: list[Stem]) -> int:
    return max(s.rate for s in stems)


def output_frames(stems: list[Stem], rate: int) -> int:
    """Buffer length: the longest stem at the output rate, plus a second of slack for estimates."""
    longest = max(-(-s.frames * rate // s.rate) for s in stems)
    return min(longest, MAX_SECONDS * rate) + rate


class _Resampler:
    """Streaming linear-interpolation resampler that adds its output into a buffer."""

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        self.src, self.dst = src_rate, dst_rate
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

    def finish(self, dest: np.ndarray) -> int:
        """Emit the output frames that fall after the last input sample (holding its value),
        so N input frames always give ceil(N * dst / src) output frames."""
        end = min(len(dest), -(-self.consumed * self.dst // self.src))
        if self.prev is not None and end > self.out:
            dest[self.out : end] += self.prev
            self.out = end
        return self.out


def add_stem(stem: Stem, dest: np.ndarray, rate: int) -> int:
    """Decode `stem` and add it into dest (frames, 2) at `rate`. Returns frames written."""
    resampler = _Resampler(stem.rate, rate) if stem.rate != rate else None
    written = 0
    with sf.SoundFile(io.BytesIO(stem.data())) as f:
        # The file is read again here; it must still be the one that was validated.
        if (f.samplerate, f.channels, f.frames) != (stem.rate, stem.channels, stem.frames):
            raise ValueError(f"{stem.name} changed while the song was loading")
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
    if resampler is not None:
        written = resampler.finish(dest)
    return written


def mix(
    stems: list[Stem],
    lead_name: str | None,
    progress: Callable[[str], None] = lambda msg: None,
) -> tuple[np.ndarray, np.ndarray | None, int]:
    """Mix stems into (backing, lead or None, sample_rate), peak-normalised to 0.98."""
    rate = output_rate(stems)
    n = output_frames(stems, rate)
    has_lead = any(s.name == lead_name for s in stems)
    if n * 2 * 4 * (2 if has_lead else 1) > MAX_BUFFER_BYTES:
        raise ValueError(f"audio is too long to load at {rate} Hz")
    backing = np.zeros((n, 2), np.float32)
    lead = np.zeros((n, 2), np.float32) if has_lead else None
    used = 0
    for i, stem in enumerate(stems, 1):
        progress(f"decoding {stem.name} ({i}/{len(stems)})")
        dest = lead if (lead is not None and stem.name == lead_name) else backing
        used = max(used, add_stem(stem, dest, rate))
    if used == 0:
        raise ValueError("the audio files contain no sound")
    backing = backing[:used]
    lead = lead[:used] if lead is not None else None

    progress("mixing")
    # The lead fades between muted and full, so both the backing alone and the full
    # mix must stay below full scale (the mix in between is bounded by the two).
    peak = 0.0
    for i in range(0, used, BLOCK):
        seg = backing[i : i + BLOCK]
        peak = max(peak, float(np.abs(seg).max(initial=0.0)))
        if lead is not None:
            peak = max(peak, float(np.abs(seg + lead[i : i + BLOCK]).max(initial=0.0)))
    if peak > 0.98:
        backing *= 0.98 / peak
        if lead is not None:
            lead *= 0.98 / peak
    return backing, lead, rate


PREVIEW_RATE = 48_000  # previews all play at one rate, so one device serves every song


def resample(block: np.ndarray, src: int, dst: int) -> np.ndarray:
    """A whole (frames, 2) block at another rate."""
    if src == dst:
        return block
    out = np.zeros((-(-len(block) * dst // src), 2), np.float32)
    r = _Resampler(src, dst)
    r.feed(block, out)
    r.finish(out)
    return out


def preview_window(
    reads: list[Callable[[], bytes]], start: float | None, seconds: float, rate: int = PREVIEW_RATE
) -> np.ndarray:
    """`seconds` of every stem mixed from `start` (None: 30% of the way in), as (frames, 2) at `rate`.

    Seeks straight to the window, so it decodes only what it plays: tens of milliseconds.
    """
    files = []
    try:
        for read in reads:
            f = sf.SoundFile(io.BytesIO(_repaired(read())))
            files.append(f)
            if not (MIN_RATE <= f.samplerate <= MAX_RATE and 1 <= f.channels <= MAX_CHANNELS):
                raise ValueError(f"unsupported audio ({f.samplerate} Hz, {f.channels} channels)")
        if not files:
            raise ValueError("no audio files found")
        length = max(f.frames / f.samplerate for f in files)
        start = length * 0.3 if start is None else start
        start = max(0.0, min(start, length - seconds))
        out = np.zeros((int(seconds * rate), 2), np.float32)
        for f in files:
            f.seek(min(f.frames, int(start * f.samplerate)))
            block = f.read(int(seconds * f.samplerate), dtype="float32", always_2d=True)
            if block.shape[1] == 1:
                block = np.repeat(block, 2, axis=1)
            elif block.shape[1] > 2:
                block = np.ascontiguousarray(block[:, :2])
            block = resample(block, f.samplerate, rate)[: len(out)]
            out[: len(block)] += block
    finally:
        for f in files:
            f.close()
    peak = float(np.abs(out).max(initial=0.0))
    if peak > 0.9:
        out *= 0.9 / peak
    return out
