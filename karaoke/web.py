"""The web player: the songs that are ready, published to a website where anyone with its address
can sing them in a browser, anywhere, without this computer (README: "Web player").

The website (karaoke/cloudflare) serves the pages, deployed from GitHub, and the songs, kept in
a Cloudflare R2 bucket. This module writes what goes in the bucket: the song list
(catalog.json), each song's lyrics and settings (songs/<id>.json) and its files (media/<id>/:
the music, the singer's voice, the sound levels the animations move with, the picture). Videos
are left out. It sends them through the website with a key only this computer and the website
know: <data dir>/web-publish.key here, the PUBLISH_KEY secret there.

Visitors can ask for songs by their YouTube links; `Requests` lists them here (the Songs page)
and adds or dismisses them.

`python -m karaoke.web pages DIR` writes the pages (the CI does, before deploying).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable

    from .service import Service

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
NOT_PAGES = {"tray-icon.png", "tray-template.png"}  # the desktop app's
WEB_MARK = ('<html lang="en">', '<html lang="en" data-mode="web">')
KEY_FILE = "web-publish.key"
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")  # a YouTube video's id
WATCH = "https://www.youtube.com/watch?v="  # how the library keeps YouTube links (download.py)
# What the player and the song list read from the settings (cfg. and the answer to /api/songs
# in static/app.js and web.js); tests/test_web.py checks it has all of them.
PLAYER_SETTINGS = (
    "countdown_enabled", "countdown_min_gap", "countdown_seconds", "fade_in_seconds",
    "lead_in_seconds", "line_scroll_ms", "lyrics_clear_after", "lyrics_clear_gap",
    "player_controls_hide_seconds", "singer_steps", "skip_intro", "skip_intro_seconds",
    "songs_after_end", "tv_controls_hide_seconds", "video_ahead_mb", "visual_fps",
    "visual_strength", "visual_tv_fps", "visual_tv_width", "visual_width",
    "background_brightness", "search_lyrics_from", "song_list_refresh_seconds",
    "tv_songs_per_row", "open_player_when_ready", "autoplay_next", "autoplay_wait_seconds",
    "dj_variety", "dj_artist_gap", "car_home_layout",
    "radio_on", "radio_name", "radio_message_every", "radio_occasion_every", "radio_ident_every",
    "radio_time_every", "radio_weather_every", "radio_singer_volume", "radio_preload_seconds",
    "radio_music_level", "radio_chime", "radio_dialogue_every", "radio_story_chance",
    "radio_music_gap",
    "radio_music_peak", "radio_duck_seconds", "radio_fade_seconds", "radio_skip_intro",
    "record_effect", "record_effect_amount", "record_voice_volume", "record_echo_cancellation",
    "record_autotune",
    "record_noise",
    "record_mic_sensitivity",
    "record_help",
)


class WebError(Exception):
    """Publishing failed; the message is for the user."""


def pages(out: Path) -> None:
    """The web player's pages: Karaoke's own, in web mode (static/web.js answers for the
    server)."""
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(STATIC, out, ignore=lambda _d, names: [n for n in names if n in NOT_PAGES])
    index = out / "index.html"
    html = index.read_text(encoding="utf-8")
    if html.count(WEB_MARK[0]) != 1:
        raise WebError(f"static/index.html has no {WEB_MARK[0]!r} to mark the web player's pages")
    index.write_text(html.replace(*WEB_MARK), encoding="utf-8")


@dataclass
class File:
    """One file in the bucket: its key, and its bytes or where they are."""

    key: str
    type: str
    data: bytes | None = None
    path: Path | None = None

    def read(self) -> bytes:
        return self.data if self.data is not None else self.path.read_bytes()

    @cached_property
    def md5(self) -> str:
        if self.data is not None:
            return hashlib.md5(self.data).hexdigest()
        digest = hashlib.md5()
        with self.path.open("rb") as fh:
            while chunk := fh.read(1 << 20):
                digest.update(chunk)
        return digest.hexdigest()

    @cached_property
    def size(self) -> int:
        return len(self.data) if self.data is not None else self.path.stat().st_size


def _json(key: str, value: Any) -> File:
    return File(key, "application/json",
                json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def web_copy(src: Path, kbps: int, channels: int) -> Path:
    """The web player's own, smaller copy of a song's music (web_music_kbps, web_voice_kbps),
    made once and kept next to it: web-<name>-<kbps>[m].mp3. The file itself if kbps is 0, or if
    the copy can't be made."""
    from . import media

    out = src.with_name(f"web-{src.stem}-{kbps}{'m' if channels == 1 else ''}.mp3")
    if kbps and out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    for old in src.parent.glob(f"web-{src.stem}-*.mp3"):  # another quality, or made before
        old.unlink(missing_ok=True)
    if not kbps:
        return src
    try:
        media.transcode(src, out, kbps, channels)
    except (media.MediaError, OSError) as exc:
        log.warning("the web player gets the music as it is here: a smaller copy can't be made",
                    extra={"file": str(src), "fallback": True, "error": str(exc)})
        return src
    return out


