# term-hero (prototype)

A terminal rhythm game spike. It exists to test the risky parts before building the real thing:

1. **Audio-clock sync**: the audio stream is the master clock (`audio.py`).
2. **Key press and release in the terminal**: kitty keyboard protocol, with a tap-only fallback (`term.py`).
3. **Smooth note highway in a terminal**: eighth-block sub-cell rendering, diff-only redraws, synchronized output (`render.py`, `game.py`).

It ships with three songs (see [Built-in songs](#built-in-songs)), plays Clone Hero songs, and has a generated demo song. The demo is made in code (`synth.py`), so its music and chart are in sync by construction.

## Run

```sh
uv run termhero                 # song list: built-in songs, the demo, and songs from the default folders
uv run termhero ~/Songs x.sng   # or point it at song folders, .sng files, or directories of them
uv run termhero keytest         # see exactly which key events your terminal sends
uvx --from . termhero           # the eventual `uvx termhero` experience
```

Default song folders (the ones that exist are scanned): `$TERMHERO_SONGS` (`:`-separated), `~/.termhero/songs`, `~/Clone Hero/Songs`, `~/Documents/Clone Hero/Songs`, `~/.clonehero/Songs`.

Options: `--offset MS`, `--speed SECONDS`, `--no-kitty` (force tap-only), `--autoplay`, `--null-audio`.

Your audio offset, note speed and last instrument/difficulty are saved to `~/.termhero/settings.json` (or `$TERMHERO_HOME/settings.json`) after each song and on quit. `--offset` and `--speed` override the saved values.

## Clone Hero songs

Supported:

- Song folders with `notes.chart` or `notes.mid`, `song.ini`, and audio stems (`song`, `guitar`, `bass`, `rhythm`, `keys`, `drums[_1-4]`, `vocals[_1-2]`, `crowd` as `.opus`, `.ogg`, `.mp3`, `.wav` or `.flac`).
- `.sng` single-file packages.
- Original Frets on Fire songs, whose MIDI guitar track has no part name.
- 5-fret Guitar, Bass, Rhythm, Guitar Co-op and Keys, on every difficulty. Open notes are played with the space bar.
- Tempo and time-signature changes, `song.ini` `delay` and `.chart` `Offset`, and the `.mid` sustain cutoff (including `sustain_cutoff_threshold`).
- The instrument's own stem (for example `guitar.ogg` for Guitar) is muted when you miss.

Not yet supported: drums, 6-fret, star power, HOPO/tap rules (every note is pressed), and zipped songs (extract them first).

## Built-in songs

| Song | Artist | Difficulties |
| --- | --- | --- |
| War of Freedom | Sectoid | Easy, Medium, Hard, Expert |
| Escape from Chaosland | Sectoid | Easy, Medium, Hard, Expert |
| Metal Madness | Sectoid | Easy, Medium, Hard, Expert |

The songs, performances and charts are Copyright (c) 2006/2007 Carlos Viola Iborra (Sectoid), released for Frets on Fire under the MIT license (via Debian's `fretsonfire-songs-sectoid` package). Each song folder in `src/termhero/songs/` keeps the license. For termhero the Easy charts were generated from Medium and the metadata tidied; the audio is unchanged. `scripts/bundle_sectoid.py` rebuilds them from the original pack.

## Controls

| Key | Action |
|---|---|
| `A S D F G` | lanes |
| `space` | open notes |
| `-` / `=` | audio offset −/+ 5 ms |
| `c` | auto-calibrate: shift the offset by your mean error over the last ~30 hits |
| `↑` / `↓` (in song), `[` / `]` | note speed |
| `/` | search the song list |
| `q` | end song / back / quit |

## Calibrating

Play about 20 notes, watch the `error` line and histogram in the HUD, and press `c`. A positive mean error means you hit late, which usually means the audio reaches your ears later than the clock assumes (Bluetooth headphones add 150 ms or more).

## Layout

```
src/termhero/
  __init__.py  CLI entry (argparse)
  audio.py     miniaudio playback, lead-stem muting, song clock
  term.py      raw tty, kitty keyboard protocol probe/push/pop, key parser, keytest
  render.py    cell canvas + diffing presenter
  game.py      loop, judging, sustains, HUD, song list, track picker, results
  chart.py     format-agnostic model: Note, TempoMap, ParsedChart, Song
  library.py   song discovery, audio stem decoding/mixing, loading
  formats/     song.ini, .chart, .mid and .sng readers
  settings.py  settings saved between runs
  synth.py     procedural demo song + chart
tests/         pytest suite; helpers.py exports the demo song as .chart/.mid/.sng fixtures
```
