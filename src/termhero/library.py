"""Finding and loading songs: Clone Hero folders, .sng files and the built-in demo."""

from __future__ import annotations

import math
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .bests import chart_id
from .chart import INSTRUMENTS, MAX_OFFSET, Note, ParsedChart, Song
from .formats import decode_text, strip_tags
from .formats.chartfile import parse_chart, song_section
from .formats.ini import ini_float, parse_ini
from .formats.midifile import parse_midi
from .formats.sng import SngPackage
from .mixdown import Stem, mix, open_stem, preview_window

AUDIO_EXTS = (".opus", ".ogg", ".mp3", ".wav", ".flac")
MAX_TEXT_FILE = 1 << 20  # song.ini
MAX_CHART_FILE = 32 << 20  # notes.chart / notes.mid
MAX_AUDIO_FILE = 512 << 20
STEMS = [
    "song", "guitar", "bass", "rhythm", "keys",
    "drums", "drums_1", "drums_2", "drums_3", "drums_4",
    "vocals", "vocals_1", "vocals_2", "crowd",
]  # fmt: skip
# Fallback when a .chart names its audio in [Song] instead of using reserved names.
STREAM_KEYS = {
    "musicstream": "song", "guitarstream": "guitar", "rhythmstream": "rhythm",
    "bassstream": "bass", "keysstream": "keys", "drumstream": "drums",
    "drum2stream": "drums_2", "drum3stream": "drums_3", "drum4stream": "drums_4",
    "vocalstream": "vocals", "crowdstream": "crowd",
}  # fmt: skip


BUNDLED_SONGS = Path(__file__).resolve().parent / "songs"


def bundled_songs() -> list[SongEntry]:
    """Songs shipped with termhero, in their folders' order (the folder names are numbered)."""
    if not BUNDLED_SONGS.is_dir():
        return []
    entries, _ = scan([BUNDLED_SONGS])
    for e in entries:
        e.builtin = True
    return sorted(entries, key=lambda e: e.path.name if e.path else "")


def songs_home() -> Path:
    """Where `termhero add` puts songs: ~/.termhero/songs, or songs/ under $TERMHERO_HOME."""
    home = os.environ.get("TERMHERO_HOME")
    return (Path(home).expanduser() if home else Path.home() / ".termhero") / "songs"


def default_song_dirs() -> list[Path]:
    home = Path.home()
    candidates = [
        songs_home(),
        home / "Clone Hero" / "Songs",
        home / "Documents" / "Clone Hero" / "Songs",
        home / ".clonehero" / "Songs",
    ]
    env = os.environ.get("TERMHERO_SONGS")
    if env:
        candidates = [Path(p).expanduser() for p in env.split(os.pathsep) if p] + candidates
    return [p for p in candidates if p.is_dir()]


# -- sources: a song folder or an .sng, behind one interface ------------------


def read_regular_file(path: Path, limit: int) -> bytes:
    """Read a file only if it is a regular file (not a FIFO or device) within the size limit."""
    st = path.stat()  # follows symlinks, so the target is what gets checked
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{path.name} is not a regular file")
    if st.st_size > limit:
        raise ValueError(f"{path.name} is too large ({st.st_size >> 20} MB)")
    with open(path, "rb") as f:
        return f.read(limit + 1)[:limit]


def _read_ini(path: Path) -> dict[str, str]:
    return parse_ini(read_regular_file(path, MAX_TEXT_FILE))


class FolderSource:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.files = {p.name.lower(): p for p in path.iterdir() if p.is_file()}
        ini = self.files.get("song.ini")
        self.metadata = _read_ini(ini) if ini else {}

    def read(self, name: str, limit: int = MAX_AUDIO_FILE) -> bytes:
        return read_regular_file(self.files[name.lower()], limit)


class SngSource:
    def __init__(self, path: Path) -> None:
        self.pkg = SngPackage(path)
        self.files = self.pkg.files
        self.metadata = self.pkg.metadata

    def read(self, name: str, limit: int = MAX_AUDIO_FILE) -> bytes:
        size = self.pkg.size(name)
        if size > limit:
            raise ValueError(f"{name} is too large ({size >> 20} MB)")
        return self.pkg.read(name)


Source = FolderSource | SngSource


