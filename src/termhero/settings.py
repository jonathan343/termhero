"""Settings saved between runs: audio offset, note speed and the last track picked."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .chart import DIFFICULTIES, INSTRUMENTS


def settings_path() -> Path:
    home = os.environ.get("TERMHERO_HOME")
    return (Path(home).expanduser() if home else Path.home() / ".termhero") / "settings.json"


@dataclass
class Settings:
    offset_ms: float = 0.0
    speed: float = 1.6  # seconds a gem is on screen
    instrument: str = "guitar"
    difficulty: str = "expert"

    @classmethod
    def load(cls, path: Path) -> Settings:
        """Read settings, falling back to defaults for a missing, corrupt or partial file."""
        try:
            raw = json.loads(path.read_text())
        except (OSError, ValueError):
            return cls()
        if not isinstance(raw, dict):
            return cls()
        s = cls()
        for f in fields(cls):
            value = raw.get(f.name)
            if f.type == "float" and isinstance(value, (int, float)) and not isinstance(value, bool):
                setattr(s, f.name, float(value))
            elif f.type == "str" and isinstance(value, str):
                setattr(s, f.name, value)
        s.speed = min(4.0, max(0.6, s.speed))
        s.offset_ms = min(1000.0, max(-1000.0, s.offset_ms))
        if s.instrument not in INSTRUMENTS:
            s.instrument = "guitar"
        if s.difficulty not in DIFFICULTIES:
            s.difficulty = "expert"
        return s

    def save(self, path: Path) -> None:
        """Write atomically so a crash mid-write never leaves a corrupt file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2) + "\n")
        os.replace(tmp, path)
