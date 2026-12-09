"""Find a song's real lyrics online, for correct.py to fix misheard words with.

Sources, in this order until one clearly matches what the speech model heard:

1. The description of the song's own YouTube video; some artists put the lyrics there.
2. LRCLIB (https://lrclib.net), a free, open lyrics database with an official API.

LRCLIB lists Persian songs under Latin titles with no fixed spelling ("Do Panjereh", "Dou
Panjereh"), and finds only exact words. So every piece of the song's title is tried, and then
the titles YouTube's search finds for it: it understands Persian titles and other spellings,
and other uploads of the song are titled differently.

A title is never trusted: each text found is compared with what was heard (correct.match), and
only a clear match is used. Sent out: the song's title and artist, as search words. The audio
and the transcription stay on this computer.
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from .correct import Match, MatchOptions, letters_of, match
from .download import LinkError, LinkInfo
from .lyrics import Lyrics, from_plain_text

log = logging.getLogger(__name__)

LRCLIB = "https://lrclib.net"
USER_AGENT = "Karaoke/0.1 (home karaoke app)"  # LRCLIB asks apps to say who they are
PAUSE_S = 0.3  # between requests, as LRCLIB's documentation asks (200-500 ms)
MIN_LETTERS = 60  # shorter texts ("Instrumental", a hashtag list) are not a song's lyrics


class LookupFailed(Exception):
    """The lyrics site could not be reached or answered with an error."""


@dataclass
class Reference:
    """Lyrics to check the heard words against, and where they came from."""

    text: str
    provider: str  # lrclib | video | human | agent
    title: str = ""
    artist: str = ""
    url: str = ""
    model: str | None = None  # the AI model, when an agent supplied them

    def lyrics(self) -> Lyrics:
        return from_plain_text(self.text)


@dataclass
class Found:
    reference: Reference
    match: Match


@dataclass
class Search:
    """What was tried, for the song's details and the log."""

    queries: list[str] = field(default_factory=list)
    compared: int = 0
    best_score: float = 0.0
    problems: list[str] = field(default_factory=list)  # safe to show to the user


# Search words ---------------------------------------------------------------------------

_NOISE = re.compile(
    r"\b(official|music|video|audio|lyrics?|lyric|clip|visuali[sz]er|hd|hq|4k|full|original|"
    r"version|remaster(ed)?|karaoke|feat|ft|with|mp3|new|persian|iranian|subtitles?|english|"
    r"translation|songs?)\b|موزیک|ویدیو|ویدئو|رسمی|کلیپ|آهنگ|ترانه|متن|کیفیت|اجرای|زنده",
    re.I)
_BRACKETS = re.compile(r"[(\[{][^)\]}]*[)\]}]")
_SEPARATORS = re.compile(r"\s[-–—ـ:]\s|[-–—]\s|\s[-–—]|[|/•«»\"“”()\[\]{}~,،]|\s{3,}")
_PERSIAN = re.compile(r"[؀-ۿ‌]+(?:\s+[؀-ۿ‌]+)*")


