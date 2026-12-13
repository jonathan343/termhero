"""The .chart text format (Moonscraper / Clone Hero).

    [Song] { Resolution = 192 ... }
    [SyncTrack] { 0 = TS 4   0 = B 120000 }
    [ExpertSingle] { 768 = N 0 96   768 = S 2 384 }

N types: 0-4 = green..orange, 5 = forced (HOPO flip), 6 = tap, 7 = open.
Modifiers (5, 6) don't matter in tap mode, so they are skipped. S 2 events mark
star power phrases for their difficulty.
"""

from __future__ import annotations

import math

from ..chart import (
    DIFFICULTIES,
    INSTRUMENTS,
    MAX_OFFSET,
    OPEN_LANE,
    Note,
    ParsedChart,
    TempoMap,
    clean_notes,
    merge_spans,
    span_index,
)
from . import decode_text

_SECTION_TO_TRACK = {
    f"{diff.title()}{suffix}": (inst, diff) for inst, (_, suffix, _, _) in INSTRUMENTS.items() for diff in DIFFICULTIES
}


def _sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1].strip(), [])
        elif line in ("{", "}"):
            continue
        elif current is not None:
            current.append(line)
    return sections


def _song_meta(sections: dict[str, list[str]]) -> dict[str, str]:
    meta: dict[str, str] = {}
    for line in sections.get("Song", []):
        key, sep, value = line.partition("=")
        if sep:
            meta[key.strip().lower()] = value.strip().strip('"')
    return meta


def song_section(data: bytes | str) -> dict[str, str]:
    """The [Song] section's values, with lowercase keys, without parsing any notes."""
    return _song_meta(_sections(decode_text(data) if isinstance(data, bytes) else data))


def parse_chart(data: bytes | str) -> ParsedChart:
    text = decode_text(data) if isinstance(data, bytes) else data
    sections = _sections(text)

    meta = _song_meta(sections)
    try:
        resolution = int(float(meta.get("resolution", 192)))
    except ValueError:
        resolution = 192
    try:
        offset = float(meta.get("offset", 0))
    except ValueError:
        offset = 0.0
    if not math.isfinite(offset) or abs(offset) > MAX_OFFSET:
        offset = 0.0

    tempos: list[tuple[int, float]] = []
    sigs: list[tuple[int, int, int]] = []
    end_tick = 0
    for line in sections.get("SyncTrack", []):
        parts = line.replace("=", " ").split()
        if len(parts) < 3:
            continue
        try:
            tick = int(parts[0])
            if parts[1] == "B":
                bpm_milli = int(parts[2])
                if bpm_milli > 0:
                    tempos.append((tick, 60_000_000_000 / bpm_milli))
            elif parts[1] == "TS":
                sigs.append((tick, int(parts[2]), int(parts[3]) if len(parts) > 3 else 2))
        except ValueError:
            continue
        end_tick = max(end_tick, tick)
    tempo = TempoMap(resolution, tempos, sigs)

    raw_tracks: dict[tuple[str, str], tuple[list[tuple[int, int, int]], list[tuple[int, int]]]] = {}
    for name, lines in sections.items():
        track = _SECTION_TO_TRACK.get(name)
        if track is None:
            continue
        notes: list[tuple[int, int, int]] = []
        star: list[tuple[int, int]] = []
        for line in lines:
            parts = line.replace("=", " ").split()
            if len(parts) < 4 or parts[1] not in ("N", "S"):
                continue
            try:
                tick, kind, length = int(parts[0]), int(parts[2]), int(parts[3])
            except ValueError:
                continue
            if parts[1] == "S":
                if kind == 2 and length > 0:
                    star.append((tick, tick + length))
                continue
            if 0 <= kind <= 4:
                lane = kind
            elif kind == 7:
                lane = OPEN_LANE
            else:
                continue
            notes.append((tick, lane, length))
            end_tick = max(end_tick, tick + length)
        if notes:
            raw_tracks[track] = (notes, star)

    tracks = {
        key: notes for key, (raw, star) in raw_tracks.items() if (notes := clean_notes(_to_notes(tempo, raw, star)))
    }
    return ParsedChart(tempo=tempo, tracks=tracks, end_tick=end_tick, metadata=meta, offset=offset)


def _to_notes(tempo: TempoMap, notes: list[tuple[int, int, int]], star: list[tuple[int, int]]) -> list[Note]:
    starts, ends = merge_spans(star)
    out = []
    for tick, lane, length in sorted(set(notes)):
        t = tempo.seconds(tick)
        dur = tempo.seconds(tick + length) - t if length > 0 else 0.0
        out.append(Note(time=t, lane=lane, dur=dur, phrase=span_index(starts, ends, tick)))
    return out
