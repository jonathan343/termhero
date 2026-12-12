"""song.ini: a [song] section of `key = value` lines.

Hand-rolled instead of configparser because real-world files have duplicate
keys, odd encodings and values containing `%`, `=` or `;`.
"""

from __future__ import annotations

import math

from . import decode_text


def parse_ini(data: bytes | str) -> dict[str, str]:
    text = decode_text(data) if isinstance(data, bytes) else data
    out: dict[str, str] = {}
    in_song = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in ";#":
            continue
        if line.startswith("[") and line.endswith("]"):
            in_song = line[1:-1].strip().lower() == "song"
            continue
        if in_song and "=" in line:
            key, _, value = line.partition("=")
            out[key.strip().lower()] = value.strip()
    return out


def ini_float(meta: dict[str, str], key: str, default: float = 0.0) -> float:
    """A finite float from the metadata, else default (rejects junk, NaN and infinity)."""
    try:
        value = float(meta.get(key, default))
    except ValueError:
        return default
    return value if math.isfinite(value) else default
