"""Game loop, judging and screens."""

from __future__ import annotations

import math
import statistics
import time
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .audio import NoAudioDevice, Player, PreviewPlayer
from .bests import Best, Bests, Outcome
from .chart import DIFFICULTIES, HIT, INSTRUMENTS, MISSED, OPEN_LANE, PENDING, Note, Song, generate_star_phrases
from .library import PREVIEW_SECONDS, PreparedSong, SongEntry, load, prepare, preview_audio, scan, songs_home
from .mixdown import PREVIEW_RATE, resample
from .render import LEFT, LOWER, Canvas, Color, Presenter, printable
from .settings import OFFSET_LIMIT_MS, Settings
from .synth import SR as FANFARE_SR
from .synth import celebration
from .term import PRESS, RELEASE, REPEAT, KeyEvent, Terminal

LANE_KEYS = ["a", "s", "d", "f", "g", "space"]  # index 5 = open notes
LANE_COLORS: list[tuple[int, int, int]] = [
    (82, 242, 157),
    (255, 87, 112),
    (255, 218, 66),
    (83, 159, 255),
    (255, 147, 60),
    (193, 119, 255),  # open
]
INK = (16, 13, 24)
PANEL = (35, 29, 48)
LANE_BG = (26, 22, 37)
SEP = (66, 56, 83)
BEAT_LINE = (57, 48, 72)
BAR_LINE = (90, 75, 111)
TEXT = (250, 246, 237)
WHITE = (255, 255, 255)  # only for a glint on a badge
DIM = (169, 158, 188)
ACCENT = (218, 255, 84)
LILAC = (191, 160, 255)
PINK = (255, 117, 180)
ERROR = (255, 110, 126)
MISS_GRAY = (106, 96, 119)
TIERS = {"PERFECT": ACCENT, "GREAT": LANE_COLORS[0], "OK": LANE_COLORS[2], "MISS": ERROR}

PERFECT, GREAT, OK = 0.035, 0.070, 0.100  # hit windows (± seconds)
LANE_W = 6
HIGHWAY_W = 5 * LANE_W + 6
HUD_W = 37
PLAY_W = HIGHWAY_W + 3 + HUD_W
SETTING_SECONDS = 2.5
STAR = (112, 226, 255)  # star power: electric cyan, apart from every fret colour
STAR_PHRASE = 0.25  # meter gained per completed phrase
STAR_READY = 0.5  # meter needed to activate
STAR_BEATS = 32  # beats a full meter lasts once active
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


# Six pixels high, packed into three terminal rows.
WORDMARK = (
    ("▀▀██▀▀ ██▀▀▀ ██▀▀█▄ ██▄ ▄██", "██  ██ ██▀▀▀ ██▀▀█▄ ▄█▀▀█▄"),
    ("  ██   ██▀▀  ██▄█▀  ██▀█▀██", "██▀▀██ ██▀▀  ██▄█▀  ██  ██"),
    ("  ██   ██▄▄▄ ██ ▀█▄ ██   ██", "██  ██ ██▄▄▄ ██ ▀█▄ ▀█▄▄█▀"),
)
DIGITS = {
    "0": ("█▀█", "█ █", "▀▀▀"),
    "1": ("▄█ ", " █ ", "▀▀▀"),
    "2": ("▀▀█", "█▀▀", "▀▀▀"),
    "3": ("▀▀█", " ▀█", "▀▀▀"),
    "4": ("█ █", "▀▀█", "  ▀"),
    "5": ("█▀▀", "▀▀█", "▀▀▀"),
    "6": ("█▀▀", "█▀█", "▀▀▀"),
    "7": ("▀▀█", "  █", "  ▀"),
    "8": ("█▀█", "█▀█", "▀▀▀"),
    "9": ("█▀█", "▀▀█", "▀▀▀"),
    ",": (" ", " ", "█"),
}


def clip(s: str, width: int) -> str:
    if width < 1:
        return ""
    return s if len(s) <= width else s[: width - 1] + "…"


def draw_score(c: Canvas, x: int, y: int, width: int, score: str) -> None:
    rows = [" ".join(DIGITS[d][i] for d in score) for i in range(3)]
    if len(rows[0]) > width:
        c.text(x, y + 1, score, ACCENT, bold=True)
        return
    for i, row in enumerate(rows):
        c.text(x, y + i, row, ACCENT)


def masthead(c: Canvas, x: int, y: int, width: int, compact: bool = False, dance: float | None = None) -> int:
    """Return the first free row below the logo. dance: seconds into a celebration, to bounce the spectrum."""
    if width < 55 or c.h < 20 or compact:
        c.text(x, y, "TERM", TEXT, bold=True)
        c.text(x + 4, y, "HERO", ACCENT, bold=True)
        c.text(x + 10, y, "▂▅█▃▆", LILAC)
        return y + 1
    for i, (term, hero) in enumerate(WORDMARK):
        c.text(x, y + i, term, TEXT)
        c.text(x + 29, y + i, hero, ACCENT)
    # A little spectrum printed on the sleeve, independent of audio playback.
    peaks = (2, 5, 9, 3, 6, 14, 20, 9, 4, 12, 7, 17, 23, 13, 8, 15, 6, 3)
    if width >= 58 + len(peaks):
        for i, peak in enumerate(peaks):
            col = mix(LILAC, PINK, i / (len(peaks) - 1))
            if dance is not None and dance < Game.FIREWORKS:  # a bounce, then a sway while it's on screen
                peak = round(peak * (0.35 + 0.65 * abs(math.sin(dance * 7 + i * 1.3))))
            elif dance is not None:
                peak = round(peak * (0.75 + 0.25 * math.sin(dance * 2.2 + i * 0.9)))
            for j in range(3):
                c.set(x + width - len(peaks) + i, y + 2 - j, LOWER[min(8, max(0, peak - j * 8))], col)
    return y + 3


def section(c: Canvas, x: int, y: int, width: int, title: str, detail: str = "", color: Color = TEXT) -> None:
    c.text(x, y, title, LILAC, bold=True)
    end = x + width - len(detail)
    start = x + len(title) + 1
    c.text(start, y, "─" * (end - start - bool(detail)), SEP)
    c.text(end, y, detail, color, bold=True)


