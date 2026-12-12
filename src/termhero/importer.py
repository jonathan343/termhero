"""`termhero add`: copy songs from .sng files, song folders and .zip archives into the library.

Every song is staged in a temporary folder inside the library, checked with the same code the
game uses to load it, and only then moved into place, so a broken song never shows up half
added. Archives come from downloads, so extraction refuses paths that would land outside the
staging folder, skips links, and caps how much it will write.
"""

from __future__ import annotations

import os
import shlex
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .chart import DIFFICULTIES, INSTRUMENTS
from .library import MAX_AUDIO_FILE, PreparedSong, SongEntry, prepare, scan, songs_home
from .render import printable

MAX_ARCHIVE_FILES = 10_000
MAX_ARCHIVE_BYTES = 4 << 30  # total written while extracting one archive
SKIPPED_ARCHIVE_PARTS = {"__MACOSX", ".DS_Store", "Thumbs.db"}
OTHER_ARCHIVES = (".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz")
ALREADY_ADDED = "already in your library"


@dataclass
class Report:
    added: list[tuple[PreparedSong, Path]] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (song or file, reason)
    errors: list[str] = field(default_factory=list)  # inputs that couldn't be read at all


def paths_from_text(text: str) -> list[Path]:
    """Paths typed or pasted into the game: what terminals send when files are dropped on them.

    Terminals differ: most escape spaces with backslashes or quote each path, some send file://
    URLs, and some put each file on its own line. A line that is itself an existing path wins,
    so a path with unescaped spaces still works.
    """
    paths = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        whole = _as_path(line)
        if whole.exists():
            paths.append(whole)
            continue
        try:
            if os.name == "nt":  # backslashes separate folders: only quotes group words
                words = [w[1:-1] if len(w) > 1 and w[0] == w[-1] == '"' else w for w in shlex.split(line, posix=False)]
            else:
                words = shlex.split(line)
        except ValueError:  # an unmatched quote
            words = [line]
        paths.extend(_as_path(w) for w in words)
    return paths


def _as_path(s: str) -> Path:
    if s.startswith("file://"):
        s = url2pathname(urlsplit(s).path)  # file:///C:/Songs/a.zip is C:\Songs\a.zip on Windows
    return Path(s).expanduser()


def add(paths: list[Path], dest: Path | None = None, replace: bool = False) -> Report:
    dest = dest or songs_home()
    dest.mkdir(parents=True, exist_ok=True)
    report = Report()
    for path in paths:
        path = path.expanduser()
        label = path.name or str(path)
        if not path.exists():
            report.errors.append(f"{path}: not found")
            continue
        with tempfile.TemporaryDirectory(dir=dest, prefix=".adding-") as tmp:
            staging = Path(tmp)
            try:
                found, broken = _collect(path, staging / "in")
            except (OSError, ValueError, zipfile.BadZipFile) as e:
                report.errors.append(f"{label}: {e}")
                continue
            report.skipped.extend(_split_error(err) for err in broken)
            if not found and not broken:
                report.errors.append(
                    f"{label}: no songs found. A song needs a notes.chart or notes.mid file and audio."
                )
                continue
            for entry in found:
                _add_one(entry, staging, dest, replace, report)
    return report


def _collect(path: Path, into: Path) -> tuple[list[SongEntry], list[str]]:
    """Copy or extract the input into a staging folder; return the songs found there and scan errors."""
    suffix = path.suffix.lower()
    if path.is_dir():
        _copy_tree(path, into)
    elif not path.is_file():  # a FIFO or device would block or never end
        raise ValueError("not a regular file")
    elif suffix == ".sng":
        into.mkdir(parents=True)
        _copy_file(path, into / path.name)
    elif suffix == ".zip" or zipfile.is_zipfile(path):
        _extract_zip(path, into)
    elif suffix in OTHER_ARCHIVES:
        raise ValueError(f"termhero can't open {suffix} files. Extract it, then run: termhero add <folder>")
    else:
        raise ValueError("not a song folder, .sng file or .zip archive")
    return scan([into])


def _split_error(err: str) -> tuple[str, str]:
    name, _, reason = err.partition(": ")
    return name, reason or "couldn't be read"


def _copy_file(src: Path, dst: Path) -> None:
    st = src.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{src.name} is not a regular file")
    if st.st_size > MAX_AUDIO_FILE:
        raise ValueError(f"{src.name} is too large ({st.st_size >> 20} MB)")
    shutil.copyfile(src, dst)


def _copy_tree(src: Path, dst: Path) -> None:
    """Copy regular files and folders; links are skipped, never followed."""
    count = 0
    for dirpath, dirnames, filenames in os.walk(src):  # doesn't descend into linked folders
        rel = Path(dirpath).relative_to(src)
        # Skip staging folders too, or adding a folder that holds the library would copy its own copy.
        dirnames[:] = sorted(d for d in dirnames if d not in SKIPPED_ARCHIVE_PARTS and not d.startswith(".adding-"))
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for name in filenames:
            p = Path(dirpath) / name
            if name in SKIPPED_ARCHIVE_PARTS or p.is_symlink() or not p.is_file():
                continue
            count += 1
            if count > MAX_ARCHIVE_FILES:
                raise ValueError(f"more than {MAX_ARCHIVE_FILES} files")
            _copy_file(p, dst / rel / name)


