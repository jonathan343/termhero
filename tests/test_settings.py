from __future__ import annotations

import json

from termhero.settings import Settings


def test_roundtrip(tmp_path):
    path = tmp_path / "nested" / "settings.json"
    Settings(offset_ms=37.5, speed=1.2, instrument="bass", difficulty="hard").save(path)
    assert Settings.load(path) == Settings(offset_ms=37.5, speed=1.2, instrument="bass", difficulty="hard")
    assert not path.with_suffix(".json.tmp").exists()


def test_missing_or_corrupt_file_gives_defaults(tmp_path):
    assert Settings.load(tmp_path / "nope.json") == Settings()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert Settings.load(bad) == Settings()
    bad.write_text("[1, 2]")
    assert Settings.load(bad) == Settings()


def test_bad_values_are_ignored_or_clamped(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"offset_ms": "lots", "speed": 99, "instrument": "drums", "difficulty": "hard", "extra": 1}))
    assert Settings.load(p) == Settings(offset_ms=0.0, speed=4.0, instrument="guitar", difficulty="hard")
    p.write_text(json.dumps({"offset_ms": True, "speed": 1}))
    assert Settings.load(p) == Settings(offset_ms=0.0, speed=1.0)
