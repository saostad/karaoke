"""What the player shows at each moment of a song, written as subtitles for a video.

The rules are the player's (app.js: breakCues, countdownAt, lineShowTimes, lineClearTimes and
renderLines, glideLines), so an exported video shows the same lines, countdowns and breaks at
the same times; tests compare the two. Every screen is one ASS subtitle event holding all its
lines, so libass (in ffmpeg) wraps and centers them like the browser does.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from .lyrics import Line, Lyrics

WIDTH, HEIGHT = 1920, 1080  # the subtitles' own units; libass scales them to the video

# The player's full-screen sizes (style.css), in pixels of a 1920x1080 screen.
CURRENT, NEXT, PAST, GAP = 108, 65, 50, 24
COUNT, DOTS, LABEL, TITLE, ARTIST = 128, 60, 30, 46, 34
# ASS measures a font from its highest to its lowest point, CSS by its em square. The ratio of
# Vazirmatn 33.003: (usWinAscent + usWinDescent) / unitsPerEm.
EM = (2200 + 1300) / 2048
TEXT, SUNG, MUTED = "&HFEEEF3&", "&H47E0FD&", "&HC89CA9&"  # style.css --text, --sung, --muted (BGR)
GONE = "&HFF&"
EASE = 0.6  # libass: below 1 starts fast and slows down
DIM, DIMMER, OFF = "&H50&", "&H80&", "&HC0&"  # how transparent: next line, others, unlit dots
LRM = "\u200e"  # invisible; the dots go from left to right
FADE_MS = 600  # a sung line leaving the screen (style.css .gone)

_RTL = re.compile(r"[֐-ࣿיִ-﷿ﹰ-ﻼ]")


@dataclass(frozen=True)
class ScreenOptions:
    """The Display settings the player uses."""

    lead_in: float
    clear_gap: float
    clear_after: float
    countdown: int  # 0: none
    countdown_min_gap: float
    scroll: float = 0.0  # seconds the lines take to their next place; 0: at once


@dataclass(frozen=True)
class Screen:
    """From `start` to `end` (lyric time, seconds): the line being sung (-1: before the first)
    and the number counted down to the next one (0: none)."""

    start: float
    end: float
    line: int
    count: int


class Timeline:
    """Times of every line, computed once for a song."""

    def __init__(self, lyrics: Lyrics, opts: ScreenOptions):
        self.opts = opts
        self.lines: list[Line] = lyrics.lines
        self.starts = [ln.start or 0.0 for ln in self.lines]
        self.ends = [ln.end if ln.end is not None else (ln.start or 0.0) for ln in self.lines]
        before = [0.0, *self.ends[:-1]]
        self.cues = {i for i, s in enumerate(self.starts)
                     if opts.countdown and s - before[i] >= opts.countdown_min_gap}
        self.show = [s if i in self.cues else min(s, max(s - opts.lead_in, before[i]))
                     for i, s in enumerate(self.starts)]
        self.clear = [self._clear(i) for i in range(len(self.lines))]

    def _clear(self, i: int) -> float:
        gap = self.opts.clear_gap
        last = i + 1 == len(self.lines)
        if gap and (last or self.starts[i + 1] - self.ends[i] >= gap):
            return self.ends[i] + self.opts.clear_after
        return math.inf

    def at(self, t: float) -> tuple[int, int]:
        """(line, count) on screen at lyric time t."""
        line = -1
        for i, show in enumerate(self.show):
            if show > t:
                break
            line = i
        nxt = next((i for i, s in enumerate(self.starts) if s > t), None)
        if nxt in self.cues:
            left = self.starts[nxt] - t
            if left <= self.opts.countdown and t >= (self.ends[nxt - 1] if nxt else 0.0):
                return line, math.ceil(left)
        return line, 0

    def screens(self, start: float, end: float) -> list[Screen]:
        """Every change of the screen between two lyric times."""
        cuts = {start, end, *self.show, *self.starts, *self.ends}
        cuts |= {self.starts[j] - n for j in self.cues for n in range(1, self.opts.countdown + 1)}
        times = sorted(t for t in cuts if start <= t <= end)
        out: list[Screen] = []
        for a, b in zip(times, times[1:], strict=False):
            line, count = self.at((a + b) / 2)
            if out and (out[-1].line, out[-1].count) == (line, count):
                out[-1] = Screen(out[-1].start, b, line, count)
            else:
                out.append(Screen(a, b, line, count))
        return out


# ASS ------------------------------------------------------------------------------------

_HEAD = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {WIDTH}
PlayResY: {HEIGHT}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: None

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, \
Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, \
Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Lyrics,Vazirmatn SemiBold,{{size}},&H00FEEEF3,&H00FEEEF3,&H50000000,&H90000000,\
0,0,0,0,100,100,0,0,1,2.5,2,5,77,77,0,-1
Style: Title,Vazirmatn SemiBold,{{title}},&H00FEEEF3,&H00FEEEF3,&H50000000,&H90000000,\
0,0,0,0,100,100,0,0,1,2,2,8,77,77,60,-1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

# libass fills a word from left to right, except in text turned by 180 degrees. Turning it
# around all three axes puts it back where it was, and the words fill from right to left.
_FILL_FROM_RIGHT = r"\frx180\fry180\frz180"


def ass(lyrics: Lyrics, opts: ScreenOptions, duration: float, offset: float = 0.0,
        title: str = "", artist: str = "", title_seconds: float = 0.0) -> str:
    """The subtitles of a whole video. offset: lyrics later (+) or earlier (-), in seconds."""
    line = Timeline(lyrics, opts)
    out = [_HEAD.format(size=_size(NEXT), title=_size(TITLE))]
    if title and title_seconds > 0:
        name = rf"{{\fad(400,600)}}{_safe(title)}"
        if artist:
            name += rf"\N{{\fs{_size(ARTIST)}\c{MUTED}}}{_safe(artist)}"
        out.append(_event(0.0, min(title_seconds, duration), "Title", name))
    before: list[Row] = []
    for s in line.screens(-offset, duration - offset):
        rows = _rows(line, s)
        out.append(_event(s.start + offset, s.end + offset, "Lyrics",
                          _screen(line, s, before, rows)))
        before = rows
    return "".join(out)


@dataclass(frozen=True)
class Row:
    """One line of a screen."""

    key: int | str  # the number of the lyrics line, or which part of the countdown
    text: str
    size: int  # CSS pixels
    color: str = TEXT
    bold: bool = False
    alpha: str = "&H00&"  # how transparent when the screen appears
    fade_at: float | None = None  # seconds into the screen when it leaves before a break
    sung: bool = False  # `text` has karaoke tags

    @property
    def at_end(self) -> str:
        return GONE if self.fade_at is not None else self.alpha


def _rows(tl: Timeline, s: Screen) -> list[Row]:
    """Previous, current (or the countdown), next, next but one."""
    def line(i: int, size: int, alpha: str, fade_at: float | None = None) -> Row:
        there = 0 <= i < len(tl.lines)
        return Row(i, _safe(tl.lines[i].text) if there else r"\h", size,  # empty: keeps its place
                   alpha=alpha if there else GONE, fade_at=fade_at)

    after = [line(s.line + 1, NEXT, DIM), line(s.line + 2, NEXT, DIMMER)]
    if s.count:
        dots = "".join(rf"{{\1a{'&H00&' if k < s.count else OFF}}}•"
                       for k in range(tl.opts.countdown))
        return [line(s.line, PAST, *_leaving(tl, s, s.line, DIMMER)),
                Row("count", str(s.count), COUNT, SUNG, bold=True),
                Row("dots", LRM + dots, DOTS, SUNG),
                Row("label", "GET READY", LABEL, MUTED), *after]
    rows = [line(s.line - 1, PAST, *_leaving(tl, s, s.line - 1, DIMMER))]
    if s.line < 0:
        return [*rows, line(-1, CURRENT, GONE), *after]
    alpha, fade_at = _leaving(tl, s, s.line, "&H00&")
    return [*rows, Row(s.line, _words(tl, s), CURRENT, SUNG, True, alpha, fade_at, sung=True),
            *after]


def _screen(tl: Timeline, s: Screen, before: list[Row], rows: list[Row]) -> str:
    """The text of one screen. Lines of the screen before it start at the place and size they
    had there: libass centers the lines anew for every picture, so growing and shrinking them
    moves all of them, like scrolling. Lines that come or go start or end with no height."""
    ms = round(min(tl.opts.scroll, s.end - s.start) * 1000) if before else 0
    old, new = {r.key: r for r in before}, {r.key: r for r in rows}
    if not ms or not old.keys() & new.keys():
        merged = [(r, r) for r in rows]
    else:
        merged = _merge(before, rows)

    def gap(n: int, screen: int) -> int:
        """The space under row n: only if the screen (0: old, 1: new) has it and one below."""
        return GAP if merged[n][screen] and any(m[screen] for m in merged[n + 1:]) else 0

    out = [_row(*merged[0], ms)]
    for n, (a, b) in enumerate(merged[1:]):
        out.append(rf"\N{{\k0{_glide(ms, gap(n, 0), gap(n, 1))}}}\h\N")
        out.append(_row(a, b, ms))
    shown = min(max(s.line, 0), len(tl.lines) - 1)
    right = bool(_RTL.search(tl.lines[shown].text))
    return (f"{{{_FILL_FROM_RIGHT}}}" if right else "") + "".join(out)


def _merge(before: list[Row], rows: list[Row]) -> list[tuple[Row | None, Row | None]]:
    """Both screens' rows in one order, as (old, new); None where a screen doesn't have it."""
    a, b = [r.key for r in before], [r.key for r in rows]
    out: list[tuple[Row | None, Row | None]] = []
    for _, i, i2, j, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if a[i:i2] == b[j:j2]:
            out += zip(before[i:i2], rows[j:j2], strict=True)
        else:
            out += [(r, None) for r in before[i:i2]] + [(None, r) for r in rows[j:j2]]
    return out


def _row(a: Row | None, b: Row | None, ms: int) -> str:
    r = b or a
    font = rf"\fnVazirmatn {'ExtraBold' if r.bold else 'SemiBold'}"
    size = _glide(ms, a.size if a else 0, b.size if b else 0)
    if b and b.key == "count" and (a is None or a is b or a.text != b.text):
        light = rf"\alpha{GONE}\t(0,150,\alpha&H00&)"  # each number appears softly
    else:
        light = _change(ms, r"\alpha", a.at_end if a else GONE, b.alpha if b else GONE)
    if b and b.fade_at is not None:
        at = round(b.fade_at * 1000)
        light += rf"\t({at},{at + FADE_MS},\alpha{GONE})"
    if b and b.sung:
        color = rf"\1c{SUNG}\2c{TEXT}"
        text = b.text
    else:
        color = _change(ms, r"\1c", a.color if a else r.color, r.color) + rf"\2c{r.color}"
        text = r.text if b else _plain(r.text)  # leaving: fades as a whole
    spacing = {"dots": r"\fsp14", "label": r"\fsp6"}.get(r.key, r"\fsp0")
    return rf"{{{font}{size}{color}{light}{spacing}}}{text}"


def _glide(ms: int, a: int, b: int) -> str:
    """Font size from a to b. libass takes 0 for the style's own size, so 1 is the smallest."""
    return _change(ms, r"\fs", *(str(max(1, _size(x))) for x in (a, b)))


