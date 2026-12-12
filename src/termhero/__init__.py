"""Term Hero: a terminal rhythm game prototype."""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import replace
from pathlib import Path


def main() -> None:
    argv = sys.argv[1:]
    if argv[:1] == ["keytest"]:
        kt = _Parser(prog="termhero keytest", description="Show raw key events from your terminal.")
        kt.add_argument("--no-kitty", action="store_true", help="don't enable the kitty keyboard protocol")
        args = kt.parse_args(argv[1:])
        _require_tty()
        from .term import keytest

        keytest(use_kitty=not args.no_kitty)
        return

    if argv[:1] == ["add"]:
        ad = _Parser(
            prog="termhero add",
            description="Copy songs into your termhero library, checking that each one plays.",
        )
        ad.add_argument("paths", nargs="+", type=Path, help=".sng files, .zip archives, or song folders")
        ad.add_argument("--replace", action="store_true", help="update songs already in your library")
        args = ad.parse_args(argv[1:])
        from .importer import add, print_report
        from .library import songs_home

        dest = songs_home()
        sys.exit(print_report(add(args.paths, dest, replace=args.replace), dest))

    parser = _Parser(
        prog="termhero",
        description="A guitar rhythm game for your terminal. Comes with three songs and plays Clone Hero songs "
        "(folders or .sng files).",
        epilog="Other commands: `termhero add PATH...` adds songs to your library, and `termhero keytest` "
        "shows which key events your terminal reports.",
    )
    parser.add_argument(
        "paths", nargs="*", type=Path,
        help="song folders, .sng files, or directories of them "
        "(default: $TERMHERO_SONGS, ~/.termhero/songs, ~/Clone Hero/Songs, ~/Documents/Clone Hero/Songs)",
    )  # fmt: skip
    parser.add_argument("--offset", type=float, help="audio offset in ms, positive = audio heard later (saved)")
    parser.add_argument("--speed", type=float, help="seconds a gem is on screen, lower = faster (saved)")
    parser.add_argument("--no-kitty", action="store_true", help="force tap-only input, without key releases")
    parser.add_argument("--autoplay", action="store_true", help="hit every note automatically (debug)")
    parser.add_argument("--null-audio", action="store_true", help="play silently, for machines without a sound device")
    parser.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    args = parser.parse_args(argv)
    _require_tty()

    import time

    from .bests import Bests, bests_path
    from .game import ERROR, Game
    from .library import BUNDLED_SONGS, SongEntry, bundled_songs, default_song_dirs, scan
    from .render import printable
    from .settings import Settings, settings_path
    from .synth import demo_length, demo_song
    from .term import Terminal

    dirs = args.paths or default_song_dirs()
    # File names can come from downloads via shell globs: strip control characters before printing.
    missing = [printable(str(p)) for p in args.paths if not p.exists()]
    if missing:
        sys.exit(f"termhero: not found: {', '.join(missing)}")
    if dirs:
        print(f"scanning {printable(', '.join(str(d) for d in dirs))}…", flush=True)
    entries, errors = scan(dirs)
    entries = [e for e in entries if BUNDLED_SONGS not in (e.path.parents if e.path else ())]
    demo = SongEntry(
        path=None,
        kind="demo",
        name="Pentatonic Panic",
        artist="termhero (generated demo)",
        length_ms=round(demo_length() * 1000),
    )
    home = str(Path.home())
    shown = [str(d).replace(home, "~", 1) for d in dirs]

    path = settings_path()
    saved = Settings.load(path)
    settings = saved
    if args.offset is not None:
        if not math.isfinite(args.offset):
            sys.exit("termhero: --offset must be a number of milliseconds")
        settings = replace(settings, offset_ms=args.offset)
    if args.speed is not None:
        if not math.isfinite(args.speed):
            sys.exit("termhero: --speed must be a number of seconds")
        settings = replace(settings, speed=args.speed)
    settings = settings.normalized()
    bests, bests_error = Bests.load(bests_path())

    with Terminal(use_kitty=not args.no_kitty) as term:
        game = Game(
            term,
            [*bundled_songs(), demo, *entries],
            demo=demo_song,
            song_dirs=shown,
            scan_errors=errors,
            settings=settings,
            saved_settings=saved,
            save_settings=lambda s: s.save(path),
            autoplay=args.autoplay,
            null_audio=args.null_audio,
            bests=bests,
        )
        if bests_error:
            game.message = (bests_error, ERROR, time.perf_counter())
        game.run()
    if game.save_error:
        print(f"termhero: {game.save_error}", file=sys.stderr)


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("termhero")
    except PackageNotFoundError:  # running from a source tree that isn't installed
        return "unknown"


class _Parser(argparse.ArgumentParser):
    """Usage errors quote arguments, which can be downloaded file names: strip control characters."""

    def error(self, message: str):  # type: ignore[override]
        from .render import printable

        super().error(printable(message))


def _require_tty() -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit("termhero needs an interactive terminal")
