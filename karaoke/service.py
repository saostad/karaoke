"""The single service layer. The web UI, the CLI and external agents all call these functions;
routes and CLI commands hold no logic of their own."""

from __future__ import annotations

import logging
import random
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, BinaryIO

from . import download, export, media, search, visuals
from .config import Settings, data_dir
from .db import DB, STEP_NAMES, VersionConflict
from .language import LANGUAGES, of_text
from .lyrics import Lyrics, from_lrc, from_plain_text
from .media import MEDIA_EXTS, MediaError, probe
from .screens import ScreenOptions

log = logging.getLogger(__name__)

LYRICS_SOURCES = ("whisper", "reference", "aligner", "human", "agent", "file")
# Backgrounds that are always there. The song's own picture is its video or its cover.
BACKGROUNDS = {"original": "Original", "aurora": "Aurora", "glow": "Glow", "pulse": "Pulse",
               "stars": "Stars", "plain": "Plain"}
SUPPLIED = ("human", "agent")  # who can supply the lyrics to check the words against


_PLAYLIST_ID = re.compile(r"[A-Za-z0-9]{4,40}")
MAX_PLAYLIST_SONGS = 5000


class ServiceError(Exception):
    """A user-facing error. `status` maps to an HTTP status code."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class Service:
    def __init__(self, settings: Settings | None = None, db: DB | None = None):
        self.settings = settings or Settings()
        self.root = data_dir()
        self.db = db or DB(self.root / "karaoke.db")
        self.songs_dir = self.root / "songs"
        self.uploads_dir = self.root / "uploads"
        self.downloads_dir = self.uploads_dir / "links"
        self.songs_dir.mkdir(exist_ok=True)
        self.uploads_dir.mkdir(exist_ok=True)
        self.backgrounds_dir = self.root / "backgrounds"
        self.singers_dir = self.root / "singers"
        self.radio_dir = self.root / "radio"
        self.radio_publication = threading.Lock()
        self.birthday_lyrics: dict[str, tuple[int, bool]] = {}
        self.recital_lyrics: dict[str, tuple[int, str, bool]] = {}
        self.radio_mark: str | None = None  # radio.mark, once the presenter looked
        # What bulletins.watch last read: {"checked", "raw", "issue"}
        self.weather_alerts: dict[str, Any] = {"checked": 0, "raw": None, "issue": None}
        self._measuring = threading.Lock()
        self._drawing = threading.Lock()  # one song picture at a time
        self.pipeline = None  # set by attach_pipeline
        self.exporter = None  # set by export.Exporter
        self._moods: dict[str, tuple[int, dict[str, int] | None]] = {}
        self._searchable: dict[str, tuple[int, list[search.LyricsLine]]] = {}
        self._first_words: dict[str, tuple[int, float]] = {}
        self._written_in: dict[str, tuple[int, str | None]] = {}  # song: (lyrics version, language)
        self._random_backgrounds: dict[str, str] = {}  # audio-only song: last auto-picked id
        self._last_random_background: str | None = None
        self.downloader = download  # swappable in tests (lookup/download)

    def attach_pipeline(self, pipeline) -> None:
        self.pipeline = pipeline

    def song_dir(self, song_id: str) -> Path:
        return self.songs_dir / song_id

    # adding songs --------------------------------------------------------------------
    @staticmethod
    def find_lyrics_file(media: Path) -> Path | None:
        for ext in (".lrc", ".txt"):
            cand = media.with_suffix(ext)
            if cand.exists():
                return cand
        return None

    def add_file(self, path: Path, lyrics_path: Path | None = None,
                 enqueue: bool | None = None) -> dict[str, Any]:
        """Register a media file. enqueue=None follows the 'auto_process' setting."""
        path = path.expanduser().resolve()
        if not path.is_file():
            raise ServiceError(f"File not found: {path}", 404)
        if path.suffix.lower() not in MEDIA_EXTS:
            raise ServiceError(f"Unsupported file type: {path.name}")
        existing = self.db.song_by_source(str(path))
        if existing:
            return existing
        try:
            info = probe(path)
        except MediaError as exc:
            raise ServiceError(str(exc)) from exc
        lyrics_path = lyrics_path or self.find_lyrics_file(path)
        song_id = uuid.uuid4().hex[:10]
        title, artist = _title_from(path, info.title, info.artist)
        auto = bool(self.settings["auto_process"]) if enqueue is None else enqueue
        self.db.add_song(song_id, title, artist, str(path),
                         str(lyrics_path) if lyrics_path else None, info.has_video,
                         info.duration, "queued" if auto else "new")
        log.info("song added", extra={"song_id": song_id, "file": path.name})
        if auto:
            self.process(song_id)
        return self.db.song(song_id)  # type: ignore[return-value]

    def scan_folder(self, folder: Path | None = None,
                    enqueue: bool | None = None) -> dict[str, Any]:
        folder = (folder or Path(self.settings["inbox_dir"])).expanduser()
        if not folder.is_dir():
            raise ServiceError(f"Folder not found: {folder}", 404)
        added, failed = [], []
        for p in sorted(folder.rglob("*")):
            if p.is_file() and p.suffix.lower() in MEDIA_EXTS and not p.name.startswith("."):
                try:
                    added.append(self.add_file(p, enqueue=enqueue))
                except ServiceError as exc:
                    log.error("could not add file during scan",
                              extra={"file": p.name, "error": str(exc)})
                    failed.append({"file": p.name, "error": str(exc)})
        return {"folder": str(folder), "songs": added, "failed": failed}

    def add_url(self, url: str, enqueue: bool | None = None) -> dict[str, Any]:
        """Add a YouTube (or other yt-dlp supported) video or playlist link.

        Only metadata is read here, so the song is listed at once; the pipeline's download
        step fetches the media. enqueue=None follows the 'auto_process' setting. Adding the
        link of a song that failed tries it again.
        """
        try:
            found = self.downloader.lookup(url, self.settings)
        except download.LinkError as exc:
            log.error("could not read link", extra={"error": str(exc)})
            raise ServiceError(str(exc), 400) from exc
        auto = bool(self.settings["auto_process"]) if enqueue is None else enqueue
        songs = []
        for item in found.items:
            existing = self.db.song_by_url(item.url)
            if existing:
                retry = auto and existing["status"] == "error"
                if retry:
                    log.info("failed song added again: retrying", extra={"song_id": existing["id"]})
                    existing = self.process(existing["id"])
                songs.append(existing | {"already_added": True, "retried": retry})
                continue
            song_id = uuid.uuid4().hex[:10]
            # Placeholder until the download step stores the real file path.
            self.db.add_song(song_id, item.title, item.artist, f"link:{item.url}", None,
                             False, item.duration or 0, "queued" if auto else "new",
                             source_url=item.url)
            log.info("song added from link", extra={"song_id": song_id, "url": item.url})
            if auto:
                self.process(song_id, "download")
            songs.append(self.db.song(song_id))
        for rej in found.rejected:
            log.error("link entry rejected", extra=rej)
        return {"songs": songs, "failed": found.rejected, "playlist": found.playlist_title,
                "warnings": found.warnings}

    def save_upload(self, filename: str, stream: BinaryIO,
                    lyrics: tuple[str, BinaryIO] | None = None) -> dict[str, Any]:
        safe = _safe_name(filename)
        if Path(safe).suffix.lower() not in MEDIA_EXTS:
            raise ServiceError(f"Unsupported file type: {filename}")
        dest = _unique(self.uploads_dir / safe)
        with dest.open("wb") as fh:
            shutil.copyfileobj(stream, fh)
        lyrics_dest = None
        if lyrics:
            lname, lstream = lyrics
            ext = Path(lname).suffix.lower()
            if ext not in (".txt", ".lrc"):
                dest.unlink(missing_ok=True)
                raise ServiceError("Lyrics file must be .txt or .lrc")
            lyrics_dest = dest.with_suffix(ext)
            with lyrics_dest.open("wb") as fh:
                shutil.copyfileobj(lstream, fh)
        try:
            return self.add_file(dest, lyrics_dest)
        except ServiceError:
            dest.unlink(missing_ok=True)
            if lyrics_dest:
                lyrics_dest.unlink(missing_ok=True)
            raise

    # processing ----------------------------------------------------------------------
    def process(self, song_id: str, from_step: str = "extract") -> dict[str, Any]:
        song = self._song(song_id)
        if self.pipeline is None:
            raise ServiceError("Processing is not running", 503)
        if from_step not in STEP_NAMES:
            raise ServiceError(f"Unknown step: {from_step}")
        if from_step == "download" and not song.get("source_url"):
            raise ServiceError("This song was added from a file, not a link")
        if song.get("source_url") and not Path(song["source_path"]).is_file():
            from_step = "download"  # nothing on disk yet (or it was deleted): fetch it
        self.pipeline.enqueue(song["id"], from_step)
        return self._song(song_id)

    def set_language(self, song_id: str, language: Any, source: str = "human") -> dict[str, Any]:
        """Say which language a song is sung in (None: find out again by listening), and write
        the words down again in it."""
        song = self._song(song_id)
        if language is not None and language not in LANGUAGES:
            raise ServiceError(f"language must be one of {', '.join(LANGUAGES)}, or null")
        if source not in SUPPLIED:
            raise ServiceError(f"source must be one of {', '.join(SUPPLIED)}")
        if song["status"] in ("queued", "processing"):
            raise ServiceError("This song is being processed. Try again when it is ready.", 409)
        before = {k: song[k] for k in ("language", "language_source")}
        self.db.update_song(song_id, language=language,
                            language_source=source if language else None)
        try:
            # Without the singer's voice there is nothing to listen to yet.
            heard = (self.song_dir(song_id) / "vocals16k.wav").exists()
            return self.process(song_id, "transcribe" if heard else "extract")
        except ServiceError:
            self.db.update_song(song_id, **before)
            raise

    # reading -------------------------------------------------------------------------
    def _song(self, song_id: str) -> dict[str, Any]:
        song = self.db.song(song_id)
        if not song:
            raise ServiceError("Song not found", 404)
        return song

    def list_songs(self) -> list[dict[str, Any]]:
        """All songs, newest first; those not ready yet come with their steps (progress). Each
        with how often it was sung (plays) and when last (last_played, or None)."""
        plays = self.db.plays()
        out = []
        for s in self.db.songs():
            n, last = plays.get(s["id"], (0, None))
            s |= {"plays": n, "last_played": last}
            if s["status"] in ("queued", "processing", "error"):
                s |= {"steps": self.db.steps(s["id"])}
            out.append(s)
        return out

    # web: the web player (karaoke/cloudflare), car: Android Auto, which plays from it.
    PLAY_DEVICES = ("tv", "phone", "computer", "browser", "web", "car")

    def record_play(self, song_id: str, device: str) -> dict[str, Any]:
        """A song was sung (app.js counts it once it has played 30 s, or to its end)."""
        song = self._song(song_id)
        if device not in self.PLAY_DEVICES:
            raise ServiceError(f"Unknown device: {device}", 400)
        self.db.add_play(song["id"], device)
        n, last = self.db.plays().get(song["id"], (0, None))
        return {"id": song["id"], "plays": n, "last_played": last}

    def search(self, query: str, songs: list[dict[str, Any]] | None = None
               ) -> list[dict[str, Any]]:
        """Songs by title, singer or lyrics, the best first: [{id, line}]. line: the line of the
        lyrics it was found by, if it was."""
        songs = self.db.songs() if songs is None else songs

        def lines_of(song: dict[str, Any]) -> list[search.LyricsLine]:
            known = self._searchable.get(song["id"])
            if known is None or known[0] != song["lyrics_version"]:  # reading them takes a while
                lyr = self.db.lyrics(song["id"])
                known = (song["lyrics_version"], search.lyrics_lines(lyr["data"]) if lyr else [])
                self._searchable[song["id"]] = known
            return known[1]

        found = search.search(query, songs, lines_of, self.settings["search_lyrics_from"])
        for gone in self._searchable.keys() - {s["id"] for s in songs}:
            self._searchable.pop(gone, None)
        return [{"id": f.id, "line": f.line} for f in found]

    # filters ---------------------------------------------------------------------------
    def language_of(self, song: dict[str, Any]) -> str | None:
        """The language a song is sung in: as found out when it was written down, or else by
        the letters and words of its lyrics (songs from before languages, or typed ones)."""
        if song["language"]:
            return song["language"]
        known = self._written_in.get(song["id"])
        if known is None or known[0] != song["lyrics_version"]:
            lyr = self.db.lyrics(song["id"]) if song["lyrics_version"] else None
            text = " ".join(w["text"] for ln in lyr["data"]["lines"] for w in ln["words"]) \
                if lyr else ""
            known = (song["lyrics_version"], of_text(text))
            self._written_in[song["id"]] = known
        return known[1]

    def filter_songs(self, songs: list[dict[str, Any]], language: str = "", singer: str = ""
                     ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The ready songs in a language (code) and by a singer (`singer_key`; "" = all), and
        all songs that are not ready: their language is not known yet, and they show what
        happens to a song just added. Also what can be chosen: {languages: [{code, name,
        count}], singers: [{key, name, count}]}, each with the ready songs that the other
        choice leaves."""
        if language and language not in LANGUAGES:
            raise ServiceError(f"language must be one of {', '.join(LANGUAGES)}")
        ready = [s for s in songs if s["status"] == "ready"]
        langs = {s["id"]: self.language_of(s) for s in ready}
        keys = {s["id"]: singer_key(s["artist"]) for s in ready}
        in_lang = [s for s in ready if not language or langs[s["id"]] == language]
        spellings: dict[str, Counter[str]] = {}
        for s in ready:
            if keys[s["id"]]:
                spellings.setdefault(keys[s["id"]], Counter())[singer_name(s["artist"])] += 1
        # The spelling most of their songs have; with capitals rather than without.
        name = {k: max(n, key=lambda w: (n[w], w != w.lower())) for k, n in spellings.items()}
        songs_of = Counter(keys[s["id"]] for s in in_lang if keys[s["id"]])
        counted = Counter(langs[s["id"]] for s in ready if not singer or keys[s["id"]] == singer)
        choices = {
            "languages": [{"code": c, "name": x.name, "count": counted[c]}
                          for c, x in LANGUAGES.items() if counted[c] or c == language],
            "singers": sorted(({"key": k, "name": name[k], "count": n}
                               for k, n in songs_of.items()),
                              key=lambda x: search.plain(x["name"])),
        }
        if singer and singer not in songs_of:  # none in this language: still the choice
            choices["singers"].append({"key": singer, "name": name.get(singer, singer),
                                       "count": 0})
        shown = {s["id"] for s in in_lang if not singer or keys[s["id"]] == singer}
        # Home chips and shelves need the same inferred language and singer as the filters.
        return [s | {"language": langs[s["id"]], "singer": keys[s["id"]]}
                if s["id"] in shown else s
                for s in songs if s["status"] != "ready" or s["id"] in shown], choices

    # singers' pictures (singers.py) ------------------------------------------------------
    def singer_pictures(self, songs: list[dict[str, Any]], choices: dict[str, Any],
                        web: bool = False) -> None:
        """Gives each song (singer_picture) and singer of the filter (picture) the address of
        the singer's picture, if there is one. web: only those the web player may have."""
        every = not web or self.settings["web_all_singer_pictures"]
        url = {k: f"/singers/{x['picture']}" for k, x in self.db.singers().items()
               if x["picture"] and (every or x["free"])}
        if not url:
            return
        for s in songs:
            if (pic := url.get(singer_key(s["artist"]))):
                s["singer_picture"] = pic
        for x in choices["singers"]:
            if (pic := url.get(x["key"])):
                x["picture"] = pic

    def singer_picture_file(self, name: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{12}-[0-9a-f]{6}\.jpg", name):
            raise ServiceError("Unknown picture", 404)
        path = self.singers_dir / name
        if not path.exists():
            raise ServiceError("Unknown picture", 404)
        return path

    def radio_clip_file(self, name: str) -> Path:
        path = self.radio_dir / name
        if not re.fullmatch(r"[0-9a-f]{16}\.mp3", name) or not path.exists():
            raise ServiceError("Unknown radio clip", 404)
        return path

    def singers_to_look_up(self, again_after: float) -> list[tuple[str, str]]:
        """(key, name) of the singers with ready songs whose picture hasn't been looked for, or
        wasn't found again_after seconds ago; the one with the most songs first."""
        known, now = self.db.singers(), time.time()
        _, choices = self.filter_songs(self.list_songs())
        due = [x for x in choices["singers"] if x["key"] not in known or not (
            known[x["key"]]["picture"] or known[x["key"]]["refused"]
            or known[x["key"]]["found_at"] > now - again_after)]
        return [(x["key"], x["name"]) for x in sorted(due, key=lambda x: -x["count"])]

    def singer(self, artist: str | None) -> dict[str, Any] | None:
        """The singer of a song: {key, picture?, source, page, free, refused}; None if not known."""
        key = singer_key(artist)
        return self.singer_info(key, singer_name(artist)) if key else None

    def singer_info(self, key: str, name: str) -> dict[str, Any]:
        x = self.db.singers().get(key) or {}
        return {"key": key, "name": name,
                "picture": f"/singers/{x['picture']}" if x.get("picture") else None,
                "source": x.get("source"), "page": x.get("page"), "free": bool(x.get("free")),
                "refused": bool(x.get("refused")), "looked_up": bool(x)}

    def _drop_singer_picture(self, key: str) -> dict[str, Any] | None:
        old = self.db.singers().get(key)
        if old and old["picture"]:
            (self.singers_dir / old["picture"]).unlink(missing_ok=True)
        return old

    def refuse_singer_picture(self, key: str, name: str = "") -> None:
        """"Not this singer": no picture, and it isn't looked up again."""
        old = self._drop_singer_picture(key)
        self.db.found_singer(key, (old or {}).get("name") or name or key, None, None, None,
                             False, refused=True)

    def forget_singer_picture(self, key: str) -> None:
        """Look the singer up again (the next time the pictures are looked for)."""
        self._drop_singer_picture(key)
        self.db.write("DELETE FROM singers WHERE key=?", (key,))

    def own_singer_picture(self, key: str, name: str, stream: BinaryIO) -> str:
        """The user's own picture of a singer: its address."""
        from .singers import MAX_BYTES, picture_file, save_picture
        data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ServiceError("This picture is too large (at most 8 MB)")
        picture = picture_file(key)
        try:
            save_picture(data, self.singers_dir / picture)
        except ValueError as exc:
            raise ServiceError("This file can't be used. Choose a picture (JPEG, PNG, WebP…)"
                               ) from exc
        self._drop_singer_picture(key)
        self.db.found_singer(key, name or key, picture, "own", None, True)
        return f"/singers/{picture}"

    def set_info(self, song_id: str, title: Any, artist: Any) -> dict[str, Any]:
        """Change a song's title and singer, as shown in the lists and searched for."""
        self._song(song_id)
        if not isinstance(title, str) or not title.strip():
            raise ServiceError("The title can't be empty")
        if artist is not None and not isinstance(artist, str):
            raise ServiceError("The singer must be text")
        title, artist = title.strip(), (artist or "").strip() or None
        self.db.update_song(song_id, title=title, artist=artist)
        return self._song(song_id)

    def get_song(self, song_id: str, *, fresh_background: bool = False) -> dict[str, Any]:
        song = self._song(song_id)
        lyr = self.db.lyrics(song_id)
        d = self.song_dir(song_id)
        return song | {
            "steps": self.db.steps(song_id),
            "lyrics": lyr,
            "lyrics_history": self.db.lyrics_history(song_id),
            "reference": self._reference(song_id),
            "stems": {n: (d / f"{n}.mp3").exists() for n in ("vocals", "instrumental")},
            "background_now": self.background_of(song, fresh=fresh_background),
            "languages": {code: x.name for code, x in LANGUAGES.items()},
            "suggested_info": self._suggested_info(song),
            "singer": (singer := self.singer(song["artist"])),
            **({"singer_picture": singer["picture"]} if singer and singer["picture"] else {}),
        }

    def thumbnail(self, song_id: str) -> Path:
        """Song artwork (cached JPEG). 404 when the song has no video or cover art."""
        song = self._song(song_id)
        out = self.song_dir(song_id) / "thumb.jpg"
        if out.exists():
            return out
        src = Path(song["source_path"])
        if not src.exists():
            raise ServiceError("Source file is missing", 404)
        with self._drawing:
            if out.exists():  # another screen's song list asked for it at the same time
                return out
            try:
                if not media.has_picture(src):
                    raise ServiceError("This song has no artwork", 404)
                out.parent.mkdir(parents=True, exist_ok=True)
                # A third of the way in is usually the singer, not a title card.
                media.thumbnail(src, out, (song.get("duration") or 0) / 3,
                                self.settings["thumbnail_width"])
            except MediaError as exc:
                log.error("could not make song artwork",
                          extra={"song_id": song_id, "error": str(exc)})
                raise ServiceError("Could not make artwork for this song", 502) from exc
        return out

    def video_path(self, song: dict[str, Any]) -> Path:
        """The video to play: the copy that every TV can play, or the original."""
        copy = self.song_dir(song["id"]) / "video.mp4"
        return copy if copy.exists() else Path(song["source_path"])

    def prepare_video(self, song_id: str) -> str:
        """Make that copy if the song's video needs one. Returns "original", "copy" (it was
        there already) or "converted". Raises MediaError."""
        song = self._song(song_id)
        src, copy = Path(song["source_path"]), self.song_dir(song_id) / "video.mp4"
        if not self.settings["tv_video_copy"] or media.plays_everywhere(src):
            copy.unlink(missing_ok=True)  # of an earlier download
            return "original"
        if copy.exists() and copy.stat().st_mtime >= src.stat().st_mtime:
            return "copy"
        copy.parent.mkdir(parents=True, exist_ok=True)
        media.video_copy(src, copy, self.settings["tv_video_max_height"],
                         self.settings["tv_video_crf"])
        log.info("video converted for TVs", extra={"song_id": song_id})
        return "converted"

    # playlists -----------------------------------------------------------------------
    def playlists(self) -> dict[str, Any]:
        """{playlists: [{id, name, songs: [{id, title, artist}]}], deleted: [ids]}. A song's
        title and singer are this server's when it still has the song."""
        songs = {s["id"]: s for s in self.db.songs()}
        lists = self.db.playlists()
        for p in lists:
            p["songs"] = [{"id": r["id"], "title": songs[r["id"]]["title"],
                           "artist": songs[r["id"]]["artist"] or ""}
                          for r in p["songs"] if r["id"] in songs]
        return {"playlists": lists, "deleted": self.db.deleted_playlists()}

    def save_playlist(self, playlist_id: str, data: dict[str, Any]) -> dict[str, Any]:
        """Body: {name, songs: [{id, title?, artist?}]}. One deleted on another device stays
        deleted: {deleted: true}."""
        if not _PLAYLIST_ID.fullmatch(playlist_id):
            raise ServiceError("A playlist id is 4 to 40 letters and numbers")
        name, songs = data.get("name"), data.get("songs")
        if not isinstance(name, str) or not name.strip():
            raise ServiceError("'name' is required")
        if not isinstance(songs, list) or len(songs) > MAX_PLAYLIST_SONGS:
            raise ServiceError(f"'songs' is a list of up to {MAX_PLAYLIST_SONGS} songs")
        # A song that isn't in the library (any more) is left out: one deleted on any device
        # leaves every playlist, and a device that was away doesn't bring it back.
        have = {s["id"] for s in self.db.songs()}
        refs, seen = [], set()
        for r in songs:
            sid = r.get("id") if isinstance(r, dict) else None
            if not isinstance(sid, str) or sid not in have or sid in seen:
                continue
            seen.add(sid)
            refs.append({"id": sid[:40], "title": str(r.get("title") or "")[:200],
                         "artist": str(r.get("artist") or "")[:200]})
        if not self.db.save_playlist(playlist_id, name.strip()[:60], refs):
            return {"id": playlist_id, "deleted": True}
        return {"id": playlist_id, "name": name.strip()[:60], "songs": refs}

    def delete_playlist(self, playlist_id: str) -> None:
        if not _PLAYLIST_ID.fullmatch(playlist_id):
            raise ServiceError("A playlist id is 4 to 40 letters and numbers")
        self.db.delete_playlist(playlist_id)

    # backgrounds ---------------------------------------------------------------------
    def backgrounds(self, song_id: str | None = None) -> dict[str, Any]:
        """Everything that can be behind the lyrics: {choices, for_all, brightness}; with a
        song also `now`, the id of the one it shows, and `own`: chosen for this song only."""
        own = [self._own_background(b) for b in self.db.backgrounds()]
        out = {"choices": [{"id": k, "label": v, "kind": "visual" if k in visuals.STYLES else k,
                            "url": None, "thumb": f"/backgrounds-{k}.jpg"
                            if k in visuals.STYLES else None} for k, v in BACKGROUNDS.items()]
               + own, "for_all": self.settings["background"],
               "brightness": self.settings["background_brightness"]}
        if song_id is not None:
            song = self._song(song_id)
            out |= {"now": self.background_of(song)["id"], "own": song["background"] is not None}
        return out

    @staticmethod
    def _own_background(row: dict[str, Any]) -> dict[str, Any]:
        return {"id": row["id"], "label": row["name"], "kind": row["kind"],
                "url": f"/backgrounds/{row['id']}/file",
                "thumb": f"/backgrounds/{row['id']}/thumb.jpg"}

    def _random_background_for(
        self,
        song_id: str,
        choices: dict[str, Any],
        *,
        fresh: bool = False,
    ) -> dict[str, Any]:
        """Pick an animation or custom background for an audio-only song so it never plays on
        an empty dark screen. Kept stable per song until the next play so picker, brightness,
        remote and export all agree on the same background."""
        pool = [c for c in choices.values() if c["id"] not in ("original", "plain")]
        if not pool:
            return choices["original"]
        if not fresh:
            cached = self._random_backgrounds.get(song_id)
            if cached in choices and cached not in ("original", "plain"):
                return choices[cached]
        candidates = [c for c in pool if c["id"] != self._last_random_background] or pool
        picked = random.choice(candidates)
        self._random_backgrounds[song_id] = picked["id"]
        self._last_random_background = picked["id"]
        return picked

    def background_of(self, song: dict[str, Any], *, fresh: bool = False) -> dict[str, Any]:
        """What is behind the lyrics of a song: {id, kind, url, brightness, notice}.

        Audio-only songs inheriting the default "original" setting get a random animation or
        custom background instead of a blank dark screen; video songs keep their original video.
        """
        wanted = song["background"] or self.settings["background"]
        choices = {c["id"]: c for c in self.backgrounds()["choices"]}
        notice = None
        if wanted not in choices:
            log.warning("chosen background does not exist, showing the original",
                        extra={"fallback": True, "song_id": song["id"], "background": wanted})
            notice = "The background chosen for this song is gone. Showing the original one."
            picked = choices["original"]
        elif wanted == "original" and song["background"] is None and not song["has_video"]:
            picked = self._random_background_for(song["id"], choices, fresh=fresh)
        else:
            picked = choices[wanted]
        return picked | {
            "brightness": self.settings["background_brightness"], "notice": notice}

    def set_background(self, song_id: str, background: Any = None, for_all: Any = False,
                       brightness: Any = None) -> dict[str, Any]:
        """Change what is behind the lyrics of a song, or of all songs (also of those that had
        one of their own), and how bright it is (always for all songs)."""
        self._song(song_id)
        if background is None and brightness is None:
            raise ServiceError("Send 'background' or 'brightness'")
        if background is not None and \
                background not in {c["id"] for c in self.backgrounds()["choices"]}:
            raise ServiceError("This background is not in the list any more", 404)
        if brightness is not None:
            self.settings.update({"background_brightness": brightness})
        if background is not None and for_all:
            self.settings.update({"background": background})
            self.db.forget_background()
            self._random_backgrounds.clear()
        elif background is not None:
            self.db.update_song(song_id, background=background)
            self._random_backgrounds.pop(song_id, None)
        return self.backgrounds(song_id)

    def add_background(self, filename: str, stream: BinaryIO) -> dict[str, Any]:
        """Add a picture or a video of the user's own. Anything that moves becomes a silent
        video that every TV plays. `notice` says what was changed."""
        s, background_id = self.settings, uuid.uuid4().hex[:10]
        name = Path(_safe_name(filename)).stem[:60] or "Background"
        self.backgrounds_dir.mkdir(exist_ok=True)
        notice = None
        with tempfile.TemporaryDirectory(dir=self.backgrounds_dir, prefix=".adding-") as tmp:
            src = Path(tmp) / f"upload{Path(filename).suffix.lower()}"
            with src.open("wb") as fh:
                shutil.copyfileobj(stream, fh)
            made, thumb = Path(tmp) / "made.jpg", Path(tmp) / "small.jpg"
            try:
                kind = "picture" if media.still(src, made, s["background_max_height"]) else "loop"
                if kind == "loop":
                    made, longest = Path(tmp) / "made.mp4", s["background_max_seconds"]
                    media.video_copy(src, made, s["background_max_height"], s["background_crf"],
                                     longest)
                    if (media.length(src) or 0) > longest + 1:
                        notice = (f"This video is long, so its first {longest} seconds are used, "
                                  "again and again. You can change that in Settings → "
                                  "Background.")
                media.thumbnail(made, thumb, 0, s["thumbnail_width"])
            except MediaError as exc:
                log.error("background not added", extra={"file_type": src.suffix,
                                                         "error": str(exc)})
                raise ServiceError("This file can't be used. Choose a picture (JPEG, PNG, WebP, "
                                   "GIF) or a video.") from exc
            made.replace(self._background_path(background_id, kind))
            thumb.replace(self.backgrounds_dir / f"{background_id}.thumb.jpg")
        self.db.add_background(background_id, name, kind)
        return self._own_background({"id": background_id, "name": name, "kind": kind}) | {
            "notice": notice}

    def _background_path(self, background_id: str, kind: str) -> Path:
        return self.backgrounds_dir / f"{background_id}{'.jpg' if kind == 'picture' else '.mp4'}"

    def background_file(self, background_id: str, thumb: bool = False) -> Path:
        row = next((b for b in self.db.backgrounds() if b["id"] == background_id), None)
        if row is None:
            raise ServiceError("This background is not in the list any more", 404)
        path = self.backgrounds_dir / f"{background_id}.thumb.jpg" if thumb \
            else self._background_path(background_id, row["kind"])
        if not path.is_file():
            raise ServiceError("The file of this background is missing on the computer that "
                               "runs Karaoke", 404)
        return path

    def delete_background(self, background_id: str) -> None:
        """Delete one of the user's own. Where it was used, the one for all songs is shown."""
        row = next((b for b in self.db.backgrounds() if b["id"] == background_id), None)
        if row is None:
            raise ServiceError("This background is not in the list any more", 404)
        if self.db.waiting_for_background(background_id):
            raise ServiceError("A video with this background is being made. Wait until it is "
                               "ready.", 409)
        try:
            self._background_path(background_id, row["kind"]).unlink(missing_ok=True)
            (self.backgrounds_dir / f"{background_id}.thumb.jpg").unlink(missing_ok=True)
        except OSError as exc:  # Windows: while a TV is showing it
            log.error("background not deleted", extra={"background": background_id,
                                                       "error": str(exc)})
            raise ServiceError("The file is in use. Choose another background in the player "
                               "first.", 409) from exc
        if self.settings["background"] == background_id:
            self.settings.update({"background": "original"})
        self.db.forget_background(background_id)
        self.db.delete_background(background_id)
        for sid in [k for k, v in self._random_backgrounds.items() if v == background_id]:
            del self._random_backgrounds[sid]

    def levels(self, song_id: str) -> Path:
        """The file with how loud the song is at every moment (visuals.py), made when it is
        first needed."""
        self._song(song_id)
        d = self.song_dir(song_id)
        stems, out = [d / "instrumental.mp3", d / "vocals.mp3"], d / "levels.bin"
        if not all(p.exists() for p in stems):
            raise ServiceError("This song is not ready yet; process it first", 409)
        with self._measuring:
            if out.exists() and out.stat().st_mtime >= max(p.stat().st_mtime for p in stems):
                with out.open("rb") as fh:
                    if fh.read(len(visuals.MAGIC)) == visuals.MAGIC:  # of this version
                        return out
            try:
                part = out.with_suffix(".part")
                part.write_bytes(visuals.measure(*stems))
                part.replace(out)
            except (MediaError, OSError) as exc:
                log.error("could not measure the song's sound",
                          extra={"song_id": song_id, "error": str(exc)})
                raise ServiceError("The song's sound could not be read", 502) from exc
        return out

    def first_word(self, song: dict[str, Any]) -> float:
        """First timed word before sync adjustment. Re-read only after a lyrics edit."""
        sid, version = song["id"], song["lyrics_version"]
        cached = self._first_words.get(sid)
        if cached is None or cached[0] != version:
            lyrics = self.db.lyrics(sid, version) if version else None
            lines = lyrics["data"]["lines"] if lyrics else []
            first = next((ln["words"][0].get("start") for ln in lines if ln["words"]), None)
            cached = self._first_words[sid] = (version, float(first or 0))
        return cached[1]

    def moods(self) -> dict[str, dict[str, int]]:
        """Each ready song's mood (visuals.mood), for DJ Mix. Songs not measured yet are left
        out: that takes seconds each, and playing or publishing them does it."""
        out, missing = {}, 0
        for song in self.db.songs():
            if song["status"] != "ready":
                continue
            path = self.song_dir(song["id"]) / "levels.bin"
            try:
                made = path.stat().st_mtime_ns
                known = self._moods.get(song["id"])
                if known is None or known[0] != made:
                    known = self._moods[song["id"]] = (made, visuals.mood(path.read_bytes()))
            except OSError:
                known = None
            if known and known[1]:
                out[song["id"]] = known[1]
            else:
                missing += 1
        if missing:
            log.warning("songs without a mood: DJ Mix matches them by language and length",
                        extra={"fallback": True, "songs": missing})
        return out

    # lyrics --------------------------------------------------------------------------
    def save_lyrics(self, song_id: str, payload: dict[str, Any], source: str,
                    model: str | None = None, expected_version: int | None = None,
                    note: str | None = None, realign: bool | None = None) -> dict[str, Any]:
        """Save lyrics from any producer (in-app AI, agent, human).

        payload is either {"text": "one line per lyric line"} (untimed; alignment computes
        the timing) or a full timed {"lines": [...]} structure.
        realign: run forced alignment after saving (default: when the lyrics are untimed).
        """
        if source not in LYRICS_SOURCES:
            raise ServiceError(f"source must be one of {', '.join(LYRICS_SOURCES)}")
        self._song(song_id)
        try:
            if "text" in payload and "lines" not in payload:
                lyrics = self._parse_text(str(payload["text"]))
            else:
                lyrics = Lyrics.from_dict(payload)
        except ValueError as exc:
            raise ServiceError(f"Invalid lyrics: {exc}") from exc
        if not lyrics.lines:
            raise ServiceError("Lyrics are empty")
        try:
            version = self.db.save_lyrics(song_id, lyrics.to_dict(), source, model, note,
                                          expected_version)
        except VersionConflict as exc:
            raise ServiceError(str(exc), 409) from exc
        if realign is None:
            realign = not lyrics.timed
        if realign:
            self.process(song_id, "align")
        return {"version": version, "timed": lyrics.timed, "realign": realign}

    def check_words(self, song_id: str, text: str | None = None, source: str = "human",
                    model: str | None = None) -> dict[str, Any]:
        """Fix misheard words (again) with the song's real lyrics, keeping what was sung.

        text: the lyrics, from a person or an agent; repeated parts can be left out. Without
        it they are looked up online. The result is a new lyrics version.
        """
        self._song(song_id)
        if self.db.lyrics(song_id) is None:
            raise ServiceError("This song has no words to check yet; process it first", 409)
        if source not in SUPPLIED:
            raise ServiceError(f"source must be one of {', '.join(SUPPLIED)}")
        if text is not None:
            lyrics = self._parse_text(str(text))
            if not lyrics.lines:
                raise ServiceError("Paste the song's lyrics first")
        self.db.delete_references(song_id, SUPPLIED)
        if text is not None:
            self.db.save_reference(song_id, source, lyrics.plain_text(), model=model)
        return self.process(song_id, "correct")

    def before_check(self, song_id: str) -> dict[str, Any] | None:
        """The newest lyrics as they were heard, typed or read from a file, before any word
        check or timing. A check starts from these, not from the last check's result, and not
        from timed lines: timing a whole passage once is better than its lines again (line
        starts 0.23 s off instead of 0.45 s on 9 songs, 2026-12-09)."""
        version = next((h["version"] for h in self.db.lyrics_history(song_id)
                        if h["source"] not in ("reference", "aligner")), None)
        return None if version is None else self.db.lyrics(song_id, version)

    def words_from(self, song_id: str) -> str | None:
        """Who the current words come from, before any check or timing: whisper, human..."""
        before = self.before_check(song_id)
        return before and before["source"]

    def _suggested_info(self, song: dict[str, Any]) -> dict[str, str] | None:
        """The title and singer LRCLIB lists the song under, when its lyrics were found there
        and that is not what the song is called here: YouTube titles often have the channel
        as the singer, or more words ("Official Video")."""
        found = [r for r in self.db.references(song["id"])
                 if r["provider"] == "lrclib" and r["title"].strip() and r["artist"].strip()]
        best = next((r for r in found if r["used"]), found[0] if found else None)
        if best is None:
            return None
        title, artist = best["title"].strip(), best["artist"].strip()
        if (title, artist) == (song["title"], song["artist"] or ""):
            return None
        return {"title": title, "artist": artist, "source": "LRCLIB"}

    def _reference(self, song_id: str) -> dict[str, Any] | None:
        """The lyrics the current words were fixed with, or None if they were not."""
        last = [h["source"] for h in self.db.lyrics_history(song_id)[:2]]  # newest first
        if last[:1] != ["reference"] and last != ["aligner", "reference"]:
            return None
        return next((r for r in self.db.references(song_id) if r["used"]), None)

    def restore_lyrics(self, song_id: str, version: int, expected_version: int | None = None
                       ) -> dict[str, Any]:
        """Make an earlier version the current one again, as a new version."""
        self._song(song_id)
        old = self.db.lyrics(song_id, version)
        if old is None:
            raise ServiceError(f"These lyrics have no version {version}", 404)
        return self.save_lyrics(song_id, old["data"], old["source"], old["model"],
                                expected_version, f"{old['note'] or ''} (version {version} "
                                "again)".strip(), realign=old["source"] != "aligner")

    @staticmethod
    def _parse_text(text: str) -> Lyrics:
        return from_lrc(text) if re.search(r"^\[\d+:\d", text, re.M) else from_plain_text(text)

    def set_offset(self, song_id: str, offset_ms: int) -> dict[str, Any]:
        self._song(song_id)
        if not -10000 <= offset_ms <= 10000:
            raise ServiceError("Offset must be between -10000 and 10000 ms")
        self.db.update_song(song_id, offset_ms=offset_ms)
        return self._song(song_id)

    # videos to play without Karaoke ----------------------------------------------------
    def start_export(self, song_id: str, singer: Any, offset_ms: Any = None) -> dict[str, Any]:
        """Make a video file of the song. singer: how loud the singer is, 0 to 1 (the player's
        slider); offset_ms: the player's Sync (default: as saved for the song)."""
        song = self.get_song(song_id)
        try:
            singer = float(singer)
            offset_ms = int(song["offset_ms"] if offset_ms is None else offset_ms)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ServiceError("singer must be a number from 0 to 1, and offset_ms a whole "
                               "number") from exc
        if not 0 <= singer <= 1:
            raise ServiceError("singer must be between 0 and 1")
        if not -10000 <= offset_ms <= 10000:
            raise ServiceError("Offset must be between -10000 and 10000 ms")
        if not all(song["stems"].values()) or not song["lyrics"]:
            raise ServiceError("This song is not ready yet; process it first", 409)
        if not Lyrics.from_dict(song["lyrics"]["data"]).timed:
            raise ServiceError("The lyrics are still being timed. Try again in a minute.", 409)
        if self.exporter is None:
            raise ServiceError("Making videos is not running", 503)
        back = song["background_now"]
        same = (round(singer, 3), offset_ms, song["lyrics"]["version"], back["id"],
                back["brightness"])
        for e in self.db.exports(song_id):  # pressed twice
            if e["status"] in ("queued", "running") and \
                    (e["singer"], e["offset_ms"], e["lyrics_version"], e["background"],
                     e["brightness"]) == same:
                return self._export(e)
        export_id = uuid.uuid4().hex[:10]
        self.db.add_export(export_id, song_id, *same)
        self.exporter.wake()
        return self._export(self.db.export(export_id))

    def _export(self, row: dict[str, Any] | None) -> dict[str, Any]:
        if row is None:
            raise ServiceError("This video is not in the list any more", 404)
        path = Path(row["path"]) if row["path"] else None
        names = BACKGROUNDS | {b["id"]: b["name"] for b in self.db.backgrounds()}
        return row | {"file": path.name if path else None, "missing": bool(path) and
                      not path.is_file(), "background_label":
                      names.get(row["background"] or "original", "deleted background")}

    def list_exports(self, song_id: str) -> dict[str, Any]:
        self._song(song_id)
        return {"exports": [self._export(e) for e in self.db.exports(song_id)],
                "folder": self.settings["export_dir"]}

    def export_file(self, export_id: str) -> Path:
        e = self._export(self.db.export(export_id))
        if e["status"] != "done":
            raise ServiceError("This video is not ready yet", 409)
        if e["missing"]:
            raise ServiceError("The video was moved or deleted. Make it again.", 404)
        return Path(e["path"])

    def delete_export(self, export_id: str) -> None:
        """Cancel a video that is being made, or delete a finished one and its file."""
        self._export(self.db.export(export_id))
        if self.exporter is not None:
            self.exporter.cancel(export_id)
        path = self._export(self.db.export(export_id))["path"]  # finished just now?
        if path:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError as exc:
                log.error("video not deleted", extra={"export_id": export_id, "error": str(exc)})
                raise ServiceError("The video could not be deleted. It may be open in another "
                                   "program; close it and try again.", 409) from exc
        self.db.delete_export(export_id)

    def export_job(self, row: dict[str, Any]) -> tuple[export.Job, export.Options, Path]:
        """What the exporter needs to make one video, and where it goes."""
        song, s = self._song(row["song_id"]), self.settings
        d = self.song_dir(song["id"])
        lyrics = self.db.lyrics(song["id"], row["lyrics_version"])
        back = row["background"] or "original"
        video = picture = levels = None
        if back in visuals.STYLES:
            levels = self.levels(song["id"])
        elif back not in BACKGROUNDS:
            try:
                file = self.background_file(back)
            except ServiceError as exc:
                raise export.ExportError(str(exc)) from exc
            video, picture = (None, file) if file.suffix == ".jpg" else (file, None)
        elif back == "original" and song["has_video"]:
            video = next((p for p in (Path(song["source_path"]), d / "video.mp4")
                          if p.is_file()), None)
            if video is None:
                raise export.ExportError("The song's video file is missing on this computer.")
        elif back == "original":
            try:
                picture = self.thumbnail(song["id"])
            except ServiceError as exc:
                if exc.status != 404:  # 404: it has no cover
                    raise export.ExportError(str(exc)) from exc
        job = export.Job(
            title=song["title"], artist=song["artist"] or "", duration=song["duration"],
            video=video, loop=back not in BACKGROUNDS, picture=picture,
            blur=back == "original", style=back if levels else None, levels=levels,
            instrumental=d / "instrumental.mp3", vocals=d / "vocals.mp3", singer=row["singer"],
            lyrics=Lyrics.from_dict(lyrics["data"]), offset=row["offset_ms"] / 1000)
        opts = export.Options(
            height=2 * (s["export_height"] // 2), brightness=s["background_brightness"]
            if row["brightness"] is None else row["brightness"],
            visual_width=2 * (s["visual_export_width"] // 2),
            visual_strength=s["visual_strength"],
            crf=s["export_crf"], audio_kbps=s["export_audio_kbps"],
            still_fps=s["export_still_fps"], title_seconds=s["export_title_seconds"],
            screens=ScreenOptions(
                lead_in=s["lead_in_seconds"], clear_gap=s["lyrics_clear_gap"],
                clear_after=s["lyrics_clear_after"],
                countdown=s["countdown_seconds"] if s["countdown_enabled"] else 0,
                countdown_min_gap=s["countdown_min_gap"],
                scroll=s["line_scroll_ms"] / 1000))
        folder = Path(s["export_dir"]).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        name = " - ".join(filter(None, (song["artist"], song["title"])))
        name = re.sub(r"[\s_]+", " ", _safe_name(re.sub(r"[/\\]", " ", name))).strip()[:100].strip()
        return job, opts, folder / f"{name} (karaoke, singer {row['singer'] * 100:.0f}%).mp4"

    @staticmethod
    def free_name(path: Path) -> Path:
        return _unique(path)

    def delete_song(self, song_id: str) -> str | None:
        """Remove a song and the files the app made for it. Returns a warning for the user
        if some file could not be deleted (the song itself is gone), else None."""
        song = self._song(song_id)
        if song["status"] == "processing":
            raise ServiceError("Song is being processed; try again when it finishes", 409)
        if any(e["status"] in ("queued", "running") for e in self.db.exports(song_id)):
            raise ServiceError("A video of this song is being made. Wait until it is ready, or "
                               "cancel it in the player.", 409)
        folder = self.song_dir(song_id)
        trash = folder.with_name(f".deleting-{song_id}")
        if folder.exists():
            # Rename first: on Windows this fails while a file is open (the TV or another tab
            # playing the song), and then nothing has been changed yet.
            try:
                folder.rename(trash)
            except OSError as exc:
                log.error("song files in use; not deleted",
                          extra={"song_id": song_id, "error": str(exc)})
                raise ServiceError("This song's files are in use (it may be playing on the TV "
                                   "or in another tab). Close the player and try again.",
                                   409) from exc
        self.db.delete_song(song_id)
        for p in self.db.playlists():  # out of every playlist too, on every device
            if any(r["id"] == song_id for r in p["songs"]):
                self.db.save_playlist(p["id"], p["name"],
                                      [r for r in p["songs"] if r["id"] != song_id])
        left: list[str] = []
        if trash.exists():
            shutil.rmtree(trash, onexc=lambda _fn, path, _exc: left.append(path))
        src = Path(song["source_path"])
        if src.parent in (self.uploads_dir, self.downloads_dir):  # only delete files we own
            own = [src, *(download.subtitles_file(src, code) for code in LANGUAGES)]
            if song.get("lyrics_path") and Path(song["lyrics_path"]).parent == src.parent:
                own.append(Path(song["lyrics_path"]))
            for path in own:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    left.append(str(path))
        if not left:
            return None
        log.error("some song files could not be deleted",
                  extra={"song_id": song_id, "files": left})
        return (f"The song was removed, but {len(left)} of its files could not be deleted "
                f"(still in use?). You can delete them later from {Path(left[0]).parent}.")


def singer_key(name: str | None) -> str:
    """The same for every spelling of a singer's name that only differs in capitals, accents,
    spaces, the forms of Persian letters or the download site it came from: "Googoosh",
    "googoosh" and "Googoosh [www.IranMusic.Me]"."""
    return " ".join(search.words_of(singer_name(name)))


# Download sites that put their name in the singer's: "[www.X.com]", "(X.ir)", "~ UpMusic",
# "| www.x.org |", "WwW. Chamaki.inFo", "@channel".
# A hyphen only after www.: "Assef-x.com" is a name, then an address.
_WEB_ADDRESS = (r"(?:w{3}\.\s*[\w-]+|\w+)(?:\.[\w-]+)*"
                r"\.(?:com|ir|me|in|info|org|net|biz|us|co|fm|tv)\b")
_SITE_TAGS = (re.compile(r"\[[^\]]*\]"),
              re.compile(rf"\([^)]*{_WEB_ADDRESS}[^)]*\)", re.I),
              re.compile(rf"\|[^|]*{_WEB_ADDRESS}[^|]*\|?", re.I),
              re.compile(r"\s*~.*$"),
              re.compile(_WEB_ADDRESS, re.I),
              re.compile(r"@\w+"))


def singer_name(name: str | None) -> str:
    """The singer's name without a download site's in it; the name as it is if that is all."""
    text = (name or "").replace("\ufeff", "").strip()
    bare = text
    for tag in _SITE_TAGS:
        bare = tag.sub(" ", bare)
    bare = re.sub(r"\s+", " ", bare).strip(" -&|,.")
    return bare if search.words_of(bare) else text


def _title_from(path: Path, tag_title: str | None, tag_artist: str | None
                ) -> tuple[str, str | None]:
    if tag_title:
        return tag_title, tag_artist
    stem = path.stem.replace("_", " ")
    stem = re.sub(r"\s*\[[\w-]{11}\]$", "", stem)  # yt-dlp video id suffix
    topic = re.match(r"^(.+?)\s+Topic\s+(.+)$", stem)  # YouTube "<Artist> - Topic" channels
    if topic:
        return topic.group(2).strip(), tag_artist or topic.group(1).strip()
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
        return title.strip(), tag_artist or artist.strip()
    return re.sub(r"\s+", " ", stem), tag_artist


def _safe_name(name: str) -> str:
    name = Path(name).name
    name = re.sub(r"[^\w.\- ()\[\]]", "_", name, flags=re.UNICODE).strip(". ")
    return name or "upload"


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(1, 10000):
        cand = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not cand.exists():
            return cand
    raise ServiceError("Too many files with the same name")
