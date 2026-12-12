"""Format-agnostic chart model: every chart source converts to a Song of Notes."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

import numpy as np

PENDING, HIT, MISSED = 0, 1, 2
OPEN_LANE = 5  # strum with no frets held; played with the space bar

# key -> (label, .chart section suffix, .mid track names, audio stems that carry this part)
INSTRUMENTS: dict[str, tuple[str, str, tuple[str, ...], tuple[str, ...]]] = {
    "guitar": ("Guitar", "Single", ("PART GUITAR", "T1 GEMS"), ("guitar",)),
    "bass": ("Bass", "DoubleBass", ("PART BASS",), ("bass", "rhythm")),
    "rhythm": ("Rhythm", "DoubleRhythm", ("PART RHYTHM",), ("rhythm",)),
    "coop": ("Guitar Co-op", "DoubleGuitar", ("PART GUITAR COOP",), ("guitar",)),
    "keys": ("Keys", "Keyboard", ("PART KEYS",), ("keys",)),
}
DIFFICULTIES = ["expert", "hard", "medium", "easy"]


@dataclass
class Note:
    time: float  # seconds from song start
    lane: int  # 0..4 frets, 5 = open
    dur: float = 0.0  # sustain length in seconds; 0 = tap note
    phrase: int = -1  # star power phrase on this track, or -1

    # Runtime state, reset per play.
    state: int = PENDING
    err: float = 0.0  # press time - note time, seconds (positive = late)
    holding: bool = False  # sustain currently being held
    sustain_end_state: str = ""  # "", "done", "dropped"
    scored_to: float = 0.0  # song time up to which this sustain has been scored

    def reset(self) -> None:
        self.state = PENDING
        self.err = 0.0
        self.holding = False
        self.sustain_end_state = ""
        self.scored_to = 0.0


MAX_RESOLUTION = 1 << 16  # ticks per quarter note; real charts use 192 or 480
MAX_BEAT_LINES = 100_000  # hours of beats; stops a hostile end tick from exhausting memory
MAX_OFFSET = 60.0  # seconds of chart offset/delay accepted
MAX_CHART_SECONDS = 20 * 60  # notes later than this (or non-finite) are dropped


def clean_notes(notes: list[Note]) -> list[Note]:
    """Drop notes at non-finite or absurd times and clamp sustains, so huge ticks can't break the game."""
    out = []
    for n in notes:
        if not (math.isfinite(n.time) and -MAX_OFFSET <= n.time <= MAX_CHART_SECONDS):
            continue
        if not math.isfinite(n.dur) or n.dur < 0:
            n.dur = 0.0
        n.dur = min(n.dur, MAX_CHART_SECONDS - n.time)
        out.append(n)
    return out


def merge_spans(spans: list[tuple[int, int]]) -> tuple[list[int], list[int]]:
    """Sort and merge overlapping [start, end) spans into parallel start/end lists."""
    starts: list[int] = []
    ends: list[int] = []
    for s, e in sorted(spans):
        if starts and s < ends[-1]:
            ends[-1] = max(ends[-1], e)
        else:
            starts.append(s)
            ends.append(e)
    return starts, ends


def span_index(starts: list[int], ends: list[int], tick: int) -> int:
    """Index of the merged span containing tick, or -1."""
    i = bisect_right(starts, tick) - 1
    return i if i >= 0 and tick < ends[i] else -1


# Star power for charts that don't mark any: one bar of notes every 16 seconds or so.
GENERATED_FIRST = 4.0  # seconds after the first note before the first phrase
GENERATED_SPACING = 16.0  # seconds from one phrase's start to the earliest next one
GENERATED_NOTES = (3, 16)  # a bar with fewer or more notes is skipped


def generate_star_phrases(notes: list[Note], bars: list[float]) -> int:
    """Mark star power phrases on a track that has none; returns how many were made.

    Each phrase is the notes of one bar. Phrases start at least GENERATED_SPACING apart,
    skipping bars that are nearly empty or too dense to be fair (fast solos). Without a
    tempo map (the generated demo song), two-second windows stand in for bars.
    """
    if not notes:
        return 0
    times = [n.time for n in notes]
    first, last = times[0], times[-1]
    if len(bars) < 2:
        bars = [first + 2.0 * k for k in range(int((last - first) / 2.0) + 2)]
    count = 0
    next_at = first + GENERATED_FIRST
    for start, end in zip(bars, bars[1:], strict=False):
        if start < next_at:
            continue
        lo, hi = bisect_left(times, start), bisect_left(times, end)
        if not GENERATED_NOTES[0] <= hi - lo <= GENERATED_NOTES[1]:
            continue
        for n in notes[lo:hi]:
            n.phrase = count
        count += 1
        next_at = start + GENERATED_SPACING
    return count


