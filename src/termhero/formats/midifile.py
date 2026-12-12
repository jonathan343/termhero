"""notes.mid (Rock Band / Clone Hero MIDI charts).

Each instrument is a track named e.g. "PART GUITAR". Five-fret notes sit at
fixed pitches per difficulty (Expert green = 96 ... orange = 100; Hard is 12
lower, and so on). Open notes are either pitch base-1 when the track has an
[ENHANCED_OPENS] text event, or green notes inside a Phase Shift SysEx
"open" phrase. Star power phrases are note 116 spans (note 103 in older charts
that have no 116), shared by all difficulties. The tempo map comes from set_tempo
events (normally track 0).
"""

from __future__ import annotations

import io
import struct
from bisect import bisect_right

import mido

from ..chart import (
    DIFFICULTIES,
    INSTRUMENTS,
    OPEN_LANE,
    Note,
    ParsedChart,
    TempoMap,
    clean_notes,
    merge_spans,
    span_index,
)

_GREEN = {"expert": 96, "hard": 84, "medium": 72, "easy": 60}
_SYSEX_DIFF = {"easy": 0, "medium": 1, "hard": 2, "expert": 3}
# "All difficulties" is 0xFF in the file, but mido's clip=True turns data bytes into 0x7F.
_SYSEX_ALL = (0xFF, 0x7F)
_STAR_POWER, _OLD_STAR_POWER = 116, 103
_TRACK_TO_INSTRUMENT = {name: inst for inst, (_, _, names, _) in INSTRUMENTS.items() for name in names}


def parse_midi(data: bytes, sustain_cutoff: int | None = None) -> ParsedChart:
    check_structure(data)
    mid = mido.MidiFile(file=io.BytesIO(data), clip=True)
    resolution = mid.ticks_per_beat
    # Sustains shorter than a 1/12 step are treated as taps unless song.ini overrides.
    cutoff = sustain_cutoff if sustain_cutoff and sustain_cutoff > 0 else resolution // 3

    tempos: list[tuple[int, float]] = []
    sigs: list[tuple[int, int, int]] = []
    parsed_tracks: dict[str, tuple[list[tuple[int, int, int]], bool, list[tuple[int, int, int]]]] = {}
    end_tick = 0

    instruments = [_TRACK_TO_INSTRUMENT.get(track.name.strip().upper()) for track in mid.tracks]
    if not any(instruments) and (fallback := _frets_on_fire_guitar_track(mid)) is not None:
        instruments[fallback] = "guitar"

    for track, inst in zip(mid.tracks, instruments, strict=True):
        tick = 0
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
        star = [(s, e) for s, e, p in notes if p == _STAR_POWER]
        star = star or [(s, e) for s, e, p in notes if p == _OLD_STAR_POWER]
        star_starts, star_ends = merge_spans(star)
        for diff in DIFFICULTIES:
            green = _GREEN[diff]
            starts, ends = _merge_phrases(
                [(s, e) for d, s, e in sysex_open if d == _SYSEX_DIFF[diff] or d in _SYSEX_ALL]
            )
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
            converted = clean_notes(
                [
                    Note(
                        time=tempo.seconds(s),
                        lane=lane,
                        dur=tempo.seconds(s + length) - tempo.seconds(s) if length else 0.0,
                        phrase=span_index(star_starts, star_ends, s),
                    )
                    for s, lane, length in sorted(out)
                ]
            )
            if converted:
                tracks[(inst, diff)] = converted
    return ParsedChart(tempo=tempo, tracks=tracks, end_tick=end_tick)


_GUITAR_PITCHES = {g + lane for g in _GREEN.values() for lane in range(5)}


def _frets_on_fire_guitar_track(mid: mido.MidiFile) -> int | None:
    """Original Frets on Fire charts (2006-2008) predate track names: the guitar part is
    whichever track has notes in the difficulty ranges, often named after the sequencer
    ("Sampler (MIDI)") or not named at all. Pick the track with the most such notes."""
    best, best_count = None, 0
    for i, track in enumerate(mid.tracks):
        count = sum(1 for m in track if m.type == "note_on" and m.velocity and m.note in _GUITAR_PITCHES)
        if count > best_count:
            best, best_count = i, count
    return best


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


# -- framing check --------------------------------------------------------------
# mido decodes variable-length numbers of any length by repeatedly shifting a
# growing integer, so a long run of continuation bytes takes quadratic time. A
# linear pass over the chunk and event framing (mirroring mido's running-status
# rules) rejects such files first. Real files never use more than 4 bytes.

_SYSTEM_MESSAGE_SIZE = {0xF1: 2, 0xF2: 3, 0xF3: 2, 0xF6: 1, 0xF8: 1, 0xFA: 1, 0xFB: 1, 0xFC: 1, 0xFE: 1}


def check_structure(data: bytes) -> None:
    if data[:4] != b"MThd":
        raise ValueError("not a MIDI file")
    pos = 0
    while pos + 8 <= len(data):
        (length,) = struct.unpack_from(">I", data, pos + 4)
        end = pos + 8 + length
        if end > len(data):
            raise ValueError("truncated MIDI chunk")
        if data[pos : pos + 4] == b"MTrk":
            _check_track(data, pos + 8, end)
        pos = end


def _vlq(data: bytes, p: int, end: int) -> tuple[int, int]:
    value = 0
    for _ in range(4):
        if p >= end:
            raise ValueError("truncated MIDI event")
        b = data[p]
        p += 1
        value = (value << 7) | (b & 0x7F)
        if b < 0x80:
            return value, p
    raise ValueError("malformed MIDI variable-length number")


def _check_track(data: bytes, p: int, end: int) -> None:
    last_status: int | None = None
    while p < end:
        _, p = _vlq(data, p, end)  # delta time
        if p >= end:
            raise ValueError("truncated MIDI event")
        status = data[p]
        p += 1
        peeked = 0
        if status < 0x80:
            if last_status is None:
                raise ValueError("MIDI running status without a status byte")
            status, peeked = last_status, 1
        elif status != 0xFF:
            last_status = status  # meta events don't set running status (as in mido)
        if status == 0xFF:
            p += 1  # meta type
            length, p = _vlq(data, p, end)
            p += length
        elif status in (0xF0, 0xF7):
            length, p = _vlq(data, p, end)
            p += length
        else:
            if status < 0xF0:
                size = 2 if 0xC0 <= status < 0xE0 else 3
            elif status in _SYSTEM_MESSAGE_SIZE:
                size = _SYSTEM_MESSAGE_SIZE[status]
            else:
                raise ValueError(f"invalid MIDI status byte 0x{status:02x}")
            p += size - 1 - peeked
        if p > end:
            raise ValueError("truncated MIDI event")