def songs_files(svc: Service, progress: Callable[[int, int, str], None] = lambda *_: None
                ) -> tuple[list[File], File, list[str]]:
    """What goes in the bucket for the songs that are ready: their files, then the song list
    (sent last, so it never lists a song whose files aren't there yet), and notices about what
    was left out. The music goes as the web player's smaller copies (web_copy), made first
    (progress: done, of total, what)."""
    from . import radio, search, visuals
    from .config import WEB_BACKGROUNDS
    from .language import LANGUAGES
    from .service import BACKGROUNDS, ServiceError, singer_key

    settings, notices = svc.settings, []
    default_back = settings["web_background"]
    ready = [s for s in svc.list_songs() if s["status"] == "ready"]
    music = make_web_copies(svc, ready, progress)
    files: list[File] = []
    listed: list[dict[str, Any]] = []
    for song in ready:
        sid, d = song["id"], svc.song_dir(song["id"])
        stems = [d / "instrumental.mp3", d / "vocals.mp3"]
        lyr = svc.db.lyrics(sid)
        if not lyr or not all(p.exists() for p in stems):
            log.warning("a ready song can't be published: its music or lyrics are missing",
                        extra={"song_id": sid, "fallback": True})
            notices.append(f"“{song['title']}” was left out: its music or lyrics are missing. "
                           "Process it again.")
            continue
        song_files = [File(f"media/{sid}/{p.name}", "audio/mpeg", path=music.get(p, p))
                      for p in stems]
        song_mood: dict[str, int] | None = None
        try:
            levels_path = svc.levels(sid)
            files.append(File(f"media/{sid}/levels", "application/octet-stream",
                              path=levels_path))
            song_mood = visuals.mood(levels_path.read_bytes())
        except ServiceError as exc:
            # In the server's log only: Settings lists what can be done something about.
            log.warning("song published without its sound levels: its animation stands still",
                        extra={"song_id": sid, "fallback": True, "error": str(exc)})
        except OSError as exc:
            log.warning("could not extract song mood profile from levels",
                        extra={"song_id": sid, "fallback": True, "error": str(exc)})
        try:
            song_files.append(File(f"media/{sid}/thumb.jpg", "image/jpeg",
                                   path=svc.thumbnail(sid)))
        except ServiceError as exc:
            if exc.status != 404:  # 404: the song has no picture; it gets coloured squares
                log.warning("song published without its picture",
                            extra={"song_id": sid, "fallback": True, "error": str(exc)})
        # The song's own animation, if one was chosen for it; videos and pictures aren't sent.
        back = song["background"] if song["background"] in WEB_BACKGROUNDS else None
        song_files.append(_json(f"songs/{sid}.json", {
            "id": sid, "title": song["title"], "artist": song["artist"],
            "duration": song["duration"], "has_video": False, "status": "ready", "notices": [],
            "stems": {"instrumental": True, "vocals": True}, "offset_ms": song["offset_ms"],
            "background": back or default_back,
            "lyrics": {k: lyr[k] for k in ("data", "source", "model", "note", "version")},
        }))
        files += song_files
        lines = search.lyrics_lines(lyr["data"])
        listed.append({
            "id": sid, "title": song["title"], "artist": song["artist"],
            "duration": song["duration"], "has_video": False, "status": "ready", "notices": [],
            "source_video": bool(song["has_video"]),
            "language": svc.language_of(song), "singer": singer_key(song["artist"]),
            "youtube": youtube_id(song["source_url"]),  # the website says it is here already
            "find": {"title": search.words_of(song["title"]),
                     "artist": search.words_of(song["artist"] or ""),
                     "lines": [[ln.text, ln.plain] for ln in lines]},
            # Each file's MD5, which is also its ETag on the website: the Android app streams
            # and caches songs by it, and sees which songs changed without asking per file.
            "md5": {"song.json" if f.key.startswith("songs/") else f.key.rsplit("/", 1)[-1]: f.md5
                    for f in song_files},
            **({"mood": song_mood} if song_mood else {}),
        })
    ids = {s["id"] for s in listed}
    _, choices = svc.filter_songs([s for s in ready if s["id"] in ids])
    # Keep the daily pick pool identical even when a local picture must stay off the web.
    covers = {k for k, singer in svc.db.singers().items() if singer["picture"]}
    for item in listed:
        item["cover"] = item["singer"] in covers
    # Singers' pictures: those anyone may share, unless all were allowed in Settings.
    svc.singer_pictures(listed, choices, web=True)
    for pic in sorted({x["picture"] for x in choices["singers"] if x.get("picture")}):
        files.append(File(pic.lstrip("/"), "image/jpeg",
                          path=svc.singer_picture_file(pic.rsplit("/", 1)[-1])))
    said = radio.manifest(svc, ids, moods={s["id"]: s["mood"] for s in listed if "mood" in s})
    files += [File(f"radio/{name}", "audio/mpeg", path=svc.radio_dir / name)
              for name in sorted(set(radio.named(said)))]
    # Not the pictures and videos added on this computer.
    built_in = [c | ({"label": "Song picture"} if c["id"] == "original" else {})
                for c in svc.backgrounds()["choices"] if c["id"] in BACKGROUNDS]
    catalog = _json("catalog.json", {
        "songs": listed,
        "languages": [{"code": c, "name": x.name} for c, x in LANGUAGES.items()],
        "singers": [{k: x[k] for k in ("key", "name", "picture") if k in x}
                    for x in choices["singers"]],
        "backgrounds": built_in, "background": default_back, "radio": said,
        "settings": {k: settings[k] for k in PLAYER_SETTINGS},
        # For the website (cloudflare/worker.js) and the pages (the "Request a song" button).
        "requests": {"on": settings["web_requests"], "max": settings["web_requests_max"],
                     "text_max": settings["web_request_text_max"],
                     "check_seconds": settings["web_request_check_seconds"]},
    })
    return files, catalog, notices


