"""Singers' pictures, shown for a song that has none of its own and in the singer filter.

Each singer of the library is looked up once, in the background: on Wikipedia first (its
pictures on Wikimedia Commons are free to share, so the web player may get them), then on
Deezer, only for an artist with exactly the same name. A picture is downloaded, made smaller
and kept in data_dir/singers. "Not this singer" on a song's page removes a wrong one for good;
the user can also choose their own.

The app says who it is and waits between requests; a singer that wasn't found is looked up
again after a while, in case one was added.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .websites import USER_AGENT

log = logging.getLogger(__name__)

MAX_BYTES = 8_000_000  # of a picture
SIDE = 512  # the longest side of a kept picture, in pixels
WAIT = 2.0  # seconds between two requests (Wikipedia refuses quicker ones)
# What a page about a singer or a band says about them (in its short description).
_MUSIC = re.compile(r"\b(singers?|musicians?|bands?|rappers?|songwriters?|vocalists?|composers?|"
                    r"musical|music group|pop group|duo|trio|DJ|record producer|"
                    r"chanteuse|chanteur)\b", re.I)
# Where pictures may be downloaded from.
_PICTURE_HOSTS = re.compile(r"^((upload|thumb)\.wikimedia\.org|[\w-]+\.dzcdn\.net)$")

Fetch = Callable[[str], bytes]


@dataclass(frozen=True)
class Found:
    url: str  # of the picture
    source: str  # wikipedia | deezer
    page: str  # where it is shown with the singer's name
    free: bool  # its license lets anyone share it (Wikimedia Commons)


def fetch(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json, image/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (https only)
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("too large")
    return data


def _json(get: Fetch, url: str) -> Any:
    try:
        return json.loads(get(url))
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 404):  # no such page (or a name it can't have)
            return None
        raise


def from_wikipedia(name: str, get: Fetch) -> Found | None:
    """The picture on the English Wikipedia page of a singer or band of this name."""
    for title in (name, f"{name} (singer)", f"{name} (band)"):
        page = _json(get, "https://en.wikipedia.org/api/rest_v1/page/summary/"
                     + urllib.parse.quote(title.replace(" ", "_"), safe=""))
        if not page or page.get("type") != "standard":
            continue  # none, or a page listing several of this name
        about = f"{page.get('description') or ''} {(page.get('extract') or '')[:300]}"
        url = (page.get("thumbnail") or {}).get("source")
        if not _MUSIC.search(about):
            continue
        if not url:
            return None  # it is them, without a picture
        return Found(url, "wikipedia",
                     (page.get("content_urls") or {}).get("desktop", {}).get("page", ""),
                     free="/wikipedia/commons/" in url)
    return None


def from_deezer(name: str, key: str, get: Fetch, key_of: Callable[[str], str]) -> Found | None:
    """The picture of the Deezer artist with exactly this name (the best known, if several)."""
    found = _json(get, "https://api.deezer.com/search/artist?limit=10&q="
                  + urllib.parse.quote(name))
    same = [a for a in (found or {}).get("data", [])
            if key_of(a.get("name", "")) == key and a.get("picture_big")
            and "/artist//" not in a["picture_big"]]  # no picture: Deezer's grey one
    if not same:
        return None
    best = max(same, key=lambda a: a.get("nb_fan") or 0)
    return Found(best["picture_big"], "deezer", best.get("link", ""), free=False)


def picture_file(key: str) -> str:
    """A new name for a singer's picture file (a new one each time, so no screen shows an old
    picture from its cache)."""
    return f"{hashlib.md5(key.encode()).hexdigest()[:12]}-{secrets.token_hex(3)}.jpg"


def save_picture(data: bytes, out: Path) -> None:
    """A JPEG of at most SIDE pixels. ValueError if it isn't a picture."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((SIDE, SIDE))
            if im.mode != "RGB":
                flat = Image.new("RGB", im.size, (0, 0, 0))
                flat.paste(im, mask=im.getchannel("A") if "A" in im.getbands() else None)
                im = flat
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".part")
            im.save(tmp, "JPEG", quality=85, optimize=True)
            tmp.replace(out)
    except (OSError, SyntaxError, Image.DecompressionBombError, UnidentifiedImageError) as exc:
        raise ValueError("not a picture") from exc


class Finder:
    """Looks up the singers that have no picture yet, the one with the most songs first, every
    singer_pictures_check_seconds (Settings → Library → Find singers' pictures)."""

    def __init__(self, svc, get: Fetch = fetch, pause: Callable[[float], None] | None = None):
        self.svc, self.get = svc, get
        self._stop = threading.Event()
        self._pause = pause or self._stop.wait
        self._thread: threading.Thread | None = None
        self._last = 0.0

    def _polite(self, url: str) -> bytes:
        wait = self._last + WAIT - time.monotonic()
        if wait > 0:
            self._pause(wait)
        try:
            return self.get(url)
        except urllib.error.HTTPError as exc:
            if exc.code != 429:  # "too many requests": once more, when it says to
                raise
            try:
                after = float(exc.headers.get("Retry-After") or 10) if exc.headers else 10.0
            except ValueError:
                after = 10.0
            self._pause(min(max(after, WAIT), 60.0))
            return self.get(url)
        finally:
            self._last = time.monotonic()

    def look_up(self, key: str, name: str) -> bool:
        """Find and keep one singer's picture: True if it has one now. Raises OSError when the
        websites can't be reached (then it is tried again later)."""
        from .service import singer_key
        found = from_wikipedia(name, self._polite) or \
            from_deezer(name, key, self._polite, singer_key)
        picture = None
        if found and urllib.parse.urlsplit(found.url).scheme == "https" and \
                _PICTURE_HOSTS.match(urllib.parse.urlsplit(found.url).hostname or ""):
            picture = picture_file(key)
            try:
                save_picture(self._polite(found.url), self.svc.singers_dir / picture)
            except ValueError:
                log.warning("a singer's picture could not be read",
                            extra={"singer": key, "url": found.url, "fallback": True})
                picture = None
        if not picture:
            found = None
        self.svc.db.found_singer(key, name, picture, found.source if found else None,
                                 found.page if found else None, bool(found and found.free))
        return picture is not None

    def tick(self) -> int:
        """Look up the singers due; how many it looked up."""
        s = self.svc.settings
        if not s["singer_pictures"]:
            return 0
        done = 0
        for key, name in self.svc.singers_to_look_up(s["singer_pictures_retry_days"] * 86400):
            if self._stop.is_set():
                break
            try:
                if self.look_up(key, name):
                    log.info("found a singer's picture", extra={"singer": key})
            except (urllib.error.HTTPError, ValueError) as exc:  # this one: next time
                log.warning("could not look up a singer's picture now; trying again later",
                            extra={"singer": key, "error": str(exc), "fallback": True})
                continue
            except OSError as exc:  # offline
                log.warning("could not look up singers' pictures now; trying again later",
                            extra={"singer": key, "error": str(exc), "fallback": True})
                break
            done += 1
        return done

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="singer-pictures", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        wait = min(30.0, self.svc.settings["singer_pictures_check_seconds"])  # soon after start
        while not self._stop.wait(wait):
            wait = self.svc.settings["singer_pictures_check_seconds"]
            try:
                self.tick()
            except Exception as exc:  # e.g. the library can't be read
                log.exception("looking up singers' pictures failed", extra={"error": str(exc)})
