from __future__ import annotations

import pytest

from termhero.audio import SongClock

SR = 48000
FRAMES = 480  # 10 ms periods


def feed(clock: SongClock, t0: float, pos0: int, n: int) -> tuple[float, int]:
    """n steady callbacks starting at wall time t0 and stream position pos0."""
    t, pos = t0, pos0
    for _ in range(n):
        clock.on_callback(t, pos, FRAMES)
        t += FRAMES / SR
        pos += FRAMES
    return t, pos


def test_steady_clock_tracks_the_stream():
    c = SongClock(SR, latency=0.03)
    t, pos = feed(c, 100.0, 0, 50)
    # Halfway through the last delivered period, song time = stream position - latency.
    last_start = pos - FRAMES
    assert c.song_time(t - 0.005) == pytest.approx(last_start / SR + 0.005 - 0.03, abs=1e-6)
    # It never runs past the audio handed over so far, even if the next callback is late.
    assert c.song_time(t + 0.005) == pytest.approx(pos / SR - 0.03, abs=1e-6)


def test_clock_freezes_while_audio_is_stalled():
    c = SongClock(SR, latency=0.0)
    t, pos = feed(c, 100.0, 0, 50)
    at_stall = c.song_time(t)
    # No callbacks for 300 ms: the clock may run at most ~one period past the last audio.
    assert c.song_time(t + 0.3) <= pos / SR + FRAMES / SR + 1e-9
    assert c.song_time(t + 0.3) - at_stall < 0.025


def test_clock_resyncs_after_a_stall_without_jumping_back():
    c = SongClock(SR, latency=0.0)
    t, pos = feed(c, 100.0, 0, 50)
    frozen = c.song_time(t + 0.3)
    # Audio resumes 300 ms late, continuing from where it stopped.
    t2, pos2 = feed(c, t + 0.3, pos, 5)
    now = c.song_time(t2)
    assert now == pytest.approx(pos2 / SR, abs=FRAMES / SR)  # tracks the real position immediately
    assert now >= frozen - FRAMES / SR  # at most one period of correction
    # And it keeps tracking: no delayed backward jump once the old samples would have aged out.
    t3, pos3 = feed(c, t2, pos2, 80)
    assert c.song_time(t3) == pytest.approx(pos3 / SR, abs=FRAMES / SR)


def test_not_started_until_after_priming():
    c = SongClock(SR, latency=0.0)
    feed(c, 0.0, 0, 3)
    assert not c.started
    feed(c, 0.03, 3 * FRAMES, 1)
    assert c.started


def test_stall_detected_when_device_resumes_with_a_bigger_buffer():
    c = SongClock(SR, latency=0.0)
    t, pos = feed(c, 100.0, 0, 50)
    # 300 ms gap, then a 100 ms callback: the gap is judged against the old 10 ms period.
    c.on_callback(t + 0.3, pos, 4800)
    assert c.song_time(t + 0.3) == pytest.approx(pos / SR, abs=1e-6)


def test_stall_freezes_exactly_where_the_stream_resumes():
    # The review's case: 10 ms callbacks, 30 ms latency, 300 ms stall.
    c = SongClock(SR, latency=0.03)
    t, pos = feed(c, 100.0, 0, 50)
    frozen = c.song_time(t + 0.3)  # a frame drawn during the stall
    c.on_callback(t + 0.3, pos, FRAMES)  # audio resumes where it stopped
    assert c.song_time(t + 0.3) == pytest.approx(frozen, abs=1e-9)  # no step back, nothing premature


def test_stall_detected_when_device_resumes_with_a_smaller_buffer():
    c = SongClock(SR, latency=0.0)
    big = 4800  # 100 ms callbacks
    t, pos = 100.0, 0
    for _ in range(50):
        c.on_callback(t, pos, big)
        t, pos = t + 0.1, pos + big
    c.on_callback(t + 0.3, pos, FRAMES)  # 300 ms late, then 10 ms callbacks
    assert c.song_time(t + 0.3) == pytest.approx(pos / SR, abs=1e-6)
    c.on_callback(t + 0.31, pos + FRAMES, FRAMES)
    assert c.song_time(t + 0.31) == pytest.approx((pos + FRAMES) / SR, abs=1e-6)