def make_web_copies(svc: Service, songs: list[dict[str, Any]],
                    progress: Callable[[int, int, str], None]) -> dict[Path, Path]:
    """Each song's music file → the web player's copy of it, several at once (only new or
    changed songs take time)."""
    s = svc.settings
    jobs = [(p, kbps, channels) for song in songs
            for p, kbps, channels in ((svc.song_dir(song["id"]) / "instrumental.mp3",
                                       s["web_music_kbps"], 2),
                                      (svc.song_dir(song["id"]) / "vocals.mp3",
                                       s["web_voice_kbps"], 1))
            if p.exists()]
    done, out = 0, {}
    with ThreadPoolExecutor(max(1, min(8, (os.cpu_count() or 2) // 2))) as pool:
        for (p, *_), copy in zip(jobs, pool.map(lambda j: web_copy(*j), jobs), strict=True):
            out[p] = copy
            done += 1
            if done % 20 == 0 or done == len(jobs):
                progress(0, 0, "Making the web player's copies of the music: "
                               f"{done} of {len(jobs)}")
    return out


def youtube_id(url: str | None) -> str | None:
    """The video of a YouTube link as the library keeps it, else None."""
    if url and url.startswith(WATCH) and VIDEO.fullmatch(url[len(WATCH):]):
        return url[len(WATCH):]
    return None


def publish_key(root: Path) -> str:
    """The key this computer publishes with; made the first time (README: Web player)."""
    path = root / KEY_FILE
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        log.info("made the key for publishing to the web player", extra={"path": str(path)})
    return path.read_text(encoding="utf-8").strip()


class Website:
    """The publishing side of the web player's Worker (karaoke/cloudflare/worker.js)."""

    def __init__(self, url: str, key: str, timeout: float, version: str = "") -> None:
        if not url:
            raise WebError("The web player is not set up: Settings → Web player address.")
        self.url, self.key, self.timeout = url.rstrip("/"), key, timeout
        self.host = urlsplit(self.url).netloc
        self.agent = f"Karaoke/{version or 'dev'}"

    def _call(self, method: str, path: str, body: bytes | None = None,
              headers: dict[str, str] | None = None) -> dict[str, Any]:
        req = urllib.request.Request(f"{self.url}/_publish{path}", data=body, method=method,
                                     headers={"Authorization": f"Bearer {self.key}",
                                              "User-Agent": self.agent, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            said = _error_of(exc)
            log.error("the web player refused a publishing request",
                      extra={"host": self.host, "method": method, "path": path,
                             "status": exc.code, "error": said})
            if exc.code == 401:
                raise WebError("The website refused this computer's publishing key. Set the "
                               "key again (README: Web player).") from exc
            if exc.code == 404:
                raise WebError(f"{self.host} is not the web player, or it is not deployed "
                               "yet.") from exc
            raise WebError(f"{self.host} answered: {said or f'error {exc.code}'}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log.error("could not reach the web player",
                      extra={"host": self.host, "method": method, "path": path,
                             "error": str(exc)})
            raise WebError(f"Can't reach {self.host}. Check the internet connection and the "
                           "web player address in Settings.") from exc
        except json.JSONDecodeError as exc:
            log.error("the web player's answer is not JSON",
                      extra={"host": self.host, "path": path})
            raise WebError(f"{self.host} is not the web player (its answer is not one).") from exc

    def files(self) -> dict[str, str | None]:
        """What is in the bucket: {key: md5}."""
        return self._call("GET", "")["files"]

    def put(self, f: File) -> None:
        self._call("PUT", "/" + quote(f.key), f.read(),
                   {"Content-Type": f.type, "X-Content-MD5": f.md5})

    def delete(self, keys: list[str]) -> None:
        self._call("POST", "/delete", json.dumps({"keys": keys}).encode(),
                   {"Content-Type": "application/json"})

    def requests(self) -> list[dict[str, Any]]:
        """The song requests waiting: one for each time someone asked."""
        return self._call("GET", "/requests")["requests"]

    def plays(self) -> list[dict[str, Any]]:
        """The plays on the website and in Android Auto not counted yet: [{key, id, device,
        at}]."""
        return self._call("GET", "/plays")["plays"]

    def drop_plays(self, keys: list[str]) -> None:
        self._call("POST", "/plays/delete", json.dumps({"keys": keys}).encode(),
                   {"Content-Type": "application/json"})

    def drop_requests(self, videos: list[str]) -> None:
        self._call("POST", "/requests/delete", json.dumps({"videos": videos}).encode(),
                   {"Content-Type": "application/json"})


def _error_of(exc: urllib.error.HTTPError) -> str:
    try:
        return str(json.loads(exc.read()).get("error") or "")
    except (ValueError, AttributeError, OSError):
        return ""


# What visitors leave in the bucket for this computer; publishing never removes it.
KEPT_THERE = ("requests/", "plays/", "voice/")


def count_plays(svc: Service, site: Website) -> int:
    """Count the songs played on the website and in Android Auto (the Library's play counts),
    then take them off the website. Returns how many were counted; a play of a song the library
    no longer has is dropped."""
    plays = site.plays()
    if not plays:
        return 0
    have, counted = {s["id"] for s in svc.db.songs()}, 0
    for p in plays:
        if p.get("id") in have and p.get("device") in svc.PLAY_DEVICES:
            svc.db.add_play(p["id"], p["device"], float(p["at"]))
            counted += 1
    site.drop_plays([p["key"] for p in plays])
    log.info("counted the plays on the web player",
             extra={"host": site.host, "counted": counted, "dropped": len(plays) - counted})
    return counted


def publish(svc: Service, site: Website,
            progress: Callable[[int, int, str], None] = lambda done, total, what: None
            ) -> dict[str, Any]:
    """Make the bucket hold the songs that are ready: send what changed, then the song list,
    then remove what is no longer there. Returns what was done."""
    # The catalog names files that are read later for hashing or upload.
    # Keep that generation alive even if the presenter finishes a new one.
    with svc.radio_publication:
        return _publish(svc, site, progress)


def _publish(svc: Service, site: Website,
             progress: Callable[[int, int, str], None]) -> dict[str, Any]:
    files, catalog, notices = songs_files(svc, progress)
    progress(0, 0, "Looking at what is on the website…")
    there = site.files()
    send = [f for f in files if there.get(f.key) != f.md5]
    if there.get(catalog.key) != catalog.md5:
        send.append(catalog)
    total, done = sum(f.size for f in send), 0
    # A presenter adjustment replaces thousands of small clips at once. Upload
    # these in bounded batches, keeping the catalog last even on a failed PUT.
    radio = [f for f in send if f.key.startswith("radio/")]
    if radio:
        workers = svc.settings["web_radio_uploads"]
        progress(done, total, radio[0].key)
        with ThreadPoolExecutor(workers) as pool:
            for i in range(0, len(radio), workers):
                pending = {pool.submit(site.put, f): f for f in radio[i:i+workers]}
                for task in as_completed(pending):
                    task.result()
                    done += pending[task].size
                    progress(done, total, pending[task].key)
    for f in send:
        if f.key.startswith("radio/"):
            continue
        progress(done, total, f.key)
        site.put(f)
        done += f.size
    gone = sorted(k for k in there.keys() - {f.key for f in [*files, catalog]}
                  if not k.startswith(KEPT_THERE))
    if gone:
        progress(done, total, "removing songs no longer published")
        site.delete(gone)
    progress(done, total, "")
    songs = len(json.loads(catalog.data)["songs"])
    log.info("published the songs to the web player",
             extra={"host": site.host, "songs": songs, "sent": len(send), "bytes": total,
                    "removed": len(gone), "left_out": len(notices)})
    return {"songs": songs, "sent": len(send), "bytes": total, "removed": len(gone),
            "notices": notices}


# What the website shows besides the songs: publishing again is needed when one of these changes.
SITE_SETTINGS = (*PLAYER_SETTINGS, "radio_music_threshold", "radio_birthdays",
                 "radio_occasions", "radio_schedule",
                 "radio_interludes", "radio_interlude_every", "radio_station_music",
                 "radio_recorded_duets", "radio_recitals",
                 "radio_interlude_seconds", "radio_interlude_fade",
                 "radio_news_tomorrow", "radio_news_ahead", "radio_news_events",
                 "radio_news_highlights", "radio_news_alerts", "radio_news_fuel_hours",
                 "radio_news_pause", "radio_news_section_pause", "radio_news_brief",
                 "radio_song_seconds", "radio_song_fade_seconds", "radio_fade_search_seconds",
                 "radio_vocal_quiet_percent", "radio_tail_silence_seconds", "radio_tail_db",
                 "radio_tail_fade_ms", "radio_news", "radio_news_times", "radio_news_window",
                 "radio_listeners", "radio_listener_every", "radio_listener_days",
                 "radio_listener_seconds", "radio_listener_limit",
                 "radio_pool_percent", "radio_rotation_percent", "radio_repeat_gap",
                 "web_background", "web_requests",
                 "web_requests_max", "web_request_text_max", "web_request_check_seconds",
                 "web_all_singer_pictures", "web_music_kbps", "web_voice_kbps")


def library_mark(svc: Service) -> str:
    """Changes whenever publishing would send something: a song becomes ready, one that is ready
    changes (lyrics, name, timing, background…) or is deleted, or a setting the website reads
    changes. Cheap: it reads no song files."""
    songs = sorted((s["id"], s["updated_at"]) for s in svc.db.songs() if s["status"] == "ready")
    site = {k: svc.settings[k] for k in SITE_SETTINGS}
    pictures = sorted((k, x["picture"], x["free"]) for k, x in svc.db.singers().items()
                      if x["picture"])
    said = svc.radio_mark or "not looked yet"
    # A player defers its own last songs. Send everyone's before that runs out.
    turn = sum(n for n, _ in svc.db.plays().values()) // max(1, svc.settings["radio_repeat_gap"])
    return hashlib.sha256(json.dumps([songs, site, pictures, said, turn],
                                     default=str).encode()).hexdigest()


class Publisher:
    """Publishing, one at a time with progress: in the background when Publish is pressed on the
    Settings page, or by AutoPublisher. sent: library_mark of what was last published."""

    def __init__(self, svc: Service, version: str = "") -> None:
        self.svc, self.version = svc, version
        publish_key(svc.root)  # made now, so it can be given to the website before publishing
        self._lock = threading.Lock()
        self.status: dict[str, Any] = {"state": "idle"}
        self.sent: str | None = None

    def info(self) -> dict[str, Any]:
        return self.status | {"url": self.svc.settings["web_url"],
                              "auto": self.svc.settings["web_auto_publish"]}

    def _claim(self, by: str) -> bool:
        with self._lock:
            if self.status["state"] == "publishing":
                return False
            self.status = {"state": "publishing", "by": by, "done_bytes": 0, "total_bytes": 0,
                           "current": "Looking at what is on the website…"}
            return True

    def start(self) -> dict[str, Any]:
        from .service import ServiceError

        if not self.svc.settings["web_url"]:
            raise ServiceError("Set the web player's address first (Settings → Web player).",
                               503)
        if not self._claim("you"):
            raise ServiceError("Already publishing", 409)
        threading.Thread(target=self._run, name="web-publish", daemon=True).start()
        return self.info()

    def publish_now(self, by: str) -> bool | None:
        """Publish in this thread: True when it worked, False when it failed (status says why),
        None when one is running already."""
        return self._run() if self._claim(by) else None

    def _run(self) -> bool:
        by = self.status["by"]

        def progress(done: int, total: int, what: str) -> None:
            self.status = self.status | {"done_bytes": done, "total_bytes": total,
                                         "current": what}

        try:
            mark = library_mark(self.svc)
            site = Website(self.svc.settings["web_url"], publish_key(self.svc.root),
                           self.svc.settings["web_publish_timeout"], self.version)
            result = publish(self.svc, site, progress)
            self.sent = mark
            self.status = {"state": "done", "by": by, "finished": time.time(), **result}
            return True
        except WebError as exc:
            self.status = {"state": "error", "by": by, "error": str(exc),
                           "finished": time.time()}
        except Exception as exc:  # shown on the Settings page; the details are in the log
            log.exception("publishing to the web player failed",
                          extra={"error": str(exc), "by": by})
            self.status = {"state": "error", "by": by, "finished": time.time(),
                           "error": "Publishing failed unexpectedly. The log has the details."}
        return False


class AutoPublisher:
    """Publishes by itself (Settings → Web player → Publish new songs by itself): every
    web_auto_publish_check_seconds it looks whether the library changed since the last publish,
    and publishes once the change has settled (looked the same twice in a row), so a song that
    is still being finished goes once. After a failure it waits web_auto_publish_retry_seconds
    before trying again; the Settings and Songs pages say what went wrong meanwhile."""

    def __init__(self, web: Publisher, clock: Callable[[], float] = time.monotonic) -> None:
        self.web, self.svc, self.clock = web, web.svc, clock
        self.seen: str | None = None  # the mark the last look found
        self.failed_at: float | None = None
        self.plays_at: float | None = None  # when the website's plays were last counted
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> bool | None:
        """One look: True or False when it published (and how that went), else None."""
        s = self.svc.settings
        if not (s["web_auto_publish"] and s["web_url"]):
            self.seen = None
            return None
        mark, before = library_mark(self.svc), self.seen
        self.seen = mark
        if mark == self.web.sent or mark != before:
            return None  # nothing new, or it is still changing
        if self.failed_at is not None and \
                self.clock() - self.failed_at < s["web_auto_publish_retry_seconds"]:
            return None
        ok = self.web.publish_now("auto")
        if ok is None:
            return None  # Publish was pressed: the next look sees what that did
        if ok:
            self.failed_at = None
            log.info("published the songs to the web player by itself")
        else:
            self.failed_at = self.clock()
            log.warning("publishing by itself failed; it tries again later",
                        extra={"fallback": True, "error": self.web.status.get("error"),
                               "retry_seconds": s["web_auto_publish_retry_seconds"]})
        return ok

    def count_plays(self) -> int | None:
        """Every web_plays_check_seconds, while the web player has an address: counts its plays
        (see count_plays). None when it wasn't time, or the website couldn't be asked."""
        s = self.svc.settings
        if not s["web_url"] or (self.plays_at is not None and
                                self.clock() - self.plays_at < s["web_plays_check_seconds"]):
            return None
        self.plays_at = self.clock()
        try:
            return count_plays(self.svc, Website(s["web_url"], publish_key(self.svc.root),
                                                 s["web_publish_timeout"], self.web.version))
        except WebError as exc:
            log.warning("the web player's plays are counted later",
                        extra={"fallback": True, "error": str(exc)})
            return None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="web-auto-publish", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.svc.settings["web_auto_publish_check_seconds"]):
            try:
                self.count_plays()
            except Exception as exc:  # e.g. the database is busy; the next look tries again
                log.exception("could not count the web player's plays", extra={"error": str(exc)})
            try:
                self.tick()
            except Exception as exc:  # e.g. the library can't be read; shown like a failure
                log.exception("publishing by itself could not look at the library",
                              extra={"error": str(exc)})
                self.failed_at = self.clock()
                if self.web.status["state"] != "publishing":
                    self.web.status = {"state": "error", "by": "auto", "finished": time.time(),
                                       "error": "Publishing by itself failed unexpectedly. "
                                                "The log has the details."}


class Requests:
    """The songs visitors of the web player asked for, for the Songs page: listed with who asked
    and whether the library has the song; added (then dismissed) or dismissed."""

    def __init__(self, svc: Service, version: str = "") -> None:
        self.svc, self.version = svc, version

    def _site(self) -> Website:
        s = self.svc.settings
        return Website(s["web_url"], publish_key(self.svc.root), s["web_publish_timeout"],
                       self.version)

    def list(self) -> dict[str, Any]:
        """{url, requests: [{video, url, title, channel, asked: [{name, note, at}], song,
        notices}]}, the latest asked first. No address: nothing to list (url is empty)."""
        from .service import ServiceError

        if not self.svc.settings["web_url"]:
            return {"url": "", "requests": []}
        try:
            got = self._site().requests()
        except WebError as exc:
            raise ServiceError(f"Can't check the song requests: {exc}", 502) from exc
        songs: dict[str, dict[str, Any]] = {}
        for r in got:
            video = str(r.get("video") or "")
            if not VIDEO.fullmatch(video):
                log.error("the website sent a song request without a video",
                          extra={"video": video[:20]})
                continue
            one = songs.setdefault(video, {"video": video, "url": WATCH + video, "title": None,
                                           "channel": None, "asked": [], "notices": []})
            if r.get("unreadable"):
                one["notices"].append("A request for it could not be read on the website.")
                continue
            one["title"] = one["title"] or r.get("title")
            one["channel"] = one["channel"] or r.get("channel")
            one["asked"].append({k: r.get(k) or "" for k in ("name", "note", "at")})
            if r.get("unchecked") and not one["title"]:
                one["notices"].append(f"Not checked when asked for: {r['unchecked']}.")
        out = []
        for one in songs.values():
            one["asked"].sort(key=lambda a: a["at"], reverse=True)
            one["notices"] = list(dict.fromkeys(one["notices"]))
            have = self.svc.db.song_by_url(one["url"])
            one["song"] = have and {k: have[k] for k in ("id", "title", "status")}
            out.append(one)
        out.sort(key=lambda o: o["asked"][0]["at"] if o["asked"] else "", reverse=True)
        return {"url": self.svc.settings["web_url"], "requests": out}

    def _check(self, video: str) -> None:
        from .service import ServiceError

        if not VIDEO.fullmatch(video):
            raise ServiceError("Not a YouTube video's id", 400)
        if not self.svc.settings["web_url"]:
            raise ServiceError("Set the web player's address first (Settings → Web player).",
                               503)

    def dismiss(self, video: str) -> dict[str, Any]:
        from .service import ServiceError

        self._check(video)
        try:
            self._site().drop_requests([video])
        except WebError as exc:
            raise ServiceError(f"The request was not dismissed: {exc}", 502) from exc
        log.info("song request dismissed", extra={"video": video})
        return {"dismissed": video}

    def add(self, video: str) -> dict[str, Any]:
        """Add the song to the library (as a pasted link is), then take the request off the
        website. Returns what adding the link returns, with a notice if it is still there."""
        self._check(video)
        added = self.svc.add_url(WATCH + video)
        added["notices"] = []
        if added["songs"]:
            try:
                self._site().drop_requests([video])
            except WebError as exc:
                log.warning("song added, but its request is still on the website",
                            extra={"video": video, "error": str(exc), "fallback": True})
                added["notices"].append(f"The song was added, but its request is still listed: "
                                        f"{exc}")
        return added


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "pages":
        print("usage: python -m karaoke.web pages DIR", file=sys.stderr)
        return 2
    try:
        pages(Path(argv[1]))
    except (WebError, OSError) as exc:
        print(f"error: the web player's pages were not written: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
