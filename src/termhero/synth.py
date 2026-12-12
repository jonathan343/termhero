"""Procedurally generated demo song.

The music and the chart come out of the same note list, so they are in sync by
construction and there is nothing to license or download. The backing track and
the lead (the part the player "plays") are rendered as separate stems so the
lead can be muted on a miss.
"""

from __future__ import annotations

import numpy as np

from .bests import chart_id
from .chart import Note, Song

SR = 44100

# A minor pentatonic over two octaves, as semitone offsets from A3 (MIDI 57).
# Ten degrees map onto five lanes: lane = degree // 2, so higher pitch = further right.
PENTATONIC = [0, 3, 5, 7, 10, 12, 15, 17, 19, 22]
LEAD_BASE_MIDI = 57
PROGRESSION_ROOTS = [45, 41, 48, 43]  # Am F C G (bass, MIDI)

# Rhythm patterns per bar in eighth-note units; each sums to 8.
TIERS = [
    [[2, 2, 2, 2], [4, 2, 2], [2, 2, 4], [8], [2, 2, 2, 2]],
    [[2, 1, 1, 2, 2], [1, 1, 2, 1, 1, 2], [2, 2, 1, 1, 2], [4, 2, 1, 1], [3, 3, 2]],
    [[1, 1, 1, 1, 2, 2], [1, 1, 1, 1, 1, 1, 2], [3, 3, 2], [1, 1, 2, 4], [2, 1, 1, 1, 1, 2]],
    [[1] * 8, [1, 1, 1, 1, 1, 1, 2], [2, 1, 1, 4], [1, 1, 2, 1, 1, 2]],
]


def _midi_hz(m: float) -> float:
    return 440.0 * 2 ** ((m - 69) / 12)


def _add(buf: np.ndarray, start_s: float, sig: np.ndarray) -> None:
    i = int(round(start_s * SR))
    if i >= len(buf):
        return
    j = min(len(buf), i + len(sig))
    buf[i:j] += sig[: j - i]


def _env(n: int, attack: float, release: float) -> np.ndarray:
    e = np.ones(n, np.float32)
    a = min(n, int(attack * SR))
    r = min(n - a, int(release * SR))
    if a:
        e[:a] = np.linspace(0, 1, a, endpoint=False)
    if r:
        e[n - r :] *= np.linspace(1, 0, r)
    return e


def _square(freq: float, n: int) -> np.ndarray:
    # Band-limited-ish square from odd harmonics: softer than a naive square.
    t = np.arange(n, dtype=np.float32) / SR
    out = np.zeros(n, np.float32)
    for k in (1, 3, 5, 7, 9):
        if freq * k > SR / 2.5:
            break
        out += np.sin(2 * np.pi * freq * k * t) / k
    return out


def _kick() -> np.ndarray:
    n = int(0.18 * SR)
    t = np.arange(n) / SR
    f = 45 + 110 * np.exp(-t * 30)
    return (np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 14)).astype(np.float32)


def _snare(rng: np.random.Generator) -> np.ndarray:
    n = int(0.14 * SR)
    t = np.arange(n) / SR
    noise = rng.uniform(-1, 1, n) * np.exp(-t * 28)
    tone = np.sin(2 * np.pi * 185 * t) * np.exp(-t * 35)
    return (0.55 * noise + 0.45 * tone).astype(np.float32)


def _hat(rng: np.random.Generator) -> np.ndarray:
    n = int(0.04 * SR)
    t = np.arange(n) / SR
    noise = np.diff(rng.uniform(-1, 1, n + 1))  # crude high-pass
    return (noise * np.exp(-t * 90) * 0.5).astype(np.float32)


def _bass(freq: float, length: float) -> np.ndarray:
    n = int(length * SR)
    t = np.arange(n) / SR
    tri = 2 * np.abs(2 * ((t * freq) % 1.0) - 1) - 1
    return (tri * _env(n, 0.004, 0.03)).astype(np.float32)


def _lead_note(midi: float, length: float, sustain: bool) -> np.ndarray:
    n = int(length * SR)
    t = np.arange(n) / SR
    sig = _square(_midi_hz(midi), n)
    decay = np.exp(-t * (1.2 if sustain else 6.0)) * 0.7 + 0.3
    return (sig * decay * _env(n, 0.004, 0.04)).astype(np.float32)


DEMO_BARS = (2, 32, 2)  # intro, melody, outro


def demo_length(bpm: float = 140.0) -> float:
    """Seconds of demo audio, without generating it: shown in the song list."""
    return sum(DEMO_BARS) * 4 * 60.0 / bpm + 1.0