def _tidy(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s'‌]|_", " ", _NOISE.sub(" ", text))).strip()


def title_parts(title: str) -> tuple[list[str], list[str]]:
    """The pieces of a video title that could be a song or singer name: (Latin, Persian)."""
    latin: list[str] = []
    persian: list[str] = []
    for piece in _SEPARATORS.split(title):
        persian.extend(_tidy(p) for p in _PERSIAN.findall(piece))
        latin.append(_tidy(_PERSIAN.sub(" ", piece)))
    ok = lambda p: len(p) > 2 and not p.isdigit()  # noqa: E731
    return (list(dict.fromkeys(filter(ok, latin))), list(dict.fromkeys(filter(ok, persian))))


def queries(title: str, artist: str | None) -> tuple[list[str], list[str]]:
    """Searches for LRCLIB, which needs every word to match: (Latin, Persian)."""
    latin, persian = title_parts(title)
    who = _tidy(_PERSIAN.sub(" ", artist or ""))
    names = [p for p in latin if p.lower() != who.lower()]
    both = [f"{who} {p}" for p in names] if who else []
    return [*both, *names], persian


# LRCLIB ---------------------------------------------------------------------------------


class Lrclib:
    def __init__(self, timeout: float, opener: Callable[..., Any] = urllib.request.urlopen,
                 sleep: Callable[[float], None] = time.sleep):
        self.timeout = timeout
        self._open, self._sleep = opener, sleep
        self._used = False

    def search(self, query: str) -> list[dict[str, Any]]:
        """Records matching the words in `query`. LookupFailed when LRCLIB can't answer."""
        url = f"{LRCLIB}/api/search?" + urllib.parse.urlencode({"q": query})
        if self._used:
            self._sleep(PAUSE_S)
        self._used = True
        for attempt in (1, 2):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with self._open(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read())
                if not isinstance(data, list):
                    raise ValueError("not a list")
                return data
            except urllib.error.HTTPError as exc:
                wait = _retry_after(exc)
                if attempt == 1 and exc.code in (429, 503) and wait <= self.timeout:
                    log.warning("LRCLIB is busy; trying once more",
                                extra={"fallback": True, "status": exc.code, "wait_s": wait})
                    self._sleep(wait * (1 + 0.3 * random.random()))
                    continue
                raise LookupFailed(f"LRCLIB answered with an error ({exc.code})") from exc
            except (OSError, ValueError) as exc:  # no network, timeout, not JSON
                raise LookupFailed("LRCLIB could not be reached") from exc
        raise AssertionError("unreachable")


def _retry_after(exc: urllib.error.HTTPError) -> float:
    try:
        return max(1.0, float(exc.headers.get("Retry-After") or 1))
    except ValueError:  # an HTTP date; don't guess
        return float("inf")


# Finding --------------------------------------------------------------------------------


@dataclass(frozen=True)
class LookupOptions:
    min_match: float
    good_match: float
    max_searches: int
    youtube_results: int
    youtube_length: float  # only videos this much longer or shorter than the song (0.15 = 15%)
    timeout: float
    match: MatchOptions


@dataclass
class Song:
    title: str
    artist: str | None = None
    duration: float = 0.0  # seconds, 0 = unknown
    description: str = ""  # of its YouTube video


def find(heard: Lyrics, song: Song, opts: LookupOptions,
         search_youtube: Callable[[str, int], list[LinkInfo]],
         lrclib: Lrclib | None = None) -> tuple[Found | None, Search]:
    """The best matching lyrics (None: nothing matched) and what was tried."""
    lrclib = lrclib or Lrclib(opts.timeout)
    done = Search()
    best: Found | None = None
    seen: set[str] = set()

    def compare(ref: Reference) -> None:
        nonlocal best
        lyrics = ref.lyrics()
        letters = "".join(letters_of(w.text) for ln in lyrics.lines for w in ln.words)
        if len(letters) < MIN_LETTERS or letters in seen:
            return
        seen.add(letters)
        m = match(heard, lyrics, opts.match)
        done.compared += 1
        done.best_score = max(done.best_score, m.score)
        if m.score >= opts.min_match and (best is None or m.score > best.match.score):
            best = Found(ref, m)

    def good() -> bool:
        return best is not None and best.match.score >= opts.good_match

    if song.description:
        compare(Reference(song.description, "video", song.title, song.artist or ""))
    if good():
        return best, done
    for query in _all_queries(song, opts, search_youtube, done):
        if len(done.queries) >= opts.max_searches:
            break
        done.queries.append(query)
        try:
            records = lrclib.search(query)
        except LookupFailed as exc:
            log.error("lyrics search failed", exc_info=True, extra={"query": query})
            done.problems.append(str(exc))
            break  # the next search would most likely fail the same way
        for rec in records:
            compare(Reference(rec.get("plainLyrics") or "", "lrclib", rec.get("trackName") or "",
                              rec.get("artistName") or "", f"{LRCLIB}/api/get/{rec.get('id')}"))
        if good():
            break
    return best, done


def _all_queries(song: Song, opts: LookupOptions, search_youtube, done: Search
                 ) -> Iterator[str]:
    tried: set[str] = set()

    def new(words: list[str]) -> Iterator[str]:
        for q in words:
            if q.lower() not in tried:
                tried.add(q.lower())
                yield q

    latin, persian = queries(song.title, song.artist)
    yield from new(latin)
    for v in _videos(song, opts, search_youtube, done):
        more_latin, more_persian = queries(v.title, None)
        yield from new([q for q in more_latin if q.lower() != (v.artist or "").lower()])
        persian += more_persian
    yield from new(persian)  # last: few songs are listed under a Persian title


def _videos(song: Song, opts: LookupOptions, search_youtube, done: Search) -> list[LinkInfo]:
    """Other uploads of the song: what YouTube finds for its title, of about its length."""
    if not opts.youtube_results:
        return []
    try:
        videos = search_youtube(" ".join(filter(None, (song.artist, song.title))),
                                opts.youtube_results)
    except LinkError as exc:
        log.error("YouTube search for other spellings of the title failed", exc_info=True,
                  extra={"error": str(exc)})
        done.problems.append("YouTube could not be searched for other spellings of the title")
        return []
    if not song.duration:
        return videos
    return [v for v in videos if not v.duration or
            abs(v.duration - song.duration) <= opts.youtube_length * song.duration]
