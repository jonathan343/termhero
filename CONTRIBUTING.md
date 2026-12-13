# Contributing to termhero

Thanks for helping. Bug reports, song compatibility reports and pull requests
are all welcome.

## Development setup

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) on macOS,
Linux or Windows.

```sh
git clone https://github.com/jonathan343/termhero.git
cd termhero
uv sync
uv run termhero
```

Useful while developing:

```sh
uv run termhero --null-audio --autoplay   # silent, plays itself: check rendering and timing
uv run termhero keytest                   # show the key events your terminal sends
uv run termhero path/to/songs             # play songs from a specific folder or .sng file
```

## Checks

CI runs these on every pull request; run them before you push:

```sh
uv run pytest
uv run ruff check
uv run ruff format --check
```

The tests generate their own songs (`.chart`, `.mid` and `.sng`, with Opus, Ogg
and WAV audio) from the built-in demo, so they need no downloads or audio
device.

## Demo GIF

`docs/demo.gif`, the GIF at the top of the README, is recorded with
[VHS](https://github.com/charmbracelet/vhs) from `docs/demo.tape`. Re-record it
after visible changes to the song list or the play screen:

```sh
vhs docs/demo.tape
```

The song plays through your speakers while it records.

## Changelog

termhero uses [jmeslog](https://github.com/jamesls/jmeslog) to collect changelog
entries. For any change players would notice, add an entry in your pull
request:

```sh
uv run jmeslog new-change -t feature -c songs -d "Play zipped songs without extracting them."
```

Types are `feature`, `enhancement` and `bugfix`. Commit the file it creates in
`.changes/next-release/`.

## Releasing

1. Collect the pending entries into a release and regenerate the changelog:

   ```sh
   uv run jmeslog new-release --release-version X.Y.Z
   uv run jmeslog render -t CHANGELOG > CHANGELOG.md
   ```

2. Set `version = "X.Y.Z"` in `pyproject.toml` and run `uv lock`.
3. Commit, then tag and push: `git tag vX.Y.Z && git push origin main vX.Y.Z`.

The `Release` workflow builds the package and publishes it to PyPI with trusted
publishing.

## How it works

Three things make a terminal rhythm game hard, and each has its own module:

1. **Timing** (`audio.py`): the audio stream is the master clock. Every audio
   callback records which samples the device asked for and when, and the song
   time is derived from that, so notes stay in sync with what you hear even if
   frames are late.
2. **Holding keys** (`term.py`): terminals normally report only key presses.
   termhero enables the kitty keyboard protocol to get releases too, so
   sustains work, and falls back to taps elsewhere.
3. **Smooth graphics** (`render.py`, `game.py`): notes are drawn with
   eighth-block characters for sub-cell positions, and only changed rows are
   redrawn, inside synchronized-output brackets to avoid tearing.

```text
src/termhero/
  __init__.py  command line
  audio.py     playback, guitar-stem muting, song clock
  term.py      raw terminal mode, kitty keyboard protocol, key parser, keytest
  render.py    cell canvas and diffing presenter
  game.py      game loop, judging, sustains, HUD, song list, track picker, results
  chart.py     format-independent model: Note, TempoMap, ParsedChart, Song
  library.py   song discovery and loading
  mixdown.py   streaming audio decoding, resampling and mixing
  formats/     song.ini, .chart, .mid and .sng readers, Ogg Opus repair
  settings.py  settings saved between runs
  synth.py     generated demo song
  songs/       built-in songs
tests/         pytest suite; helpers.py writes the demo song in every format
scripts/       maintenance scripts
```

## Built-in songs

The built-in songs come from Sectoid's Frets on Fire song pack, released under
the MIT license and packaged by Debian as `fretsonfire-songs-sectoid`.
`scripts/bundle_sectoid.py` rebuilds `src/termhero/songs/` from that pack: it
copies the audio unchanged, names the chart's guitar track, generates the
missing lower difficulties (Easy from Medium, or Medium and Easy from Hard),
writes `song.ini` with each song's length and preview start, and keeps the
license in each song folder. Its docstring has the download and extraction
commands, and a rebuild reproduces the bundled songs exactly.

New built-in songs must be licensed for redistribution, such as MIT, CC0 or
CC BY. Include their license and credit them in the README.
