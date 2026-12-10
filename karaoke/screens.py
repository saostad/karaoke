"""What the player shows at each moment of a song, written as subtitles for a video.

The rules are the player's (app.js: breakCues, countdownAt, lineShowTimes, lineClearTimes and
renderLines), so an exported video shows the same lines, countdowns and breaks at the same
times; tests compare the two. Every screen is one ASS subtitle event holding all its lines, so
libass (in ffmpeg) wraps and centers them like the browser does.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .lyrics import Line, Lyrics

WIDTH, HEIGHT = 1920, 1080  # the subtitles' own units; libass scales them to the video

# The player's full-screen sizes (style.css), in pixels of a 1920x1080 screen.
CURRENT, NEXT, PAST, GAP = 108, 65, 50, 24
COUNT, DOTS, LABEL, TITLE, ARTIST = 128, 60, 30, 46, 34
# ASS measures a font from its highest to its lowest point, CSS by its em square. The ratio of
# Vazirmatn 33.003: (usWinAscent + usWinDescent) / unitsPerEm.
EM = (2200 + 1300) / 2048
TEXT, SUNG, MUTED = "&HFEEEF3&", "&H47E0FD&", "&HC89CA9&"  # style.css --text, --sung, --muted (BGR)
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
_PLACEHOLDER = r"\h"  # an empty line that keeps its height, so the others don't move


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
    for s in line.screens(-offset, duration - offset):
        out.append(_event(s.start + offset, s.end + offset, "Lyrics", _screen(line, s)))
    return "".join(out)


def _screen(tl: Timeline, s: Screen) -> str:
    """The text of one screen: previous, current (or the countdown), next, next but one."""
    current = s.line if not s.count else None
    sung = s.line - 1 if not s.count else s.line
    rows = [_line(tl, sung, PAST, _leaving(tl, s, sung, DIMMER))]
    if s.count:
        n = tl.opts.countdown
        dots = "".join(rf"{{\alpha{'&H00&' if k < s.count else OFF}}}•" for k in range(n))
        rows += [rf"{{{_font(COUNT, bold=True)}{_color(SUNG)}\alpha&HFF&\t(0,150,\alpha&H00&)}}"
                 f"{s.count}",
                 rf"{{{_font(DOTS)}{_color(SUNG)}\fsp14}}" + LRM + dots + r"{\fsp0}",
                 rf"{{{_font(LABEL)}{_color(MUTED)}\alpha&H00&\fsp6}}GET READY{{\fsp0}}"]
    elif current is not None and current >= 0:
        rows.append(_sung_words(tl, s, _leaving(tl, s, current, "&H00&")))
    else:
        rows.append(_line(tl, -1, CURRENT, ""))
    rows += [_line(tl, s.line + 1, NEXT, rf"\alpha{DIM}"),
             _line(tl, s.line + 2, NEXT, rf"\alpha{DIMMER}")]
    gap = rf"\N{{\k0\fs{GAP}}}\h\N"  # \k0 ends the karaoke of the line above
    shown = s.line if s.line >= 0 else 0
    right = bool(_RTL.search(tl.lines[shown].text))
    return (f"{{{_FILL_FROM_RIGHT}}}" if right else "") + gap.join(rows)


def _line(tl: Timeline, i: int, size: int, look: str) -> str:
    text = _safe(tl.lines[i].text) if 0 <= i < len(tl.lines) else _PLACEHOLDER
    return rf"{{{_font(size)}{_color(TEXT)}{look}}}{text}"


def _sung_words(tl: Timeline, s: Screen, look: str) -> str:
    out = [rf"{{{_font(CURRENT, bold=True)}\1c{SUNG}\2c{TEXT}{look}}}"]
    at = s.start  # how far the karaoke clock has run
    words = tl.lines[s.line].words
    for w in words:
        start = max(w.start if w.start is not None else at, at)
        end = max(w.end if w.end is not None else start, start)
        since = [_cs(t - s.start) for t in (at, start, end)]
        wait, fill = since[1] - since[0], since[2] - since[1]
        out.append(rf"{{{rf'\k{wait}' if wait else ''}\kf{fill}}}{_safe(w.text)} ")
        at = end
    return "".join(out).rstrip()


def _leaving(tl: Timeline, s: Screen, i: int, alpha: str) -> str:
    """How a sung line looks: there, fading out before a break, or gone. The line before the
    current one leaves with it, and doesn't come back after a break."""
    if i < 0:
        return ""
    clear = tl.clear[s.line]
    if s.start >= clear or (i < s.line and tl.clear[i] < math.inf):
        return r"\alpha&HFF&"
    if clear < s.end:
        ms = round((clear - s.start) * 1000)
        return rf"\alpha{alpha}\t({ms},{ms + FADE_MS},\alpha&HFF&)"
    return rf"\alpha{alpha}"


def _font(size: int, bold: bool = False) -> str:
    return rf"\fnVazirmatn {'ExtraBold' if bold else 'SemiBold'}\fs{_size(size)}"


def _size(css_px: float) -> int:
    return round(css_px * EM)


def _color(color: str) -> str:
    return rf"\1c{color}\2c{color}"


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
