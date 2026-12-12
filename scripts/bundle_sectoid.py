"""Build termhero's built-in songs from Sectoid's Frets on Fire song pack.

The songs, performances and charts are Copyright (c) 2006/2007 Carlos Viola
Iborra ("Sectoid") under the MIT license, as packaged by Debian
(fretsonfire-songs-sectoid). This script records exactly how the bundled
copies were made:

- audio files are copied unchanged;
- the chart's guitar track is named PART GUITAR (the original is named after
  the sequencer), and an Easy part is generated from Medium;
- song.ini gets tidy metadata;
- the MIT notice is kept next to each song.

Usage (from the repository root):

    curl -LO https://deb.debian.org/debian/pool/main/f/fretsonfire-songs-sectoid/fretsonfire-songs-sectoid_1.dfsg-4_all.deb
    mkdir deb && cd deb && ar x ../fretsonfire-songs-sectoid_1.dfsg-4_all.deb && tar -xf data.tar.xz && cd ..
    uv run python scripts/bundle_sectoid.py deb/usr/share/games/fretsonfire/data/songs/sectoid
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import mido

OUT = Path(__file__).resolve().parent.parent / "src" / "termhero" / "songs"

# (source folder, bundled folder, display name, genre). The prefix sets the order in the song list.
SONGS = [
    ("War of freedom", "01-war-of-freedom", "War of Freedom", "Metal"),
    ("Escape from chaosland", "02-escape-from-chaosland", "Escape from Chaosland", "Metal"),
    ("Metal madness", "03-metal-madness", "Metal Madness", "Metal"),
]

MEDIUM, EASY = 72, 60  # green note of each difficulty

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
an Easy part was generated from the Medium part, and song.ini was rewritten.
The audio is unchanged.
"""


def easy_from_medium(notes: list[tuple[int, int, int]], beat: int) -> list[tuple[int, int, int]]:
    """Easy part from Medium (start, end, lane) notes: three lanes (blue folds onto yellow),
    at most one note per beat, and sustains cut short of the next note."""
    kept: list[tuple[int, int, int]] = []
    for start, end, lane in sorted(notes):
        if kept and start - kept[-1][0] < beat:
            continue
        kept.append((start, end, min(lane, 2)))
    out = []
    for i, (start, end, lane) in enumerate(kept):
        if i + 1 < len(kept):
            end = min(end, kept[i + 1][0] - beat // 4)
        out.append((start, max(end, start + 1), lane))
    return out


def convert_chart(src: Path, dst: Path) -> int:
    mid = mido.MidiFile(src, clip=True)
    guitar = max(mid.tracks, key=lambda t: sum(1 for m in t if m.type == "note_on"))

    # Absolute-time events; collect Medium notes.
    events: list[tuple[int, int, mido.Message]] = []  # (tick, order, message)
    tick, open_notes, medium = 0, {}, []
    for msg in guitar:
        tick += msg.time
        if msg.type == "track_name":
            continue
        events.append((tick, len(events), msg))
        is_on = msg.type == "note_on" and msg.velocity > 0
        is_off = msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0)
        if MEDIUM <= getattr(msg, "note", -1) <= MEDIUM + 4:
            if is_on:
                open_notes[msg.note] = tick
            elif is_off and msg.note in open_notes:
                medium.append((open_notes.pop(msg.note), tick, msg.note - MEDIUM))

    easy = easy_from_medium(medium, mid.ticks_per_beat)
    for start, end, lane in easy:
        # Note-offs sort before note-ons at the same tick (order -1 vs. large).
        events.append((start, 10**9, mido.Message("note_on", note=EASY + lane, velocity=100, time=0)))
        events.append((end, -1, mido.Message("note_off", note=EASY + lane, velocity=0, time=0)))
    events.sort(key=lambda e: (e[0], e[1]))

    track = mido.MidiTrack([mido.MetaMessage("track_name", name="PART GUITAR", time=0)])
    last = 0
    for tick, _, msg in events:
        track.append(msg.copy(time=tick - last))
        last = tick
    mid.tracks[mid.tracks.index(guitar)] = track
    mid.save(dst)
    return len(easy)


def main(src_root: Path) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for src_name, folder, name, genre in SONGS:
        src, dst = src_root / src_name, OUT / folder
        if dst.exists():
            shutil.rmtree(dst)
        dst.mkdir()
        for stem in ("song.ogg", "guitar.ogg"):
            shutil.copyfile(src / stem, dst / stem)
        easy = convert_chart(src / "notes.mid", dst / "notes.mid")
        (dst / "song.ini").write_text(
            f"[song]\nname = {name}\nartist = Sectoid\ncharter = Sectoid\ngenre = {genre}\n"
            "year = 2007\n"
        )
        (dst / "LICENSE").write_text(LICENSE)
        print(f"{folder}: {easy} easy notes")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
