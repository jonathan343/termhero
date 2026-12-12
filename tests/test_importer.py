from __future__ import annotations

import os
import stat
import sys
import zipfile
from pathlib import Path

import helpers
import pytest

from termhero import importer, main
from termhero.importer import add
from termhero.library import scan


@pytest.fixture(scope="module")
def demo():
    return helpers.song()


@pytest.fixture
def song_dir(tmp_path, demo) -> Path:
    return helpers.write_folder(tmp_path / "downloads" / "Some Song", demo, stems="wav")


def zip_dir(src: Path, zpath: Path, prefix: str = "") -> Path:
    with zipfile.ZipFile(zpath, "w") as zf:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                zf.write(p, prefix + p.relative_to(src.parent).as_posix())
    return zpath


def library(dest: Path) -> list[str]:
    return sorted(p.name for p in dest.iterdir())


def test_adds_an_sng_file(tmp_path, demo):
    sng = helpers.write_sng_file(tmp_path / "download.sng", demo)
    dest = tmp_path / "songs"
    report = add([sng], dest)
    assert [p.name for _, p in report.added] == ["Sng Band - Pentatonic Panic.sng"]
    assert library(dest) == ["Sng Band - Pentatonic Panic.sng"]
    assert sng.exists()  # the download is left alone
    entries, errors = scan([dest])
    assert [e.artist for e in entries] == ["Sng Band"] and not errors


def test_adds_a_folder(tmp_path, song_dir):
    dest = tmp_path / "songs"
    report = add([song_dir], dest)
    assert len(report.added) == 1 and not report.skipped and not report.errors
    assert library(dest) == ["Test Band - Pentatonic Panic"]
    assert sorted(p.name for p in (dest / "Test Band - Pentatonic Panic").iterdir()) == sorted(
        p.name for p in song_dir.iterdir()
    )
    assert song_dir.exists()


def test_adds_every_song_in_a_nested_zip_and_ignores_mac_clutter(tmp_path, demo, song_dir):
    helpers.write_folder(tmp_path / "pack" / "deep" / "inside" / "Other", demo, stems="wav", ini_extra="name = Two\n")
    helpers.write_sng_file(tmp_path / "pack" / "three.sng", demo)
    (tmp_path / "pack" / "__MACOSX").mkdir()
    (tmp_path / "pack" / "__MACOSX" / "._three.sng").write_bytes(b"resource fork")
    zpath = zip_dir(tmp_path / "pack", tmp_path / "pack.zip")
    dest = tmp_path / "songs"
    report = add([zpath], dest)
    assert not report.skipped and not report.errors
    assert library(dest) == ["Sng Band - Pentatonic Panic.sng", "Test Band - Two"]


def test_existing_songs_are_skipped_unless_replaced(tmp_path, song_dir):
    dest = tmp_path / "songs"
    add([song_dir], dest)
    (song_dir / "song.ini").write_text("[Song]\nname = Pentatonic Panic\nartist = Test Band\ncharter = v2\n")
    report = add([song_dir], dest)
    assert not report.added and "already in your library" in report.skipped[0][1]
    assert "charter = tests" in (dest / "Test Band - Pentatonic Panic" / "song.ini").read_text()
    report = add([song_dir], dest, replace=True)
    assert len(report.added) == 1
    assert "charter = v2" in (dest / "Test Band - Pentatonic Panic" / "song.ini").read_text()
    assert library(dest) == ["Test Band - Pentatonic Panic"]  # no staging folders left behind


def test_broken_songs_are_skipped_with_a_reason(tmp_path, demo, song_dir):
    no_audio = tmp_path / "pack" / "No Audio"
    helpers.write_folder(no_audio, demo, stems="wav", ini_extra="name = Silent\n")
    for p in no_audio.glob("*.wav"):
        p.unlink()
    drums = tmp_path / "pack" / "Drums"
    helpers.write_folder(drums, demo, stems="wav", ini_extra="name = Drums Only\n")
    (drums / "notes.chart").write_text(helpers.chart_text(demo, section="ExpertDrums"))
    (tmp_path / "pack" / "junk.sng").write_bytes(b"junk")
    dest = tmp_path / "songs"
    report = add([tmp_path / "pack"], dest)
    reasons = dict(report.skipped)
    assert "no audio" in reasons["Silent"]
    assert "doesn't play drums" in reasons["Drums Only"]
    assert "junk.sng" in reasons
    assert not report.added and library(dest) == []


def test_inputs_without_songs_are_errors(tmp_path):
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos" / "cat.jpg").write_bytes(b"jpg")
    (tmp_path / "pack.rar").write_bytes(b"rar")
    (tmp_path / "notes.txt").write_text("hi")
    report = add([tmp_path / "photos", tmp_path / "pack.rar", tmp_path / "notes.txt", tmp_path / "missing"],
                 tmp_path / "songs")  # fmt: skip
    assert [e.split(": ")[0] for e in report.errors] == ["photos", "pack.rar", "notes.txt", str(tmp_path / "missing")]
    assert "no songs found" in report.errors[0]
    assert "can't open .rar" in report.errors[1]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_fifo_is_refused_without_blocking(tmp_path):
    fifo = tmp_path / "song.zip"
    os.mkfifo(fifo)
    report = add([fifo], tmp_path / "songs")
    assert "not a regular file" in report.errors[0]


