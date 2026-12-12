"""notes.mid (Rock Band / Clone Hero MIDI charts).

Each instrument is a track named e.g. "PART GUITAR". Five-fret notes sit at
fixed pitches per difficulty (Expert green = 96 ... orange = 100; Hard is 12
lower, and so on). Open notes are either pitch base-1 when the track has an
[ENHANCED_OPENS] text event, or green notes inside a Phase Shift SysEx
"open" phrase. The tempo map comes from set_tempo events (normally track 0).
"""

from __future__ import annotations

import io
from bisect import bisect_right

import mido

from ..chart import DIFFICULTIES, INSTRUMENTS, OPEN_LANE, Note, ParsedChart, TempoMap

_GREEN = {"expert": 96, "hard": 84, "medium": 72, "easy": 60}
_SYSEX_DIFF = {"easy": 0, "medium": 1, "hard": 2, "expert": 3}
# "All difficulties" is 0xFF in the file, but mido's clip=True turns data bytes into 0x7F.
_SYSEX_ALL = (0xFF, 0x7F)
_TRACK_TO_INSTRUMENT = {name: inst for inst, (_, _, names, _) in INSTRUMENTS.items() for name in names}


def parse_midi(data: bytes, sustain_cutoff: int | None = None) -> ParsedChart:
    mid = mido.MidiFile(file=io.BytesIO(data), clip=True)
    resolution = mid.ticks_per_beat
    # Sustains shorter than a 1/12 step are treated as taps unless song.ini overrides.
    cutoff = sustain_cutoff if sustain_cutoff and sustain_cutoff > 0 else resolution // 3

    tempos: list[tuple[int, float]] = []
    sigs: list[tuple[int, int, int]] = []
    parsed_tracks: dict[str, tuple[list[tuple[int, int, int]], bool, list[tuple[int, int, int]]]] = {}
    end_tick = 0

    for track in mid.tracks:
        tick = 0
        inst = _TRACK_TO_INSTRUMENT.get(track.name.strip().upper())
        active: dict[int, int] = {}
        notes: list[tuple[int, int, int]] = []  # (start, end, pitch)
        sysex_open: list[tuple[int, int, int]] = []  # (diff, start, end)
        open_starts: dict[int, int] = {}
        enhanced_opens = False
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo":
                tempos.append((tick, float(msg.tempo)))
            elif msg.type == "time_signature":
                exp = max(0, msg.denominator.bit_length() - 1)
                sigs.append((tick, msg.numerator, exp))
            if inst is None:
                end_tick = max(end_tick, tick)
                continue
            if msg.type == "note_on" and msg.velocity > 0:
                if msg.note in active:  # overlapping duplicate: close the old one
                    notes.append((active.pop(msg.note), tick, msg.note))
                active[msg.note] = tick
            elif msg.type in ("note_off", "note_on"):
                start = active.pop(msg.note, None)
                if start is not None:
                    notes.append((start, tick, msg.note))
            elif msg.type == "text" and "ENHANCED_OPENS" in msg.text.upper():
                enhanced_opens = True
            elif msg.type == "sysex":
                d = msg.data
                # 'P' 'S' 0x00 <type=0 phrase> <difficulty> <modifier=1 open> <1 start / 0 end>
                if len(d) >= 7 and d[0] == 0x50 and d[1] == 0x53 and d[2] == 0 and d[3] == 0 and d[5] == 1:
                    if d[6] == 1:
                        open_starts[d[4]] = tick
                    elif d[4] in open_starts:
                        sysex_open.append((d[4], open_starts.pop(d[4]), tick))
            end_tick = max(end_tick, tick)
        for pitch, start in active.items():
            notes.append((start, start, pitch))
        if inst is not None and inst not in parsed_tracks:
            parsed_tracks[inst] = (notes, enhanced_opens, sysex_open)

    tempo = TempoMap(resolution, tempos, sigs)
    tracks: dict[tuple[str, str], list[Note]] = {}
    for inst, (notes, enhanced_opens, sysex_open) in parsed_tracks.items():
        for diff in DIFFICULTIES:
            green = _GREEN[diff]
            starts, ends = _merge_phrases([(s, e) for d, s, e in sysex_open if d == _SYSEX_DIFF[diff] or d in _SYSEX_ALL])
            out: set[tuple[int, int, int]] = set()
            for start, end, pitch in notes:
                lane = pitch - green
                if lane == -1 and enhanced_opens:
                    lane = OPEN_LANE
                elif lane == 0 and _in_phrase(starts, ends, start):
                    lane = OPEN_LANE
                elif not 0 <= lane <= 4:
                    continue
                length = end - start
                out.add((start, lane, length if length > cutoff else 0))
            if out:
                tracks[(inst, diff)] = [
                    Note(
                        time=tempo.seconds(s),
                        lane=lane,
                        dur=tempo.seconds(s + length) - tempo.seconds(s) if length else 0.0,
                    )
                    for s, lane, length in sorted(out)
                ]
    return ParsedChart(tempo=tempo, tracks=tracks, end_tick=end_tick)


def _merge_phrases(phrases: list[tuple[int, int]]) -> tuple[list[int], list[int]]:
    """Sort and merge overlapping [start, end) phrases into parallel start/end lists."""
    starts: list[int] = []
    ends: list[int] = []
    for s, e in sorted(phrases):
        if starts and s <= ends[-1]:
            ends[-1] = max(ends[-1], e)
        else:
            starts.append(s)
            ends.append(e)
    return starts, ends


def _in_phrase(starts: list[int], ends: list[int], tick: int) -> bool:
    i = bisect_right(starts, tick) - 1
    return i >= 0 and tick < ends[i]
