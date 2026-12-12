"""Game loop, judging and screens."""

from __future__ import annotations

import math
import statistics
import time
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from .audio import Player
from .chart import DIFFICULTIES, HIT, INSTRUMENTS, MISSED, OPEN_LANE, PENDING, Note, Song
from .library import PreparedSong, SongEntry, load, prepare
from .render import LOWER, Canvas, Color, Presenter
from .settings import OFFSET_LIMIT_MS, Settings
from .term import PRESS, RELEASE, REPEAT, KeyEvent, Terminal

LANE_KEYS = ["a", "s", "d", "f", "g", "space"]  # index 5 = open notes
LANE_COLORS: list[tuple[int, int, int]] = [
    (60, 200, 90),
    (230, 65, 65),
    (240, 205, 50),
    (70, 135, 240),
    (245, 145, 45),
    (175, 95, 235),  # open
]
LANE_BG = (20, 20, 28)
SEP = (64, 64, 78)
BEAT_LINE = (40, 40, 52)
BAR_LINE = (58, 58, 74)
TEXT = (210, 210, 220)
DIM = (120, 120, 135)
ACCENT = (255, 200, 80)
SELECT_BG = (45, 45, 70)
ERROR = (240, 110, 110)
MISS_GRAY = (75, 75, 85)

PERFECT, GREAT, OK = 0.035, 0.070, 0.100  # hit windows (± seconds)
LANE_W = 6
HIGHWAY_W = 5 * LANE_W + 6
SUSTAIN_GRACE = 0.08  # releasing this close to the end still counts as finished
MIN_SUSTAIN = 0.15  # shorter "sustains" (common in .chart files) play as taps


def scale(c: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    return (int(c[0] * k), int(c[1] * k), int(c[2] * k))


def mix(a: tuple[int, int, int], b: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    return tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))  # type: ignore[return-value]


MICRO = 1_000_000  # scores are kept as whole micro-points, so sums never drift


def format_score(score: float) -> str:
    """Round half up. Scores are exact multiples of 1e-6, so the result never depends on frames."""
    return f"{math.floor(score + 0.5):,}"


def mmss(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 60}:{s % 60:02d}"


class Quit(Exception):
    pass


