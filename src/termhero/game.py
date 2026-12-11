"""Game loop, judging and screens."""

from __future__ import annotations

import math
import statistics
import time
from collections import deque
from dataclasses import dataclass, field

from .audio import Player
from .chart import HIT, MISSED, PENDING, Note
from .render import LOWER, Canvas, Color, Presenter
from .synth import Song
from .term import PRESS, RELEASE, REPEAT, KeyEvent, Terminal

LANE_KEYS = ["a", "s", "d", "f", "g"]
LANE_COLORS: list[tuple[int, int, int]] = [
    (60, 200, 90),
    (230, 65, 65),
    (240, 205, 50),
    (70, 135, 240),
    (245, 145, 45),
]
LANE_BG = (20, 20, 28)
SEP = (64, 64, 78)
BEAT_LINE = (40, 40, 52)
BAR_LINE = (58, 58, 74)
TEXT = (210, 210, 220)
DIM = (120, 120, 135)
MISS_GRAY = (75, 75, 85)

PERFECT, GREAT, OK = 0.035, 0.070, 0.100  # hit windows (± seconds)
LANE_W = 6
HIGHWAY_W = 5 * LANE_W + 6
SUSTAIN_GRACE = 0.08  # releasing this close to the end still counts as finished


def scale(c: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    return (int(c[0] * k), int(c[1] * k), int(c[2] * k))


def mix(a: tuple[int, int, int], b: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    return tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))  # type: ignore[return-value]


class Quit(Exception):
    pass


