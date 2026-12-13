"""Build termhero's built-in songs from Sectoid's Frets on Fire song pack.

The songs, performances and charts are Copyright (c) 2006/2007 Carlos Viola
Iborra ("Sectoid") under the MIT license, as packaged by Debian
(fretsonfire-songs-sectoid). This script records exactly how the bundled
copies were made:

- audio files are copied unchanged;
- the chart's guitar track is named PART GUITAR (the original is named after
  the sequencer), and the missing lower difficulties are generated: Easy from
  Medium, or for Feelings, which has only Hard and Expert, Medium from Hard
  and Easy from that;
- song.ini gets tidy metadata, with the audio's length and a preview start
  (the loudest stretch, or a section picked by ear);
- the MIT notice is kept next to each song.

Usage (from the repository root):

    curl -LO https://deb.debian.org/debian/pool/main/f/fretsonfire-songs-sectoid/fretsonfire-songs-sectoid_1.dfsg-6_all.deb
    mkdir deb && cd deb && ar x ../fretsonfire-songs-sectoid_1.dfsg-6_all.deb && tar -xf data.tar.xz && cd ..
    uv run python scripts/bundle_sectoid.py deb/usr/share/games/fretsonfire/data/songs/sectoid

An optional second argument writes the songs somewhere other than
src/termhero/songs, to compare a rebuild with the bundled copies.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import mido
import soundfile as sf

OUT = Path(__file__).resolve().parent.parent / "src" / "termhero" / "songs"

# (source folder, bundled folder, display name, genre or None, preview start in ms).
# The prefix sets the order in the song list.
SONGS = [
    ("War of freedom", "01-war-of-freedom", "War of Freedom", "Metal", 96000),
    ("Escape from chaosland", "02-escape-from-chaosland", "Escape from Chaosland", "Metal", 93000),
    ("Metal madness", "03-metal-madness", "Metal Madness", "Metal", 31000),
    ("Feelings", "04-feelings", "Feelings", None, 52000),  # unlabelled in the pack; loudest from 0:52
]

HARD, MEDIUM, EASY = 84, 72, 60  # green note of each difficulty

LICENSE = """\
The song, performance and chart are Copyright (c) 2006/2007 Carlos Viola
Iborra (Sectoid) <karuritosu@gmail.com>.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.

Modifications for termhero: the chart's guitar track was renamed PART GUITAR,
{generated}, and song.ini was rewritten.
The audio is unchanged.
"""


def reduce_part(notes: list[tuple[int, int, int]], gap: int, lanes: int, beat: int) -> list[tuple[int, int, int]]:
    """An easier part from (start, end, lane) notes: at most `lanes` lanes (higher ones fold onto
    the top one), notes at least `gap` ticks apart, and sustains cut short of the next note."""
    kept: list[tuple[int, int, int]] = []
    for start, end, lane in sorted(notes):
        if kept and start - kept[-1][0] < gap:
            continue
        kept.append((start, end, min(lane, lanes - 1)))
    out = []
    for i, (start, end, lane) in enumerate(kept):
        if i + 1 < len(kept):
            end = min(end, kept[i + 1][0] - beat // 4)
        out.append((start, max(end, start + 1), lane))
    return out


def convert_chart(src: Path, dst: Path) -> tuple[dict[str, int], str]:
    """Rename the guitar track and add the missing difficulties. Returns the generated parts'
    note counts and a description of what was generated, for the license."""
    mid = mido.MidiFile(src, clip=True)
    guitar = max(mid.tracks, key=lambda t: sum(1 for m in t if m.type == "note_on"))
    beat = mid.ticks_per_beat

    # Absolute-time events; collect each difficulty's notes.
    events: list[tuple[int, int, mido.Message]] = []  # (tick, order, message)
    tick, open_notes = 0, {}
    parts: dict[int, list[tuple[int, int, int]]] = {HARD: [], MEDIUM: [], EASY: []}
    for msg in guitar:
        tick += msg.time
        if msg.type == "track_name":
            continue
        events.append((tick, len(events), msg))
        is_on = msg.type == "note_on" and msg.velocity > 0
        is_off = msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0)
        base = next((b for b in parts if b <= getattr(msg, "note", -1) <= b + 4), None)
        if base is None:
            continue
        if is_on:
            open_notes[msg.note] = tick
        elif is_off and msg.note in open_notes:
            parts[base].append((open_notes.pop(msg.note), tick, msg.note - base))

    # One note a beat on four lanes, or one every beat on three lanes for Easy from Medium,
    # which is how the original three songs' Easy parts were made.
    generated: dict[int, list[tuple[int, int, int]]] = {}
    if parts[MEDIUM]:
        generated[EASY] = reduce_part(parts[MEDIUM], beat, 3, beat)
        about = "an Easy part was generated from the Medium part"
    else:
        generated[MEDIUM] = reduce_part(parts[HARD], beat, 4, beat)
        generated[EASY] = reduce_part(generated[MEDIUM], 2 * beat, 3, beat)
        about = "Medium and Easy parts were generated from the Hard part"
    for base, notes in generated.items():
        for start, end, lane in notes:
            # Note-offs sort before note-ons at the same tick (order -1 vs. large).
            events.append((start, 10**9, mido.Message("note_on", note=base + lane, velocity=100, time=0)))
            events.append((end, -1, mido.Message("note_off", note=base + lane, velocity=0, time=0)))
    events.sort(key=lambda e: (e[0], e[1]))

    track = mido.MidiTrack([mido.MetaMessage("track_name", name="PART GUITAR", time=0)])
    last = 0
    for tick, _, msg in events:
        track.append(msg.copy(time=tick - last))
        last = tick
    mid.tracks[mid.tracks.index(guitar)] = track
    mid.save(dst)
    names = {MEDIUM: "medium", EASY: "easy"}
    return {names[b]: len(n) for b, n in generated.items()}, about


def main(src_root: Path, out: Path = OUT) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for src_name, folder, name, genre, preview in SONGS:
        src, dst = src_root / src_name, out / folder
        if dst.exists():
            shutil.rmtree(dst)
        dst.mkdir()
        for stem in ("song.ogg", "guitar.ogg"):
            shutil.copyfile(src / stem, dst / stem)
        counts, about = convert_chart(src / "notes.mid", dst / "notes.mid")
        length = round(sf.info(dst / "song.ogg").duration * 1000)
        (dst / "song.ini").write_text(
            f"[song]\nname = {name}\nartist = Sectoid\ncharter = Sectoid\n"
            + (f"genre = {genre}\n" if genre else "")
            + "year = 2007\n"
            f"song_length = {length}\npreview_start_time = {preview}\n"
        )
        (dst / "LICENSE").write_text(LICENSE.format(generated=about))
        print(f"{folder}: " + ", ".join(f"{n} {d} notes" for d, n in counts.items()))


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    main(Path(sys.argv[1]), *(Path(a) for a in sys.argv[2:]))
