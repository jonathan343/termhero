"""Term Hero: a terminal rhythm game prototype."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> None:
    argv = sys.argv[1:]
    if argv[:1] == ["keytest"]:
        kt = argparse.ArgumentParser(prog="termhero keytest", description="Show raw key events from your terminal.")
        kt.add_argument("--no-kitty", action="store_true", help="don't enable the kitty keyboard protocol")
        args = kt.parse_args(argv[1:])
        _require_tty()
        from .term import keytest

        keytest(use_kitty=not args.no_kitty)
        return

    parser = argparse.ArgumentParser(
        prog="termhero",
        description="Terminal rhythm game. Plays Clone Hero songs (folders or .sng) and a built-in demo.",
        epilog="Other commands: `termhero keytest` shows which key events your terminal reports.",
    )
    parser.add_argument(
        "paths", nargs="*", type=Path,
        help="song folders, .sng files, or directories of them "
        "(default: $TERMHERO_SONGS, ~/.termhero/songs, ~/Clone Hero/Songs, ~/Documents/Clone Hero/Songs)",
    )  # fmt: skip
    parser.add_argument("--offset", type=float, help="audio offset in ms, positive = audio heard later (saved)")
    parser.add_argument("--speed", type=float, help="seconds a gem is on screen, lower = faster (saved)")
    parser.add_argument("--no-kitty", action="store_true", help="force legacy tap-only input")
    parser.add_argument("--autoplay", action="store_true", help="hit every note automatically (debug)")
    parser.add_argument("--null-audio", action="store_true", help="silent null audio backend (debug)")
    args = parser.parse_args(argv)
    _require_tty()

    from .game import Game
    from .library import SongEntry, default_song_dirs, scan
    from .render import printable
    from .settings import Settings, settings_path
    from .synth import demo_song
    from .term import Terminal

    dirs = args.paths or default_song_dirs()
    # File names can come from downloads via shell globs: strip control characters before printing.
    missing = [printable(str(p)) for p in args.paths if not p.exists()]
    if missing:
        sys.exit(f"termhero: not found: {', '.join(missing)}")
    if dirs:
        print(f"scanning {printable(', '.join(str(d) for d in dirs))}…", flush=True)
    entries, errors = scan(dirs)
    demo = SongEntry(path=None, kind="demo", name="Pentatonic Panic", artist="termhero (generated demo)")
    home = str(Path.home())
    shown = [str(d).replace(home, "~", 1) for d in dirs]

    path = settings_path()
    settings = Settings.load(path)
    if args.offset is not None:
        settings.offset_ms = args.offset
    if args.speed is not None:
        settings.speed = min(4.0, max(0.6, args.speed))

    with Terminal(use_kitty=not args.no_kitty) as term:
        Game(
            term,
            [demo, *entries],
            demo=demo_song,
            song_dirs=shown,
            scan_errors=errors,
            settings=settings,
            save_settings=lambda s: s.save(path),
            autoplay=args.autoplay,
            null_audio=args.null_audio,
        ).run()


def _require_tty() -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit("termhero needs an interactive terminal")
