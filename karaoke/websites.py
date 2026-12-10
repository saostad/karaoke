"""Read lyrics websites: search them, open the pages they find, and cut the lyrics out.

Each site is asked the way a person would ask it: its own search, then the first few pages it
lists. Where a site's search is not open to programs, the song's address is guessed instead
from the singer and title. No site needs its own reader: correct.match finds the sung words
anywhere in a page's text, and `cut_out` keeps only that part of it.

The app says who it is, follows each site's robots.txt, waits between requests, and stops asking
a site that refuses or fails. It never tries to get around a refusal.
"""

from __future__ import annotations

import html
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from html.parser import HTMLParser
from typing import Any

from .correct import Match, letters_of
from .lyrics import Lyrics

log = logging.getLogger(__name__)

USER_AGENT = "Karaoke/0.1 (home karaoke app)"
ROBOT_NAME = "Karaoke"
MAX_BYTES = 4_000_000  # of one page; the lyrics sites' pages are 20-300 kB
MAX_LETTERS = 20_000  # of a page's text to compare; a long song has 2,000


class SiteFailed(Exception):
    """The site could not be reached or refused. The text is safe to show to the user."""


class NotThere(Exception):
    """The page does not exist (or the site doesn't want programs to open it)."""


@dataclass(frozen=True)
class Site:
    name: str
    search: str = ""  # address with {q}; "" = its search is not open to programs
    song: str = ""  # pattern of the addresses of song pages in the answer
    guess: tuple[str, ...] = ()  # addresses with {artist} and {title}, as in a web address
    finds_lines: bool = False  # its search also looks inside the lyrics
    languages: tuple[str, ...] = ("fa",)  # of its songs; () = all


_NAME = r"[^\"'\\?#\s<>/]+"

SITES = {s.name: s for s in (
    Site("iranian.fi", "https://iranian.fi/search?q={q}", rf"/song/{_NAME}", finds_lines=True),
    Site("matnmusic.com", "https://matnmusic.com/?s={q}", rf"https://matnmusic\.com/{_NAME}/"),
    Site("biamusic.ir", "https://biamusic.ir/?s={q}", rf"https://biamusic\.ir/music/{_NAME}/"),
    Site("rozmusic.com", "https://rozmusic.com/?s={q}", rf"https://rozmusic\.com/{_NAME}\.html"),
    Site("ganja2music.com", "https://www.ganja2music.com/?s={q}",
         rf"https://www\.ganja2music\.com/\d+/{_NAME}/"),
    Site("genius.com", guess=("https://genius.com/{artist}-{title}-lyrics",), languages=()),
    Site("lyricstranslate.com", guess=(
        "https://lyricstranslate.com/en/{artist}-{title}-lyrics.html",
        "https://lyricstranslate.com/en/{artist}-{title}-lyrics"), languages=()),
    Site("navahang.com", guess=("https://www.navahang.com/mp3/{artist}-{title}/",)),
)}


def sites_for(names: str, language: str | None) -> tuple[str, ...]:
    """Of these sites (the setting), those that have songs in a language."""
    wanted = [n for n in names.split(", ") if n]
    return tuple(n for n in wanted if not language or not SITES[n].languages
                 or language in SITES[n].languages)


