"""Finding and loading songs: Clone Hero folders, .sng files and the built-in demo."""

from __future__ import annotations

import io
import math
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from .chart import INSTRUMENTS, MAX_OFFSET, Note, ParsedChart, Song
from .formats import strip_tags
from .formats.chartfile import parse_chart
from .formats.ini import ini_float, parse_ini
from .formats.midifile import parse_midi
from .formats.oggfix import is_ogg_opus, repair_opus_granules
from .formats.sng import SngPackage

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


def default_song_dirs() -> list[Path]:
    home = Path.home()
    candidates = [
        home / ".termhero" / "songs",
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

    @property
    def search_text(self) -> str:
        return f"{self.name} {self.artist} {self.charter}".lower()

    def source(self) -> Source:
        assert self.path is not None
        return SngSource(self.path) if self.kind == "sng" else FolderSource(self.path)


def _entry_from_meta(path: Path, kind: str, meta: dict[str, str]) -> SongEntry:
    fallback = path.stem if kind == "sng" else path.name
    return SongEntry(
        path=path,
        kind=kind,
        name=strip_tags(meta.get("name", "")) or fallback,
        artist=strip_tags(meta.get("artist", "")),
        charter=strip_tags(meta.get("charter", "") or meta.get("frets", "")),
        length_ms=int(ini_float(meta, "song_length")),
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
            dirnames.sort()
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

    @property
    def tracks(self) -> dict[tuple[str, str], int]:
        return {k: len(v) for k, v in self.chart.tracks.items()}


def prepare(entry: SongEntry) -> PreparedSong:
    """Open the source and parse its chart (fast); audio is decoded later in load()."""
    source = entry.source()
    name = find_chart_file(source.files)
    if name is None:
        raise ValueError("no notes.chart or notes.mid found")
    data = source.read(name, MAX_CHART_FILE)
    if name.endswith(".mid"):
        cutoff = int(ini_float(source.metadata, "sustain_cutoff_threshold", -1))
        chart = parse_midi(data, sustain_cutoff=cutoff)
    else:
        chart = parse_chart(data)
    # song.ini `delay` (ms) and .chart `Offset` (s) both mean "notes later relative to audio".
    # song.ini metadata takes priority over [Song], so a valid delay replaces the Offset.
    delay = ini_float(source.metadata, "delay", math.nan)
    if math.isfinite(delay):
        chart.offset = delay / 1000
    chart.offset = max(-MAX_OFFSET, min(MAX_OFFSET, chart.offset))
    if not chart.tracks:
        raise ValueError("chart has no 5-fret guitar, bass, rhythm or keys parts")
    return PreparedSong(entry, source, chart)


MIN_RATE, MAX_RATE = 8_000, 192_000
MAX_AUDIO_SECONDS = 30 * 60
MAX_CHANNELS = 8


def _check_audio(data: bytes) -> None:
    """Refuse audio whose header would make decoding or resampling allocate absurd amounts."""
    info = sf.info(io.BytesIO(data))
    if not MIN_RATE <= info.samplerate <= MAX_RATE:
        raise ValueError(f"unsupported sample rate {info.samplerate} Hz")
    if info.channels > MAX_CHANNELS:
        raise ValueError(f"too many audio channels ({info.channels})")
    if info.frames > MAX_AUDIO_SECONDS * info.samplerate:
        raise ValueError(f"audio is longer than {MAX_AUDIO_SECONDS / 60:g} minutes")


def _read_audio(data: bytes) -> tuple[np.ndarray, int]:
    try:
        _check_audio(data)
        return sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    except sf.LibsndfileError:
        # Some chart audio has bad Ogg page granules that libsndfile rejects; fix and retry.
        if not is_ogg_opus(data):
            raise
        fixed, changed = repair_opus_granules(data)
        if not changed:
            raise
        _check_audio(fixed)
        return sf.read(io.BytesIO(fixed), dtype="float32", always_2d=True)


def _decode(data: bytes, target_rate: int | None) -> tuple[np.ndarray, int]:
    audio, rate = _read_audio(data)
    if audio.shape[1] == 1:
        audio = np.repeat(audio, 2, axis=1)
    elif audio.shape[1] > 2:
        audio = audio[:, :2]
    if target_rate and rate != target_rate:
        n = int(len(audio) * target_rate / rate)
        src = np.arange(len(audio)) / rate
        dst = np.arange(n) / target_rate
        audio = np.stack([np.interp(dst, src, audio[:, c]) for c in range(2)], axis=1).astype(np.float32)
        rate = target_rate
    return np.ascontiguousarray(audio), rate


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


def load(
    prepared: PreparedSong,
    instrument: str,
    difficulty: str,
    progress: Callable[[str], None] = lambda msg: None,
) -> Song:
    entry, source, chart = prepared.entry, prepared.source, prepared.chart
    stems = find_stems(source, chart.metadata)
    if not stems:
        raise ValueError("no audio files found (song.ogg, guitar.opus, ...)")
    lead_name = next((s for s in INSTRUMENTS[instrument][3] if s in stems), None)

    rate: int | None = None
    backing: np.ndarray | None = None
    lead: np.ndarray | None = None

    def accumulate(acc: np.ndarray | None, audio: np.ndarray) -> np.ndarray:
        if acc is None:
            return audio
        if len(audio) > len(acc):
            acc, audio = audio, acc
        acc[: len(audio)] += audio
        return acc

    for i, (stem, fname) in enumerate(stems.items(), 1):
        progress(f"decoding {fname} ({i}/{len(stems)})")
        audio, rate = _decode(source.read(fname), rate)
        if stem == lead_name:
            lead = accumulate(lead, audio)
        else:
            backing = accumulate(backing, audio)
    assert rate is not None
    if backing is None:
        backing = np.zeros_like(lead)
    if lead is not None:
        # Pad to a common length so the player can index both with one position.
        n = max(len(backing), len(lead))
        backing = np.pad(backing, ((0, n - len(backing)), (0, 0)))
        lead = np.pad(lead, ((0, n - len(lead)), (0, 0)))
    progress("mixing")
    peak = float(np.abs(backing + lead).max() if lead is not None else np.abs(backing).max())
    if peak > 0.98:
        backing *= 0.98 / peak
        if lead is not None:
            lead *= 0.98 / peak

    # Fresh copies so loading the same PreparedSong twice never applies the offset twice.
    notes = [Note(n.time + chart.offset, n.lane, n.dur) for n in chart.tracks[(instrument, difficulty)]]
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
    )
