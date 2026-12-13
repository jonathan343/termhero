"""Audio playback with the audio stream as the master clock.

Every time the device asks for more samples we record (perf_counter, stream
position). The chunk we are filling will be heard roughly one buffer-length
later. A rolling median of (position - wallclock) gives a stable mapping from
perf_counter() to "song time as currently heard", which the game uses both for
drawing and for timestamping key presses.

The clock never runs ahead of the audio actually handed to the device: if the
device stalls (e.g. Bluetooth reconnecting), the song freezes instead of
scrolling notes past the player, and the mapping is rebuilt when audio resumes.
"""

from __future__ import annotations

import statistics
import time
from collections import deque

import miniaudio
import numpy as np

STALL_SECONDS = 0.1  # a gap between callbacks longer than this means the device stalled


class NoAudioDevice(Exception):
    """The sound device couldn't be opened or started: none attached, or a VM or remote session without one."""


class SongClock:
    """Maps perf_counter() to heard song time from (time, position) samples of audio callbacks."""

    def __init__(self, sample_rate: int, latency: float) -> None:
        self.sr = sample_rate
        self.latency = latency
        self.user_offset = 0.0  # seconds; extra latency compensation from calibration
        self._samples: deque[float] = deque(maxlen=64)
        self._callbacks = 0
        self._offset: float | None = None
        self._last_t: float | None = None
        self._limit = 0.0  # furthest stream position (s) the clock may report, see on_callback
        self.period = 0.0  # seconds of audio per callback
        self.jitter_ms = 0.0

    def on_callback(self, t: float, start: int, frames: int) -> None:
        """Called from the audio thread when the device asks for frames [start, start+frames)."""
        period = frames / self.sr
        # Judge the gap by the smaller of the old and new periods, so a device that resumes
        # with a different buffer size can't hide a stall behind a larger threshold.
        expected = min(self.period or period, period)
        if self._last_t is not None and t - self._last_t > max(STALL_SECONDS, 5 * expected):
            self._samples.clear()  # the old wall-clock mapping no longer holds
        self._last_t = t
        self.period = period
        # Never report past the end of the audio handed to the device so far. If callbacks
        # stop, the clock freezes exactly where the stream resumes, so judgments made during
        # a stall never run ahead of the audio. (A late callback costs a tiny freeze.)
        self._limit = (start + frames) / self.sr
        self._callbacks += 1
        if self._callbacks > 3:  # skip initial buffer priming
            self._samples.append(start / self.sr - t)
            self._offset = statistics.median(self._samples)
            if self._callbacks % 16 == 0 and len(self._samples) > 2:
                self.jitter_ms = statistics.pstdev(self._samples) * 1000

    @property
    def started(self) -> bool:
        return self._offset is not None

    def resync(self) -> None:
        """Forget the wall-clock mapping (after a pause): the next callback sets a new one."""
        self._samples.clear()
        self._last_t = None

    def song_time(self, t: float) -> float:
        if self._offset is None:
            return -1e9
        position = min(t + self._offset, self._limit)
        return position - self.latency - self.user_offset


class Player:
    def __init__(
        self,
        backing: np.ndarray,
        lead: np.ndarray | None,
        sample_rate: int,
        lead_in: float = 2.5,
        period_ms: int = 10,
        null_backend: bool = False,
    ) -> None:
        """backing/lead: float32 arrays of shape (frames, 2). lead is the muteable stem."""
        self.backing = backing
        self.lead = lead
        self.sr = sample_rate
        self.n = len(backing)
        # Start before zero so there is silence while the first notes scroll in.
        self.pos = -int(lead_in * sample_rate)  # frames handed to the device so far
        self.lead_target = 1.0
        self._lead_gain = 1.0
        # Paused: the device gets silence and neither the song nor the clock moves. With no
        # callbacks the clock freezes where the stream stopped, and picks up there on resume.
        self.paused = False

        backends = [miniaudio.Backend.NULL] if null_backend else None
        try:
            self.device = miniaudio.PlaybackDevice(
                output_format=miniaudio.SampleFormat.FLOAT32,
                nchannels=2,
                sample_rate=sample_rate,
                buffersize_msec=period_ms,
                backends=backends,
                app_name="termhero",
            )
        except miniaudio.MiniaudioError as e:
            raise NoAudioDevice(str(e)) from e
        self.backend = self.device.backend
        # pyminiaudio doesn't expose the device's real buffer depth, so estimate
        # miniaudio's default of 3 periods; the calibration offset absorbs the rest
        # (plus Bluetooth/DAC latency, which no API reports reliably anyway).
        self.clock = SongClock(sample_rate, latency=3 * period_ms / 1000)

    # -- audio thread ---------------------------------------------------------

    def _generator(self):
        frames = yield b""
        while True:
            if self.paused:
                frames = yield bytes(frames * 2 * 4)  # float32 stereo silence
                continue
            t = time.perf_counter()
            start = self.pos
            out = np.zeros((frames, 2), np.float32)
            # Ramp lead gain toward its target over ~30ms to avoid clicks.
            g0 = self._lead_gain
            step = frames / (0.03 * self.sr)
            g1 = g0 + max(-step, min(step, self.lead_target - g0))
            a, b = max(start, 0), min(start + frames, self.n)
            if b > a:
                o = a - start
                out[o : o + b - a] = self.backing[a:b]
                if self.lead is not None:
                    ramp = np.linspace(g0, g1, b - a, dtype=np.float32)[:, None]
                    out[o : o + b - a] += self.lead[a:b] * ramp
            self._lead_gain = g1
            self.pos = start + frames  # keeps advancing (silence) after the song ends
            self.clock.on_callback(t, start, frames)
            frames = yield out.tobytes()

    # -- main thread ----------------------------------------------------------

    def start(self) -> None:
        gen = self._generator()
        next(gen)
        try:
            self.device.start(gen)
        except miniaudio.MiniaudioError as e:
            raise NoAudioDevice(str(e)) from e

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.clock.resync()  # the song stood still while the wall clock ran on
        self.paused = False

    def close(self) -> None:
        try:
            self.device.stop()
        finally:
            self.device.close()

    @property
    def started(self) -> bool:
        return self.clock.started

    def song_time(self, t: float | None = None) -> float:
        """Song time (seconds) being heard at perf_counter() time t."""
        return self.clock.song_time(time.perf_counter() if t is None else t)

    @property
    def user_offset(self) -> float:
        return self.clock.user_offset

    @user_offset.setter
    def user_offset(self, value: float) -> None:
        self.clock.user_offset = value

    @property
    def latency(self) -> float:
        return self.clock.latency

    @property
    def jitter_ms(self) -> float:
        return self.clock.jitter_ms

    @property
    def period_ms(self) -> float:
        return self.clock.period * 1000


