"""Song previews: a short window of the highlighted song, decoded fast and played on the song list."""

from __future__ import annotations

import io
import time
from pathlib import Path
from types import SimpleNamespace

import helpers
import numpy as np
import pytest
import soundfile as sf
from test_game import make_game

import termhero.audio as audio_module
import termhero.game as game_module
import termhero.library as library_module
from termhero.audio import PreviewPlayer
from termhero.chart import Note
from termhero.formats.chartfile import song_section
from termhero.library import SongEntry, chart_preview_start, preview_audio, scan
from termhero.mixdown import PREVIEW_RATE, preview_window
from termhero.render import Canvas
from termhero.settings import Settings

RATE = 44100


def ramp_wav(seconds: float, rate: int = RATE, channels: int = 2) -> bytes:
    """A level that rises with time (sample = t / 1000), so a window's position can be read back."""
    t = np.arange(int(seconds * rate), dtype=np.float32) / rate
    audio = np.repeat((t / 1000)[:, None], channels, axis=1)
    buf = io.BytesIO()
    sf.write(buf, audio, rate, format="WAV", subtype="FLOAT")
    return buf.getvalue()


def level_at(window: np.ndarray, second: float) -> float:
    return float(window[int(second * PREVIEW_RATE), 0]) * 1000


def test_the_window_starts_where_asked_and_is_the_right_length():
    data = ramp_wav(60)
    w = preview_window([lambda: data], 30.0, 5.0)
    assert w.shape == (5 * PREVIEW_RATE, 2)
    assert level_at(w, 0) == pytest.approx(30.0, abs=0.01) and level_at(w, 4) == pytest.approx(34.0, abs=0.01)


def test_without_a_start_it_plays_from_30_percent_and_never_runs_off_the_end():
    data = ramp_wav(100)
    assert level_at(preview_window([lambda: data], None, 5.0), 0) == pytest.approx(30.0, abs=0.01)
    assert level_at(preview_window([lambda: data], 98.0, 5.0), 0) == pytest.approx(95.0, abs=0.01)
    short = ramp_wav(3)  # shorter than the window: all of it, then silence
    w = preview_window([lambda: short], 10.0, 5.0)
    assert level_at(w, 1) == pytest.approx(1.0, abs=0.01) and not w[4 * PREVIEW_RATE :].any()


def test_stems_at_different_rates_and_channel_counts_mix_at_one_rate():
    a, b = ramp_wav(60, 44100, channels=1), ramp_wav(60, 48000)
    w = preview_window([lambda: a, lambda: b], 20.0, 2.0)
    assert w.shape == (2 * PREVIEW_RATE, 2)
    assert level_at(w, 1) == pytest.approx(42.0, abs=0.05)  # both stems at 21 s, added


def test_loud_mixes_are_brought_under_full_scale():
    loud = io.BytesIO()
    sf.write(loud, np.full((RATE * 10, 2), 0.8, np.float32), RATE, format="WAV", subtype="FLOAT")
    data = loud.getvalue()
    w = preview_window([lambda: data, lambda: data], 2.0, 2.0)
    assert abs(w).max() == pytest.approx(0.9)


def test_songs_in_folders_and_sng_files_preview(tmp_path):
    s = helpers.song()
    folder = helpers.write_folder(tmp_path / "Folder", s, stems="wav", ini_extra="preview_start_time = 1000\n")
    helpers.write_sng_file(tmp_path / "packed.sng", s)
    entries, errors = scan([tmp_path])
    assert not errors
    by_kind = {e.kind: e for e in entries}
    assert by_kind["folder"].preview_ms == 1000 and by_kind["sng"].preview_ms == 0
    for entry in entries:
        w = preview_audio(entry)
        assert w.shape[1] == 2 and abs(w).max() > 0.01
    expected = helpers.resample(s.backing + s.lead, s.sample_rate, PREVIEW_RATE)
    start = PREVIEW_RATE  # preview_start_time = 1000 ms
    got = preview_audio(SongEntry(folder, "folder", "x", preview_ms=1000))
    assert np.allclose(
        got[:4800],
        expected[start : start + 4800] * (got[:4800].max() / max(1e-9, expected[start : start + 4800].max())),
        atol=0.05,
    )


def test_a_negative_preview_start_means_unset(tmp_path):
    helpers.write_folder(tmp_path / "S", helpers.song(), stems="wav", ini_extra="preview_start_time = -1\n")
    (entry,), _ = scan([tmp_path])
    assert entry.preview_ms == 0


def test_the_previews_setting_is_saved_and_only_takes_a_boolean(tmp_path):
    path = tmp_path / "settings.json"
    Settings(previews=False).save(path)
    assert Settings.load(path).previews is False
    path.write_text('{"previews": "no"}')
    assert Settings.load(path).previews is True


# -- the player ------------------------------------------------------------------


class FakeDevice:
    def __init__(self, **kwargs):
        self.gen = None
        self.closed = False

    def start(self, gen):
        self.gen = gen

    def stop(self):
        pass

    def close(self):
        self.closed = True


