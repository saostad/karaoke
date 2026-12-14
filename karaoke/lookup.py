"""Find a song's real lyrics online, for correct.py to fix misheard words with.

Sources, in this order until one clearly matches what the speech model heard:

1. The description of the song's own YouTube video; some artists put the lyrics there.
2. LRCLIB (https://lrclib.net), a free, open lyrics database with an official API.
3. Lyrics websites (websites.py), searched for the title and singer, and then for a few of the
   lines that were heard.

LRCLIB lists Persian songs under Latin titles with no fixed spelling ("Do Panjereh", "Dou
Panjereh"), and finds only exact words. So every piece of the song's title is tried, and then
the titles YouTube's search finds for it: it understands Persian titles and other spellings,
and other uploads of the song are titled differently. The websites need the Persian title; the
words most uploads of the song agree on are used.

A title is never trusted: each text found is compared with what was heard (correct.match), and
only a clear match is used. Sent out: the song's title and artist as search words, and a few
short pieces of the transcription if the setting allows it. The audio stays on this computer.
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
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from .correct import Match, MatchOptions, letters_of, match
from .download import LinkError, LinkInfo
from .lyrics import Lyrics, from_plain_text
from .websites import (
    SITES,
    USER_AGENT,
    NotThere,
    Site,
    SiteFailed,
    Web,
    alike,
    cut_out,
    same_script,
    slug,
)

log = logging.getLogger(__name__)

LRCLIB = "https://lrclib.net"
PAUSE_S = 0.3  # between requests, as LRCLIB's documentation asks (200-500 ms)
MIN_LETTERS = 60  # shorter texts ("Instrumental", a hashtag list) are not a song's lyrics


class LookupFailed(Exception):
    """The lyrics site could not be reached or answered with an error."""


@dataclass
class Reference:
    """Lyrics to check the heard words against, and where they came from."""

    text: str
    provider: str  # lrclib | web | video | human | agent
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
    sites: list[str] = field(default_factory=list)  # lyrics websites that were searched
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


def agreed_words(titles: list[str], persian: bool) -> str:
    """The words of one alphabet that uploads of a song agree on: its title and singer. Every
    upload adds its own ("live", "cover by ..."), which the others don't have."""
    pieces = [title_parts(t)[persian] for t in titles]
    # Persian typed on an Arabic keyboard (ي for ی): written in Persian letters. Not an Arabic
    # title, which has none of the letters only Persian writes.
    if persian and _PERSIAN_ONLY.search(" ".join(" ".join(p) for p in pieces)):
        pieces = [[w.translate(_LETTER_FORMS) for w in p] for p in pieces]
    words = [list(dict.fromkeys(" ".join(p).split())) for p in pieces]
    words = [w for w in words if w]
    if not words:
        return ""
    votes = Counter(w.lower() for ws in words for w in ws)
    need = min(2, len(words))
    kept = [[w for w in ws if votes[w.lower()] >= need] for ws in words]
    return " ".join(max(kept, key=len)) or " ".join(words[0])


_LETTER_FORMS = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک"})  # Arabic keyboards
_PERSIAN_ONLY = re.compile(r"[پچژگکی]")


def heard_lines(heard: Lyrics, count: int, size: int) -> list[str]:
    """Pieces of what was heard to search for, from different parts of the song. Long words are
    rarer, so they say more about which song it is."""
    words = [w.text for ln in heard.lines for w in ln.words if letters_of(w.text)]
    if count < 1 or len(words) < size:
        return []
    out = []
    step = len(words) / count
    for k in range(count):
        first, last = int(k * step), int((k + 1) * step)
        starts = range(first, max(first, min(last, len(words)) - size) + 1)
        fits = [s for s in starts if s + size <= len(words)]
        if fits:
            at = max(fits, key=lambda s: len({letters_of(w) for w in words[s:s + size]}) * 10 +
                     sum(len(letters_of(w)) for w in words[s:s + size]))
            out.append(" ".join(words[at:at + size]))
    return list(dict.fromkeys(out))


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
    sites: tuple[str, ...]  # names in websites.SITES
    max_pages: int  # on the websites, per song
    pages_per_search: int
    min_alike: float  # a page's address with the title and singer, 0..1
    heard_lines: int  # pieces of the transcription to search for
    heard_words: int  # words in each
    pause: float  # seconds between requests to the same website


