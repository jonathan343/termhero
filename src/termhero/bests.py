"""Personal bests: the best completed run for each chart, instrument and difficulty.

A best belongs to the chart itself, identified by a hash of the chart file, so it survives the
library being moved or renamed, is shared by a folder and an .sng copy of the same chart, and
doesn't carry over to a chart that was edited (whose notes differ) or to a different chart that
happens to share a title. Hashing needs the chart, which is only read when a song is opened, so
the file also remembers which chart each song was last seen with: the song list looks bests up
through that, without reading any charts.

Score is the headline: a run is a new best when it scores higher. Accuracy and streak are kept
as their own bests (they can come from different runs), and a flawless run (a full combo: no misses,
streak never broken), once played, stays.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .settings import settings_path

VERSION = 1


def bests_path() -> Path:
    return settings_path().with_name("bests.json")


def chart_id(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:24]


@dataclass(frozen=True)
class Best:
    score: int
    accuracy: float  # percent, kept to one decimal, as shown
    streak: int
    full_combo: bool = False
    plays: int = 1  # completed runs

    @classmethod
    def from_json(cls, raw: object) -> Best | None:
        if not isinstance(raw, dict):
            return None
        score, acc, streak = raw.get("score"), raw.get("accuracy"), raw.get("streak")
        plays = raw.get("plays", 1)
        if not (_count(score) and _count(streak) and _count(plays)):
            return None
        if not (_number(acc) and 0 <= acc <= 100):
            return None
        return cls(score, round(float(acc), 1), streak, raw.get("full_combo") is True, max(1, plays))

    def to_json(self) -> dict:
        return {
            "score": self.score,
            "accuracy": self.accuracy,
            "streak": self.streak,
            "full_combo": self.full_combo,
            "plays": self.plays,
        }

    def merged(self, other: Best) -> Best:
        """The best of both: each stat is its own best."""
        return Best(
            max(self.score, other.score),
            max(self.accuracy, other.accuracy),
            max(self.streak, other.streak),
            self.full_combo or other.full_combo,
            max(self.plays, other.plays),
        )


@dataclass(frozen=True)
class Outcome:
    """How a completed run compares with what was the best before it."""

    run: Best
    previous: Best | None
    best: Best  # after the run
    new_score: bool
    new_accuracy: bool
    new_streak: bool
    first_full_combo: bool

    @property
    def first_play(self) -> bool:
        return self.previous is None


class Bests:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path  # None: kept in memory only
        self.records: dict[str, Best] = {}
        self.songs: dict[str, str] = {}  # song key -> chart id it was last opened with
        self.dirty = False

    @staticmethod
    def song_key(entry) -> str:
        """Where a song lives. Built-in songs move with every install, so they go by folder name."""
        if entry.kind == "demo":
            return "demo"
        if entry.builtin:
            return f"builtin:{entry.path.name}"
        return str(entry.path)

    @staticmethod
    def record_key(chart: str, instrument: str, difficulty: str) -> str:
        return f"{chart}/{instrument}/{difficulty}"

    @classmethod
    def load(cls, path: Path) -> tuple[Bests, str | None]:
        """Read bests. A missing file is fine; an unreadable one is kept aside, never overwritten."""
        bests = cls(path)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return bests, None
        except OSError as e:
            bests.path = None  # don't save over a file we couldn't read
            return bests, f"could not read personal bests ({e}); they won't be saved this time"
        try:
            records, songs = _parse(data.decode("utf-8"))
        except UnicodeDecodeError:
            records, songs = None, {}
        if records is None:
            aside = path.with_name(f"bests.unreadable-{time.strftime('%Y%m%d-%H%M%S')}.json")
            try:
                os.replace(path, aside)
            except OSError as e:
                bests.path = None
                return bests, f"personal bests file is damaged and couldn't be moved aside ({e})"
            return bests, f"personal bests file was damaged; kept it as {aside.name} and started fresh"
        bests.records, bests.songs = records, songs
        return bests, None

    def remember(self, entry, chart: str) -> None:
        """Note which chart a song was opened with, for the song list."""
        key = self.song_key(entry)
        if chart and self.songs.get(key) != chart:
            self.songs[key] = chart
            self.dirty = True

    def get(self, chart: str, instrument: str, difficulty: str) -> Best | None:
        return self.records.get(self.record_key(chart, instrument, difficulty))

    def for_entry(self, entry, instrument: str, difficulty: str) -> Best | None:
        chart = self.songs.get(self.song_key(entry))
        return self.get(chart, instrument, difficulty) if chart else None

    def record(self, chart: str, instrument: str, difficulty: str, run: Best) -> Outcome:
        key = self.record_key(chart, instrument, difficulty)
        previous = self.records.get(key)
        if previous is None:
            best = run
        else:
            best = replace(previous.merged(run), plays=previous.plays + 1)
        self.records[key] = best
        self.dirty = True
        return Outcome(
            run,
            previous,
            best,
            new_score=previous is not None and run.score > previous.score,
            new_accuracy=previous is not None and run.accuracy > previous.accuracy,
            new_streak=previous is not None and run.streak > previous.streak,
            first_full_combo=run.full_combo and not (previous and previous.full_combo),
        )

    def save(self) -> None:
        """Merge with the file as it is now (another termhero may have saved meanwhile), then
        write atomically: a crash mid-save leaves the old file intact."""
        if self.path is None or not self.dirty:
            return
        try:
            on_disk, disk_songs = _parse(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            on_disk, disk_songs = None, {}
        if on_disk:
            for key, best in on_disk.items():
                mine = self.records.get(key)
                self.records[key] = best if mine is None else mine.merged(best)
            self.songs = {**disk_songs, **self.songs}
        data = {
            "version": VERSION,
            "bests": {k: v.to_json() for k, v in sorted(self.records.items())},
            "songs": dict(sorted(self.songs.items())),
        }
        text = json.dumps(data, indent=1, ensure_ascii=False, allow_nan=False) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".bests.json.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self.dirty = False


def _parse(text: str) -> tuple[dict[str, Best] | None, dict[str, str]]:
    """(records, songs); records is None when the file isn't a bests file at all. Entries that
    don't make sense are skipped one by one, so one bad entry never costs the others."""
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError):
        return None, {}
    if not isinstance(raw, dict) or not isinstance(raw.get("bests", {}), dict):
        return None, {}
    records = {}
    for key, value in raw.get("bests", {}).items():
        if isinstance(key, str) and key.count("/") == 2 and (best := Best.from_json(value)):
            records[key] = best
    songs_raw = raw.get("songs", {})
    songs = (
        {k: v for k, v in songs_raw.items() if isinstance(k, str) and isinstance(v, str)}
        if isinstance(songs_raw, dict)
        else {}
    )
    return records, songs


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