@pytest.fixture
def device(monkeypatch):
    monkeypatch.setattr(audio_module.miniaudio, "PlaybackDevice", FakeDevice)


def pull(p: PreviewPlayer, seconds: float) -> np.ndarray:
    frames = int(seconds * p.sr)
    return np.frombuffer(p.device.gen.send(frames), np.float32).reshape(-1, 2)


def test_a_preview_fades_in_plays_fades_out_and_loops_after_a_gap(device):
    p = PreviewPlayer(1000)
    p.play(np.full((5000, 2), 0.5, np.float32))  # 5 s at 1 kHz
    out = np.concatenate([pull(p, 0.5) for _ in range(14)])[:, 0]  # 7 s: one loop is 5 s + 1 s gap
    vol = 0.5 * p.VOLUME
    assert out[0] == 0 and out[300] == pytest.approx(vol * 0.5, rel=0.01)  # fading in
    assert out[1000:2900].min() == pytest.approx(vol)  # full
    assert out[4900] < vol * 0.1 and not out[5000:6000].any()  # faded out, then a gap
    assert 0 < out[6300] < vol  # and round again


def test_moving_on_fades_out_quickly_before_the_next_preview(device):
    p = PreviewPlayer(1000)
    p.play(np.full((5000, 2), 0.5, np.float32))
    pull(p, 1.5)
    p.play(np.full((5000, 2), -0.5, np.float32))
    out = pull(p, 0.1)[:, 0]
    assert out[0] > 0 and out[-1] < out[0]  # the old one fading out, never cut
    pull(p, 0.1)  # the rest of the fade
    after = np.concatenate([pull(p, 0.1) for _ in range(10)])[:, 0]
    assert after.min() < 0 and not (after > 0.01).any()  # the new one, after a fade to silence
    p.stop()
    pull(p, 0.3)
    assert not pull(p, 0.1).any()
    p.close()
    assert p.device.closed


# -- the song list ---------------------------------------------------------------


class FakePreviewPlayer:
    made: list[FakePreviewPlayer] = []
    fail = False

    def __init__(self, rate, null_backend=False):
        if FakePreviewPlayer.fail:
            raise audio_module.NoAudioDevice("failed to init device")
        self.played, self.stops, self.closed = [], 0, False
        FakePreviewPlayer.made.append(self)

    def play(self, window):
        self.played.append(window)

    def stop(self):
        self.stops += 1

    def close(self):
        self.closed = True