class PreviewPlayer:
    """Plays the song list's preview: one song at a time, looping, fading between songs.

    The main thread hands over a whole buffer with play() and asks for quiet with stop();
    the audio thread fades the current preview out before starting the next one.
    """

    VOLUME = 0.6  # under the songs themselves
    FADE_IN, FADE_OUT, GAP = 0.6, 2.0, 1.0  # seconds: the loop's own fades, then silence
    SWITCH = 0.15  # seconds to fade out when the highlight moves on

    def __init__(self, sample_rate: int, null_backend: bool = False) -> None:
        self.sr = sample_rate
        self.loop: np.ndarray | None = None  # what's playing, with its fades and gap
        self.pos = 0
        self.gain = 0.0
        self.pending: np.ndarray | None = None  # next preview, once the current one fades out
        self.switching = False  # pending (even None: silence) waits for the fade
        backends = [miniaudio.Backend.NULL] if null_backend else None
        try:
            self.device = miniaudio.PlaybackDevice(
                output_format=miniaudio.SampleFormat.FLOAT32,
                nchannels=2,
                sample_rate=sample_rate,
                buffersize_msec=20,
                backends=backends,
                app_name="termhero",
            )
            gen = self._generator()
            next(gen)
            self.device.start(gen)
        except miniaudio.MiniaudioError as e:
            raise NoAudioDevice(str(e)) from e

    def looped(self, window: np.ndarray) -> np.ndarray:
        """The window with a fade in, a long fade out and a gap of silence, ready to repeat."""
        n = len(window)
        env = np.ones(n, np.float32)
        a, r = min(n, int(self.FADE_IN * self.sr)), min(n, int(self.FADE_OUT * self.sr))
        env[:a] = np.linspace(0, 1, a, endpoint=False)
        env[n - r :] *= np.linspace(1, 0, r)
        gap = np.zeros((int(self.GAP * self.sr), 2), np.float32)
        return np.concatenate([window * env[:, None] * self.VOLUME, gap])

    def play(self, window: np.ndarray) -> None:
        self.pending, self.switching = self.looped(window), True

    def stop(self) -> None:
        self.pending, self.switching = None, True

    def _generator(self):
        frames = yield b""
        while True:
            out = np.zeros((frames, 2), np.float32)
            if self.switching and (self.loop is None or self.gain <= 0.0):
                self.loop, self.pos, self.gain = self.pending, 0, 1.0
                self.pending, self.switching = None, False
            loop = self.loop
            if loop is not None:
                idx = (self.pos + np.arange(frames)) % len(loop)
                out[:] = loop[idx]
                self.pos = (self.pos + frames) % len(loop)
                if self.switching:  # fade this block out toward the next preview
                    step = frames / (self.SWITCH * self.sr)
                    ramp = np.linspace(self.gain, max(0.0, self.gain - step), frames, dtype=np.float32)
                    out *= ramp[:, None]
                    self.gain = max(0.0, self.gain - step)
            frames = yield out.tobytes()

    def close(self) -> None:
        try:
            self.device.stop()
        finally:
            self.device.close()