def find_chart_file(names) -> str | None:
    names = list(names)
    for preferred in ("notes.mid", "notes.chart"):
        if preferred in names:
            return preferred
    for ext in (".mid", ".chart"):
        for n in sorted(names):
            if n.endswith(ext):
                return n
    return None


# -- library entries ------------------------------------------------------------


@dataclass
class SongEntry:
    path: Path | None
    kind: str  # "folder" | "sng" | "demo"
    name: str
    artist: str = ""
    charter: str = ""
    length_ms: int = 0
    builtin: bool = False  # shipped with termhero
    preview_ms: int = 0  # where the song list's preview starts; 0: unset

    @property
    def search_text(self) -> str:
        return f"{self.name} {self.artist} {self.charter}".lower()

    def source(self) -> Source:
        assert self.path is not None
        return SngSource(self.path) if self.kind == "sng" else FolderSource(self.path)


MAX_FIELD = 300  # characters kept from a display field such as name or artist


def _field(meta: dict[str, str], *keys: str) -> str:
    value = next((meta[k] for k in keys if meta.get(k)), "")
    return strip_tags(value[:MAX_FIELD])


def _entry_from_meta(path: Path, kind: str, meta: dict[str, str]) -> SongEntry:
    fallback = path.stem if kind == "sng" else path.name
    return SongEntry(
        path=path,
        kind=kind,
        name=_field(meta, "name") or fallback,
        artist=_field(meta, "artist"),
        charter=_field(meta, "charter", "frets"),
        length_ms=int(ini_float(meta, "song_length")),
        preview_ms=max(0, int(ini_float(meta, "preview_start_time"))),
    )


def scan(paths: list[Path]) -> tuple[list[SongEntry], list[str]]:
    """Find songs under each path (a song folder, an .sng, or a directory of them)."""
    entries: list[SongEntry] = []
    errors: list[str] = []
    seen: set[Path] = set()

    def add_sng(p: Path) -> None:
        try:
            if not p.is_file():  # skip FIFOs and devices, which would block or never end
                raise ValueError("not a regular file")
            entries.append(_entry_from_meta(p, "sng", SngPackage(p, read_index=False).metadata))
        except (OSError, ValueError) as e:
            errors.append(f"{p.name}: {e}")

    for root in paths:
        root = root.expanduser()
        if root.is_file() and root.suffix.lower() == ".sng":
            add_sng(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            # .adding-* folders are `termhero add` staging areas, which a crash could leave behind.
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".adding-"))
            d = Path(dirpath)
            lower = {f.lower(): f for f in filenames}
            if find_chart_file(lower) and d not in seen:
                seen.add(d)
                meta = {}
                if "song.ini" in lower:
                    try:
                        meta = _read_ini(d / lower["song.ini"])
                    except (OSError, ValueError) as e:
                        errors.append(f"{d.name}: {e}")
                entries.append(_entry_from_meta(d, "folder", meta))
            for f in sorted(filenames):
                if f.lower().endswith(".sng"):
                    add_sng(d / f)
    entries.sort(key=lambda e: (e.artist.lower(), e.name.lower()))
    return entries, errors


# -- loading ----------------------------------------------------------------------


@dataclass
class PreparedSong:
    entry: SongEntry
    source: Source
    chart: ParsedChart
    stems: list[Stem]  # headers only: audio is decoded in load()
    chart_id: str = ""  # hash of the chart file, for personal bests

    @property
    def tracks(self) -> dict[tuple[str, str], int]:
        return {k: len(v) for k, v in self.chart.tracks.items()}

    def length(self, instrument: str, difficulty: str) -> float:
        """Seconds the song plays for on this track: what the play screen shows as its length."""
        notes = self.chart.tracks[(instrument, difficulty)]
        last = max((n.time + n.dur for n in notes), default=0.0) + self.chart.offset
        audio = max(s.frames / s.rate for s in self.stems)
        return max(audio, last + 1.0)  # as Song.duration


