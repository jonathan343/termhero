"""Term Hero: a terminal rhythm game prototype."""

from __future__ import annotations

import argparse
import sys


def main() -> None:
    parser = argparse.ArgumentParser(prog="termhero", description="Terminal rhythm game prototype.")
    sub = parser.add_subparsers(dest="cmd")
    play = sub.add_parser("play", help="play the generated demo song (default)")
    for p in (parser, play):
        p.add_argument("--offset", type=float, default=0.0, help="audio offset in ms (positive = audio heard later)")
        p.add_argument("--speed", type=float, default=1.6, help="seconds a gem is on screen (lower = faster)")
        p.add_argument("--no-kitty", action="store_true", help="force legacy tap-only input")
        p.add_argument("--autoplay", action="store_true", help="hit every note automatically (debug)")
        p.add_argument("--null-audio", action="store_true", help="silent null audio backend (debug)")
        p.add_argument("--seed", type=int, default=7, help="seed for the generated song")
    kt = sub.add_parser("keytest", help="show raw key press/repeat/release events from your terminal")
    kt.add_argument("--no-kitty", action="store_true")
    args = parser.parse_args()

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit("termhero needs an interactive terminal")

    from .term import Terminal, keytest

    if args.cmd == "keytest":
        keytest(use_kitty=not args.no_kitty)
        return

    from .game import Game
    from .synth import demo_song

    print("generating song…", flush=True)
    song = demo_song(seed=args.seed)
    with Terminal(use_kitty=not args.no_kitty) as term:
        Game(
            term,
            song,
            offset_ms=args.offset,
            lookahead=args.speed,
            autoplay=args.autoplay,
            null_audio=args.null_audio,
        ).run()
