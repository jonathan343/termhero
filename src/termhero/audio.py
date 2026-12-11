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

from .synth import SR


class Player:
    def __init__(
        self,
        backing: np.ndarray,
        lead: np.ndarray,
        period_ms: int = 10,
        null_backend: bool = False,
    ) -> None:
        self.backing = backing
        self.lead = lead
        self.n = len(backing)
        self.pos = 0  # frames handed to the device so far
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
            sample_rate=SR,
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
            out = np.zeros(frames, np.float32)
            if start < self.n:
                end = min(start + frames, self.n)
                k = end - start
                # Ramp lead gain toward its target over ~30ms to avoid clicks.
                g0 = self._lead_gain
                step = frames / (0.03 * SR)
                g1 = g0 + max(-step, min(step, self.lead_target - g0))
                out[:k] = self.backing[start:end] + self.lead[start:end] * np.linspace(
                    g0, g1, k, dtype=np.float32
                )
                self._lead_gain = g1
            self.pos = start + frames  # keeps advancing (silence) after the song ends
            self._callbacks += 1
            if self._callbacks > 3:  # skip initial buffer priming
                self._samples.append(start / SR - t)
                self._offset = statistics.median(self._samples)
            frames = yield np.repeat(out[:, None], 2, axis=1).tobytes()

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
            return -1.0
        if t is None:
            t = time.perf_counter()
        return t + self._offset - self.latency - self.user_offset

    @property
    def jitter_ms(self) -> float:
        s = list(self._samples)
        return statistics.pstdev(s) * 1000 if len(s) > 2 else 0.0

    @property
    def period_ms(self) -> float:
        return self._period_frames / SR * 1000