def demo_song(bpm: float = 140.0, seed: int = 7) -> Song:
    rng = np.random.default_rng(seed)
    beat = 60.0 / bpm
    eighth = beat / 2
    bar = beat * 4
    intro_bars, melody_bars, outro_bars = DEMO_BARS
    total_bars = intro_bars + melody_bars + outro_bars
    n = int(demo_length(bpm) * SR)
    backing = np.zeros(n, np.float32)
    lead = np.zeros(n, np.float32)

    kick, snare = _kick(), _snare(rng)
    for b in range(total_bars):
        t0 = b * bar
        root = PROGRESSION_ROOTS[b % 4]
        for i in range(4):
            _add(backing, t0 + i * beat, kick * 0.9)
            if i in (1, 3):
                _add(backing, t0 + i * beat, snare * 0.5)
        for i in range(8):
            _add(backing, t0 + i * eighth, _hat(rng) * 0.6)
            if b >= intro_bars:
                _add(backing, t0 + i * eighth, _bass(_midi_hz(root), eighth * 0.9) * 0.35)

    notes: list[Note] = []
    degree = 4
    for mb in range(melody_bars):
        t = (intro_bars + mb) * bar
        tier = TIERS[min(mb // 8, len(TIERS) - 1)]
        pattern = tier[int(rng.integers(len(tier)))]
        if mb == melody_bars - 1:
            pattern = [8]  # end on a long note
        for k, units in enumerate(pattern):
            degree += int(rng.choice([-2, -1, -1, 1, 1, 2]))
            if degree < 0:
                degree = -degree
            if degree > 9:
                degree = 18 - degree
            if mb == melody_bars - 1:
                degree = 0
            length = units * eighth
            sustain = units >= 4
            lane = degree // 2
            dur = length - eighth * 0.5 if sustain else 0.0
            chart_lanes = [(lane, degree)]
            # Occasional two-note chord on the first note of every other bar.
            if mb >= 8 and k == 0 and mb % 2 == 1 and units >= 2:
                other = lane + 2 if lane <= 2 else lane - 2
                chart_lanes.append((other, other * 2 + degree % 2))
            for ln, deg in chart_lanes:
                notes.append(Note(time=t, lane=ln, dur=dur))
                sig = _lead_note(LEAD_BASE_MIDI + PENTATONIC[deg], length * 0.95, sustain)
                _add(lead, t, sig * (0.6 if len(chart_lanes) > 1 else 1.0))
            t += length

    backing *= 0.55 / max(1e-6, float(np.abs(backing).max()))
    lead *= 0.40 / max(1e-6, float(np.abs(lead).max()))
    notes.sort(key=lambda x: (x.time, x.lane))
    return Song(
        title="Pentatonic Panic",
        artist="termhero (generated demo)",
        notes=notes,
        beat_lines=[(i * beat, i % 4 == 0) for i in range(total_bars * 4 + 1)],
        backing=np.ascontiguousarray(np.column_stack([backing, backing])),
        lead=np.ascontiguousarray(np.column_stack([lead, lead])),
        sample_rate=SR,
        # The notes are the chart: a change to the generator starts its bests afresh.
        chart_id="demo-" + chart_id(";".join(f"{n.time:.4f},{n.lane},{n.dur:.4f}" for n in notes).encode()),
    )


def fanfare() -> np.ndarray:
    """A short major-arpeggio flourish for a new personal best: mono float32 at SR, 1.6 s."""
    buf = np.zeros(int(1.6 * SR), np.float32)
    for k, midi in enumerate((72, 76, 79, 84)):  # C E G C, a sixteenth apart
        _add(buf, k * 0.075, _lead_note(midi, 0.16, False) * 0.5)
    for midi in (84, 88, 91):  # then a ringing C major chord
        _add(buf, 0.3, _lead_note(midi, 1.25, True) * _env(int(1.25 * SR), 0.005, 0.6) * 0.32)
    return buf * 0.35


def firework_pop(rng: np.random.Generator) -> np.ndarray:
    """A soft thump with a short crackle: mono float32 at SR, quiet next to the fanfare."""
    n = int(0.45 * SR)
    t = np.arange(n) / SR
    thump_hz = rng.uniform(70, 120)
    thump = np.sin(2 * np.pi * thump_hz * t * (1 - 0.4 * t)) * np.exp(-t * 28)
    noise = rng.standard_normal(n)
    noise = np.convolve(noise, np.ones(6) / 6, mode="same")  # take the hiss off
    burst = noise * np.exp(-t * 40) * 0.5
    crackle = np.zeros(n)
    for _ in range(rng.integers(6, 12)):  # sparse clicks as the sparks spread
        i = int(rng.uniform(0.04, 0.4) * SR)
        crackle[i : i + 60] += rng.standard_normal(min(60, n - i)) * np.exp(-(i / SR) * 6) * 0.6
    return ((thump + burst + crackle) * 0.06).astype(np.float32)


def celebration(fanfares: tuple[float, ...], pops: tuple[float, ...]) -> np.ndarray:
    """The fanfare at each time in fanfares and a pop at each time in pops (seconds): stereo float32 at SR."""
    fan = fanfare()
    rng = np.random.default_rng(11)
    end = max(max(fanfares, default=0) + len(fan) / SR, max(pops, default=0) + 0.5)
    buf = np.zeros(int(end * SR) + 1, np.float32)
    for t in fanfares:
        _add(buf, t, fan)
    out = np.zeros((len(buf), 2), np.float32)
    out[:, 0] = out[:, 1] = buf
    for t in pops:  # each pop a little left or right, like the bursts on screen
        pop = firework_pop(rng)
        pan = rng.uniform(-0.6, 0.6)
        i = int(t * SR)
        j = min(len(buf), i + len(pop))
        out[i:j, 0] += pop[: j - i] * (1 - pan) / 2 * 2
        out[i:j, 1] += pop[: j - i] * (1 + pan) / 2 * 2
    return out
