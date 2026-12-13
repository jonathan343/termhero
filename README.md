# termhero

[![PyPI version](https://img.shields.io/pypi/v/termhero.svg)](https://pypi.org/project/termhero/)
[![Python versions](https://img.shields.io/pypi/pyversions/termhero.svg)](https://pypi.org/project/termhero/)
[![CI](https://github.com/jonathan343/termhero/actions/workflows/ci.yml/badge.svg)](https://github.com/jonathan343/termhero/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/jonathan343/termhero)](https://github.com/jonathan343/termhero/blob/main/LICENSE)

A guitar rhythm game for your terminal. Notes scroll down a five-lane highway
and you play them on your keyboard, in time with the music. It comes with three
songs and plays your Clone Hero songs too.

<p align="center">
  <img src="https://raw.githubusercontent.com/jonathan343/termhero/main/docs/demo.gif" alt="termhero playing War of Freedom on Expert: colored notes scroll down a five-lane highway next to the score, streak and timing HUD" width="862">
</p>

> [!NOTE]
> termhero is an independent, community-made game. It isn't affiliated with or
> endorsed by the makers of Guitar Hero or Clone Hero.

## Quick start

With [uv](https://docs.astral.sh/uv/getting-started/installation/) installed:

```sh
uvx termhero
```

uv downloads termhero and a suitable Python the first time, then starts in
seconds. To install it as a regular command instead:

```sh
uv tool install termhero    # or: pipx install termhero
termhero
```

Pick a song with the arrow keys and `enter`, choose a difficulty, and play the
notes as they cross the line at the bottom of the highway.

## Features

- **Four built-in songs**, each charted from Easy to Expert.
- **Your Clone Hero library**: song folders and `.sng` files for Guitar, Bass,
  Rhythm, Guitar Co-op and Keys, found automatically in the usual places.
- **Real held notes**: termhero reads key presses and releases, so you hold
  sustains for as long as they last, like on a guitar controller.
- **Tight timing**: the clock follows the audio stream itself, and a built-in
  calibration measures your speaker or headphone delay.
- **Star power**: complete the marked phrases to charge a meter, then press
  Enter to double your multiplier. Songs that don't mark star power get it too.
- **Feedback you can hear**: miss a note and the guitar drops out of the mix.
- **Smooth graphics**: 60 fps with sub-cell note positions, drawn entirely
  with text.

## Requirements

- macOS, Linux, or Windows 10 or newer.
- Python 3.11 or newer. `uvx` installs one for you if needed.
- A terminal with true color, 80 × 24 or larger for the full HUD. A compact
  layout fits in 40 × 16.
- For held notes, a terminal that supports the
  [kitty keyboard protocol](https://sw.kovidgoyal.net/kitty/keyboard-protocol/),
  such as kitty, Ghostty, WezTerm, foot or Alacritty. On Windows, every
  terminal works, including Windows Terminal and the classic console. In other
  terminals, such as macOS Terminal, termhero falls back to taps and held notes
  complete on their own. Run `termhero keytest` to see what your terminal
  reports.

## How to play

| Key | Action |
| --- | --- |
| `A` `S` `D` `F` `G` | the five lanes, green to orange |
| `space` | open notes (purple bars across the highway) |
| `-` / `=` | audio offset −/+ 5 ms |
| `c` | calibrate: shift the offset by your average timing error |
| `[` / `]`, or `↑` / `↓` during a song | note speed |
| `Enter` during a song | activate star power once the meter is half full |
| `i` during a song | show or hide timing, input and audio details |
| `/` | search the song list |
| `a` on the song list | add songs (or drop a file onto the terminal) |
| `m` on the song list | turn song previews off or on |
| `Esc`, `p` or `q` during a song | pause |
| `q` | go back, or quit (and end the song from the pause menu) |

Hit a note within 35 ms of the beat for a PERFECT, 70 ms for a GREAT and
100 ms for an OK. Every ten notes in a row raise your score multiplier, up to
×4. Holding a sustain to its end scores extra, and a miss resets your streak.

### Song previews

Rest on a song in the song list and a bit of it plays: 20 seconds from the
song's `preview_start_time` in `song.ini` (or `PreviewStart` in `notes.chart`),
or from 30% of the way in, fading in and looping until you move on. It plays on
while you pick a track, until the song starts. Press `m` to turn previews off
(or back on). Previews go quiet while termhero's window is in the background,
or after 90 seconds without a key.

### Pausing

Press `Esc` during a song to pause it. `Esc` again (or `Enter`) resumes after a
count-in of three beats, with the notes frozen in view so you can see what's
coming. `r` restarts the song and `q` ends it. You can change the offset and
note speed while paused. If you were holding a sustain, hold its fret again
before the count-in ends to keep it.

Switch to another window mid-song and termhero pauses for you, then waits on
the pause menu until you're back. This works on macOS and Linux in terminals
that report focus, including Ghostty, kitty, iTerm2, WezTerm and GNOME Terminal.

### Star power

Notes with a cyan face belong to a star power phrase. Hit every note in a
phrase to fill a quarter of the star power meter. Once the meter is half full,
the highway shows `ENTER · STAR POWER` for a moment. Press `Enter` (not Space,
which plays open notes): the highway lights up and your multiplier doubles, up
to ×8, until the meter runs out. A full meter lasts 32 beats, or 8 bars of 4/4,
and each phrase you complete while it's on keeps it going for 8 beats more.
Charts that don't mark star power get a phrase of one bar about every 16
seconds.

### Personal bests

termhero remembers your best on every song, instrument and difficulty. A run
is a new best when it scores higher than any before it, and the results screen
celebrates it, with how much you gained. The first time you finish a song is
celebrated too. Your best accuracy and longest streak are
kept too, even when they come from different runs, and a flawless run (every note
hit without breaking your streak) earns a badge that stays. The song list shows
each song's best accuracy, or ✓ for a flawless run, for the instrument and
difficulty you last played, and the highlighted song's full best at the bottom.
The track picker shows your best accuracy on every difficulty, and the best
score and streak for
the track you select.

Only finished songs count: a song ended early from the pause menu and autoplay
runs aren't saved. Bests belong to the chart itself, so they survive moving or
renaming your library, and an edited chart starts fresh.

### Calibrating

Every audio setup adds some delay, and Bluetooth headphones can add 150 ms or
more. If notes feel early or late, play about 20 notes and press `c`: termhero
moves the offset by your average error. You can also fine-tune it with `-` and
`=`. Look below the frets for each hit's timing. The early/late marker on
the full HUD shows your average over the last 30 hits or since calibration.
Changes to offset and speed appear briefly. Press `i` to keep both visible
and see the timing statistics.

## Adding songs

termhero plays songs in the Clone Hero format. It looks for them in these
folders, when they exist:

- `$TERMHERO_SONGS` (one or more folders, separated by `:`, or `;` on Windows)
- `~/.termhero/songs` (or `$TERMHERO_HOME/songs`)
- `~/Clone Hero/Songs`, `~/Documents/Clone Hero/Songs` and `~/.clonehero/Songs`

If you already have a Clone Hero library, termhero finds it. To add songs
you've downloaded, use `termhero add`. It takes `.sng` files, `.zip` archives
(including packs of many songs) and song folders:

```sh
termhero add ~/Downloads/some-song.sng ~/Downloads/setlist.zip
```

Each song is checked before it's copied into `~/.termhero/songs`, and the
summary says which songs were added and why any were skipped. Songs already in
your library are left alone unless you pass `--replace`. The downloads
themselves aren't changed, so you can delete them afterwards. `.sng` is the
simplest to download when a song is offered both ways. For `.rar` or `.7z`
archives, extract them first and add the folder.

You can also add songs without leaving the game: drop a `.sng` file, `.zip`
archive or song folder onto the terminal window while the song list is open,
then press Enter. Or press `a` and type a path.

To play songs without adding them, point termhero at them directly:

```sh
termhero ~/Downloads/some-song.sng ~/Music/charts
```

Supported:

- Song folders with `notes.chart` or `notes.mid`, `song.ini` and audio files
  (`.opus`, `.ogg`, `.mp3`, `.wav` or `.flac`), and `.sng` packages.
- Original Frets on Fire songs.
- 5-fret Guitar, Bass, Rhythm, Guitar Co-op and Keys on every difficulty,
  including open notes.
- Tempo and time-signature changes, chart offsets and sustain settings.

Not supported yet: drums, 6-fret guitar, and hammer-ons and pull-offs (every
note is pressed).

Only add songs you have the right to use.

## Settings

termhero saves your audio offset, note speed, last instrument and difficulty,
and whether song previews are on to `~/.termhero/settings.json` (or
`$TERMHERO_HOME/settings.json`), and your personal bests to `bests.json` next to
it.

| Option | Description |
| --- | --- |
| `--offset MS` | audio offset in milliseconds; positive means you hear the audio later (saved) |
| `--speed SECONDS` | how long a note is on screen; lower is faster (saved) |
| `--no-kitty` | use tap-only input even if the terminal reports key releases |
| `--autoplay` | play every note automatically |
| `--null-audio` | play silently, for machines without a sound device |
| `--version` | print the version |

## Troubleshooting

- **No sound**: termhero plays through your system's default output device.
  Check that it's the one you expect. On a machine with no sound device, such
  as a cloud VM, `termhero --null-audio` plays silently.
- **Notes feel early or late**: see [Calibrating](#calibrating).
- **Held notes end early or never register**: run `termhero keytest` and check
  that releases show up. If they don't, your terminal doesn't support the kitty
  keyboard protocol; use one that does, or play in tap-only mode. On Windows,
  releases always show up.
- **"Terminal too small"**: enlarge the window to at least 40 × 16, or 80 × 24
  to see the full HUD.

## Built-in songs

| Song | Artist | Difficulties |
| --- | --- | --- |
| War of Freedom | Sectoid | Easy, Medium, Hard, Expert |
| Escape from Chaosland | Sectoid | Easy, Medium, Hard, Expert |
| Metal Madness | Sectoid | Easy, Medium, Hard, Expert |
| Feelings | Sectoid | Easy, Medium, Hard, Expert |

The songs, performances and charts are Copyright (c) 2006/2007 Carlos Viola
Iborra (Sectoid), released for Frets on Fire under the MIT license. termhero
generated the Easy charts from the Medium ones, and Feelings' Medium and Easy
charts from its Hard one; the audio is unchanged. See
[CONTRIBUTING.md](https://github.com/jonathan343/termhero/blob/main/CONTRIBUTING.md#built-in-songs)
for how they're built.

## Contributing

Bug reports and pull requests are welcome. See
[CONTRIBUTING.md](https://github.com/jonathan343/termhero/blob/main/CONTRIBUTING.md)
to set up a development environment.

## License

termhero is released under the
[MIT license](https://github.com/jonathan343/termhero/blob/main/LICENSE). The
built-in songs are MIT-licensed by their author, as described above.
