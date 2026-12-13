"""Settings saved between runs: audio offset, note speed, the last track picked and song previews."""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

from .chart import DIFFICULTIES, INSTRUMENTS

OFFSET_LIMIT_MS = 1000.0
SPEED_MIN, SPEED_MAX = 0.6, 4.0


def settings_path() -> Path:
    home = os.environ.get("TERMHERO_HOME")
    return (Path(home).expanduser() if home else Path.home() / ".termhero") / "settings.json"


@dataclass
class Settings:
    offset_ms: float = 0.0
    speed: float = 1.6  # seconds a gem is on screen
    instrument: str = "guitar"
    difficulty: str = "expert"
    previews: bool = True  # play a bit of the highlighted song on the song list

    def normalized(self) -> Settings:
        """A copy with every value valid. All entry points (file, CLI, game) go through this,
        so a value that is saved is exactly the value that loads back."""
        default = Settings()
        offset = self.offset_ms if _finite(self.offset_ms) else default.offset_ms
        speed = self.speed if _finite(self.speed) else default.speed
        return replace(
            self,
            offset_ms=min(OFFSET_LIMIT_MS, max(-OFFSET_LIMIT_MS, float(offset))),
            speed=min(SPEED_MAX, max(SPEED_MIN, float(speed))),
            instrument=self.instrument if self.instrument in INSTRUMENTS else default.instrument,
            difficulty=self.difficulty if self.difficulty in DIFFICULTIES else default.difficulty,
        )

    @classmethod
    def load(cls, path: Path) -> Settings:
        """Read settings, falling back to defaults for a missing, corrupt or partial file."""
        try:
            raw = json.loads(path.read_text())
        except (OSError, ValueError, RecursionError):  # RecursionError: absurdly nested JSON
            return cls()
        if not isinstance(raw, dict):
            return cls()
        s = cls()
        for f in fields(cls):
            value = raw.get(f.name)
            if f.type == "float" and isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    setattr(s, f.name, float(value))
                except OverflowError:  # an integer too large for a float
                    pass
            elif f.type == "str" and isinstance(value, str):
                setattr(s, f.name, value)
            elif f.type == "bool" and isinstance(value, bool):
                setattr(s, f.name, value)
        return s.normalized()

    def save(self, path: Path) -> None:
        """Write atomically (unique temp file, then rename) so a crash or a second
        instance saving at the same time never leaves a corrupt file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(asdict(self.normalized()), indent=2, allow_nan=False) + "\n"
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