@pytest.mark.parametrize("name", ["../evil.txt", "/abs/evil.txt", "Song/../../evil.txt", "C:/evil.txt", "..\\evil.txt"])
def test_zip_paths_outside_the_staging_folder_are_refused(tmp_path, song_dir, name):
    zpath = zip_dir(song_dir, tmp_path / "evil.zip")
    with zipfile.ZipFile(zpath, "a") as zf:
        zf.writestr(name, b"pwned")
    dest = tmp_path / "home" / "songs"
    report = add([zpath], dest)
    assert "unsafe path" in report.errors[0] and not report.added
    assert not list(tmp_path.rglob("evil.txt"))
    assert library(dest) == []


def test_zip_links_are_skipped(tmp_path, song_dir):
    zpath = zip_dir(song_dir, tmp_path / "links.zip")
    with zipfile.ZipFile(zpath, "a") as zf:
        info = zipfile.ZipInfo("Some Song/link.ogg")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    dest = tmp_path / "songs"
    report = add([zpath], dest)
    assert len(report.added) == 1
    assert "link.ogg" not in os.listdir(dest / "Test Band - Pentatonic Panic")


def test_zip_bombs_are_stopped_by_what_is_written(tmp_path, song_dir, monkeypatch):
    zpath = tmp_path / "bomb.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Song/song.ogg", b"\0" * (3 << 20))
    monkeypatch.setattr(importer, "MAX_AUDIO_FILE", 2 << 20)
    report = add([zpath], tmp_path / "songs")
    assert "song.ogg is too large" in report.errors[0]

    monkeypatch.setattr(importer, "MAX_AUDIO_FILE", 512 << 20)
    monkeypatch.setattr(importer, "MAX_ARCHIVE_BYTES", 1 << 20)
    report = add([zip_dir(song_dir, tmp_path / "big.zip")], tmp_path / "songs")
    assert "the archive is too large" in report.errors[0]
    assert library(tmp_path / "songs") == []


def test_password_protected_and_duplicate_zip_members(tmp_path):
    zpath = tmp_path / "locked.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Song/notes.chart", b"x")
    # zipfile won't write encrypted entries: set the "encrypted" flag in both headers by hand.
    data = bytearray(zpath.read_bytes())
    for sig, flags_at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        data[data.index(sig) + flags_at] |= 0x1
    zpath.write_bytes(data)
    assert "password-protected" in add([zpath], tmp_path / "songs").errors[0]

    zpath = tmp_path / "twice.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Song/notes.chart", b"x")
        with pytest.warns(UserWarning, match="Duplicate name"):
            zf.writestr("Song/notes.chart", b"y")
    assert "contains notes.chart twice" in add([zpath], tmp_path / "songs").errors[0]


def test_folder_names_are_safe(tmp_path, demo):
    d = helpers.write_folder(tmp_path / "dl" / "x", demo, stems="wav")
    (d / "song.ini").write_text("[Song]\nname = ../What?: A <Song>\x1b[31m.\nartist = AC/DC\n")
    dest = tmp_path / "songs"
    add([d], dest)
    [name] = library(dest)
    assert "/" not in name and "\x1b" not in name and not name.endswith(".")
    assert name.startswith("AC_DC - ")


def test_adding_the_library_itself_finds_only_duplicates(tmp_path, song_dir):
    dest = tmp_path / "home" / "songs"
    add([song_dir], dest)
    report = add([tmp_path / "home"], dest)
    assert not report.added and not report.errors
    assert [reason for _, reason in report.skipped] == ["already in your library"]
    assert library(dest) == ["Test Band - Pentatonic Panic"]


def test_scan_ignores_leftover_staging_folders(tmp_path, demo):
    helpers.write_folder(tmp_path / ".adding-abc123" / "in" / "Song", demo, stems="wav")
    assert scan([tmp_path]) == ([], [])


def test_cli(tmp_path, monkeypatch, capsys, song_dir):
    monkeypatch.setenv("TERMHERO_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "argv", ["termhero", "add", str(song_dir)])
    with pytest.raises(SystemExit) as exit:
        main()
    out = capsys.readouterr().out
    assert exit.value.code == 0
    assert "Added 1 song to" in out and "Pentatonic Panic · Test Band · charted by tests" in out
    assert "Guitar (" in out
    assert library(tmp_path / "home" / "songs") == ["Test Band - Pentatonic Panic"]

    with pytest.raises(SystemExit) as exit:  # already there: nothing to do, but not a failure
        main()
    assert exit.value.code == 0 and "already in your library (add --replace to update it)" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["termhero", "add", str(tmp_path / "missing")])
    with pytest.raises(SystemExit) as exit:
        main()
    assert exit.value.code == 1 and "not found" in capsys.readouterr().out