@dataclass
class Song:
    title: str
    artist: str | None = None
    duration: float = 0.0  # seconds, 0 = unknown
    description: str = ""  # of its YouTube video


def find(heard: Lyrics, song: Song, opts: LookupOptions,
         search_youtube: Callable[[str, int], list[LinkInfo]],
         lrclib: Lrclib | None = None, web: Web | None = None) -> tuple[Found | None, Search]:
    """The best matching lyrics (None: nothing matched) and what was tried."""
    hunt = _Hunt(heard, song, opts, search_youtube)
    if song.description:
        hunt.compare(Reference(song.description, "video", song.title, song.artist or ""))
    if not hunt.good():
        hunt.ask_lrclib(lrclib or Lrclib(opts.timeout))
    if not hunt.good() and opts.sites and opts.max_pages:
        hunt.ask_websites(web or Web(opts.timeout, opts.pause))
    return hunt.best, hunt.done


class _Hunt:
    """One song's search: what was tried and the best lyrics so far."""

    def __init__(self, heard: Lyrics, song: Song, opts: LookupOptions, search_youtube):
        self.heard, self.song, self.opts = heard, song, opts
        self.done = Search()
        self.best: Found | None = None
        self._search_youtube = search_youtube
        self._videos: list[LinkInfo] | None = None
        self._seen: set[str] = set()

    def good(self) -> bool:
        return self.best is not None and self.best.match.score >= self.opts.good_match

    def compare(self, ref: Reference, cut: bool = False) -> None:
        """Keep `ref` if it matches best so far. `cut`: it is a whole page, not only lyrics."""
        lyrics = ref.lyrics()
        letters = "".join(letters_of(w.text) for ln in lyrics.lines for w in ln.words)
        if len(letters) < MIN_LETTERS or letters in self._seen:
            return
        self._seen.add(letters)
        m = match(self.heard, lyrics, self.opts.match)
        self.done.compared += 1
        if cut and m.score >= self.opts.min_match:
            ref.text = cut_out(ref.text, m)
            m = match(self.heard, ref.lyrics(), self.opts.match)
        self.done.best_score = max(self.done.best_score, m.score)
        if m.score >= self.opts.min_match and (
                self.best is None or m.score > self.best.match.score):
            self.best = Found(ref, m)

    # LRCLIB

    def ask_lrclib(self, lrclib: Lrclib) -> None:
        for query in self._lrclib_queries():
            if len(self.done.queries) >= self.opts.max_searches:
                break
            self.done.queries.append(query)
            try:
                records = lrclib.search(query)
            except LookupFailed as exc:
                log.error("lyrics search failed", exc_info=True, extra={"query": query})
                self.done.problems.append(str(exc))
                break  # the next search would most likely fail the same way
            for rec in records:
                self.compare(Reference(
                    rec.get("plainLyrics") or "", "lrclib", rec.get("trackName") or "",
                    rec.get("artistName") or "", f"{LRCLIB}/api/get/{rec.get('id')}"))
            if self.good():
                break

    def _lrclib_queries(self) -> Iterator[str]:
        tried: set[str] = set()

        def new(words: list[str]) -> Iterator[str]:
            for q in words:
                if q.lower() not in tried:
                    tried.add(q.lower())
                    yield q

        latin, persian = queries(self.song.title, self.song.artist)
        yield from new(latin)
        for v in self.videos():
            if not self._same_length(v):
                continue
            more_latin, more_persian = queries(v.title, None)
            yield from new([q for q in more_latin if q.lower() != (v.artist or "").lower()])
            persian += more_persian
        yield from new(persian)  # last: few songs are listed under a Persian title

    # YouTube

    def videos(self) -> list[LinkInfo]:
        """What YouTube finds for the song's title (asked once)."""
        if self._videos is None:
            self._videos = []
            if self.opts.youtube_results:
                try:
                    self._videos = self._search_youtube(
                        " ".join(filter(None, (self.song.artist, self.song.title))),
                        self.opts.youtube_results)
                except LinkError as exc:
                    log.error("YouTube search for other spellings of the title failed",
                              exc_info=True, extra={"error": str(exc)})
                    self.done.problems.append(
                        "YouTube could not be searched for other spellings of the title")
        return self._videos

    def _same_length(self, v: LinkInfo) -> bool:
        length = self.song.duration
        return not length or not v.duration or \
            abs(v.duration - length) <= self.opts.youtube_length * length

    # Websites

    def names(self) -> tuple[str, str]:
        """Title and singer as search words: (Persian, Latin); "" when not known."""
        title, who = self.song.title, self.song.artist or ""
        latin, persian = title_parts(title)
        same = self._same_song()
        own = " ".join(dict.fromkeys(" ".join([*title_parts(who)[0], *latin]).split()))
        return (" ".join(persian) if len(persian) > 1 else agreed_words([title, *same], True),
                own if latin else agreed_words(same, False))

    def _same_song(self) -> list[str]:
        """Titles of uploads of this song, live and covers too; not the singer's other songs."""
        def names(text: str) -> set[str]:
            return {p.lower() for part in title_parts(text) for p in part}

        ours = names(self.song.title) - names(self.song.artist or "")
        return [v.title for v in self.videos() if ours & names(v.title)]

    def ask_websites(self, web: Web) -> None:
        sites = [SITES[name] for name in self.opts.sites]
        persian, latin = self.names()
        pages = 0
        opened: set[str] = set()

        def failed(site: Site, exc: SiteFailed) -> None:
            log.error("lyrics website failed; going on without it", exc_info=True,
                      extra={"fallback": True, "site": site.name})
            self.done.problems.append(str(exc))
            sites.remove(site)

        def read(site: Site, urls: list[str]) -> None:
            nonlocal pages
            for url in urls:
                if url in opened or pages >= self.opts.max_pages or self.good():
                    continue
                opened.add(url)
                pages += 1
                try:
                    text = web.page(site, url)
                except NotThere:
                    continue
                self.compare(Reference(same_script(text, self.heard), "web", "", "", url),
                             cut=True)

        def by_name(urls: list[str]) -> list[str]:
            """Most like the title first; no menus, and few of the singer's other songs."""
            like = {u: max(alike(u, n) for n in (persian, latin) if n) for u in urls}
            return sorted((u for u in urls if like[u] >= self.opts.min_alike),
                          key=lambda u: -like[u])

        def ask(words: str, which: Callable[[Site], Any], pick=by_name) -> None:
            for site in [s for s in sites if which(s)]:
                if self.good() or pages >= self.opts.max_pages:
                    return
                self._note(site, words)
                try:
                    read(site, pick(web.search(site, words))[:self.opts.pages_per_search])
                except NotThere:
                    log.error("lyrics website can't be searched; going on without it",
                              extra={"fallback": True, "site": site.name})
                    self.done.problems.append(f"{site.name} can't be searched by apps any more")
                    sites.remove(site)
                except SiteFailed as exc:
                    failed(site, exc)

        for words in filter(None, dict.fromkeys((persian, latin))):
            ask(words, lambda s: s.search)
        for site in [s for s in sites if s.guess]:
            if self.good():
                return
            try:
                urls = self._guesses(site)
                if urls:
                    self._note(site)
                read(site, urls)
            except SiteFailed as exc:
                failed(site, exc)
        for words in heard_lines(self.heard, self.opts.heard_lines, self.opts.heard_words):
            ask(words, lambda s: s.finds_lines, pick=list)  # whatever they are called

    def _note(self, site: Site, words: str = "") -> None:
        if site.name not in self.done.sites:
            self.done.sites.append(site.name)
        if words and words not in self.done.queries:
            self.done.queries.append(words)

    def _guesses(self, site: Site) -> list[str]:
        """Likely addresses, also with the spellings of the title that other uploads use."""
        who = slug(" ".join(title_parts(self.song.artist or "")[0]))
        names = [p for t in (self.song.title, *self._same_song()) for p in title_parts(t)[0]]
        titles = [t for t in dict.fromkeys(map(slug, names)) if t and t != who]
        return [g.format(artist=who, title=t) for t in titles[:self.opts.pages_per_search] if who
                for g in site.guess]
