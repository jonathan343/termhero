"""Audio playback with the audio stream as the master clock.

Every time the device asks for more samples we record (perf_counter, stream
position). The chunk we are filling will be heard roughly one buffer-length
later. A rolling median of (position - wallclock) gives a stable mapping from
perf_counter() to "song time as currently heard", which the game uses both for
drawing and for timestamping key presses.
"""

from __future__ import annotations

import statistics
import time
from collections import deque

import miniaudio
import numpy as np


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
        self.user_offset = 0.0  # seconds; extra latency compensation from calibration
        self._samples: deque[float] = deque(maxlen=64)
        self._callbacks = 0
        self._offset: float | None = None
        self._period_frames = 0

        backends = [miniaudio.Backend.NULL] if null_backend else None
        self.device = miniaudio.PlaybackDevice(
            output_format=miniaudio.SampleFormat.FLOAT32,
            nchannels=2,
            sample_rate=sample_rate,
            buffersize_msec=period_ms,
            backends=backends,
            app_name="termhero",
        )
        self.backend = self.device.backend
        # pyminiaudio doesn't expose the device's real buffer depth, so estimate
        # miniaudio's default of 3 periods; the calibration offset absorbs the rest
        # (plus Bluetooth/DAC latency, which no API reports reliably anyway).
        self.latency = 3 * period_ms / 1000

    # -- audio thread ---------------------------------------------------------

    def _generator(self):
        frames = yield b""
        while True:
            t = time.perf_counter()
            start = self.pos
            self._period_frames = frames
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
            self._callbacks += 1
            if self._callbacks > 3:  # skip initial buffer priming
                self._samples.append(start / self.sr - t)
                self._offset = statistics.median(self._samples)
            frames = yield out.tobytes()

    # -- main thread ----------------------------------------------------------

    def start(self) -> None:
        gen = self._generator()
        next(gen)
        self.device.start(gen)

    def close(self) -> None:
        try:
            self.device.stop()
        finally:
            self.device.close()

    @property
    def started(self) -> bool:
        return self._offset is not None

    def song_time(self, t: float | None = None) -> float:
        """Song time (seconds) being heard at perf_counter() time t."""
        if self._offset is None:
            return -1e9
        if t is None:
            t = time.perf_counter()
        return t + self._offset - self.latency - self.user_offset

    @property
    def jitter_ms(self) -> float:
        s = list(self._samples)
        return statistics.pstdev(s) * 1000 if len(s) > 2 else 0.0

    @property
    def period_ms(self) -> float:
        return self._period_frames / self.sr * 1000