def hints(c: Canvas, y: int, pairs: list[tuple[str, str]]) -> None:
    size = sum(len(key) + len(label) + 1 for key, label in pairs)
    gap = min(4, max(1, (c.w - 2 - size) // max(1, len(pairs) - 1)))
    x = max(0, (c.w - size - gap * (len(pairs) - 1)) // 2)
    for key, label in pairs:
        c.text(x, y, key, ACCENT, bold=True)
        c.text(x + len(key) + 1, y, label, TEXT)
        x += len(key) + len(label) + gap + 1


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
    star_meter: float = 0.0  # 0..1 while inactive; while active, Game.star_meter(t) is the truth
    star_active: bool = False
    phrases_done: int = 0
    phrases_total: int = 0
    activations: int = 0

    @property
    def score(self) -> float:
        return self.micro_score / MICRO

    def add_points(self, points: int) -> None:
        self.micro_score += points * self.multiplier * MICRO

    @property
    def base_multiplier(self) -> int:
        return min(4, 1 + self.streak // 10)

    @property
    def multiplier(self) -> int:
        return self.base_multiplier * (2 if self.star_active else 1)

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
        bests: Bests | None = None,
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
        self.kitty = term.kitty  # key releases are reported: kitty protocol, or the Windows console
        self.input_name = getattr(term, "input_name", "Kitty" if term.kitty else "Legacy")
        self.stats = Stats()
        self.player: Player | None = None
        self.fanfare: Player | None = None
        self.results_at: float | None = None  # when the results screen opened, for its animation
        self.fps = 0.0
        self.details = False
        self.setting_notice = ""
        self.notice_until = 0.0
        # Song select state.
        self.sel = 0
        self.query = ""
        self.searching = False
        self.adding = False  # typing or dropping paths to add to the library
        self.add_text = ""
        self.pasted = ""  # text of the latest paste event
        self.message: tuple[str, Color, float] | None = None
        if scan_errors:
            self.message = (
                f"{len(scan_errors)} song(s) could not be read: {scan_errors[0]}",
                ERROR,
                time.perf_counter(),
            )
        self.last_track = (self.settings.instrument, self.settings.difficulty)
        self.bests = bests if bests is not None else Bests()
        self.outcome: Outcome | None = None  # how the last run compared with the player's best
        self.ended_early = False
        # Song previews: a bit of the highlighted song plays once the highlight rests on it.
        self.previews = self.settings.previews  # the player's choice (M), saved
        self.preview_player: PreviewPlayer | None = None  # open only while the song list is
        self.preview_failed = False  # no sound device: stay quiet for the rest of the session
        self.preview_entry: SongEntry | None = None  # what the highlight is on
        self.preview_moved = 0.0  # when the highlight last moved
        self.preview_job: Future | None = None  # decoding the highlighted song's preview
        self.preview_started = False  # the highlighted song's preview has been handed over
        self.preview_pool: ThreadPoolExecutor | None = None
        self.focused = True  # the terminal window has focus (as far as the terminal says)
        self.last_input = time.perf_counter()  # a preview stops after a while with no keys
        self.paused_away = False  # the song paused because the window lost focus

    # -- top level ------------------------------------------------------------

    def run(self) -> None:
        try:
            while True:
                entry = self.song_select()
                song = self.open_song(entry)  # the preview plays on through the track picker
                if song is None:
                    continue
                self.close_preview()
                while True:
                    result = self.play(song)
                    if result == "error":
                        break  # back to the song list, which shows the error
                    if result == "restart":
                        continue  # from the pause menu: straight back in, nothing recorded
                    self.record_run(result)
                    self.persist()  # after every song, so a crash later loses nothing
                    self.open_results()
                    try:
                        choice = self.menu(self.draw_results, self.results_key, self.results_frame)
                    finally:
                        self.stop_fanfare()
                    if choice == "back":
                        break
        except Quit:
            return
        finally:
            self.close_preview()
            self.persist()

    def persist(self) -> None:
        current = Settings(
            offset_ms=round(self.user_offset * 1000, 1),
            speed=self.lookahead,
            instrument=self.last_track[0],
            difficulty=self.last_track[1],
            previews=self.previews,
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
        try:
            self.bests.save()
        except (OSError, ValueError) as e:
            self.save_error = f"could not save personal bests: {e}"
            self.message = (self.save_error, ERROR, time.perf_counter())

    def record_run(self, result: str) -> None:
        """Compare a finished run with the player's best. Autoplay and songs ended early don't count."""
        s, song = self.stats, self.song
        self.outcome = None
        self.ended_early = result == "quit"
        judged = s.hits + s.counts["MISS"]
        if result != "done" or self.autoplay or not song.chart_id or not judged:
            return
        run = Best(
            score=round(s.score),
            accuracy=round(s.hits / judged * 100, 1),
            streak=s.best_streak,
            full_combo=s.counts["MISS"] == 0 and s.best_streak == s.hits,  # no misses, streak never broken
        )
        self.outcome = self.bests.record(song.chart_id, song.instrument, song.difficulty, run)

    def open_song(self, entry: SongEntry) -> Song | None:
        if entry.kind == "demo":
            song = self.busy(entry, "generating song…", lambda: self.demo())
            if song is not None:
                self.bests.remember(entry, song.chart_id)
            return song
        prepared = self.busy(entry, "reading chart…", lambda: prepare(entry))
        if prepared is None:
            return None
        self.bests.remember(entry, prepared.chart_id)
        choice = self.track_select(prepared)
        if choice is None:
            return None
        self.last_track = choice

        def progress(msg: str) -> None:
            self.draw_busy(entry, msg)

        return self.busy(entry, "loading audio…", lambda: load(prepared, *choice, progress=progress))

    def busy(self, entry: SongEntry, msg: str, fn, heading: str = "LOADING"):
        """Run a blocking step behind a loading screen; on failure, report it on the song list."""
        self.draw_busy(entry, msg, heading)
        try:
            return fn()
        except Exception as e:  # a broken song must not crash the game
            self.message = (f"{entry.name}: {e}", ERROR, time.perf_counter())
            return None

    def draw_busy(self, entry: SongEntry, msg: str, heading: str = "LOADING") -> None:
        w, h = self.term.size
        c = Canvas(w, h, INK)
        width = min(76, w - 2)
        x = (w - width) // 2
        y = masthead(c, x, max(0, h // 2 - 6), width)
        section(c, x, y + 1, width, heading)
        c.text(x, y + 3, clip(entry.name, width), TEXT, bold=True)
        c.text(x, y + 4, clip(entry.artist, width), DIM)
        c.text(x, y + 6, "▂▅█▃▆", PINK)
        c.text(x + 7, y + 6, clip(msg, width - 7), ACCENT)
        self.presenter.present(c)

    def menu(
        self,
        draw: Callable[[Canvas], None],
        on_key: Callable[[str], object],
        frame: Callable[[], float] = lambda: 1 / 30,
    ):
        """Run a menu screen until on_key returns something other than None. frame: seconds between redraws."""
        while True:
            for ev in self.inp.read(frame()):
                if ev.key in ("focus_in", "focus_out"):
                    self.focused = ev.key == "focus_in"
                    continue
                if ev.kind == RELEASE:
                    continue
                self.last_input = time.perf_counter()
                if ev.key == "ctrl+c":
                    raise Quit
                if ev.key == "paste":
                    self.pasted = ev.text
                result = on_key(ev.key)
                if result is not None:
                    return result
            w, h = self.term.size
            c = Canvas(w, h, INK)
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
        self.show_setting(self.speed_label if key in ("[", "]") else self.offset_label)
        return True

    @property
    def offset_label(self) -> str:
        return f"Offset {self.user_offset * 1000:+.0f} ms"

    @property
    def speed_label(self) -> str:
        return f"Speed  {self.lookahead:.1f} s on screen"

    def show_setting(self, text: str) -> None:
        self.setting_notice = text
        self.notice_until = time.perf_counter() + SETTING_SECONDS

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
        def draw(c: Canvas) -> None:
            self.tick_preview()
            self.draw_song_select(c)

        return self.menu(draw, self.song_select_key)

    # -- song previews ----------------------------------------------------------

    PREVIEW_DELAY = 0.35  # seconds the highlight rests on a song before its preview loads
    PREVIEW_IDLE = 90.0  # seconds without a key before a preview stops, for terminals that can't say

    def highlighted(self) -> SongEntry | None:
        items = self.filtered
        if self.adding or not items:
            return None
        return items[min(self.sel, len(items) - 1)]

    def tick_preview(self) -> None:
        """Called every frame on the song list: follow the highlight, start and switch previews."""
        now = time.perf_counter()
        # Quiet while the window is in the background, or long left alone.
        here = self.focused and now - self.last_input < self.PREVIEW_IDLE
        entry = (
            self.highlighted() if here and self.previews and not self.null_audio and not self.preview_failed else None
        )
        if entry is not self.preview_entry:
            self.preview_entry, self.preview_moved = entry, now
            self.preview_job, self.preview_started = None, False  # a stale result is dropped
            if self.preview_player is not None:
                self.preview_player.stop()
        if entry is None or self.preview_started:
            return
        if self.preview_job is None:
            if now - self.preview_moved >= self.PREVIEW_DELAY:
                if self.preview_pool is None:
                    self.preview_pool = ThreadPoolExecutor(1, thread_name_prefix="preview")
                self.preview_job = self.preview_pool.submit(self.preview_window, entry)
            return
        if not self.preview_job.done():
            return
        self.preview_started = True
        try:
            window = self.preview_job.result()
        except Exception:
            return  # a song that won't decode just has no preview; opening it reports why
        try:
            if self.preview_player is None:
                self.preview_player = PreviewPlayer(PREVIEW_RATE)
            self.preview_player.play(window)
        except Exception:  # no sound device: the song list stays quiet, as the game would
            self.preview_failed = True
            self.close_preview()

    def preview_window(self, entry: SongEntry):
        if entry.kind != "demo":
            return preview_audio(entry)
        song = self.demo()
        start = int(len(song.backing) * 0.3)
        part = song.backing[start : start + int(PREVIEW_SECONDS * song.sample_rate)].copy()
        if song.lead is not None:
            part += song.lead[start : start + len(part)]
        return resample(part, song.sample_rate, PREVIEW_RATE) * 0.9 / max(0.9, float(abs(part).max(initial=0)))

    def close_preview(self) -> None:
        self.preview_entry, self.preview_job, self.preview_started = None, None, False
        if self.preview_player is not None:
            try:
                self.preview_player.close()
            except Exception:
                pass
            self.preview_player = None

    def toggle_previews(self) -> None:
        self.previews = not self.previews
        if not self.previews:
            self.close_preview()
        self.show_setting("Song previews on" if self.previews else "Song previews off")

    def song_select_key(self, key: str) -> SongEntry | None:
        if self.adding:
            self.add_key(key)
            return None
        if key == "paste":
            if self.searching:
                self.query += printable(" ".join(self.pasted.split()))
                self.sel = 0
            else:  # most terminals paste a dropped file's path: offer to add it
                self.adding, self.add_text = True, self.pasted
            return None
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
        elif key in ("a", "A"):
            self.adding, self.add_text = True, ""
        elif key in ("m", "M"):
            self.toggle_previews()
        elif key in ("q", "escape"):
            if self.query:
                self.query, self.sel = "", 0
            else:
                raise Quit
        else:
            self.adjust_settings(key)
        return None

    def add_key(self, key: str) -> None:
        if key == "escape":
            self.adding, self.add_text = False, ""
        elif key == "enter":
            self.add_songs()
        elif key == "backspace":
            self.add_text = self.add_text[:-1]
        elif key == "paste":
            self.add_text += self.pasted
        elif key == "space" or len(key) == 1:
            self.add_text += " " if key == "space" else key

    def add_songs(self) -> None:
        from .importer import ALREADY_ADDED, add, paths_from_text

        paths = paths_from_text(self.add_text)
        self.adding, self.add_text = False, ""
        if not paths:
            return
        dest = songs_home()
        shown = str(dest).replace(str(Path.home()), "~", 1)
        more = f" and {len(paths) - 1} more" if len(paths) > 1 else ""
        label = SongEntry(path=None, kind="demo", name=f"{paths[0].name}{more}", artist=f"into {shown}")
        report = self.busy(label, "checking songs…", lambda: add(paths, dest), heading="ADDING SONGS")
        if report is None:
            return  # busy() has put the error on the song list
        new, _ = scan([p for _, p in report.added])
        if new:
            fixed = [e for e in self.entries if e.builtin or e.kind == "demo"]
            own = [e for e in self.entries if not (e.builtin or e.kind == "demo")] + new
            own.sort(key=lambda e: (e.artist.lower(), e.name.lower()))
            self.entries = fixed + own
            self.query, self.searching = "", False
            self.sel = self.entries.index(new[0])
            if shown not in self.song_dirs:
                self.song_dirs = [*self.song_dirs, shown]
        n = len(report.added)
        problems = [f"{name}: {reason}" for name, reason in report.skipped] + report.errors
        if n:
            text, color = f"Added {n} song{'s' * (n != 1)}", ACCENT
            if problems:
                text += f", skipped {len(problems)} ({problems[0]})"
        elif problems:
            dupes = not report.errors and all(r == ALREADY_ADDED for _, r in report.skipped)
            text, color = problems[0], LILAC if dupes else ERROR
            if len(problems) > 1:
                text += f" (and {len(problems) - 1} more)"
        else:
            return
        self.message = (printable(text.replace(str(Path.home()), "~")), color, time.perf_counter())

    def draw_song_select(self, c: Canvas) -> None:
        items = self.filtered
        self.sel = max(0, min(self.sel, len(items) - 1))
        w = min(104, c.w - (4 if c.w >= 60 else 2))
        x = (c.w - w) // 2
        dense = c.h < 20 or len(self.entries) > c.h - 13
        padding = 0 if dense else 1
        inset = max(0, (c.h - max(24, 13 + 2 * len(self.entries))) // 2)
        y = masthead(c, x, inset + padding, w, compact=dense and w < 71) + padding
        # Give short libraries room to breathe. Large libraries fit a full Page Down.
        list_h = max(1, c.h - 2 * inset - (8 if dense else 13))
        step = 2 if len(items) * 2 <= list_h else 1
        stacked = step == 2 and w < 55
        top = max(0, min(self.sel - list_h // 2, len(items) - list_h))
        shown = items[top : top + list_h]
        # Each song's best on the track Enter would pick: its accuracy, or ✓ for a flawless run.
        bests = [self.bests.for_entry(entry, *self.last_track) for entry in shown]
        count = f"{len(items)} of {len(self.entries)} songs" if self.searching or self.query else f"{len(items)} songs"
        if self.adding:
            label = "ADD SONGS"
            typed = printable(" ".join(self.add_text.split("\n")))
            room = max(1, w - len(label) - 4)
            c.text(x, y, "+ " + (typed + "▏")[-room:], ACCENT, bold=True)
            if not typed:
                tip = "drop a .sng, .zip or song folder here, or type a path"
                c.text(x + 3, y, clip(tip, room - 1), DIM)
            c.text(x + w - len(label), y, label, DIM)
        elif self.searching or self.query:
            query = self.query + ("▏" if self.searching else "")
            c.text(x, y, "/ " + query[-max(1, w - len(count) - 4) :], ACCENT, bold=True)
            c.text(x + w - len(count), y, count, DIM)
        else:
            inst, diff = self.last_track
            note = f"{count} · bests on {INSTRUMENTS[inst][0]} {diff.title()}"
            section(c, x, y, w, "SONG SELECT", note if any(bests) and w >= 60 else count)

        digits = max(2, len(str(len(items))))
        rights = []
        for entry in shown:
            tag = "DEMO" if entry.kind == "demo" else "BUILT-IN" if entry.builtin else ""
            duration = mmss(entry.length_ms / 1000) if entry.length_ms else ""
            charter = clip(entry.charter, min(18, w // 3 - len(duration) - 2))
            # The tag takes the charter's place (the artist column already names them); the length stays.
            if tag and duration and w < 60:  # a narrow screen keeps just the length, leaving the title room
                rights.append(("", duration))
                continue
            rights.append((tag, "  ".join(t for t in (tag or charter, duration) if t)))
        # Bests line up in a column; on a narrow screen a best takes the place of the tag or charter.
        narrow = w < 60
        column = not narrow and any(bests)
        best_x = x + w - 1 - max(len(r) for _, r in rights) - 2 - 6 if column else x + w
        for row, entry in enumerate(shown):
            i = top + row
            yy = y + step * (row + 1) - int(stacked)
            selected = i == self.sel
            fg, sub = (INK, PANEL) if selected else (TEXT, DIM)
            if selected:
                c.fill(x, yy, w, 2 if stacked else 1, ACCENT)
                c.set(x, yy, "›", INK, bold=True)
            c.text(x + 2, yy, f"{i + 1:0{digits}}", sub)
            (tag, right), best = rights[row], bests[row]
            mark = ("✓" if best.full_combo else f"{best.accuracy:.1f}%") if best else ""
            if mark and narrow:
                right, tag = mark, ""
            end = x + w - len(right) - 1
            if mark and narrow:
                c.text(end, yy, right, INK if selected else ACCENT, bold=best.full_combo)
            else:
                c.text(end, yy, right, sub)
                if tag and not selected:
                    c.text(end, yy, tag, LILAC)
            if column:  # every row leaves the column free, so titles and artists stay aligned
                end = min(end, best_x)
                fc = bool(best and best.full_combo)
                c.text(best_x + 6 - len(mark), yy, mark, INK if selected else ACCENT, bold=fc)
            start = x + digits + 4
            room = end - start - 2
            if stacked:
                c.text(start, yy, clip(entry.name, room), fg, bold=selected)
                c.text(start, yy + 1, clip(entry.artist, x + w - start - 1), sub)
                continue
            # Align short titles, then let a longer one borrow unused artist space.
            split = min(w * 2 // 5, room * 2 // 3)
            title_w = max(split - 2, room - len(entry.artist) - 2) if entry.artist else room
            c.text(start, yy, clip(entry.name, title_w), fg, bold=selected)
            artist_x = start + max(split, min(title_w, len(entry.name)) + 2)
            c.text(artist_x, yy, clip(entry.artist, end - artist_x - 2), sub)
        if not items:
            self._center(c, y + 1 + list_h // 2, "No matching songs", DIM)

        foot = c.h - inset - 4
        builtins_only = all(e.builtin or e.kind == "demo" for e in self.entries)
        now = time.perf_counter()
        if self.message and now - self.message[2] < 8:
            c.text(x, foot, clip(self.message[0], w), self.message[1])
        elif now < self.notice_until:
            self._center(c, foot, self.setting_notice, LILAC)
        elif (best_line := self.highlighted_best(items, w)) and not self.adding:
            self._center(c, foot, best_line, LILAC)
        elif builtins_only and not (self.adding or self.searching or self.query):
            self._center(c, foot, "Drop a .sng, .zip or song folder here", DIM)
        if not self.kitty:
            # The only up-front sign that held notes can't be played in this terminal.
            tap_only = "Tap-only input: held notes finish on their own" if w >= 56 else "Tap-only input"
            self._center(c, foot + 1, tap_only, LANE_COLORS[2])

        if self.adding:
            keys = [("Enter", "add"), ("Esc", "cancel")]
        elif self.searching or self.query:
            keys = [("Enter", "play"), ("Esc", "clear")]
        else:
            keys = [("Enter", "play"), ("/", "search"), ("A", "add"), ("Q", "quit")]
            if w >= 64:
                keys.insert(3, ("M", "unmute" if not self.previews else "mute"))
        hints(c, c.h - inset - (1 if dense or w < 71 else 2), keys)

    def highlighted_best(self, items: list[SongEntry], width: int) -> str:
        """The highlighted song's best: on the track Enter would pick, or else the first one played."""
        if not items:
            return ""
        entry = items[self.sel]
        tracks = [self.last_track, *((i, d) for i in INSTRUMENTS for d in DIFFICULTIES)]
        for inst, diff in tracks:
            if best := self.bests.for_entry(entry, inst, diff):
                break
        else:
            return ""
        track = f"{INSTRUMENTS[inst][0]} {diff.title()}"
        acc = "flawless" if best.full_combo else f"{best.accuracy:.1f}%"
        full = "   ·   ".join([f"Best {format_score(best.score)}", acc, f"streak {best.streak}", track])
        return full if len(full) <= width else f"{'Flawless' if best.full_combo else 'Best ' + acc} · {track}"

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
            w = min(76, c.w - (4 if c.w >= 60 else 2))
            x = (c.w - w) // 2
            roomy = c.h >= 22
            inset = max(0, (c.h - 24) // 2)
            bottom = c.h - inset
            y = masthead(c, x, inset + int(roomy), w, compact=not roomy) + int(roomy)
            section(c, x, y, w, "TRACK SELECT")
            if c.h >= 24:
                y += 1
            c.text(x, y + 1, clip(entry.name, w), TEXT, bold=True)
            byline = " · ".join(t for t in (entry.artist, f"charted by {entry.charter}" if entry.charter else "") if t)
            c.text(x, y + 2, clip(byline, w), DIM)

            col_w = max(1, (w - 12) // 4)
            label_w = w - col_w * 4
            y += 4 if roomy or len(insts) <= 3 else 3
            step = 2 if roomy and len(insts) <= 3 else 1
            if len(insts) == 1:
                y += 1
            for k, d in enumerate(DIFFICULTIES):
                active = k == cursor[1]
                label = d.upper() if col_w >= 6 else d[:3].upper()
                c.text(x + label_w + k * col_w, y, label.center(col_w), ACCENT if active else DIM, bold=active)
            for r, i in enumerate(insts):
                yy = y + step * (r + 1)
                active = r == cursor[0]
                if active:
                    c.fill(x, yy, w, 1, PANEL)
                c.text(x, yy, INSTRUMENTS[i][0], ACCENT if active else TEXT, bold=active)
                for k, d in enumerate(DIFFICULTIES):
                    count = tracks.get((i, d))
                    on = active and k == cursor[1]
                    cell = str(count) if count is not None else "─"
                    fg = INK if on else TEXT if count is not None else DIM
                    c.text(x + label_w + k * col_w, yy, cell.center(col_w), fg, ACCENT if on else False, bold=on)

            yy = y + step * len(insts) + 1
            choice = (insts[cursor[0]], DIFFICULTIES[cursor[1]])
            chart = getattr(prepared, "chart_id", "")
            row = [self.bests.get(chart, choice[0], d) for d in DIFFICULTIES] if chart else []
            if any(row):  # the instrument's best on every difficulty: accuracy, or ✓ for a flawless run
                c.text(x, yy, "BEST", LILAC, bold=True)
                for k, best in enumerate(row):
                    cell = ("✓" if best.full_combo else f"{best.accuracy:.1f}%") if best else "·"
                    if best and len(cell) >= col_w:
                        cell = f"{best.accuracy:.0f}%"
                    color = ACCENT if best and k == cursor[1] else LILAC if best else SEP
                    c.text(x + label_w + k * col_w, yy, cell.center(col_w), color, bold=bool(best and best.full_combo))
                yy += 1
            if (roomy or len(insts) <= 3) and yy < bottom - 5:
                yy += 1
            if choice in notes:
                track = notes[choice]
                opens = sum(1 for n in track if n.lane == OPEN_LANE)
                length = prepared.length(*choice)
                self._center(c, yy, f"{len(track)} note{'s' * (len(track) != 1)}   ·   {mmss(length)}", TEXT)
                if opens:
                    self._center(c, yy + 1, f"{opens} open note{'s' * (opens != 1)} on Space", LILAC)
                last = yy + bool(opens)
                if best := self.bests.get(chart, *choice):  # accuracy is in the row above
                    last += 1
                    self._center(c, last, f"Best {format_score(best.score)}   ·   streak {best.streak}", ACCENT)
                if max(last + 2, yy + 3) <= bottom - 5:
                    # Preview the fret colours before the song starts.
                    left = (c.w - HIGHWAY_W) // 2
                    for lane in range(5):
                        key = LANE_KEYS[lane].upper().center(LANE_W)
                        c.text(self.lane_x(left, lane), bottom - 5, key, INK, LANE_COLORS[lane], bold=True)
            else:
                self._center(c, yy, "Not charted", ERROR)
            if time.perf_counter() < self.notice_until:
                self._center(c, bottom - 3, self.setting_notice, LILAC)
            hints(c, bottom - (2 if roomy else 1), [("Enter", "play"), ("Esc", "back")])

        def draw_with_preview(c: Canvas) -> None:
            self.tick_preview()  # the song's preview carries on, or starts if it was still loading
            draw(c)

        result = self.menu(draw_with_preview, on_key)
        return None if result == "back" else result

    def results_key(self, key: str) -> str | None:
        if key in ("space", "enter"):
            return "again"
        if key in ("escape", "q", "backspace"):
            return "back"
        self.adjust_settings(key)
        return None

    # -- gameplay -------------------------------------------------------------

    def setup_song(self, song: Song) -> None:
        """Per-play state: notes reset, sustains normalised, star power phrases counted."""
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
        self.reset_play_state()

    def reset_play_state(self) -> None:
        notes = self.song.notes
        self.stats = Stats()
        if not any(n.phrase >= 0 for n in notes):
            generate_star_phrases(notes, [t for t, bar in self.song.beat_lines if bar])
        # Notes left to hit in each star power phrase; a miss removes the phrase.
        self.phrase_left: dict[int, int] = {}
        for n in notes:
            if n.phrase >= 0:
                self.phrase_left[n.phrase] = self.phrase_left.get(n.phrase, 0) + 1
        self.phrase_broken: set[int] = set()
        self.stats.phrases_total = len(self.phrase_left)
        # Star power drains per quarter note; the demo song's beat lines are quarters already.
        self.quarters = self.song.quarters or [t for t, _ in self.song.beat_lines]
        self.star_end_beat = 0.0  # while active, the (fractional) quarter where star power runs out
        self.star_flash = -1.0  # perf_counter of the last phrase completion or activation
        self.star_cue = -1.0  # perf_counter a phrase last left star power ready: says which key
        self.details = False
        self.notice_until = 0.0
        self.first_pending = 0
        self.sustains: list[Note] = []
        self.held: set[int] = set()
        self.last_press = [-1.0] * 6  # perf_counter of last press, for legacy debounce + flash
        self.last_hit = [-1.0] * 6
        self.judgment: tuple[str, Color, float, float] | None = None  # text, color, err, perf time
        self.clock_floor = -1e9  # song time never goes below this, for frames and key events
        self.paused_at: float | None = None  # song time the song stopped at, while paused
        self.resume_at: float | None = None  # perf time the count-in ends, once it has started
        self.paused_away = False

    def play(self, song: Song) -> str:
        self.setup_song(song)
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
            if isinstance(e, NoAudioDevice):  # miniaudio only says "failed to init device"
                text = "Couldn't open a sound device. Try termhero --null-audio to play silently"
            else:
                text = f"could not start audio: {e}"
            self.message = (text, ERROR, time.perf_counter())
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
                if self.resume_at is not None and t >= self.resume_at:
                    self.resume()
                if self.paused_at is not None:
                    now = self.paused_at  # nothing moves while paused
                else:
                    now = self.song_time(t)
                    if self.player.started:
                        self.update(now)
                        if now > self.duration + 0.5:
                            return "done"
                w, h = self.term.size
                c = Canvas(w, h, INK)
                self.draw_play(c, now)
                if self.paused_at is not None:
                    self.draw_pause(c, t)
                self.presenter.present(c)
                dt = t - last_frame
                last_frame = t
                if dt > 0:
                    self.fps = self.fps * 0.9 + (1 / dt) * 0.1
                next_frame += frame
                if next_frame < t - frame:
                    next_frame = t + frame
        finally:
            self.notice_until = 0.0
            self.user_offset = self.player.user_offset
            self.player.close()
            self.player = None

    def handle(self, ev: KeyEvent) -> str | None:
        assert self.player is not None
        key = ev.key.lower() if len(ev.key) == 1 else ev.key
        if ev.kind == PRESS and key == "ctrl+c":
            raise Quit
        if key in ("focus_in", "focus_out"):
            self.focused = key == "focus_in"
            if key == "focus_out":  # switched to another window: stop, and wait there
                if self.paused_at is None:
                    self.pause()
                    self.paused_away = self.paused_at is not None
                else:
                    self.resume_at = None  # a count-in nobody is watching
            return None
        # Modifiers don't matter for frets: pressing Ctrl mid-hold must not lose the release.
        base = key.split("+")[-1] if "+" in key else key
        if self.paused_at is not None:
            return self.pause_key(ev, key, base)
        if ev.kind == PRESS and key in ("q", "escape", "p"):  # q sits just above A: pause, don't quit
            self.pause()
            self.paused_away = False
            return None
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
            if key == "i" and ev.kind == PRESS:
                self.details = not self.details
            elif key == "enter" and ev.kind == PRESS:
                if self.player.started and not self.autoplay:
                    t = self.song_time(ev.t)
                    self.advance(t)
                    self.activate_star(t)
            elif key == "c" and ev.kind == PRESS:
                if len(self.stats.recent_errors) >= 5:
                    self.set_offset(self.user_offset + statistics.mean(self.stats.recent_errors))
                    self.stats.recent_errors.clear()
                    self.show_setting(self.offset_label)
                else:
                    self.show_setting(f"{self.offset_label} · Need 5 hits")
            elif key in ("up", "down"):
                self.adjust_settings("[" if key == "up" else "]")
            else:
                self.adjust_settings(key)
        return None

    # -- pause ------------------------------------------------------------------
    # Esc, P or Q stops the song where it is. Resuming counts in three beats on a frozen
    # highway, then the song carries on from exactly where it stopped. A sustain held when
    # the song stopped needs its fret held again by the end of the count-in, or it drops.

    COUNT_BEATS = 3

    def pause(self) -> None:
        assert self.player is not None
        if not self.player.started:
            return
        self.paused_at = self.song_time(time.perf_counter())
        self.advance(self.paused_at)  # settle everything up to the moment it stopped
        self.player.pause()
        self.resume_at = None

    def count_in(self) -> float:
        """Seconds per count: the song's beat where it stopped, kept between brisk and patient."""
        assert self.paused_at is not None
        b = self.beat_at(self.paused_at)
        return min(0.8, max(0.35, self.time_at_beat(b + 1) - self.time_at_beat(b)))

    def resume(self) -> None:
        assert self.player is not None and self.paused_at is not None
        if self.kitty and not self.autoplay:
            for s in list(self.sustains):
                if s.holding and s.lane not in self.held:
                    self.release(s.lane, self.paused_at)  # let go during the pause: dropped
            self.sustains = [s for s in self.sustains if s.holding]
        self.paused_at = self.resume_at = None
        self.player.resume()

    def pause_key(self, ev: KeyEvent, key: str, base: str) -> str | None:
        if base in LANE_KEYS:  # frets can be pressed again, ready to hold a sustain, but judge nothing
            lane = LANE_KEYS.index(base)
            if ev.kind == PRESS:
                self.held.add(lane)
                self.last_press[lane] = ev.t
            elif ev.kind == RELEASE:
                self.held.discard(lane)
            return None
        if ev.kind != PRESS:
            return None
        if key == "q":
            return "quit"
        if key == "r":
            return "restart"
        if key in ("escape", "p", "enter"):
            if self.resume_at is None:
                self.resume_at = time.perf_counter() + self.COUNT_BEATS * self.count_in()
            elif key in ("escape", "p"):
                self.resume_at = None  # changed their mind: stay paused
        elif key in ("up", "down"):
            self.adjust_settings("[" if key == "up" else "]")
        else:
            self.adjust_settings(key)
        return None

    def held_sustain_keys(self) -> list[str]:
        """Frets to hold again by the end of the count-in, to keep a sustain going."""
        if not self.kitty or self.autoplay:
            return []
        names = [k.upper() if len(k) == 1 else k.title() for k in LANE_KEYS]
        return [names[s.lane] for s in self.sustains if s.holding and s.lane not in self.held]

    def draw_pause(self, c: Canvas, t: float) -> None:
        """The pause menu over the dimmed, frozen highway; or the count-in, over a clear one."""
        hold = self.held_sustain_keys()
        if self.resume_at is not None:  # the notes stay in plain sight, to read what's coming
            count = max(1, math.ceil((self.resume_at - t) / self.count_in()))
            hx, hw, _ = getattr(self, "highway", (0, c.w, c.h - 5))
            mid = hx + hw // 2
            y = 3  # high up, over the notes furthest away; just the digit's own cells
            for i, row in enumerate(DIGITS[str(count)]):
                for k, ch in enumerate(row):
                    if ch != " ":
                        c.set(mid - len(row) // 2 + k, y + i, ch, ACCENT)
            if hold:
                line = f" Hold {' + '.join(hold)} "
                c.text(mid - len(line) // 2, y + 4, line, INK, STAR, bold=True)
            return
        for y in range(c.h):
            fg, bg = c.fg[y], c.bg[y]
            for x in range(c.w):
                if fg[x] is not None:
                    fg[x] = mix(fg[x], INK, 0.65)
                if bg[x] is not None:
                    bg[x] = mix(bg[x], INK, 0.65)
        w = min(40, c.w - 2)
        x = (c.w - w) // 2
        y = max(0, c.h // 2 - 4)
        c.fill(x - 1, y - 1, w + 2, 9, PANEL)
        progress = f"{mmss(max(0.0, self.paused_at or 0.0))} / {mmss(self.duration)}"
        section(c, x, y, w, "PAUSED", progress, TEXT)
        c.text(x, y + 1, clip(self.song.title, w), DIM)
        if self.paused_away and not hold:
            self._center(c, y + 3, "Paused while you were away", LILAC)
        if hold:
            self._center(c, y + 3, clip(f"Hold {' + '.join(hold)} when you resume to keep your sustain", w), STAR)
        if time.perf_counter() < self.notice_until:
            self._center(c, y + 4, self.setting_notice, LILAC)
        hints(c, y + 5, [("Esc", "resume"), ("R", "restart"), ("Q", "quit")])
        hints(c, y + 6, [("-/=", "offset"), ("↑/↓", "speed")])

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
        if n.phrase in self.phrase_left:
            self.phrase_left[n.phrase] -= 1
            if not self.phrase_left[n.phrase]:
                del self.phrase_left[n.phrase]
                self.complete_phrase(n.time + err)
        s.recent_errors.append(err)
        s.all_errors.append(err)
        color = TIERS[tier]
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
        if self.phrase_left.pop(n.phrase, None) is not None:
            self.phrase_broken.add(n.phrase)
        n.state = MISSED
        self.stats.counts["MISS"] += 1
        self.stats.streak = 0
        self.judgment = ("MISS", ERROR, 0.0, time.perf_counter())
        assert self.player is not None
        self.player.lead_target = 0.0

    # -- star power -----------------------------------------------------------

    def beat_at(self, t: float) -> float:
        """Fractional quarter-note number at song time t, extrapolated past either end of the map."""
        bt = self.quarters
        if len(bt) < 2:
            return t / 0.5
        i = min(max(bisect_right(bt, t) - 1, 0), len(bt) - 2)
        return i + (t - bt[i]) / max(bt[i + 1] - bt[i], 1e-6)

    def time_at_beat(self, b: float) -> float:
        bt = self.quarters
        if len(bt) < 2:
            return b * 0.5
        i = min(max(math.floor(b), 0), len(bt) - 2)
        return bt[i] + (b - i) * (bt[i + 1] - bt[i])

    def star_meter(self, t: float) -> float:
        s = self.stats
        if s.star_active:
            return max(0.0, min(1.0, (self.star_end_beat - self.beat_at(t)) / STAR_BEATS))
        return s.star_meter

    def can_activate(self) -> bool:
        return not self.stats.star_active and self.stats.star_meter >= STAR_READY - 1e-9

    def complete_phrase(self, t: float) -> None:
        s = self.stats
        s.phrases_done += 1
        self.star_flash = time.perf_counter()
        if s.star_active:
            # Extends the run, but never past a full meter from now.
            self.star_end_beat = min(self.star_end_beat + STAR_PHRASE * STAR_BEATS, self.beat_at(t) + STAR_BEATS)
        else:
            s.star_meter = min(1.0, s.star_meter + STAR_PHRASE)
            if self.can_activate() and not self.autoplay:
                self.star_cue = self.star_flash

    def activate_star(self, t: float) -> None:
        s = self.stats
        if not self.can_activate():
            return
        s.star_active = True
        s.activations += 1
        self.star_end_beat = self.beat_at(t) + s.star_meter * STAR_BEATS
        s.star_meter = 0.0
        self.star_flash = time.perf_counter()
        self.star_cue = -1.0

    def end_star(self) -> None:
        self.stats.star_active = False
        self.stats.star_meter = 0.0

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

        Misses (a note's window closing), sustain completions and star power
        running out all change the streak or multiplier, so they are applied
        one at a time, earliest first, with held sustains scored up to each one
        before it happens.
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
            star_at = self.time_at_beat(self.star_end_beat) if self.stats.star_active else math.inf
            if star_at <= t and star_at < end_at and star_at <= miss_at:
                for s in holding:
                    self.score_sustain(s, star_at)
                self.end_star()
            elif end_at <= t and end_at <= miss_at:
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
            # Activate once charged, as long as notes are coming to spend it on.
            nxt = self.first_pending
            if self.can_activate() and nxt < len(notes) and notes[nxt].time - now < 1.0:
                self.advance(now)
                self.activate_star(now)
        self.advance(now)

    # -- drawing --------------------------------------------------------------

    def lane_x(self, hx: int, lane: int, lane_w: int = LANE_W) -> int:
        return hx + 1 + lane * (lane_w + 1)

    def draw_play(self, c: Canvas, now: float) -> None:
        if c.w < HIGHWAY_W + 4 or c.h < 16:
            self._center(c, c.h // 2 - 1, f"Terminal too small ({c.w}x{c.h})", TEXT)
            self._center(c, c.h // 2, f"Need {HIGHWAY_W + 4}x16+", ACCENT)
            return
        song = self.song
        show_hud = c.w >= PLAY_W + 2 and c.h >= 20
        # Grow in pairs of cells so the two-cell sustain stays centred.
        extra = min(3, max(0, (c.w - 80) // 30)) if show_hud else 0
        lane_w = LANE_W + 2 * extra
        highway_w = 5 * lane_w + 6
        gap = 3 + 2 * extra
        hx = (c.w - highway_w - (gap + HUD_W if show_hud else 0)) // 2
        top, strike = 1, c.h - 5
        self.highway = (hx, highway_w, strike)  # where the count-in goes
        span = strike + 0.5 - top
        perf = time.perf_counter()

        def yc(t: float) -> float:
            return strike + 0.5 - (t - now) / self.lookahead * span

        # Fixed rails, with a pool of lane colour just above each fret. Star power
        # tints the highway and lights the outer rails; a charged meter lights the arrows.
        active = self.stats.star_active
        lane_bg = mix(LANE_BG, STAR, 0.12) if active else LANE_BG
        bar_col = mix(BAR_LINE, STAR, 0.45) if active else BAR_LINE
        beat_col = mix(BEAT_LINE, STAR, 0.3) if active else BEAT_LINE
        c.fill(hx, top, highway_w, strike - top + 1, lane_bg)
        for k in range(6):
            x = hx + k * (lane_w + 1)
            rail = (STAR if k in (0, 5) else mix(SEP, STAR, 0.35)) if active else SEP
            for y in range(top, strike):
                c.set(x, y, "│", rail)
            c.set(x, strike, "┼", DIM)
        arrows = STAR if active or self.can_activate() else TEXT
        c.set(hx, strike, "»", arrows, bold=True)
        c.set(hx + highway_w - 1, strike, "«", arrows, bold=True)

        open_flash = perf - self.last_hit[OPEN_LANE] < 0.12
        for lane in range(5):
            col = LANE_COLORS[OPEN_LANE if open_flash else lane]
            x = self.lane_x(hx, lane, lane_w)
            flash = open_flash or perf - self.last_hit[lane] < 0.12
            pressed = self.is_pressed(lane, perf)
            for dy in range(1, 4):
                glow = (4 - dy) * (0.12 if flash else 0.06 if pressed else 0.025)
                c.fill(x, strike - dy, lane_w, 1, mix(lane_bg, col, glow))
            bg = mix(col, TEXT, 0.55) if flash else mix(lane_bg, col, 0.55 if pressed else 0.2)
            c.text(x, strike, "━" * lane_w, TEXT if flash else col, bg)
            key = LANE_KEYS[lane].upper().center(lane_w)
            c.text(x, strike + 1, key, INK if pressed or flash else col, col if pressed or flash else PANEL, bold=True)

        lo = bisect_left(self.beat_times, now)
        hi = bisect_right(self.beat_times, now + self.lookahead * 1.05)
        for t, is_bar in song.beat_lines[lo:hi]:
            y = int(yc(t))
            if top <= y < strike:
                line = "─" * lane_w if is_bar else "·" + " " * (lane_w - 2) + "·"
                for lane in range(5):
                    x = self.lane_x(hx, lane, lane_w)
                    c.text(x, y, line, bar_col if is_bar else beat_col)
                    if is_bar:
                        c.set(x - 1, y, "┼" if lane else "├", bar_col)
                if is_bar:
                    c.set(hx + highway_w - 1, y, "┤", bar_col)

        # Notes (tails first, then gems).
        horizon = now + self.lookahead * 1.05
        lo = bisect_left(self.note_times, now - 0.3 - self.max_dur)
        hi = bisect_right(self.note_times, horizon)
        visible = [n for n in song.notes[lo:hi] if n.time + n.dur >= now - 0.3]
        for n in visible:
            if n.dur > 0:
                lane = 2 if n.lane == OPEN_LANE else n.lane
                x = self.lane_x(hx, lane, lane_w) + lane_w // 2 - 1
                self.draw_tail(c, x, n, yc, top, strike)
        for n in visible:
            if n.state == HIT:
                continue
            col = MISS_GRAY if n.state == MISSED else LANE_COLORS[n.lane]
            star = n.state == PENDING and n.phrase >= 0 and n.phrase not in self.phrase_broken
            if n.lane == OPEN_LANE:
                self.draw_gem(c, hx + 1, highway_w - 2, yc(n.time), col, top, strike, star)
            else:
                x = self.lane_x(hx, n.lane, lane_w) + 1
                self.draw_gem(c, x, lane_w - 2, yc(n.time), col, top, strike, star)

        if not self.player or not self.player.started:
            c.text(hx + highway_w // 2 - 8, top + 3, " Starting audio… ", INK, ACCENT, bold=True)
        elif self.paused_at is None:
            self.draw_star_cue(c, hx, highway_w, top + 3, perf)

        # On narrow screens diagnostics take only the margins, never the lanes.
        if not show_hud and self.details:
            self.draw_compact_details(c)
            return

        label = mmss(now) if show_hud else clip(song.title, 17)
        duration = " " + mmss(self.duration) if show_hud else ""
        c.text(hx, 0, label, TEXT)
        c.text(hx + highway_w - len(duration), 0, duration, DIM)
        width = highway_w - len(label) - len(duration) - 1
        pos = hx + len(label) + 1
        frac = max(0.0, min(1.0, now / self.duration)) if self.duration > 0 else 0.0
        filled = int(frac * (width - 1))
        c.text(pos, 0, "━" * filled + "╸", ACCENT)
        c.text(pos + filled + 1, 0, "─" * (width - filled - 1), SEP)

        if self.judgment and perf - self.judgment[3] < 0.7:
            tier, col, err, _ = self.judgment
            y = strike + (3 if show_hud else 2)
            if tier == "MISS":
                c.text(hx, y, tier.center(highway_w), col, bold=True)
            else:
                ms = round(err * 1000)
                timing = f"{abs(ms)} ms {'early' if ms < 0 else 'late'}" if ms else "on time"
                c.text(hx + highway_w // 2 - 10, y, tier.rjust(7), col, bold=True)
                c.text(hx + highway_w // 2 - 1, y, timing, DIM)

        s = self.stats
        judged = s.hits + s.counts["MISS"]
        acc = s.hits / judged * 100 if judged else 100.0
        if show_hud:
            self.draw_hud(c, hx + highway_w + gap, acc, perf, now)
        else:
            if perf < self.notice_until:
                self._center(c, strike + 3, self.setting_notice, LILAC)
            else:
                c.text(hx, strike + 3, f"SCORE {format_score(s.score)}", ACCENT)
                c.text(hx + 18, strike + 3, f"{acc:5.1f}%", TEXT)
                if self.can_activate():
                    c.text(hx + 27, strike + 3, "ENTER ✶", STAR, bold=True)
                else:
                    c.text(hx + 27, strike + 3, "I details", DIM)
            self.draw_streak(c, hx, strike + 4, now, compact=True)

    def draw_streak(self, c: Canvas, x: int, y: int, now: float, compact: bool = False) -> None:
        s = self.stats
        c.text(x, y, "STREAK", DIM)
        c.text(x + 7, y, str(s.streak), TEXT, bold=True)
        lit = 10 if s.base_multiplier == 4 else s.streak % 10
        c.text(x + 19, y, "▐" * lit, ACCENT)
        c.text(x + 19 + lit, y, "▐" * (10 - lit), SEP)
        badge = STAR if s.star_active else ACCENT
        c.text(x + 32, y, f" ×{s.multiplier} ".ljust(4), INK, badge, bold=True)
        if compact and len(str(s.streak)) <= 4:
            # A one-cell-per-phrase meter in the gap after the streak count.
            c.set(x + 12, y, "✶", STAR if s.star_active or self.can_activate() else DIM)
            self.draw_meter(c, x + 13, y, 4, self.star_meter(now))

    def draw_meter(self, c: Canvas, x: int, y: int, cells: int, frac: float) -> None:
        """A left-to-right bar in eighths of a cell; the half-way cell edge marks the threshold."""
        eighths = round(frac * cells * 8)
        for i in range(cells):
            k = max(0, min(8, eighths - 8 * i))
            c.set(x + i, y, LEFT[k] if k else "·", STAR if k else SEP, PANEL)

    def is_pressed(self, lane: int, perf: float) -> bool:
        if self.kitty and not self.autoplay:
            return lane in self.held
        return perf - self.last_press[lane] < 0.1

    def draw_gem(
        self,
        c: Canvas,
        x0: int,
        width: int,
        center: float,
        col: tuple[int, int, int],
        top: int,
        strike: int,
        star: bool = False,
    ) -> None:
        r = math.floor(center - 0.5)
        k = round((center - 0.5 - r) * 8)
        # Pale inset face with two darker end caps. Invert a lower block for
        # the upper fraction, so both rows meet even over a tinted fret.
        # Star power gems keep lane-coloured caps around an electric face.
        edge = col if star else scale(col, 0.73)
        highlight = mix(STAR, TEXT, 0.45) if star else mix(col, TEXT, 0.32)
        body = STAR if star else col
        for i in range(width):
            face = edge if i in (0, width - 1) else highlight if i in (1, width - 2) else body
            x = x0 + i
            if top <= r <= strike and k < 8:
                c.set(x, r, LOWER[8 - k], face)
            if top <= r + 1 <= strike and k:
                c.set(x, r + 1, LOWER[8 - k], c.bg[r + 1][x], face)

    def draw_tail(self, c: Canvas, x: int, n: Note, yc, top: int, strike: int) -> None:
        if n.sustain_end_state == "done":
            return
        base = LANE_COLORS[n.lane]
        if n.state == MISSED or n.sustain_end_state == "dropped":
            base = MISS_GRAY
        start_y = strike + 0.5 if n.holding else yc(n.time)
        end_y = max(float(top), yc(n.time + n.dur))
        if end_y >= start_y:
            return
        r_top = math.floor(end_y)
        cap = LOWER[max(1, round((1 - (end_y - r_top)) * 8))]
        light = mix(base, TEXT, 0.35) if n.holding else scale(base, 0.75)
        shade = scale(base, 0.85 if n.holding else 0.45)
        for y in range(r_top, min(strike, math.floor(start_y)) + 1):
            ch = cap if y == r_top else "█"
            c.set(x, y, ch, light)
            c.set(x + 1, y, ch, shade)

    def draw_counts(self, c: Canvas, x: int, y: int, width: int) -> None:
        for i, (label, color) in enumerate([*TIERS.items(), ("GHOST", DIM)]):
            start = x + i * width // 5
            size = x + (i + 1) * width // 5 - start
            value = self.stats.ghosts if label == "GHOST" else self.stats.counts[label]
            c.text(start, y, label.center(size), color, PANEL, bold=True)
            c.text(start, y + 1, str(value).center(size), TEXT, PANEL)

    STAR_CUE = 2.0  # seconds the cue stays over the highway

    def draw_star_cue(self, c: Canvas, hx: int, width: int, y: int, perf: float) -> None:
        """Where the player is looking, which key spends a charged meter: flashing in, then steady."""
        age = perf - self.star_cue
        if not 0 <= age < self.STAR_CUE or not self.can_activate():
            return
        label = " ENTER · STAR POWER "  # the highway is always wider (36+)
        x = hx + (width - len(label)) // 2
        if age < 0.4 and int(age / 0.1) % 2:
            c.text(x, y, label, STAR, INK, bold=True)
        else:
            c.text(x, y, label, INK, STAR, bold=True)

    def draw_star_row(self, c: Canvas, x: int, y: int, now: float, perf: float) -> None:
        s = self.stats
        fresh = perf - self.star_flash < 0.4
        label = STAR if s.star_active or self.can_activate() or fresh else DIM
        c.text(x, y, "STAR POWER", label, bold=fresh or s.star_active)
        self.draw_meter(c, x + 19, y, 10, self.star_meter(now))
        if self.can_activate():
            c.text(x + 32, y, "ENTER", INK, STAR, bold=True)

    def draw_hud(self, c: Canvas, x: int, acc: float, perf: float, now: float) -> None:
        s, song = self.stats, self.song
        w = HUD_W
        c.text(x, 0, "▂▅█▃▆", PINK)
        c.text(x + 7, 0, clip(song.title, w - 7), TEXT, bold=True)
        c.text(x + 7, 1, clip(song.artist, w - 7), DIM)
        c.text(x + 7, 2, song.track_label, LILAC)
        if self.autoplay:
            c.text(x + w - 8, 2, "AUTOPLAY", DIM)

        score = format_score(s.score)
        accuracy = f"{acc:.1f}% accuracy"
        # Reserve 15 rows below the streak for counts, calibration and diagnostics.
        streak_y = min(c.h // 2, c.h - 16) if self.details else c.h // 2
        if c.h >= 24:
            y = min(c.h // 4, streak_y - 4)
            section(c, x, y, w, "SCORE", accuracy)
            draw_score(c, x, y + 1, w, score)
        else:
            y = min(5, streak_y - 1)
            c.text(x, y, f"SCORE  {score}", ACCENT, bold=True)
            c.text(x + w - len(accuracy), y, accuracy, TEXT)
        self.draw_streak(c, x, streak_y, now)
        self.draw_star_row(c, x, streak_y + (1 if self.details else 2), now, perf)

        if self.details:
            self.draw_details(c, x, streak_y + 2)
            c.text(x, c.h - 1, "I hide details", DIM)
            return

        # The marker uses the same recent hits as auto-calibration.
        y = c.h * 3 // 4 - 1
        c.text(x, y, "early", DIM)
        c.text(x + 6, y, "─" * 12 + "┼" + "─" * 12, SEP)
        c.text(x + w - 4, y, "late", DIM)
        if s.recent_errors:
            mean = sum(s.recent_errors) / len(s.recent_errors)
            c.set(x + 18 + round(12 * mean / OK), y, "◆", LILAC)
        if perf < self.notice_until:
            c.text(x, y + 2, self.setting_notice, LILAC)
        c.text(x, c.h - 2, "I details", DIM)
        c.text(x + w - 9, c.h - 2, "Esc pause", DIM)

    def draw_details(self, c: Canvas, x: int, y: int) -> None:
        s, p = self.stats, self.player
        w = HUD_W

        def pair(row: int, left: str, right: str, color: Color = DIM) -> None:
            right = clip(right, w - len(left) - 1)
            c.text(x, row, left, color)
            c.text(x + w - len(right), row, right, color)

        pair(y, f"Notes {s.hits + s.counts['MISS']}/{len(self.song.notes)}", f"Best streak {s.best_streak}")
        self.draw_counts(c, x, y + 1, w)
        y = max(y + 4, c.h * 3 // 4 - 4)
        errs = s.recent_errors
        buckets = [0] * 25
        for e in errs:
            k = int((e + OK) / (2 * OK) * (len(buckets) - 1) + 0.5)
            buckets[max(0, min(len(buckets) - 1, k))] += 1
        peak = max(buckets) or 1
        pair(y, "early", "late")
        for k, v in enumerate(buckets):
            ch = LOWER[math.ceil(v / peak * 8)] if v else ("┼" if k == len(buckets) // 2 else "·")
            c.set(x + 6 + k, y, ch, ACCENT if v else DIM)
        if errs:
            mean, sd = statistics.mean(errs) * 1000, statistics.pstdev(errs) * 1000
            pair(y + 1, f"Mean {mean:+.1f} ms  SD {sd:.1f} ms", f"n={len(errs)}")
        pair(y + 2, self.offset_label, "- = adjust   C auto", TEXT)
        pair(y + 3, self.speed_label, "↑ ↓", TEXT)
        y = c.h - 5
        section(c, x, y, w, "SYSTEM", f"{self.fps:.0f} FPS", DIM)
        pair(y + 1, "Input", f"{self.input_name} · {'press + release' if self.kitty else 'tap-only'}")
        if p:
            pair(y + 2, "Audio", f"{p.backend} · {p.sr / 1000:g} kHz · {p.period_ms:.0f} ms")
            pair(y + 3, "Clock", f"≈{p.latency * 1000:.0f} ms latency  {p.jitter_ms:.2f} ms jitter")

    def draw_compact_details(self, c: Canvas) -> None:
        p, s = self.player, self.stats
        mode = self.input_name
        if p:
            self._center(c, 0, f"{p.backend}  {p.sr / 1000:g} kHz  {p.period_ms:.0f} ms   {self.fps:.0f} FPS", DIM)
            self._center(c, c.h - 3, f"{mode}  ≈{p.latency * 1000:.0f} ms latency  {p.jitter_ms:.2f} ms jitter", DIM)
        errs = s.recent_errors
        timing = "No hits yet"
        if errs:
            mean, sd = statistics.mean(errs) * 1000, statistics.pstdev(errs) * 1000
            timing = f"Mean {mean:+.0f}  SD {sd:.0f} ms  n={len(errs)}"
        self._center(c, c.h - 2, f"{timing}   Ghost {s.ghosts}", TEXT)
        self._center(c, c.h - 1, f"{self.offset_label}  Speed {self.lookahead:.1f} s  I hide", LILAC)

    def _center(self, c: Canvas, y: int, s: str, col: Color = TEXT, bold: bool = False) -> None:
        s = s[: c.w]
        c.text(max(0, (c.w - len(s)) // 2), y, s, col, bold=bold)

    # -- celebration ---------------------------------------------------------------
    # A saved run's score counts up. NEW BEST stamps in the moment the count passes the old
    # best (as it lands on a first run), and FLAWLESS when it lands. A new best, the first run
    # of a song included, or a first flawless run also gets fireworks, a dancing spectrum and a
    # fanfare. Nothing waits on it: keys work throughout.

    COUNT_UP = 1.2  # seconds for the score to count up
    FLASH = 0.5  # seconds a badge flashes after it stamps in
    BURSTS = ((0.0, 0.18, 0.55), (0.3, 0.82, 0.45), (0.65, 0.5, 0.25), (1.0, 0.3, 0.3))  # delay, x, y
    VOLLEYS = 5  # the bursts go off this many times, each volley in new places
    VOLLEY_GAP = 1.6  # seconds between volleys
    SPARK_LIFE = 1.4
    FANFARES = 5  # the fanfare plays with this many volleys (every one), back to back
    FIREWORKS = (VOLLEYS - 1) * VOLLEY_GAP + BURSTS[-1][0] + SPARK_LIFE  # seconds of fireworks after the count lands

    @property
    def celebrating(self) -> bool:
        o = self.outcome
        if o is None:
            return False
        # A first run is a new best too (the screen says so), as long as it scored at all.
        return bool(o.new_score or (o.first_play and o.run.score > 0) or o.first_full_combo)

    def open_results(self) -> None:
        self.results_at = time.perf_counter()
        if not self.celebrating:
            return
        try:  # timed to land with the count; a missing device just means a silent celebration
            sound = self.celebration_sound()
            self.fanfare = Player(sound, None, FANFARE_SR, lead_in=self.COUNT_UP, null_backend=self.null_audio)
            self.fanfare.start()
        except Exception:
            self.stop_fanfare()

    @classmethod
    def celebration_sound(cls):
        """The fanfare with each of the first volleys, and a pop as each burst goes off. Made once."""
        if not hasattr(cls, "_celebration_sound"):
            pops = tuple(v * cls.VOLLEY_GAP + d for v in range(cls.VOLLEYS) for d, _, _ in cls.BURSTS)
            fanfares = tuple(v * cls.VOLLEY_GAP for v in range(cls.FANFARES))  # one per volley, as long as a volley
            cls._celebration_sound = celebration(fanfares, pops)
        return cls._celebration_sound

    def stop_fanfare(self) -> None:
        if self.fanfare is not None:
            try:
                self.fanfare.close()
            except Exception:
                pass
            self.fanfare = None

    def results_frame(self) -> float:
        """Redraw as smoothly as play while sparks fly, then at the menus' usual pace."""
        return 1 / 60 if self.results_age() < self.COUNT_UP + self.FIREWORKS + 0.2 else 1 / 30

    def results_age(self) -> float:
        """Seconds since the results opened: big (the animation is over) when nothing was saved."""
        if self.outcome is None or self.results_at is None:
            return 1e9
        return time.perf_counter() - self.results_at

    def counted_score(self, age: float) -> int:
        p = min(1.0, age / self.COUNT_UP)
        return round(self.stats.score * (1 - (1 - p) ** 3))  # ease out: fast, then settling

    def stamp_at(self, text: str) -> float:
        """When a badge stamps in: NEW BEST as the count passes the old best, the rest as it lands."""
        o = self.outcome
        if text != "NEW BEST" or not o or not o.previous or self.stats.score <= 0:
            return self.COUNT_UP
        ratio = min(1.0, o.previous.score / self.stats.score)
        return self.COUNT_UP * (1 - (1 - ratio) ** (1 / 3))

    def draw_badge(self, c: Canvas, x: int, y: int, text: str, bg: Color, age: float) -> None:
        """Nothing until the badge stamps in, then a few flashes, then a shine every couple of seconds."""
        label = f" {text} "
        since = age - self.stamp_at(text)
        if since < 0:
            return
        if since < self.FLASH and int(since / 0.1) % 2 == 0:
            c.text(x, y, label, bg, TEXT, bold=True)
            return
        c.text(x, y, label, INK, bg, bold=True)
        if self.results_at is None or self.outcome is None:
            return  # a still screen (tests, or nothing saved)
        # A highlight sweeps left to right, then rests: 0.6 s across, every 2.4 s.
        sweep = ((age - self.COUNT_UP - self.FLASH) % 2.4) / 0.6
        if age < self.COUNT_UP + self.FLASH or sweep > 1:
            return
        # A white core with darker edges either side: citron is nearly as light as white,
        # so a plain highlight would barely show on NEW BEST.
        centre = -3 + sweep * (len(label) + 6)
        for k, ch in enumerate(label):
            d = abs(k - centre)
            if d < 1.5:
                c.set(x + k, y, ch, INK, mix(bg, WHITE, 1 - d / 1.5 * 0.6), bold=True)
            elif d < 3:
                c.set(x + k, y, ch, INK, mix(bg, INK, 0.3 * (1 - (d - 1.5) / 1.5)), bold=True)

    def draw_fireworks(self, c: Canvas, age: float) -> None:
        """Sparks bursting over the screen, drawn only on empty cells so no text is covered."""
        if not self.celebrating:
            return
        t0 = age - self.COUNT_UP
        colors = (ACCENT, PINK, STAR, LILAC)
        if t0 > self.FIREWORKS - 0.4 and self.results_at is not None:
            self.draw_twinkles(c, t0, colors)
        for v in range(self.VOLLEYS):
            for n, (delay, fx, fy) in enumerate(self.BURSTS):
                self.draw_burst(c, t0 - v * self.VOLLEY_GAP - delay, fx, fy, v, n * 5 + v * 2, colors)

    def draw_burst(self, c: Canvas, life: float, fx: float, fy: float, volley: int, k: int, colors) -> None:
        """One burst of sparks, life seconds after it went off. Each volley mirrors and shifts the last."""
        if not 0 <= life < self.SPARK_LIFE:
            return
        if volley % 2:
            fx = 1 - fx
        ox, oy = ((fx + 0.13 * volley) % 1) * c.w, fy * c.h
        for i in range(32):
            angle = (i + 0.37 * k) / 32 * math.tau + math.sin(i * 12.9898 + k) * 0.2
            speed = 9 + 7 * abs(math.sin(i * 78.233 + k * 3.1))
            px = ox + math.cos(angle) * speed * life
            py = oy + math.sin(angle) * speed * life * 0.5 + 5 * life * life  # cells are tall: half speed down
            fade = life / self.SPARK_LIFE
            ch = "*" if fade < 0.4 else "+" if fade < 0.7 else "·"  # in every terminal font
            col = colors[(i + k) % len(colors)]
            xi, yi = round(px), round(py)
            if 0 <= xi < c.w and 0 <= yi < c.h and c.ch[yi][xi] == " ":
                c.set(xi, yi, ch, mix(col, INK, max(0.0, fade - 0.5)), bold=fade < 0.4)

    def draw_twinkles(self, c: Canvas, t0: float, colors: tuple[Color, ...]) -> None:
        """After the fireworks, a few sparks keep twinkling in empty cells while the results are up."""
        for lane in range(6):  # six twinkles at a time, each on its own 1.2 s cycle
            cycle, phase = divmod(t0 / 1.2 + lane / 6, 1.0)
            seed = int(cycle) * 6 + lane
            xi = int(abs(math.sin(seed * 12.9898)) * 43758.5453) % c.w
            yi = int(abs(math.sin(seed * 78.233)) * 24634.6345) % c.h
            if c.ch[yi][xi] != " ":
                continue
            ch = "·+*+·"[min(4, int(phase * 5))]
            c.set(xi, yi, ch, mix(colors[seed % len(colors)], INK, abs(phase - 0.5)), bold=ch == "*")

    def result_badges(self) -> list[tuple[str, Color]]:
        """The moments worth a screenshot: a new best score, and a flawless run (no misses, streak never broken)."""
        o = self.outcome
        badges = []
        if o and (o.new_score or o.first_play):
            badges.append(("NEW BEST", ACCENT))
        if o and o.run.full_combo:
            badges.append(("FLAWLESS", PINK))
        return badges

    def best_note(self, width: int) -> str:
        """One quiet line about the best: the one to beat, or why this run didn't count."""
        o = self.outcome
        if o is None:
            if self.autoplay:
                return "Autoplay · not saved"
            return "Ended early · not saved" if self.ended_early else ""
        if o.previous is None:
            return ""
        label = "Previous best" if o.new_score else "Best"
        score = format_score(o.previous.score)
        return f"{label}{score:>{max(1, width - len(label))}}"

    def draw_results(self, c: Canvas) -> None:
        s = self.stats
        judged = s.hits + s.counts["MISS"]
        acc = s.hits / judged * 100 if judged else 0.0
        w = min(76, c.w - (4 if c.w >= 60 else 2))
        x = (c.w - w) // 2
        roomy = c.h >= 22 and w >= 60
        y = max(0, (c.h - (22 if roomy else 16)) // 2)
        age = self.results_age()
        landed = age >= self.COUNT_UP
        score = format_score(self.counted_score(age))
        dancing = self.celebrating and age >= self.COUNT_UP and self.results_at is not None
        if roomy:
            y = masthead(c, x, y, w, dance=age - self.COUNT_UP if dancing else None) + 1
        section(c, x, y, w, "RESULTS", self.song.track_label)
        c.text(x, y + 1, clip(self.song.title, w), TEXT, bold=True)
        y += 3 if roomy else 2
        o = self.outcome
        new_acc = bool(o and o.new_accuracy) and landed
        new_streak = bool(o and o.new_streak) and landed
        badges = self.result_badges()
        if roomy:
            c.text(x, y, "SCORE", DIM)
            bx = x + 7
            for text, bg in badges:
                self.draw_badge(c, bx, y, text, bg, age)
                bx += len(text) + 3
            if o and o.new_score and o.previous and landed:
                c.text(bx, y, f"+{format_score(s.score - o.previous.score)}", ACCENT, bold=True)
            c.text(x + w - 24, y, self.best_note(24), DIM)
            # A row of space under the badges, so a citron badge doesn't run into the citron digits.
            draw_score(c, x, y + 1 + bool(badges), w - 26, score)
            c.text(x + w - 24, y + 1, f"Accuracy      {acc:>9.1f}%", TEXT, bold=True)
            c.text(x + w - 24, y + 3, f"Best streak   {s.best_streak:>10}", TEXT, bold=True)
            if new_acc:  # the value itself turns citron, with a word to say why
                c.text(x + w - 10, y + 1, f"{acc:>9.1f}%", ACCENT, bold=True)
                c.text(x + w - 8, y + 2, "new best", ACCENT)
            if new_streak:
                c.text(x + w - 10, y + 3, f"{s.best_streak:>10}", ACCENT, bold=True)
                c.text(x + w - 8, y + 4, "new best", ACCENT)
            y += 5
        else:
            self._center(c, y, f"Score   {score:>{len(format_score(s.score))}}", ACCENT, bold=True)
            self._center(c, y + 1, f"Accuracy {acc:.1f}%   Best streak {s.best_streak}")
            if badges:
                gain = f"+{format_score(s.score - o.previous.score)}" if o and o.new_score and o.previous else ""
                size = sum(len(t) + 4 for t, _ in badges) + len(gain) - (0 if gain else 2)
                bx = (c.w - size) // 2
                for t, bg in badges:
                    self.draw_badge(c, bx, y + 2, t, bg, age)
                    bx += len(t) + 4
                if landed:
                    c.text(bx, y + 2, gain, ACCENT, bold=True)
            else:
                self._center(c, y + 2, self.best_note(w), DIM)
            y += 3
        self.draw_counts(c, x, y, w)
        if s.sustains_done or s.sustains_dropped:
            self._center(c, y + 3, f"Sustains   {s.sustains_done} held   {s.sustains_dropped} dropped", TEXT)
        if s.phrases_total:
            used = f"used {s.activations}×" if s.activations else "never used"
            self._center(c, y + 4, f"Star power   {s.phrases_done} of {s.phrases_total} phrases   {used}", STAR)
        if len(s.all_errors) >= 5:
            mean = statistics.mean(s.all_errors) * 1000
            sd = statistics.pstdev(s.all_errors) * 1000
            self._center(c, y + 5, f"Mean {mean:+.1f} ms  SD {sd:.1f} ms  {len(s.all_errors)} hits", DIM)
            hint = (
                "You hit late. Press = to raise offset"
                if mean > 8
                else "You hit early. Press - to lower offset"
                if mean < -8
                else "Timing looks centred"
            )
            self._center(c, y + 6, hint, LILAC)
        if time.perf_counter() < self.notice_until:
            self._center(c, y + 7, self.setting_notice, LILAC)
        elif len(s.all_errors) >= 5:
            self._center(c, y + 7, self.offset_label, TEXT)
        hints(c, y + 9, [("Space", "play again"), ("Esc", "song list")])
        self.draw_fireworks(c, age)
