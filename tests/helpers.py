"""Build Clone Hero-format fixtures from the generated demo song (known ground truth)."""

from __future__ import annotations

from pathlib import Path

import mido
import numpy as np
import soundfile as sf

from termhero.chart import OPEN_LANE, Song
from termhero.formats.sng import write_sng
from termhero.synth import demo_song

BPM = 140.0


def song() -> Song:
    return demo_song(bpm=BPM)


def to_ticks(t: float, res: int) -> int:
    return round(t / (60 / BPM) * res)


def chart_text(s: Song, res: int = 192, section: str = "ExpertSingle", offset: float = 0.0) -> str:
    lines = [
        "[Song]", "{", '  Name = "Pentatonic Panic"', f"  Resolution = {res}", f"  Offset = {offset}", "}",
        "[SyncTrack]", "{", "  0 = TS 4", f"  0 = B {int(BPM * 1000)}", "}",
        "[Events]", "{", '  0 = E "section Intro"', "}",
        f"[{section}]", "{",
    ]  # fmt: skip
    for n in s.notes:
        fret = 7 if n.lane == OPEN_LANE else n.lane
        lines.append(f"  {to_ticks(n.time, res)} = N {fret} {to_ticks(n.dur, res) if n.dur else 0}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def midi_bytes(s: Song, res: int = 480, track_name: str = "PART GUITAR") -> bytes:
    mid = mido.MidiFile(type=1, ticks_per_beat=res)
    tempo = mido.MidiTrack()
    tempo.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(BPM), time=0))
    tempo.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))
    mid.tracks.append(tempo)
    events: list[tuple[int, int, mido.Message]] = []
    for n in s.notes:
        start = to_ticks(n.time, res)
        length = to_ticks(n.dur, res) if n.dur else res // 8  # short = tap (under the 1/12 cutoff)
        events.append((start, 1, mido.Message("note_on", note=96 + n.lane, velocity=100)))
        events.append((start + length, 0, mido.Message("note_off", note=96 + n.lane, velocity=0)))
    mid.tracks.append(_track(track_name, events))
    import io

    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


def _track(name: str, events: list[tuple[int, int, mido.Message]]) -> mido.MidiTrack:
    tr = mido.MidiTrack()
    tr.append(mido.MetaMessage("track_name", name=name, time=0))
    last = 0
    for tick, _, msg in sorted(events, key=lambda e: (e[0], e[1])):
        tr.append(msg.copy(time=tick - last))
        last = tick
    return tr


def wav_bytes(audio: np.ndarray, rate: int, fmt: str = "WAV", subtype: str | None = None) -> bytes:
    import io

    buf = io.BytesIO()
    # Chunked: libsndfile segfaults encoding a long Vorbis stream in a single write.
    with sf.SoundFile(buf, "w", rate, audio.shape[1], format=fmt, subtype=subtype) as f:
        for i in range(0, len(audio), 16384):
            f.write(audio[i : i + 16384])
    return buf.getvalue()


def resample(audio: np.ndarray, src: int, dst: int) -> np.ndarray:
    n = int(len(audio) * dst / src)
    x, xp = np.arange(n) / dst, np.arange(len(audio)) / src
    return np.stack([np.interp(x, xp, audio[:, c]) for c in range(audio.shape[1])], axis=1).astype(np.float32)


def write_folder(d: Path, s: Song, chart: str = "chart", ini_extra: str = "", stems: str = "ogg+opus") -> Path:
    """song.ogg (44.1k vorbis) + guitar.opus (48k) by default, to exercise decoding and resampling."""
    d.mkdir(parents=True, exist_ok=True)
    (d / "song.ini").write_text(f"[Song]\nname = Pentatonic Panic\nartist = Test Band\ncharter = tests\n{ini_extra}")
    if chart == "chart":
        (d / "notes.chart").write_text(chart_text(s))
    else:
        (d / "notes.mid").write_bytes(midi_bytes(s))
    if stems == "ogg+opus":
        (d / "song.ogg").write_bytes(wav_bytes(s.backing, s.sample_rate, "OGG", "VORBIS"))
        (d / "guitar.opus").write_bytes(wav_bytes(resample(s.lead, s.sample_rate, 48000), 48000, "OGG", "OPUS"))
    else:
        (d / "song.wav").write_bytes(wav_bytes(s.backing, s.sample_rate))
        (d / "guitar.wav").write_bytes(wav_bytes(s.lead, s.sample_rate))
    return d


def write_sng_file(path: Path, s: Song) -> Path:
    write_sng(
        path,
        {"name": "Pentatonic Panic", "artist": "Sng Band", "charter": "tests", "delay": "0"},
        {
            "notes.chart": chart_text(s).encode(),
            "song.wav": wav_bytes(s.backing, s.sample_rate),
            "guitar.wav": wav_bytes(s.lead, s.sample_rate),
        },
        mask=bytes([0xA5, 0x13, 0x77, 0x00, 0xFF, 0x42, 0x09, 0x88, 0x10, 0x20, 0x30, 0x40, 0x50, 0x60, 0x70, 0x80]),
    )
    return path
