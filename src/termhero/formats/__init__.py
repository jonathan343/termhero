"""Readers for Clone Hero song formats: song.ini, .chart, .mid and the .sng container."""

from __future__ import annotations

import re


def decode_text(data: bytes) -> str:
    """Decode chart/ini text: UTF-8 (with or without BOM), UTF-16 with BOM, else Latin-1."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


_TAG = re.compile(r"<[^<>]*>")  # [^<>] keeps matching linear on inputs like "<<<<<<"


def strip_tags(s: str) -> str:
    """Remove rich-text tags such as <color=#00FF00>...</color> from display strings."""
    return _TAG.sub("", s).strip()