def _change(ms: int, tag: str, a: str, b: str) -> str:
    return f"{tag}{b}" if a == b or not ms else rf"{tag}{a}\t(0,{ms},{EASE},{tag}{b})"


def _plain(text: str) -> str:
    return re.sub(r"\{[^}]*\}", "", text)


def _words(tl: Timeline, s: Screen) -> str:
    """The current line with each word's time, which it fills in."""
    out = []
    at = s.start  # how far the karaoke clock has run
    for w in tl.lines[s.line].words:
        start = max(w.start if w.start is not None else at, at)
        end = max(w.end if w.end is not None else start, start)
        since = [_cs(t - s.start) for t in (at, start, end)]
        wait, fill = since[1] - since[0], since[2] - since[1]
        out.append(rf"{{{rf'\k{wait}' if wait else ''}\kf{fill}}}{_safe(w.text)} ")
        at = end
    return "".join(out).rstrip()


def _leaving(tl: Timeline, s: Screen, i: int, alpha: str) -> tuple[str, float | None]:
    """How a sung line looks, as (alpha, fade_at): there, fading out before a break, or gone.
    The line before the current one leaves with it, and doesn't come back after a break."""
    if i < 0:
        return GONE, None
    clear = tl.clear[s.line]
    if s.start >= clear or (i < s.line and tl.clear[i] < math.inf):
        return GONE, None
    return alpha, clear - s.start if clear < s.end else None


def _size(css_px: float) -> int:
    return round(css_px * EM)


def _cs(seconds: float) -> int:
    return round(seconds * 100)


def _safe(text: str) -> str:
    """Text that ASS shows as it is: no tags ({}), no escapes (a backslash)."""
    return re.sub(r"\s+", " ", text).replace("\\", "⧵").replace("{", "(").replace("}", ")")


def _event(start: float, end: float, style: str, text: str) -> str:
    return f"Dialogue: 0,{_time(start)},{_time(end)},{style},,0,0,0,,{text}\n"


def _time(seconds: float) -> str:
    cs = max(0, _cs(seconds))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"