@dataclass
class Stats:
    score: float = 0.0
    streak: int = 0
    best_streak: int = 0
    counts: dict[str, int] = field(default_factory=lambda: {"PERFECT": 0, "GREAT": 0, "OK": 0, "MISS": 0})
    ghosts: int = 0
    recent_errors: deque[float] = field(default_factory=lambda: deque(maxlen=30))
    all_errors: list[float] = field(default_factory=list)
    sustains_done: int = 0
    sustains_dropped: int = 0

    @property
    def multiplier(self) -> int:
        return min(4, 1 + self.streak // 10)

    @property
    def hits(self) -> int:
        return self.counts["PERFECT"] + self.counts["GREAT"] + self.counts["OK"]


class Game:
    def __init__(
        self,
        term: Terminal,
        song: Song,
        offset_ms: float = 0.0,
        lookahead: float = 1.6,
        autoplay: bool = False,
        null_audio: bool = False,
    ) -> None:
        self.term = term
        self.song = song
        self.inp = term.input
        self.presenter = Presenter()
        self.user_offset = offset_ms / 1000
        self.lookahead = lookahead
        self.autoplay = autoplay
        self.null_audio = null_audio
        self.kitty = term.kitty
        self.stats = Stats()
        self.player: Player | None = None
        self.fps = 0.0

    # -- top level ------------------------------------------------------------

    def run(self) -> None:
        try:
            if self.menu(self.draw_title) == "quit":
                return
            while True:
                self.play()  # returns on song end or [q]
                if self.menu(self.draw_results) == "quit":
                    return
        except Quit:
            return

    def menu(self, draw) -> str:
        while True:
            for ev in self.inp.read(1 / 30):
                if ev.kind != PRESS:
                    continue
                if ev.key == "ctrl+c":
                    raise Quit
                if ev.key in ("q", "escape"):
                    return "quit"
                if ev.key in ("space", "enter"):
                    return "go"
                self.adjust_settings(ev.key)
            w, h = self.term.size
            c = Canvas(w, h)
            draw(c)
            self.presenter.present(c)

    def adjust_settings(self, key: str) -> None:
        if key in ("-", "_"):
            self.set_offset(self.user_offset - 0.005)
        elif key in ("=", "+"):
            self.set_offset(self.user_offset + 0.005)
        elif key == "up":
            self.lookahead = max(0.6, round(self.lookahead - 0.1, 2))
        elif key == "down":
            self.lookahead = min(4.0, round(self.lookahead + 0.1, 2))

    def set_offset(self, value: float) -> None:
        self.user_offset = value
        if self.player:
            self.player.user_offset = value

    # -- gameplay -------------------------------------------------------------

    def play(self) -> str:
        notes = self.song.notes
        for n in notes:
            n.reset()
        self.stats = Stats()
        self.first_pending = 0
        self.sustains: list[Note] = []
        self.held: set[int] = set()
        self.last_press = [-1.0] * 5  # perf_counter of last press, for legacy debounce + flash
        self.last_hit = [-1.0] * 5
        self.judgment: tuple[str, Color, float, float] | None = None  # text, color, err, perf time
        self.prev_now = 0.0

        self.player = Player(self.song.backing, self.song.lead, null_backend=self.null_audio)
        self.player.user_offset = self.user_offset
        self.player.start()
        frame = 1 / 60
        next_frame = time.perf_counter()
        last_frame = next_frame
        try:
            while True:
                for ev in self.inp.read(next_frame - time.perf_counter()):
                    result = self.handle(ev)
                    if result:
                        return result
                t = time.perf_counter()
                if t < next_frame:
                    continue
                now = self.player.song_time(t)
                if self.player.started:
                    self.update(now)
                    if now > self.song.duration + 0.5:
                        return "done"
                w, h = self.term.size
                c = Canvas(w, h)
                self.draw_play(c, now)
                self.presenter.present(c)
                dt = t - last_frame
                last_frame = t
                if dt > 0:
                    self.fps = self.fps * 0.9 + (1 / dt) * 0.1
                next_frame += frame
                if next_frame < t - frame:
                    next_frame = t + frame
        finally:
            self.user_offset = self.player.user_offset
            self.player.close()
            self.player = None

    def handle(self, ev: KeyEvent) -> str | None:
        assert self.player is not None
        key = ev.key.lower() if len(ev.key) == 1 else ev.key
        if ev.kind == PRESS and key == "ctrl+c":
            raise Quit
        if ev.kind == PRESS and key in ("q", "escape"):
            return "title"
        if key in LANE_KEYS:
            lane = LANE_KEYS.index(key)
            if ev.kind == PRESS:
                if not self.kitty and ev.t - self.last_press[lane] < 0.06:
                    self.last_press[lane] = ev.t  # legacy auto-repeat: ignore
                    return None
                self.last_press[lane] = ev.t
                self.held.add(lane)
                if self.player.started and not self.autoplay:
                    self.judge(lane, self.player.song_time(ev.t))
            elif ev.kind == RELEASE:
                self.held.discard(lane)
                if not self.autoplay:
                    self.release(lane, self.player.song_time(ev.t))
            return None
        if ev.kind in (PRESS, REPEAT):
            if key == "c" and ev.kind == PRESS:
                if len(self.stats.recent_errors) >= 5:
                    self.set_offset(self.user_offset + statistics.mean(self.stats.recent_errors))
                    self.stats.recent_errors.clear()
            else:
                self.adjust_settings(key)
        return None

    def judge(self, lane: int, t: float) -> None:
        notes = self.song.notes
        for i in range(self.first_pending, len(notes)):
            n = notes[i]
            if n.time > t + OK:
                break
            if n.state == PENDING and n.lane == lane and abs(n.time - t) <= OK:
                self.hit(n, t - n.time)
                return
        self.stats.ghosts += 1

    def hit(self, n: Note, err: float) -> None:
        s = self.stats
        n.state = HIT
        n.err = err
        a = abs(err)
        tier = "PERFECT" if a <= PERFECT else "GREAT" if a <= GREAT else "OK"
        s.counts[tier] += 1
        s.streak += 1
        s.best_streak = max(s.best_streak, s.streak)
        s.score += {"PERFECT": 100, "GREAT": 70, "OK": 40}[tier] * s.multiplier
        s.recent_errors.append(err)
        s.all_errors.append(err)
        color = {"PERFECT": (120, 230, 255), "GREAT": (120, 240, 140), "OK": (240, 220, 120)}[tier]
        self.judgment = (tier, color, err, time.perf_counter())
        self.last_hit[n.lane] = time.perf_counter()
        assert self.player is not None
        self.player.lead_target = 1.0
        if n.dur > 0:
            # Without release events we can't know if the key is held: auto-complete.
            n.holding = True
            self.sustains.append(n)

    def miss(self, n: Note) -> None:
        n.state = MISSED
        self.stats.counts["MISS"] += 1
        self.stats.streak = 0
        self.judgment = ("MISS", (230, 80, 80), 0.0, time.perf_counter())
        assert self.player is not None
        self.player.lead_target = 0.0

    def release(self, lane: int, t: float) -> None:
        for n in self.sustains:
            if n.lane == lane and n.holding:
                n.holding = False
                if t < n.time + n.dur - SUSTAIN_GRACE:
                    n.sustain_end_state = "dropped"
                    self.stats.sustains_dropped += 1
                    self.stats.streak = 0
                    assert self.player is not None
                    self.player.lead_target = 0.0
                else:
                    n.sustain_end_state = "done"
                    self.stats.sustains_done += 1

    def update(self, now: float) -> None:
        notes = self.song.notes
        if self.autoplay:
            for i in range(self.first_pending, len(notes)):
                n = notes[i]
                if n.time > now:
                    break
                if n.state == PENDING:
                    self.hit(n, now - n.time)
                    self.last_press[n.lane] = time.perf_counter()
        i = self.first_pending
        while i < len(notes) and notes[i].time < now - OK:
            if notes[i].state == PENDING:
                self.miss(notes[i])
            i += 1
        self.first_pending = i

        dt = max(0.0, now - self.prev_now)
        self.prev_now = now
        still = []
        for n in self.sustains:
            if not n.holding:
                continue
            end = n.time + n.dur
            if now >= end:
                n.holding = False
                n.sustain_end_state = "done"
                self.stats.sustains_done += 1
                self.stats.score += 50 * self.stats.multiplier
                continue
            self.stats.score += 40 * self.stats.multiplier * dt
            still.append(n)
        self.sustains = still

    # -- drawing --------------------------------------------------------------

    def lane_x(self, hx: int, lane: int) -> int:
        return hx + 1 + lane * (LANE_W + 1)

    def draw_play(self, c: Canvas, now: float) -> None:
        if c.w < HIGHWAY_W + 4 or c.h < 16:
            c.text(1, 1, f"Terminal too small ({c.w}x{c.h}); need {HIGHWAY_W + 4}x16+", TEXT)
            return
        show_hud = c.w >= HIGHWAY_W + 2 + 40
        hx = max(1, (c.w - HIGHWAY_W - 42) // 2) if show_hud else (c.w - HIGHWAY_W) // 2
        top, strike = 1, c.h - 5
        span = strike + 0.5 - top
        perf = time.perf_counter()

        def yc(t: float) -> float:
            return strike + 0.5 - (t - now) / self.lookahead * span

        # Highway background and separators.
        c.fill(hx, top, HIGHWAY_W, strike - top + 1, LANE_BG)
        for k in range(6):
            x = hx + k * (LANE_W + 1)
            for y in range(top, strike + 1):
                c.set(x, y, "│", SEP, LANE_BG)

        # Beat lines.
        beat = 60 / self.song.bpm
        b0 = math.ceil(now / beat)
        b = b0
        while True:
            t = b * beat
            y = int(yc(t))
            if y < top:
                break
            if y <= strike and t <= self.song.duration:
                col = BAR_LINE if b % 4 == 0 else BEAT_LINE
                for x in range(hx + 1, hx + HIGHWAY_W - 1):
                    if c.ch[y][x] == " ":
                        c.set(x, y, "─", col, LANE_BG)
            b += 1

        # Strike line buttons.
        for lane in range(5):
            col = LANE_COLORS[lane]
            x0 = self.lane_x(hx, lane)
            pressed = lane in self.held if self.kitty else perf - self.last_press[lane] < 0.1
            if self.autoplay:
                pressed = perf - self.last_press[lane] < 0.1
            flash = perf - self.last_hit[lane] < 0.12
            bg = mix(col, (255, 255, 255), 0.5) if flash else scale(col, 0.7 if pressed else 0.28)
            for x in range(x0, x0 + LANE_W):
                c.set(x, strike, "▔", scale(col, 0.9), bg)

        # Notes (tails first, then gems).
        horizon = now + self.lookahead * 1.05
        visible = [n for n in self.song.notes if n.time <= horizon and n.time + n.dur >= now - 0.3]
        for n in visible:
            if n.dur > 0:
                self.draw_tail(c, hx, n, yc, top, strike, now)
        for n in visible:
            if n.state == HIT:
                continue
            col = MISS_GRAY if n.state == MISSED else LANE_COLORS[n.lane]
            self.draw_gem(c, hx, n.lane, yc(n.time), col, top, strike)

        # Key labels.
        for lane in range(5):
            x0 = self.lane_x(hx, lane)
            col = LANE_COLORS[lane]
            pressed = lane in self.held if self.kitty else perf - self.last_press[lane] < 0.1
            label = f"  {LANE_KEYS[lane].upper()}   "
            if pressed:
                c.text(x0, strike + 1, label, (0, 0, 0), col, bold=True)
            else:
                c.text(x0, strike + 1, label, col, None, bold=True)

        # Judgment + streak under the highway.
        s = self.stats
        if self.judgment and perf - self.judgment[3] < 0.7:
            text, col, err, _ = self.judgment
            msg = text if text == "MISS" else f"{text} {err * 1000:+.0f}ms"
            c.text(hx + (HIGHWAY_W - len(msg)) // 2, strike + 2, msg, col, bold=True)
        streak = f"streak {s.streak}  x{s.multiplier}"
        c.text(hx + (HIGHWAY_W - len(streak)) // 2, strike + 3, streak, TEXT)

        # Progress bar.
        frac = max(0.0, min(1.0, now / self.song.duration))
        filled = int(frac * HIGHWAY_W)
        c.text(hx, c.h - 1, "━" * filled, (150, 150, 170))
        c.text(hx + filled, c.h - 1, "━" * (HIGHWAY_W - filled), (50, 50, 60))

        if not self.player or not self.player.started:
            c.text(hx + 10, top + 3, "starting audio…", TEXT, LANE_BG)
        if show_hud:
            self.draw_hud(c, hx + HIGHWAY_W + 2, now)

    def draw_gem(self, c: Canvas, hx: int, lane: int, center: float, col: Color, top: int, strike: int) -> None:
        x0 = self.lane_x(hx, lane) + 1
        yt = center - 0.5
        r0 = math.floor(yt)
        f = yt - r0
        k_low = round((1 - f) * 8)  # bottom part of row r0
        k_top = round(f * 8)  # top part of row r0 + 1
        for x in range(x0, x0 + LANE_W - 2):
            if top <= r0 <= strike and k_low > 0:
                c.set(x, r0, LOWER[k_low], col, c.bg[r0][x])
            r1 = r0 + 1
            if top <= r1 <= strike and k_top > 0:
                if k_top >= 8:
                    c.set(x, r1, "█", col, c.bg[r1][x])
                else:
                    # Top-aligned partial block: invert a lower block.
                    c.set(x, r1, LOWER[8 - k_top], c.bg[r1][x], col)

    def draw_tail(self, c: Canvas, hx: int, n: Note, yc, top: int, strike: int, now: float) -> None:
        base = LANE_COLORS[n.lane]
        if n.state == MISSED or n.sustain_end_state == "dropped":
            col = MISS_GRAY
        elif n.holding:
            col = mix(base, (255, 255, 255), 0.25)
        elif n.sustain_end_state == "done":
            return
        else:
            col = scale(base, 0.65)
        start_y = strike + 0.5 if n.holding else yc(n.time)
        end_y = max(float(top), yc(n.time + n.dur))
        if end_y >= start_y:
            return
        x0 = self.lane_x(hx, n.lane) + 2
        r_top = math.floor(end_y)
        frac = end_y - r_top
        for y in range(max(top, r_top), min(strike, math.floor(start_y)) + 1):
            ch = LOWER[max(1, round((1 - frac) * 8))] if y == r_top else "█"
            for x in (x0, x0 + 1):
                c.set(x, y, ch, col, c.bg[y][x])

    def draw_hud(self, c: Canvas, x: int, now: float) -> None:
        s = self.stats
        p = self.player
        total = len(self.song.notes)
        judged = s.hits + s.counts["MISS"]
        acc = s.hits / judged * 100 if judged else 100.0
        y = 1

        def line(label: str, value: str = "", col: Color = TEXT) -> None:
            nonlocal y
            c.text(x, y, f"{label:<8}", DIM)
            c.text(x + 8, y, value[:32], col)
            y += 1

        def header(title: str) -> None:
            nonlocal y
            y += 1
            c.text(x, y, title, (160, 160, 200), bold=True)
            y += 1

        c.text(x, y, "TERM HERO", (255, 200, 80), bold=True)
        c.text(x + 10, y, "· prototype", DIM)
        y += 1
        mm = lambda t: f"{int(max(0, t)) // 60}:{int(max(0, t)) % 60:02d}"  # noqa: E731
        line("song", self.song.title)
        line("time", f"{mm(now)} / {mm(self.song.duration)}")
        line("score", f"{int(s.score):,}", (255, 255, 255))
        line("streak", f"{s.streak} (best {s.best_streak})  x{s.multiplier}")
        line("notes", f"{judged}/{total}  acc {acc:.1f}%")
        line("judged", f"P{s.counts['PERFECT']} G{s.counts['GREAT']} O{s.counts['OK']} X{s.counts['MISS']} ghost {s.ghosts}")
        line("sustain", f"held {s.sustains_done}  dropped {s.sustains_dropped}")

        header("timing")
        if self.judgment:
            text, col, err, _ = self.judgment
            line("last", text if text == "MISS" else f"{text} {err * 1000:+.0f} ms {'late' if err > 0 else 'early'}", col)
        else:
            line("last", "-")
        errs = list(s.recent_errors)
        if len(errs) >= 2:
            line("error", f"mean {statistics.mean(errs) * 1000:+.1f} sd {statistics.pstdev(errs) * 1000:.1f} ms n={len(errs)}")
        else:
            line("error", "hit some notes…")
        # One-row histogram of recent errors, -100ms .. +100ms.
        width = 25
        buckets = [0] * width
        for e in errs:
            k = int((e + OK) / (2 * OK) * (width - 1) + 0.5)
            buckets[max(0, min(width - 1, k))] += 1
        peak = max(buckets) or 1
        c.text(x, y, "early", DIM)
        for k, v in enumerate(buckets):
            ch = LOWER[math.ceil(v / peak * 8)] if v else ("┼" if k == width // 2 else "·")
            col = (120, 230, 255) if v else DIM
            c.set(x + 6 + k, y, ch, col)
        c.text(x + 7 + width, y, "late", DIM)
        y += 1
        line("offset", f"{self.user_offset * 1000:+.0f} ms  [-][=] adjust [c] auto")
        line("speed", f"{self.lookahead:.1f} s on screen  [↑][↓]")

        header("system")
        line("input", "kitty (press + release)" if self.kitty else "legacy (tap-only)",
             (120, 240, 140) if self.kitty else (240, 200, 100))
        if p:
            line("audio", f"{p.backend}, {p.period_ms:.0f} ms periods")
            line("clock", f"latency≈{p.latency * 1000:.0f} ms  jitter {p.jitter_ms:.2f} ms")
        line("fps", f"{self.fps:.0f}")
        if self.autoplay:
            line("mode", "AUTOPLAY", (255, 120, 255))
        y += 1
        c.text(x, y, "[q] end song   [ctrl+c] quit", DIM)

    def _center(self, c: Canvas, y: int, s: str, col: Color = TEXT, bold: bool = False) -> None:
        c.text(max(0, (c.w - len(s)) // 2), y, s, col, bold=bold)

    def draw_title(self, c: Canvas) -> None:
        y = max(1, c.h // 2 - 9)
        song = self.song
        self._center(c, y, "T E R M   H E R O", (255, 200, 80), bold=True)
        self._center(c, y + 1, "prototype", DIM)
        dur = f"{int(song.duration) // 60}:{int(song.duration) % 60:02d}"
        self._center(c, y + 3, f"{song.title}  ·  {song.bpm:.0f} BPM  ·  {dur}  ·  {len(song.notes)} notes")
        if self.kitty:
            self._center(c, y + 5, "kitty keyboard protocol detected: key releases tracked, sustains enabled", (120, 240, 140))
        else:
            self._center(c, y + 5, "legacy terminal input: tap-only, sustains auto-complete", (240, 200, 100))
        x = (c.w - 25) // 2
        for lane, key in enumerate(LANE_KEYS):
            c.text(x + lane * 5, y + 7, f" {key.upper()} ", (0, 0, 0), LANE_COLORS[lane], bold=True)
        self._center(c, y + 8, "press the lane key as each gem crosses the line", DIM)
        self._center(c, y + 10, f"audio offset {self.user_offset * 1000:+.0f} ms  ([-] / [=])     speed {self.lookahead:.1f} s  ([↑] / [↓])")
        self._center(c, y + 11, "during play, press [c] after ~10 hits to auto-calibrate the offset", DIM)
        self._center(c, y + 13, "[space] start      [q] quit", (255, 255, 255), bold=True)

    def draw_results(self, c: Canvas) -> None:
        s = self.stats
        y = max(1, c.h // 2 - 9)
        judged = s.hits + s.counts["MISS"]
        acc = s.hits / judged * 100 if judged else 0.0
        self._center(c, y, "RESULTS", (255, 200, 80), bold=True)
        self._center(c, y + 2, f"score {int(s.score):,}", (255, 255, 255), bold=True)
        self._center(c, y + 3, f"accuracy {acc:.1f}%   best streak {s.best_streak}")
        self._center(c, y + 4, f"perfect {s.counts['PERFECT']}   great {s.counts['GREAT']}   ok {s.counts['OK']}   miss {s.counts['MISS']}   ghost {s.ghosts}")
        self._center(c, y + 5, f"sustains held {s.sustains_done}   dropped {s.sustains_dropped}")
        if len(s.all_errors) >= 5:
            mean = statistics.mean(s.all_errors) * 1000
            sd = statistics.pstdev(s.all_errors) * 1000
            self._center(c, y + 7, f"timing: mean {mean:+.1f} ms   sd {sd:.1f} ms   over {len(s.all_errors)} hits")
            hint = "you hit late on average: try a higher offset" if mean > 8 else "you hit early on average: try a lower offset" if mean < -8 else "timing looks centred"
            self._center(c, y + 8, hint, DIM)
        self._center(c, y + 10, f"audio offset {self.user_offset * 1000:+.0f} ms  ([-] / [=])", TEXT)
        self._center(c, y + 12, "[space] play again      [q] quit", (255, 255, 255), bold=True)
