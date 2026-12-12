from __future__ import annotations

import json

from termhero.settings import Settings


def test_roundtrip(tmp_path):
    path = tmp_path / "nested" / "settings.json"
    Settings(offset_ms=37.5, speed=1.2, instrument="bass", difficulty="hard").save(path)
    assert Settings.load(path) == Settings(offset_ms=37.5, speed=1.2, instrument="bass", difficulty="hard")
    assert [p.name for p in path.parent.iterdir()] == ["settings.json"]  # no temp files left


def test_missing_or_corrupt_file_gives_defaults(tmp_path):
    assert Settings.load(tmp_path / "nope.json") == Settings()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert Settings.load(bad) == Settings()
    bad.write_text("[1, 2]")
    assert Settings.load(bad) == Settings()


def test_bad_values_are_ignored_or_clamped(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(
        json.dumps({"offset_ms": "lots", "speed": 99, "instrument": "drums", "difficulty": "hard", "extra": 1})
    )
    assert Settings.load(p) == Settings(offset_ms=0.0, speed=4.0, instrument="guitar", difficulty="hard")
    p.write_text(json.dumps({"offset_ms": True, "speed": 1}))
    assert Settings.load(p) == Settings(offset_ms=0.0, speed=1.0)


def test_huge_numbers_and_deep_nesting_give_defaults(tmp_path):
    p = tmp_path / "s.json"
    p.write_text('{"speed": 1' + "0" * 310 + ', "offset_ms": 20}')
    assert Settings.load(p) == Settings(offset_ms=20.0)
    p.write_text("[" * 100_000 + "]" * 100_000)
    assert Settings.load(p) == Settings()


def test_non_finite_values_are_never_saved_and_everything_round_trips(tmp_path):
    p = tmp_path / "s.json"
    Settings(offset_ms=float("nan"), speed=float("inf")).save(p)
    assert "NaN" not in p.read_text() and "Infinity" not in p.read_text()
    assert Settings.load(p) == Settings()
    Settings(offset_ms=1005.0).save(p)
    assert Settings.load(p).offset_ms == 1000.0
    assert json.loads(p.read_text())["offset_ms"] == 1000.0  # saved value == loaded value


def test_concurrent_saves_use_separate_temp_files(tmp_path, monkeypatch):
    import os

    p = tmp_path / "settings.json"
    real_replace = os.replace
    temps = []

    def record(src, dst):
        temps.append(src)
        if len(temps) == 1:
            Settings(speed=2.0).save(p)  # a second instance saves mid-way through the first
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", record)
    Settings(speed=1.0).save(p)
    assert len(set(temps)) == 2
    assert Settings.load(p).speed == 1.0