class TempoMap:
    """Converts ticks to seconds given tempo changes (microseconds per quarter note)."""

    def __init__(
        self,
        resolution: int,
        tempos: list[tuple[int, float]],
        time_sigs: list[tuple[int, int, int]] | None = None,
    ) -> None:
        if not 0 < resolution <= MAX_RESOLUTION:
            raise ValueError(f"invalid chart resolution {resolution}")
        self.resolution = resolution
        by_tick: dict[int, float] = {}
        # Sort by tick only (stable): with two changes on one tick, the later event wins.
        for tick, us in sorted(tempos, key=lambda e: e[0]):
            if us > 0:
                by_tick[tick] = us
        if 0 not in by_tick:
            by_tick[0] = 500_000.0  # 120 BPM default
        self.ticks = sorted(by_tick)
        self.us = [by_tick[t] for t in self.ticks]
        self.secs = [0.0]
        for i in range(1, len(self.ticks)):
            self.secs.append(self.secs[-1] + (self.ticks[i] - self.ticks[i - 1]) * self.us[i - 1] / 1e6 / resolution)
        # (tick, numerator, denominator exponent); default 4/4.
        # Denominator exponent 0..6 covers x/1 .. x/64; anything else is junk.
        sigs = {t: (n, d) for t, n, d in sorted(time_sigs or [], key=lambda e: e[0]) if 0 < n <= 64 and 0 <= d <= 6}
        sigs.setdefault(0, (4, 2))
        self.time_sigs = [(t, *sigs[t]) for t in sorted(sigs)]

    def seconds(self, tick: float) -> float:
        i = bisect_right(self.ticks, tick) - 1
        return self.secs[i] + (tick - self.ticks[i]) * self.us[i] / 1e6 / self.resolution

    def quarter_times(self, end_tick: int) -> list[float]:
        """The time of every quarter note up to end_tick: the beat star power drains by,
        whatever the time signature."""
        times: list[float] = []
        tick = 0
        while tick < end_tick and len(times) < MAX_BEAT_LINES:
            t = self.seconds(tick)
            if not t <= MAX_CHART_SECONDS:
                break
            times.append(t)
            tick += self.resolution
        return times

    def beat_lines(self, end_tick: int) -> list[tuple[float, bool]]:
        """(time, is_bar_start) for every beat up to end_tick."""
        lines: list[tuple[float, bool]] = []
        for i, (start, num, exp) in enumerate(self.time_sigs):
            stop = self.time_sigs[i + 1][0] if i + 1 < len(self.time_sigs) else end_tick
            step = self.resolution * 4 / (2**exp)
            k = 0
            tick = float(start)
            while tick < stop and len(lines) < MAX_BEAT_LINES:
                t = self.seconds(tick)
                if not t <= MAX_CHART_SECONDS:  # also stops on inf/nan
                    return lines
                lines.append((t, k % num == 0))
                tick += step
                k += 1
        return lines


@dataclass
class ParsedChart:
    """What a chart file (.chart or .mid) yields before audio is attached."""

    tempo: TempoMap
    tracks: dict[tuple[str, str], list[Note]]  # (instrument, difficulty) -> notes
    end_tick: int
    metadata: dict[str, str] = field(default_factory=dict)  # lowercase keys
    offset: float = 0.0  # seconds; positive = notes later relative to audio


@dataclass
class Song:
    title: str
    artist: str
    notes: list[Note]
    beat_lines: list[tuple[float, bool]]
    backing: np.ndarray  # float32, shape (frames, 2)
    lead: np.ndarray | None  # float32, shape (frames, 2): the stem muted on a miss
    sample_rate: int
    charter: str = ""
    instrument: str = "guitar"
    difficulty: str = "expert"
    quarters: list[float] = field(default_factory=list)  # quarter-note times; beat lines stand in if empty
    chart_id: str = ""  # identifies the chart for personal bests (see bests.py); empty: not recorded

    @property
    def duration(self) -> float:
        audio = len(self.backing) / self.sample_rate
        last = max((n.time + n.dur for n in self.notes), default=0.0)
        return max(audio, last + 1.0)

    @property
    def track_label(self) -> str:
        return f"{INSTRUMENTS[self.instrument][0]} · {self.difficulty.title()}"