@pytest.fixture
def song_list(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(game_module.time, "perf_counter", lambda: now[0])
    FakePreviewPlayer.made, FakePreviewPlayer.fail = [], False
    monkeypatch.setattr(game_module, "PreviewPlayer", FakePreviewPlayer)
    g = make_game([])
    g.term.size = (80, 24)
    g.entries = [SongEntry(Path(f"/lib/{n}"), "folder", n) for n in ("Alpha", "Beta")]
    g.preview_window = lambda entry: entry.name  # the "audio" says which song it came from
    return g, now


def settle(g, now, seconds):
    """Let time pass on the song list, letting any decoding job finish."""
    now[0] += seconds
    g.tick_preview()
    if g.preview_job is not None:
        g.preview_job.exception(timeout=5)  # wait for it; the game deals with any error
    g.tick_preview()


def test_a_preview_starts_once_the_highlight_rests(song_list):
    g, now = song_list
    g.tick_preview()
    settle(g, now, 0.2)
    assert not FakePreviewPlayer.made  # still moving through the list, maybe
    settle(g, now, 0.2)
    (p,) = FakePreviewPlayer.made
    assert p.played == ["Alpha"]
    settle(g, now, 5)
    assert p.played == ["Alpha"]  # handed over once; the player loops it


def test_moving_on_stops_the_preview_and_drops_a_late_result(song_list):
    g, now = song_list
    g.tick_preview()
    settle(g, now, 0.4)
    (p,) = FakePreviewPlayer.made
    release = []
    g.preview_window = lambda entry: release.append(1) or time.sleep(0.05) or entry.name
    g.song_select_key("down")
    g.tick_preview()
    assert p.stops == 1
    now[0] += 0.4
    g.tick_preview()  # Beta's job starts
    job = g.preview_job
    g.song_select_key("up")  # back to Alpha before Beta's preview arrives
    g.tick_preview()
    job.result(timeout=5)
    g.tick_preview()
    assert p.played == ["Alpha"]  # Beta's late result was never played
    settle(g, now, 0.4)
    assert p.played == ["Alpha", "Alpha"]


def test_m_turns_previews_off_and_on_and_it_is_saved(song_list):
    g, now = song_list
    g.tick_preview()
    settle(g, now, 0.4)
    (p,) = FakePreviewPlayer.made
    g.song_select_key("m")
    assert p.closed and not g.previews and g.setting_notice == "Song previews off"
    settle(g, now, 1)
    assert len(FakePreviewPlayer.made) == 1
    saved = []
    g.save_settings = saved.append
    g.persist()
    assert saved[-1].previews is False
    g.song_select_key("M")
    g.tick_preview()  # the usual short wait starts now
    settle(g, now, 0.4)
    assert len(FakePreviewPlayer.made) == 2 and FakePreviewPlayer.made[1].played == ["Alpha"]


def test_typing_m_in_a_search_types_it(song_list):
    g, _ = song_list
    g.song_select_key("/")
    g.song_select_key("m")
    assert g.query == "m" and g.previews


def test_no_previews_without_sound(song_list):
    g, now = song_list
    g.null_audio = True
    g.tick_preview()
    settle(g, now, 1)
    assert not FakePreviewPlayer.made
    g.null_audio = False
    FakePreviewPlayer.fail = True
    g.tick_preview()
    settle(g, now, 1)
    assert g.preview_failed and g.message is None  # quiet, no error
    FakePreviewPlayer.fail = False
    g.song_select_key("down")
    settle(g, now, 1)
    assert not FakePreviewPlayer.made  # not retried every song


def test_a_song_that_wont_decode_has_no_preview(song_list):
    g, now = song_list

    def broken(entry):
        raise ValueError("bad ogg")

    g.preview_window = broken
    g.tick_preview()
    settle(g, now, 0.4)
    assert not FakePreviewPlayer.made or not FakePreviewPlayer.made[0].played
    assert g.message is None


def test_the_preview_plays_on_through_the_track_picker_and_stops_when_the_song_starts(song_list):
    g, now = song_list
    g.tick_preview()
    settle(g, now, 0.4)
    (p,) = FakePreviewPlayer.made
    seen = {}

    def open_song(entry):
        seen["open"] = not p.closed  # still playing while the track is picked and loaded
        return g.song

    def play(song):
        seen["play"] = p.closed and g.preview_player is None
        raise game_module.Quit

    g.menu = lambda draw, on_key: g.entries[0]
    g.open_song, g.play, g.persist = open_song, play, lambda: None
    g.run()
    assert seen == {"open": True, "play": True}


def test_track_picker_frames_keep_previews_going(song_list):
    g, _ = song_list
    ticks = []
    g.tick_preview = lambda: ticks.append(1)  # starts a preview that was still loading at Enter
    notes = {("guitar", "expert"): [Note(1.0, 0)]}
    prepared = SimpleNamespace(
        entry=g.entries[0],
        chart_id="",
        tracks={k: len(v) for k, v in notes.items()},
        chart=SimpleNamespace(tracks=notes),
        length=lambda instrument, difficulty: 100.0,
    )

    def menu(draw, on_key):
        draw(Canvas(80, 24))

    g.menu = menu
    g.track_select(prepared)
    assert ticks


def test_the_hint_says_mute_or_unmute(song_list):
    g, _ = song_list

    def footer():
        c = Canvas(80, 24)
        g.term.size = (80, 24)
        g.draw_song_select(c)
        return "".join(c.ch[-2])

    assert "M mute" in footer()
    g.song_select_key("m")
    assert "M unmute" in footer()


def test_the_demo_previews_from_its_generated_audio():
    g = make_game([])
    demo = SimpleNamespace(
        backing=np.full((RATE * 60, 2), 0.2, np.float32),
        lead=np.full((RATE * 60, 2), 0.1, np.float32),
        sample_rate=RATE,
    )
    g.demo = lambda: demo
    w = g.preview_window(SongEntry(None, "demo", "Pentatonic Panic"))
    assert w.shape[0] == pytest.approx(20 * PREVIEW_RATE, abs=2) and w[1000, 0] == pytest.approx(0.3, abs=0.01)


@pytest.mark.parametrize(
    ("ini", "chart", "start"),
    [
        ("", "  PreviewStart = 12.5\n", 12.5),  # only the chart says
        ("preview_start_time = 30000\n", "  PreviewStart = 12.5\n", 30.0),  # song.ini wins
        ("", "", None),  # neither: 30% in
        ("", "  PreviewStart = 0\n", None),  # Moonscraper writes 0 for unset
        ("", "  PreviewStart = soon\n", None),
    ],
)
def test_a_chart_preview_start_is_used_when_song_ini_has_none(tmp_path, monkeypatch, ini, chart, start):
    d = helpers.write_folder(tmp_path / "S", helpers.song(), stems="wav", ini_extra=ini)
    text = (d / "notes.chart").read_text()
    (d / "notes.chart").write_text(text.replace("  Resolution", chart + "  Resolution", 1))
    (entry,), _ = scan([tmp_path])
    asked = []
    monkeypatch.setattr(library_module, "preview_window", lambda reads, s, seconds: asked.append(s))
    preview_audio(entry)
    assert asked == [start]


def test_midi_songs_have_no_chart_preview_start(tmp_path):
    d = helpers.write_folder(tmp_path / "S", helpers.song(), chart="mid", stems="wav")
    assert chart_preview_start(SongEntry(d, "folder", "S").source()) is None


def test_reading_the_song_section_skips_the_notes():
    meta = song_section('[Song]\n{\n  Name = "A"\n  PreviewStart = 4\n}\n[ExpertSingle]\n{\n  0 = N 0 0\n}\n')
    assert meta == {"name": "A", "previewstart": "4"}
