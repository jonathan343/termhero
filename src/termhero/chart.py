"""Format-agnostic chart model: every chart source converts to a list of Notes."""

from __future__ import annotations

from dataclasses import dataclass

PENDING, HIT, MISSED = 0, 1, 2


@dataclass
class Note:
    time: float  # seconds from song start
    lane: int  # 0..4
    dur: float = 0.0  # sustain length in seconds; 0 = tap note

    # Runtime state, reset per play.
    state: int = PENDING
    err: float = 0.0  # press time - note time, seconds (positive = late)
    holding: bool = False  # sustain currently being held
    sustain_end_state: str = ""  # "", "done", "dropped"

    def reset(self) -> None:
        self.state = PENDING
        self.err = 0.0
        self.holding = False
        self.sustain_end_state = ""