def prepare(entry: SongEntry) -> PreparedSong:
    """Open the source, parse its chart and read the audio headers (fast); audio is decoded in load()."""
    source = entry.source()
    name = find_chart_file(source.files)
    if name is None:
        raise ValueError("no notes.chart or notes.mid found")
    data = source.read(name, MAX_CHART_FILE)
    if name.endswith(".mid"):
        cutoff = int(ini_float(source.metadata, "sustain_cutoff_threshold", -1))
        chart = parse_midi(data, sustain_cutoff=cutoff)
        # The sustain cutoff changes the notes, so it's part of the chart's identity.
        identity = f"mid:{cutoff}:".encode() + data
    else:
        text = decode_text(data)
        chart = parse_chart(text)
        # Windows and Unix line endings are the same chart.
        identity = text.replace("\r\n", "\n").encode()
    # song.ini `delay` (ms) and .chart `Offset` (s) both mean "notes later relative to audio".
    # song.ini metadata takes priority over [Song], so a valid delay replaces the Offset.
    delay = ini_float(source.metadata, "delay", math.nan)
    if math.isfinite(delay):
        chart.offset = delay / 1000
    chart.offset = max(-MAX_OFFSET, min(MAX_OFFSET, chart.offset))
    if not chart.tracks:
        raise ValueError("chart has no 5-fret guitar, bass, rhythm or keys parts")
    stems = find_stems(source, chart.metadata)
    if not stems:
        raise ValueError("no audio files found (song.ogg, guitar.opus, ...)")
    # Each stem is re-read when decoded, so only one file's contents is in memory at a time.
    opened = [open_stem(stem, lambda f=fname: source.read(f)) for stem, fname in stems.items()]
    return PreparedSong(entry, source, chart, opened, chart_id(identity))


def find_stems(source: Source, chart_meta: dict[str, str]) -> dict[str, str]:
    stems: dict[str, str] = {}
    for stem in STEMS:
        for ext in AUDIO_EXTS:
            if stem + ext in source.files:
                stems[stem] = stem + ext
                break
    if any(f"drums_{i}" in stems for i in range(1, 5)):
        stems.pop("drums", None)
    if any(f"vocals_{i}" in stems for i in range(1, 3)):
        stems.pop("vocals", None)
    if not stems:
        for key, stem in STREAM_KEYS.items():
            fname = chart_meta.get(key, "").replace("\\", "/").split("/")[-1].lower()
            if fname and fname in source.files:
                stems[stem] = fname
    return stems


PREVIEW_SECONDS = 20.0


def preview_audio(entry: SongEntry) -> np.ndarray:
    """A short mix of the song for the song list, from its preview start (see preview_window)."""
    source = entry.source()
    stems = find_stems(source, {})
    if stems:
        reads = [lambda f=fname: source.read(f) for fname in stems.values()]
    else:  # streams named only inside the chart: prepare() finds those
        reads = [s.read for s in prepare(entry).stems]
    start = entry.preview_ms / 1000 if entry.preview_ms else chart_preview_start(source)
    return preview_window(reads, start, PREVIEW_SECONDS)


def chart_preview_start(source: Source) -> float | None:
    """A .chart's PreviewStart (seconds), for songs whose song.ini doesn't give one."""
    name = find_chart_file(source.files)
    if name is None or not name.endswith(".chart"):
        return None
    try:
        start = float(song_section(source.read(name, MAX_CHART_FILE)).get("previewstart", "nan"))
    except ValueError:
        return None
    return start if math.isfinite(start) and start > 0 else None


def load(
    prepared: PreparedSong,
    instrument: str,
    difficulty: str,
    progress: Callable[[str], None] = lambda msg: None,
) -> Song:
    entry, chart = prepared.entry, prepared.chart
    names = {s.name for s in prepared.stems}
    lead_name = next((s for s in INSTRUMENTS[instrument][3] if s in names), None)
    backing, lead, rate = mix(prepared.stems, lead_name, progress)

    # Fresh copies so loading the same PreparedSong twice never applies the offset twice.
    notes = [Note(n.time + chart.offset, n.lane, n.dur, n.phrase) for n in chart.tracks[(instrument, difficulty)]]
    beats = [(t + chart.offset, bar) for t, bar in chart.tempo.beat_lines(chart.end_tick)]
    return Song(
        title=entry.name,
        artist=entry.artist,
        charter=entry.charter,
        notes=notes,
        beat_lines=beats,
        backing=backing,
        lead=lead,
        sample_rate=rate,
        instrument=instrument,
        difficulty=difficulty,
        quarters=[t + chart.offset for t in chart.tempo.quarter_times(chart.end_tick)],
        chart_id=prepared.chart_id,
    )
