# term-hero (prototype)

A terminal rhythm game spike. It exists to test the risky parts before building the real thing:

1. **Audio-clock sync**: the audio stream is the master clock (`audio.py`).
2. **Key press and release in the terminal**: kitty keyboard protocol, with a tap-only fallback (`term.py`).
3. **Smooth note highway in a terminal**: eighth-block sub-cell rendering, diff-only redraws, synchronized output (`render.py`, `game.py`).

The demo song is generated in code (`synth.py`), so the music and chart are in sync by construction and need no download.

## Run

```sh
uv run termhero            # play
uv run termhero keytest    # see exactly which key events your terminal sends
uvx --from . termhero      # the eventual `uvx termhero` experience
```

Options: `--offset MS`, `--speed SECONDS`, `--no-kitty` (force tap-only), `--autoplay`, `--null-audio`.

## Controls

| Key | Action |
|---|---|
| `A S D F G` | lanes |
| `-` / `=` | audio offset −/+ 5 ms |
| `c` | auto-calibrate: shift the offset by your mean error over the last ~30 hits |
| `↑` / `↓` | note speed |
| `q` | end song (results) / quit from menus |

## Calibrating

Play about 20 notes, watch the `error` line and histogram in the HUD, and press `c`. A positive mean error means you hit late, which usually means the audio reaches your ears later than the clock assumes (Bluetooth headphones add 150 ms or more).

## Layout

```
src/termhero/
  __init__.py  CLI entry (argparse)
  audio.py     miniaudio playback, lead-stem muting, song clock
  term.py      raw tty, kitty keyboard protocol probe/push/pop, key parser, keytest
  render.py    cell canvas + diffing presenter
  game.py      loop, judging, sustains, HUD, title/results screens
  chart.py     format-agnostic Note model
  synth.py     procedural demo song + chart
```