def site_of(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.removeprefix("www.")


def slug(name: str) -> str:
    return re.sub(r"[\W_]+", "-", name.lower().replace("'", "").replace("\u200c", "-")).strip("-")


_EXTRAS = re.compile(r"-(lyrics|download|html)$|^(دانلود-)?(متن-)?(آهنگ-)?")


def alike(url: str, name: str) -> float:
    """How much a page's address looks like a song's name, 0..1."""
    last = urllib.parse.unquote(url).rstrip("/").rsplit("/", 1)[-1]
    return SequenceMatcher(None, _EXTRAS.sub("", slug(last)), slug(name), autojunk=False).ratio()


class Robots:
    """A site's robots.txt, read as RFC 9309 says: the rules for this app by name, or else for
    everyone; the longest rule that fits decides, and "allow" wins a tie. Python's own reader
    does this only since late 2026: older ones ignore wildcards and take the first rule."""

    def __init__(self, text: str):
        groups: dict[str, list[tuple[str, bool]]] = {}
        names: list[str] = []
        in_rules = False
        for raw in text.lstrip("\ufeff").splitlines():
            key, _, value = raw.partition("#")[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if in_rules:
                    names, in_rules = [], False
                names.append(value.lower())
                groups.setdefault(value.lower(), [])
            elif key in ("allow", "disallow"):
                in_rules = True
                if value:
                    for name in names:
                        groups[name].append((value, key == "allow"))
        self.rules = groups.get(ROBOT_NAME.lower(), groups.get("*", []))

    def allows(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        path = _same_form(f"{parts.path or '/'}{f'?{parts.query}' if parts.query else ''}")
        best = (-1, True)
        for rule, allow in self.rules:
            end = rule.endswith("$")
            pattern = ".*".join(map(re.escape, _same_form(rule.removesuffix("$")).split("*")))
            if re.match(pattern + ("$" if end else ""), path):
                best = max(best, (len(rule), allow))
        return best[1]


def _same_form(path: str) -> str:
    """Percent-encoding is optional in robots.txt; write both sides the same way."""
    return urllib.parse.quote(urllib.parse.unquote(path), safe="/?&=*$:@!',;+()~")


class Web:
    """Opens pages of the lyrics sites, for one song."""

    def __init__(self, timeout: float, pause: float,
                 opener: Callable[..., Any] = urllib.request.urlopen,
                 sleep: Callable[[float], None] = time.sleep):
        self.timeout, self.pause = timeout, pause
        self._open, self._sleep = opener, sleep
        self._rules: dict[str, Robots] = {}
        self._asked: set[str] = set()  # hosts

    def search(self, site: Site, words: str) -> list[str]:
        """Addresses of the song pages the site finds, in its order."""
        url = site.search.format(q=urllib.parse.quote(words))
        text = self._get(site, url)
        found = (urllib.parse.urljoin(url, html.unescape(m)) for m in re.findall(site.song, text))
        return list(dict.fromkeys(urllib.parse.quote(u, safe="/:%?&=~+,;@!$'()*") for u in found))

    def page(self, site: Site, url: str) -> str:
        """The text of a page, one line per line on screen."""
        return page_text(self._get(site, url))

    def _get(self, site: Site, url: str) -> str:
        if not self._allowed(site, url):
            raise NotThere(url)
        return self._fetch(site, url)

    def _allowed(self, site: Site, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        host = parts.netloc
        if host not in self._rules:
            try:
                text = self._fetch(site, f"{parts.scheme}://{host}/robots.txt")
            except NotThere:  # no rules: everything is allowed
                text = ""
            self._rules[host] = Robots(text)
        ok = self._rules[host].allows(url)
        if not ok:
            log.warning("the site's robots.txt doesn't allow this page; leaving it out",
                        extra={"fallback": True, "site": site.name, "url": url})
        return ok

    def _fetch(self, site: Site, url: str) -> str:
        host = urllib.parse.urlsplit(url).netloc
        if host in self._asked:
            self._sleep(self.pause)
        self._asked.add(host)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept-Language": "fa,en;q=0.8"})
        try:
            with self._open(req, timeout=self.timeout) as resp:
                if resp.status != 200:  # 202: "prove you are a person"
                    raise SiteFailed(f"{site.name} refused the search ({resp.status})")
                data = resp.read(MAX_BYTES)
                charset = resp.headers.get_content_charset() or "utf-8"
            return data.decode(charset, "replace")
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                raise NotThere(url) from exc
            what = "refused the search" if exc.code in (401, 403, 429) else \
                "answered with an error"
            raise SiteFailed(f"{site.name} {what} ({exc.code})") from exc
        except (OSError, ValueError, LookupError) as exc:  # no network, timeout, odd charset
            raise SiteFailed(f"{site.name} could not be reached") from exc


# A page's text --------------------------------------------------------------------------

_HIDDEN = {"script", "style", "noscript", "svg", "head", "template", "select", "textarea"}
_INLINE = {"a", "abbr", "b", "bdi", "bdo", "cite", "em", "font", "i", "mark", "q", "s", "small",
           "span", "strong", "sub", "sup", "u", "wbr", "img"}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "body":  # ends a <head> that was never closed
            self.hidden.clear()
        if tag in _HIDDEN:
            self.hidden.append(tag)
        elif tag not in _INLINE:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if tag not in _HIDDEN and tag not in _INLINE:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.hidden:
            del self.hidden[self.hidden.index(tag):]
        elif tag not in _INLINE:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            # Some sites write lyrics with line breaks in the text and show them with CSS. Those
            # at its ends only lay out the page's code.
            ends = re.fullmatch(r"(\s*)(.*?)(\s*)", data, re.S)
            self.parts.append(f"{' ' if ends[1] else ''}{ends[2]}{' ' if ends[3] else ''}")


def page_text(page: str) -> str:
    parser = _Text()
    parser.feed(page)
    parser.close()
    lines = (re.sub(r"\s+", " ", ln).strip() for ln in "".join(parser.parts).split("\n"))
    return "\n".join(ln for ln in lines if ln)


_ARABIC = re.compile(r"[؀-ۿ]")


def same_script(text: str, heard: Lyrics) -> str:
    """Only the lines in the alphabet that was sung: no menus, translations or Latin spelling."""
    persian = bool(_ARABIC.search(heard.plain_text()))
    out, size = [], 0
    for line in text.split("\n"):
        if bool(_ARABIC.search(line)) == persian:
            size += len(letters_of(line))
            if size > MAX_LETTERS:
                break
            out.append(line)
    return "\n".join(out)


def cut_out(text: str, found: Match) -> str:
    """The part of a page that was sung: the run of lines that explains most of what was heard,
    with as few others as possible. Verses the singer skipped stay if sung lines are around."""
    lines = text.split("\n")
    worth = [-0.5 * len(letters_of(line)) for line in lines]
    for b in found.blocks:
        if b.r1 > b.r0 >= 0:
            worth[found.lyrics.line_of[b.r0]] += 1.5 * max(0.0, b.letters - b.cost)
    best = total = 0.0
    start = 0
    span = (0, 0)
    for i, w in enumerate(worth):
        if total <= 0:
            total, start = 0.0, i
        total += w
        if total > best:
            best, span = total, (start, i + 1)
    return "\n".join(lines[slice(*span)])