@dataclass
class Stats:
    micro_score: int = 0
    streak: int = 0
    best_streak: int = 0
    counts: dict[str, int] = field(default_factory=lambda: {"PERFECT": 0, "GREAT": 0, "OK": 0, "MISS": 0})
    ghosts: int = 0
    recent_errors: deque[float] = field(default_factory=lambda: deque(maxlen=30))
    all_errors: list[float] = field(default_factory=list)
    sustains_done: int = 0
    sustains_dropped: int = 0

    @property
    def score(self) -> float:
        return self.micro_score / MICRO

    def add_points(self, points: int) -> None:
        self.micro_score += points * self.multiplier * MICRO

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
        entries: list[SongEntry],
        demo: Callable[[], Song],
        song_dirs: list[str],
        scan_errors: list[str] | None = None,
        settings: Settings | None = None,
        saved_settings: Settings | None = None,
        save_settings: Callable[[Settings], None] = lambda s: None,
        autoplay: bool = False,
        null_audio: bool = False,
    ) -> None:
        self.term = term
        self.inp = term.input
        self.presenter = Presenter()
        self.entries = entries
        self.demo = demo
        self.song_dirs = song_dirs
        self.settings = (settings or Settings()).normalized()
        # What is on disk: settings are saved whenever they differ from this, including
        # values that came from the command line rather than from playing.
        self.saved_settings = saved_settings if saved_settings is not None else self.settings
        self.save_settings = save_settings
        self.save_error: str | None = None
        self.user_offset = self.settings.offset_ms / 1000
        self.lookahead = self.settings.speed
        self.autoplay = autoplay
        self.null_audio = null_audio
        self.kitty = term.kitty
        self.stats = Stats()
        self.player: Player | None = None
        self.fps = 0.0
        # Song select state.
        self.sel = 0
        self.query = ""
        self.searching = False
        self.message: tuple[str, Color, float] | None = None
        if scan_errors:
            self.message = (
                f"{len(scan_errors)} song(s) could not be read: {scan_errors[0]}",
                ERROR,
                time.perf_counter(),
            )
        self.last_track = (self.settings.instrument, self.settings.difficulty)

    # -- top level ------------------------------------------------------------

    def run(self) -> None:
        try:
            while True:
                entry = self.song_select()
                song = self.open_song(entry)
                if song is None:
                    continue
                while True:
                    if self.play(song) == "error":
                        break  # back to the song list, which shows the error
                    self.persist()  # after every song, so a crash later loses nothing
                    if self.menu(self.draw_results, self.results_key) == "back":
                        break
        except Quit:
            return
        finally:
            self.persist()

    def persist(self) -> None:
        current = Settings(
            offset_ms=round(self.user_offset * 1000, 1),
            speed=self.lookahead,
            instrument=self.last_track[0],
            difficulty=self.last_track[1],
        ).normalized()
        if current != self.saved_settings:
            try:
                self.save_settings(current)
                self.saved_settings = current
                self.save_error = None
            except (OSError, ValueError) as e:
                # Shown on the song list; the CLI also prints it after quitting, when no
                # screen is left to show it on.
                self.save_error = f"could not save settings: {e}"
                self.message = (self.save_error, ERROR, time.perf_counter())

    def open_song(self, entry: SongEntry) -> Song | None:
        if entry.kind == "demo":
            return self.busy(entry, "generating song…", lambda: self.demo())
        prepared = self.busy(entry, "reading chart…", lambda: prepare(entry))
        if prepared is None:
            return None
        choice = self.track_select(prepared)
        if choice is None:
            return None
        self.last_track = choice

        def progress(msg: str) -> None:
            self.draw_busy(entry, msg)

        return self.busy(entry, "loading audio…", lambda: load(prepared, *choice, progress=progress))

    def busy(self, entry: SongEntry, msg: str, fn):
        """Run a blocking step behind a loading screen; on failure, report it on the song list."""
        self.draw_busy(entry, msg)
        try:
            return fn()
        except Exception as e:  # a broken song must not crash the game
            self.message = (f"{entry.name}: {e}", ERROR, time.perf_counter())
            return None

    def draw_busy(self, entry: SongEntry, msg: str) -> None:
        w, h = self.term.size
        c = Canvas(w, h)
        self._center(c, h // 2 - 2, entry.name, (255, 255, 255), bold=True)
        if entry.artist:
            self._center(c, h // 2 - 1, entry.artist, DIM)
        self._center(c, h // 2 + 1, msg, TEXT)
        self.presenter.present(c)

    def menu(self, draw: Callable[[Canvas], None], on_key: Callable[[str], object]):
        """Run a menu screen until on_key returns something other than None."""
        while True:
            for ev in self.inp.read(1 / 30):
                if ev.kind == RELEASE:
                    continue
                if ev.key == "ctrl+c":
                    raise Quit
                result = on_key(ev.key)
                if result is not None:
                    return result
            w, h = self.term.size
            c = Canvas(w, h)
            draw(c)
            self.presenter.present(c)

    def adjust_settings(self, key: str) -> bool:
        if key in ("-", "_"):
            self.set_offset(self.user_offset - 0.005)
        elif key in ("=", "+"):
            self.set_offset(self.user_offset + 0.005)
        elif key == "[":
            self.lookahead = max(0.6, round(self.lookahead - 0.1, 2))
        elif key == "]":
            self.lookahead = min(4.0, round(self.lookahead + 0.1, 2))
        else:
            return False
        return True

    def set_offset(self, value: float) -> None:
        if not math.isfinite(value):
            return
        limit = OFFSET_LIMIT_MS / 1000
        value = min(limit, max(-limit, value))
        self.user_offset = value
        if self.player:
            self.player.user_offset = value

    # -- song select ------------------------------------------------------------

    @property
    def filtered(self) -> list[SongEntry]:
        q = self.query.lower().strip()
        return [e for e in self.entries if q in e.search_text] if q else self.entries

    def song_select(self) -> SongEntry:
        return self.menu(self.draw_song_select, self.song_select_key)

    def song_select_key(self, key: str) -> SongEntry | None:
        items = self.filtered
        page = max(1, self.term.size[1] - 8)
        moves = {"up": -1, "down": 1, "pageup": -page, "pagedown": page, "home": -(10**9), "end": 10**9}
        if key in moves:
            self.sel = max(0, min(len(items) - 1, self.sel + moves[key]))
        elif key == "enter" or (key == "space" and not self.searching):
            if items:
                self.searching = False
                return items[min(self.sel, len(items) - 1)]
        elif self.searching:
            if key == "escape":
                self.query, self.searching, self.sel = "", False, 0
            elif key == "backspace":
                self.query = self.query[:-1]
                self.sel = 0
            elif key == "space" or len(key) == 1:
                self.query += " " if key == "space" else key
                self.sel = 0
        elif key == "/":
            self.searching = True
        elif key in ("q", "escape"):
            if self.query:
                self.query, self.sel = "", 0
            else:
                raise Quit
        else:
            self.adjust_settings(key)
        return None

    def draw_song_select(self, c: Canvas) -> None:
        items = self.filtered
        self.sel = max(0, min(self.sel, len(items) - 1))
        c.text(1, 0, "TERM HERO", ACCENT, bold=True)
        mode = "kitty input ✓" if self.kitty else "legacy input (tap-only)"
        status = f"{mode}   offset {self.user_offset * 1000:+.0f} ms   speed {self.lookahead:.1f} s"
        c.text(max(12, c.w - len(status) - 1), 0, status, (120, 240, 140) if self.kitty else (240, 200, 100))
        c.text(1, 1, "─" * (c.w - 2), SEP)

        list_top, list_h = 2, max(1, c.h - 6)
        top = max(0, min(self.sel - list_h // 2, len(items) - list_h))
        for row, entry in enumerate(items[top : top + list_h]):
            i = top + row
            y = list_top + row
            selected = i == self.sel
            bg = SELECT_BG if selected else None
            if selected:
                c.fill(0, y, c.w, 1, SELECT_BG)
            right = (
                "demo"
                if entry.kind == "demo"
                else "built-in"
                if entry.builtin
                else "  ".join(
                    x for x in (entry.charter[:18], mmss(entry.length_ms / 1000) if entry.length_ms else "") if x
                )
            )
            title_w = c.w - len(right) - 6
            c.text(1, y, "›" if selected else " ", ACCENT, bg)
            c.text(3, y, entry.name[:title_w], (255, 255, 255) if selected else TEXT, bg, bold=selected)
            if entry.artist and len(entry.name) + 3 < title_w:
                c.text(3 + len(entry.name) + 2, y, entry.artist[: title_w - len(entry.name) - 2], DIM, bg)
            c.text(c.w - len(right) - 1, y, right, DIM, bg)
        if not items:
            c.text(3, list_top, f'no songs match "{self.query}"', DIM)

        y = c.h - 4
        c.text(1, y, "─" * (c.w - 2), SEP)
        if self.searching or self.query:
            c.text(1, y + 1, f"/ {self.query}" + ("▏" if self.searching else ""), ACCENT)
            c.text(c.w - 30, y + 1, f"{len(items)} of {len(self.entries)} songs"[:29], DIM)
        elif not (own := sum(1 for e in self.entries if e.kind != "demo" and not e.builtin)):
            hint = "Add your own: Clone Hero songs in ~/.termhero/songs, or run: termhero PATH"
            c.text(1, y + 1, hint[: c.w - 2], (240, 200, 100))
        else:
            c.text(1, y + 1, f"{own} songs from {', '.join(self.song_dirs)}"[: c.w - 2], DIM)
        if self.message and time.perf_counter() - self.message[2] < 8:
            c.text(1, y + 2, self.message[0][: c.w - 2], self.message[1])
        keys = "[↑↓] move  [enter] play  [/] search  [-][=] offset  [[][]] speed  [q] quit"
        c.text(1, c.h - 1, keys[: c.w - 2], DIM)

    # -- track select -------------------------------------------------------------

    def track_select(self, prepared: PreparedSong) -> tuple[str, str] | None:
        tracks = prepared.tracks
        insts = [i for i in INSTRUMENTS if any((i, d) in tracks for d in DIFFICULTIES)]
        if not insts:
            return None
        inst, diff = self.last_track
        if inst not in insts:
            inst = insts[0]
        if (inst, diff) not in tracks:
            diff = next(d for d in DIFFICULTIES if (inst, d) in tracks)
        cursor = [insts.index(inst), DIFFICULTIES.index(diff)]
        notes = prepared.chart.tracks

        def on_key(key: str):
            if key in ("escape", "q", "backspace"):
                return "back"
            if key in ("enter", "space"):
                choice = (insts[cursor[0]], DIFFICULTIES[cursor[1]])
                return choice if choice in tracks else None
            if key == "up":
                cursor[0] = (cursor[0] - 1) % len(insts)
            elif key == "down":
                cursor[0] = (cursor[0] + 1) % len(insts)
            elif key == "left":
                cursor[1] = (cursor[1] - 1) % len(DIFFICULTIES)
            elif key == "right":
                cursor[1] = (cursor[1] + 1) % len(DIFFICULTIES)
            else:
                self.adjust_settings(key)
            return None

        def draw(c: Canvas) -> None:
            entry = prepared.entry
            y = max(1, c.h // 2 - 6 - len(insts) // 2)
            self._center(c, y, entry.name, (255, 255, 255), bold=True)
            byline = " · ".join(x for x in (entry.artist, f"charted by {entry.charter}" if entry.charter else "") if x)
            self._center(c, y + 1, byline, DIM)
            col_w, label_w = 9, 14
            x0 = max(1, (c.w - label_w - col_w * 4) // 2)
            for k, d in enumerate(DIFFICULTIES):
                c.text(x0 + label_w + k * col_w, y + 3, d.title().center(col_w), DIM)
            for r, i in enumerate(insts):
                yy = y + 4 + r
                c.text(x0, yy, INSTRUMENTS[i][0], TEXT)
                for k, d in enumerate(DIFFICULTIES):
                    count = tracks.get((i, d))
                    cell = f"{count}" if count else "–"
                    on = cursor == [r, k]
                    fg = (0, 0, 0) if on else (TEXT if count else SEP)
                    c.text(x0 + label_w + k * col_w, yy, cell.center(col_w), fg, ACCENT if on else None, bold=on)
            choice = (insts[cursor[0]], DIFFICULTIES[cursor[1]])
            yy = y + 5 + len(insts)
            if choice in notes:
                track = notes[choice]
                opens = sum(1 for n in track if n.lane == OPEN_LANE)
                length = track[-1].time if track else 0
                info = f"{len(track)} notes · {mmss(length)}" + (f" · {opens} open notes on [space]" if opens else "")
                self._center(c, yy, info, TEXT)
            else:
                self._center(c, yy, "not charted", SEP)
            self._center(c, yy + 2, "[↑↓] instrument  [←→] difficulty  [enter] play  [esc] back", DIM)

        result = self.menu(draw, on_key)
        return None if result == "back" else result

    def results_key(self, key: str) -> str | None:
        if key in ("space", "enter"):
            return "again"
        if key in ("escape", "q", "backspace"):
            return "back"
        self.adjust_settings(key)
        return None

    # -- gameplay -------------------------------------------------------------

    def play(self, song: Song) -> str:
        self.song = song
        notes = song.notes
        last_in_lane: dict[int, Note] = {}
        for n in notes:  # sorted by time
            n.reset()
            # A sustain ends at the next note in its lane: one key can't hold two notes.
            if (prev := last_in_lane.get(n.lane)) is not None:
                prev.dur = min(prev.dur, n.time - prev.time)
            last_in_lane[n.lane] = n
        for n in notes:
            # Compare in whole microseconds: a cut computed as t2 - t1 can land a hair
            # under 0.15 s for an interval that is exactly 150 ms.
            if n.dur > 0 and round(n.dur * MICRO) < round(MIN_SUSTAIN * MICRO):
                n.dur = 0.0
        self.duration = song.duration  # after normalising sustains; constant from here on
        self.note_times = [n.time for n in notes]
        self.max_dur = max((n.dur for n in notes), default=0.0)
        self.beat_times = [t for t, _ in song.beat_lines]
        self.stats = Stats()
        self.first_pending = 0
        self.sustains: list[Note] = []
        self.held: set[int] = set()
        self.last_press = [-1.0] * 6  # perf_counter of last press, for legacy debounce + flash
        self.last_hit = [-1.0] * 6
        self.judgment: tuple[str, Color, float, float] | None = None  # text, color, err, perf time
        self.clock_floor = -1e9  # song time never goes below this, for frames and key events

        try:
            self.player = Player(song.backing, song.lead, song.sample_rate, null_backend=self.null_audio)
            self.player.user_offset = self.user_offset
            self.player.start()
        except Exception as e:  # no output device, device unplugged, ...
            if self.player is not None:
                try:
                    self.player.close()
                except Exception:
                    pass
                self.player = None
            self.message = (f"could not start audio: {e}", ERROR, time.perf_counter())
            return "error"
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
                now = self.song_time(t)
                if self.player.started:
                    self.update(now)
                    if now > self.duration + 0.5:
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
            return "quit"
        # Modifiers don't matter for frets: pressing Ctrl mid-hold must not lose the release.
        base = key.split("+")[-1] if "+" in key else key
        if base in LANE_KEYS:
            lane = LANE_KEYS.index(base)
            if ev.kind == PRESS:
                if not self.kitty and ev.t - self.last_press[lane] < 0.06:
                    self.last_press[lane] = ev.t  # legacy auto-repeat: ignore
                    return None
                self.last_press[lane] = ev.t
                self.held.add(lane)
                if self.player.started and not self.autoplay:
                    t = self.song_time(ev.t)
                    self.advance(t)  # everything before this press is settled first
                    self.judge(lane, t)
            elif ev.kind == RELEASE:
                self.held.discard(lane)
                if self.player.started and not self.autoplay:
                    t = self.song_time(ev.t)
                    self.advance(t)
                    self.release(lane, t)
            return None
        if ev.kind in (PRESS, REPEAT):
            if key == "c" and ev.kind == PRESS:
                if len(self.stats.recent_errors) >= 5:
                    self.set_offset(self.user_offset + statistics.mean(self.stats.recent_errors))
                    self.stats.recent_errors.clear()
            elif key == "up":
                self.lookahead = max(0.6, round(self.lookahead - 0.1, 2))
            elif key == "down":
                self.lookahead = min(4.0, round(self.lookahead + 0.1, 2))
            else:
                self.adjust_settings(key)
        return None

    def song_time(self, perf: float) -> float:
        """Monotonic song time: after the clock re-syncs (e.g. an audio stall) it can step back
        slightly; never judge or draw earlier than anything already settled."""
        assert self.player is not None
        self.clock_floor = max(self.player.song_time(perf), self.clock_floor)
        return self.clock_floor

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
        s.add_points({"PERFECT": 100, "GREAT": 70, "OK": 40}[tier])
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
            n.scored_to = n.time + max(0.0, err)  # score only time actually held after the note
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
                self.score_sustain(n, t)
                if t < n.time + n.dur - SUSTAIN_GRACE:
                    n.holding = False
                    n.sustain_end_state = "dropped"
                    self.stats.sustains_dropped += 1
                    self.stats.streak = 0
                    assert self.player is not None
                    self.player.lead_target = 0.0
                else:
                    self.complete_sustain(n)

    def score_sustain(self, n: Note, upto: float) -> None:
        upto = min(upto, n.time + n.dur)
        if upto > n.scored_to:
            # 40 points per second, counted in whole microseconds: rounding each endpoint (not
            # each interval) makes the total independent of how frames split the hold.
            held_us = round(upto * MICRO) - round(n.scored_to * MICRO)
            self.stats.micro_score += 40 * self.stats.multiplier * held_us
            n.scored_to = upto

    def complete_sustain(self, n: Note) -> None:
        n.holding = False
        n.sustain_end_state = "done"
        self.stats.sustains_done += 1
        self.stats.add_points(50)

    def advance(self, t: float) -> None:
        """Settle everything that happens before song time t, in time order.

        Misses (a note's window closing) and sustain completions both change
        the streak or multiplier, so they are applied one at a time, earliest
        first, with held sustains scored up to each one before it happens.
        """
        notes = self.song.notes
        while True:
            while self.first_pending < len(notes) and notes[self.first_pending].state != PENDING:
                self.first_pending += 1
            miss_note = notes[self.first_pending] if self.first_pending < len(notes) else None
            miss_at = miss_note.time + OK if miss_note else math.inf
            holding = [s for s in self.sustains if s.holding]
            ending = min(holding, key=lambda s: s.time + s.dur, default=None)
            end_at = ending.time + ending.dur if ending else math.inf
            if end_at <= t and end_at <= miss_at:
                for s in holding:
                    self.score_sustain(s, end_at)
                self.complete_sustain(ending)
            elif miss_at < t:
                for s in holding:
                    self.score_sustain(s, miss_at)
                self.miss(miss_note)
                self.first_pending += 1
            else:
                break
        for s in self.sustains:
            if s.holding:
                self.score_sustain(s, t)
        self.sustains = [s for s in self.sustains if s.holding]

    def update(self, now: float) -> None:
        notes = self.song.notes
        if self.autoplay:
            for i in range(self.first_pending, len(notes)):
                n = notes[i]
                if n.time > now:
                    break
                if n.state == PENDING:
                    self.advance(n.time)  # settle earlier misses and sustain ends first
                    self.hit(n, now - n.time)
                    self.last_press[n.lane] = time.perf_counter()
        self.advance(now)

    # -- drawing --------------------------------------------------------------

    def lane_x(self, hx: int, lane: int) -> int:
        return hx + 1 + lane * (LANE_W + 1)

    def draw_play(self, c: Canvas, now: float) -> None:
        if c.w < HIGHWAY_W + 4 or c.h < 16:
            c.text(1, 1, f"Terminal too small ({c.w}x{c.h}); need {HIGHWAY_W + 4}x16+", TEXT)
            return
        song = self.song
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

        # Beat lines from the chart's tempo map.
        lo = bisect_left(self.beat_times, now)
        hi = bisect_right(self.beat_times, now + self.lookahead * 1.05)
        for t, is_bar in song.beat_lines[lo:hi]:
            y = int(yc(t))
            if top <= y <= strike:
                col = BAR_LINE if is_bar else BEAT_LINE
                for x in range(hx + 1, hx + HIGHWAY_W - 1):
                    if c.ch[y][x] == " ":
                        c.set(x, y, "─", col, LANE_BG)

        # Strike line buttons.
        open_flash = perf - self.last_hit[OPEN_LANE] < 0.12
        for lane in range(5):
            col = LANE_COLORS[lane]
            x0 = self.lane_x(hx, lane)
            pressed = self.is_pressed(lane, perf)
            if open_flash:
                bg = mix(LANE_COLORS[OPEN_LANE], (255, 255, 255), 0.4)
            elif perf - self.last_hit[lane] < 0.12:
                bg = mix(col, (255, 255, 255), 0.5)
            else:
                bg = scale(col, 0.7 if pressed else 0.28)
            for x in range(x0, x0 + LANE_W):
                c.set(x, strike, "▔", scale(col, 0.9), bg)

        # Notes (tails first, then gems).
        horizon = now + self.lookahead * 1.05
        lo = bisect_left(self.note_times, now - 0.3 - self.max_dur)
        hi = bisect_right(self.note_times, horizon)
        visible = [n for n in song.notes[lo:hi] if n.time + n.dur >= now - 0.3]
        for n in visible:
            if n.dur > 0:
                self.draw_tail(c, hx, n, yc, top, strike)
        for n in visible:
            if n.state == HIT:
                continue
            col = MISS_GRAY if n.state == MISSED else LANE_COLORS[n.lane]
            if n.lane == OPEN_LANE:
                self.draw_gem(c, hx + 1, HIGHWAY_W - 2, yc(n.time), col, top, strike)
            else:
                self.draw_gem(c, self.lane_x(hx, n.lane) + 1, LANE_W - 2, yc(n.time), col, top, strike)

        # Key labels.
        for lane in range(5):
            x0 = self.lane_x(hx, lane)
            col = LANE_COLORS[lane]
            label = f"  {LANE_KEYS[lane].upper()}   "
            if self.is_pressed(lane, perf):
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
        frac = max(0.0, min(1.0, now / self.duration)) if self.duration > 0 else 0.0
        filled = int(frac * HIGHWAY_W)
        c.text(hx, c.h - 1, "━" * filled, (150, 150, 170))
        c.text(hx + filled, c.h - 1, "━" * (HIGHWAY_W - filled), (50, 50, 60))

        if not self.player or not self.player.started:
            c.text(hx + 10, top + 3, "starting audio…", TEXT, LANE_BG)
        if show_hud:
            self.draw_hud(c, hx + HIGHWAY_W + 2, now)

    def is_pressed(self, lane: int, perf: float) -> bool:
        if self.kitty and not self.autoplay:
            return lane in self.held
        return perf - self.last_press[lane] < 0.1

    def draw_gem(self, c: Canvas, x0: int, width: int, center: float, col: Color, top: int, strike: int) -> None:
        yt = center - 0.5
        r0 = math.floor(yt)
        f = yt - r0
        k_low = round((1 - f) * 8)  # bottom part of row r0
        k_top = round(f * 8)  # top part of row r0 + 1
        r1 = r0 + 1
        for x in range(x0, x0 + width):
            if top <= r0 <= strike and k_low > 0:
                c.set(x, r0, LOWER[k_low], col, c.bg[r0][x])
            if top <= r1 <= strike and k_top > 0:
                if k_top >= 8:
                    c.set(x, r1, "█", col, c.bg[r1][x])
                else:
                    # Top-aligned partial block: invert a lower block.
                    c.set(x, r1, LOWER[8 - k_top], c.bg[r1][x], col)

    def draw_tail(self, c: Canvas, hx: int, n: Note, yc, top: int, strike: int) -> None:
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
        lane = 2 if n.lane == OPEN_LANE else n.lane  # open sustains run down the middle
        x0 = self.lane_x(hx, lane) + 2
        r_top = math.floor(end_y)
        frac = end_y - r_top
        for y in range(max(top, r_top), min(strike, math.floor(start_y)) + 1):
            ch = LOWER[max(1, round((1 - frac) * 8))] if y == r_top else "█"
            for x in (x0, x0 + 1):
                c.set(x, y, ch, col, c.bg[y][x])

    def draw_hud(self, c: Canvas, x: int, now: float) -> None:
        s = self.stats
        p = self.player
        song = self.song
        total = len(song.notes)
        judged = s.hits + s.counts["MISS"]
        acc = s.hits / judged * 100 if judged else 100.0
        y = 0

        def line(label: str, value: str = "", col: Color = TEXT) -> None:
            nonlocal y
            c.text(x, y, f"{label:<8}", DIM)
            room = max(0, c.w - x - 9)
            c.text(x + 8, y, value if len(value) <= room else value[: room - 1] + "…", col)
            y += 1

        def header(title: str) -> None:
            nonlocal y
            y += 1
            c.text(x, y, title, (160, 160, 200), bold=True)
            y += 1

        line("song", song.title, (255, 255, 255))
        line("", song.artist, DIM)
        line("track", song.track_label)
        line("time", f"{mmss(now)} / {mmss(self.duration)}")
        line("score", format_score(s.score), (255, 255, 255))
        line("streak", f"{s.streak} (best {s.best_streak})  x{s.multiplier}")
        line("notes", f"{judged}/{total}  acc {acc:.1f}%")
        line(
            "judged",
            f"P{s.counts['PERFECT']} G{s.counts['GREAT']} O{s.counts['OK']} X{s.counts['MISS']} ghost {s.ghosts}",
        )

        header("timing")
        if self.judgment:
            text, col, err, _ = self.judgment
            line(
                "last", text if text == "MISS" else f"{text} {err * 1000:+.0f} ms {'late' if err > 0 else 'early'}", col
            )
        else:
            line("last", "-")
        errs = list(s.recent_errors)
        if len(errs) >= 2:
            line(
                "error",
                f"mean {statistics.mean(errs) * 1000:+.1f} sd {statistics.pstdev(errs) * 1000:.1f} ms n={len(errs)}",
            )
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
            c.set(x + 6 + k, y, ch, (120, 230, 255) if v else DIM)
        c.text(x + 7 + width, y, "late", DIM)
        y += 1
        line("offset", f"{self.user_offset * 1000:+.0f} ms  [-][=] adjust [c] auto")
        line("speed", f"{self.lookahead:.1f} s on screen  [↑][↓]")

        header("system")
        line(
            "input",
            "kitty (press + release)" if self.kitty else "legacy (tap-only)",
            (120, 240, 140) if self.kitty else (240, 200, 100),
        )
        if p:
            line("audio", f"{p.backend}, {p.sr / 1000:g} kHz, {p.period_ms:.0f} ms")
            line("clock", f"latency≈{p.latency * 1000:.0f} ms  jitter {p.jitter_ms:.2f} ms")
        line("fps", f"{self.fps:.0f}" + ("   AUTOPLAY" if self.autoplay else ""))
        c.text(x, c.h - 1, "[q] end song   [ctrl+c] quit", DIM)

    def _center(self, c: Canvas, y: int, s: str, col: Color = TEXT, bold: bool = False) -> None:
        s = s[: c.w]
        c.text(max(0, (c.w - len(s)) // 2), y, s, col, bold=bold)

    def draw_results(self, c: Canvas) -> None:
        s = self.stats
        y = max(1, c.h // 2 - 9)
        judged = s.hits + s.counts["MISS"]
        acc = s.hits / judged * 100 if judged else 0.0
        self._center(c, y, "RESULTS", ACCENT, bold=True)
        self._center(c, y + 1, f"{self.song.title} · {self.song.track_label}", DIM)
        self._center(c, y + 3, f"score {format_score(s.score)}", (255, 255, 255), bold=True)
        self._center(c, y + 4, f"accuracy {acc:.1f}%   best streak {s.best_streak}")
        self._center(
            c,
            y + 5,
            f"perfect {s.counts['PERFECT']}   great {s.counts['GREAT']}   ok {s.counts['OK']}"
            f"   miss {s.counts['MISS']}   ghost {s.ghosts}",
        )
        self._center(c, y + 6, f"sustains held {s.sustains_done}   dropped {s.sustains_dropped}")
        if len(s.all_errors) >= 5:
            mean = statistics.mean(s.all_errors) * 1000
            sd = statistics.pstdev(s.all_errors) * 1000
            self._center(c, y + 8, f"timing: mean {mean:+.1f} ms   sd {sd:.1f} ms   over {len(s.all_errors)} hits")
            hint = (
                "you hit late on average: try a higher offset"
                if mean > 8
                else "you hit early on average: try a lower offset"
                if mean < -8
                else "timing looks centred"
            )
            self._center(c, y + 9, hint, DIM)
        self._center(c, y + 11, f"audio offset {self.user_offset * 1000:+.0f} ms  ([-] / [=])", TEXT)
        self._center(c, y + 13, "[space] play again      [esc] song list", (255, 255, 255), bold=True)