def _member_path(name: str) -> PurePosixPath | None:
    """The member's path relative to the extraction folder, or None if it must be skipped."""
    p = PurePosixPath(name.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or (p.parts and ":" in p.parts[0]):
        raise ValueError(f"unsafe path in archive: {printable(name)}")
    if not p.parts or any(part in SKIPPED_ARCHIVE_PARTS for part in p.parts):
        return None
    return p


def _extract_zip(path: Path, into: Path) -> None:
    into.mkdir(parents=True)
    written = 0
    with zipfile.ZipFile(path) as zf:
        members = zf.infolist()
        if len(members) > MAX_ARCHIVE_FILES:
            raise ValueError(f"more than {MAX_ARCHIVE_FILES} files")
        for info in members:
            rel = _member_path(info.filename)
            if rel is None or info.is_dir():
                continue
            if stat.S_ISLNK(info.external_attr >> 16):
                continue  # links could point anywhere: skip them
            if info.flag_bits & 0x1:
                raise ValueError("the archive is password-protected")
            target = into.joinpath(*rel.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            # Count what is actually written rather than trusting the sizes in the archive.
            limit = min(MAX_AUDIO_FILE, MAX_ARCHIVE_BYTES - written)
            if target.exists():
                raise ValueError(f"the archive contains {printable(rel.name)} twice")
            with zf.open(info) as src, open(target, "xb") as dst:
                size = 0
                while chunk := src.read(1 << 20):
                    size += len(chunk)
                    if size > limit:
                        what = "the archive" if limit < MAX_AUDIO_FILE else printable(rel.name)
                        raise ValueError(f"{what} is too large")
                    dst.write(chunk)
            written += size


def _add_one(entry: SongEntry, staging: Path, dest: Path, replace: bool, report: Report) -> None:
    label = entry.name
    try:
        prepared = prepare(entry)  # also reads every audio file's header
    except (OSError, ValueError) as e:
        reason = str(e)
        if "no 5-fret" in reason:
            reason = "no guitar, bass, rhythm or keys chart (termhero doesn't play drums or vocals yet)"
        report.skipped.append((label, reason))
        return
    assert entry.path is not None
    final = dest / (_folder_name(entry) + (".sng" if entry.kind == "sng" else ""))
    if final.exists() or final.is_symlink():
        if not replace:
            report.skipped.append((label, ALREADY_ADDED))
            return
        # Move the old copy aside first, and put it back if the new one can't be moved in.
        old = Path(tempfile.mkdtemp(dir=staging, prefix="old-")) / "song"
        os.replace(final, old)
        try:
            os.replace(entry.path, final)
        except OSError as e:
            os.replace(old, final)
            report.skipped.append((label, str(e)))
            return
    else:
        try:
            os.replace(entry.path, final)
        except OSError as e:
            report.skipped.append((label, str(e)))
            return
    report.added.append((prepared, final))


def _folder_name(entry: SongEntry) -> str:
    name = f"{entry.artist} - {entry.name}" if entry.artist else entry.name
    name = "".join("_" if c in '/\\:*?"<>|' else c for c in printable(name))
    name = " ".join(name.split()).strip(". ")[:120].rstrip(". ")
    return name or "song"


def track_summary(prepared: PreparedSong) -> str:
    parts = []
    for inst, (label, *_) in INSTRUMENTS.items():
        diffs = [d for d in reversed(DIFFICULTIES) if (inst, d) in prepared.chart.tracks]
        if not diffs:
            continue
        if len(diffs) == len(DIFFICULTIES):
            parts.append(f"{label} (Easy–Expert)")
        else:
            parts.append(f"{label} ({', '.join(d.title() for d in diffs)})")
    return ", ".join(parts)


def print_report(report: Report, dest: Path) -> int:
    """Print what happened; return the exit status."""
    home = str(Path.home())
    shown = printable(str(dest).replace(home, "~", 1))
    n = len(report.added)
    if n:
        print(f"Added {n} song{'s' * (n != 1)} to {shown}")
        for prepared, _ in report.added:
            e = prepared.entry
            line = " · ".join(x for x in (e.name, e.artist, f"charted by {e.charter}" if e.charter else "") if x)
            print(f"  {printable(line)}")
            print(f"    {track_summary(prepared)}")
    if report.skipped:
        print(f"Skipped {len(report.skipped)}:")
        width = min(32, max(len(printable(name)) for name, _ in report.skipped))
        for name, reason in report.skipped:
            hint = " (add --replace to update it)" if reason == ALREADY_ADDED else ""
            print(f"  {printable(name)[:width]:<{width}}  {printable(reason)}{hint}")
    for err in report.errors:
        print(f"termhero: {printable(err)}")
    if n:
        print("\nRun termhero to play.")
    already = all(reason == ALREADY_ADDED for _, reason in report.skipped)
    return 0 if n or (report.skipped and already and not report.errors) else 1
