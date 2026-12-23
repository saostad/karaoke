"""FastAPI app: thin routes over `Service`, static web UI, media streaming, phone remote."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import ipaddress
import json
import logging
import re
import socket
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import bulletins, listeners, radio, search
from .config import Settings, SettingsValidationError
from .discovery import Announcement, Announcer
from .export import Exporter
from .language import LANGUAGES
from .lyrics import Lyrics
from .pipeline import Pipeline
from .service import Service, ServiceError
from .singers import Finder as SingerFinder
from .web import AutoPublisher, Publisher, Requests

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


VPN_RANGE = ipaddress.ip_network("100.64.0.0/10")  # shared address space (RFC 6598)


def lan_addresses() -> list[str]:
    """This computer's IPv4 addresses on its networks, so phones and the TV can connect: the
    one on the default route first, VPNs last. No name lookups: resolving the computer's own
    host name can take seconds (it delayed the server's start and the phone page)."""
    primary = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET address; no packet is sent for UDP connect
            primary.append(s.getsockname()[0])
    except OSError as exc:
        log.warning("could not detect LAN address via routing table",
                    extra={"fallback": True, "error": str(exc)})
    others: set[str] = set()
    try:
        import ifaddr

        for adapter in ifaddr.get_adapters():
            others.update(ip.ip for ip in adapter.ips if isinstance(ip.ip, str))
    except OSError as exc:
        log.warning("could not list the network interfaces", exc_info=True,
                    extra={"fallback": True, "error": str(exc)})
    usable = [ip for ip in primary + sorted(others - set(primary))
              if not ip.startswith(("127.", "169.254.", "0."))]
    # Tailscale and similar VPNs: guests' phones and the TV are not on them, so they go last.
    return sorted(dict.fromkeys(usable), key=lambda ip: ipaddress.ip_address(ip) in VPN_RANGE)


def qr_svg(text: str) -> str:
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


def often_asked(req: Request, data: Any) -> Response:
    """JSON that screens ask for every few seconds (the song list: half a megabyte for a
    thousand songs). Gzipped, and with an ETag: a screen that has it gets 304, no body."""
    body = json.dumps(jsonable_encoder(data), ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode()
    tag = f'"{hashlib.md5(body).hexdigest()}"'
    headers = {"ETag": tag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
    if tag in req.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    if "gzip" in req.headers.get("accept-encoding", "") and len(body) > 1024:
        body = gzip.compress(body, compresslevel=5)
        headers["Content-Encoding"] = "gzip"
    return Response(body, media_type="application/json", headers=headers)


def pages_version(folder: Path = STATIC) -> str:
    """Changes when any of the web pages' files does: a page that sees another one than it was
    loaded with reloads itself (a TV app keeps its page open for days)."""
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        digest.update(path.relative_to(folder).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


class PagesHeader:
    """Puts pages_version() on every answer. Plain ASGI: Starlette's BaseHTTPMiddleware would
    hold up the remote control's event stream."""

    def __init__(self, app: Any, version: str) -> None:
        self.app, self.header = app, (b"x-karaoke-pages", version.encode())

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        async def with_header(message: Any) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), self.header]
            await send(message)

        await self.app(scope, receive, with_header if scope["type"] == "http" else send)


class Pages(StaticFiles):
    """The web pages. Browsers ask every time whether a file changed (a tiny request, answered
    "not modified"), or they would go on showing the old pages after an update."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


class Remote:
    """Tiny pub/sub so a phone can control the player on the computer or TV screen."""

    def __init__(self) -> None:
        # queue -> which screen it is: "tv", "1" (a computer or phone with the player or, on
        # the Karaoke computer, the song list), or "" (a remote that only watches)
        self.subscribers: dict[asyncio.Queue, str] = {}
        self.meta: dict[asyncio.Queue, dict[str, str]] = {}
        self.last_state: dict[str, Any] = {}

    def is_display(self, q: asyncio.Queue) -> bool:
        """A Karaoke display: the TV app, or the song list or player on the Karaoke computer.
        Not a phone that has a song open: it only takes remote control, not songs to play."""
        return bool(self.subscribers.get(q)) and (self.meta.get(q) or {}).get("display") == "1"

    def screens(self) -> list[dict[str, str]]:
        """The Karaoke displays open now, that a song can be sent to."""
        seen: dict[str, dict[str, str]] = {}
        for q, screen in list(self.subscribers.items()):
            if not self.is_display(q):
                continue
            info = self.meta.get(q) or {}
            sid = info.get("id") or f"{screen}-{id(q)}"
            seen[sid] = {
                "id": sid,
                "name": info.get("name") or ("Karaoke TV" if screen == "tv" else "Karaoke Screen"),
                "kind": "tv" if screen == "tv" else "browser",
            }
        return sorted(
            seen.values(),
            key=lambda s: (0 if s["kind"] == "tv" else 1, s["name"].lower()),
        )

    def publish(self, message: dict[str, Any]) -> int:
        """Send to everyone (or one targeted screen); returns how many screens got it. A song
        to play goes to the TV if Karaoke is open there, and not to the computer too."""
        target = message.get("target")
        to = list(self.subscribers.items())
        if target:
            to = [(q, s) for q, s in to if (self.meta.get(q) or {}).get("id") == target]
        elif message.get("action") == "play_song":
            to = [(q, screen) for q, screen in to if self.is_display(q)]
            if any(screen == "tv" for _, screen in to):
                to = [(q, screen) for q, screen in to if screen == "tv"]
        for q, _ in to:
            q.put_nowait(message)
        return sum(bool(screen) for _, screen in to)


def create_app(service: Service | None = None, start_pipeline: bool = True,
               announce_port: int | None = None) -> FastAPI:
    """announce_port: when set, advertise the server on the LAN for the TV app."""
    svc = service or Service(Settings())
    pipeline = Pipeline(svc)
    exporter = Exporter(svc)
    remote = Remote()
    announcer = Announcer()
    web = Publisher(svc, pages_version())
    auto_web = AutoPublisher(web)
    singers = SingerFinder(svc)
    presenter = radio.Presenter(svc)
    inbox = listeners.Inbox(svc)
    review = listeners.ReviewAccess(svc)
    asked = Requests(svc, pages_version())

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_pipeline:
            pipeline.start()
            exporter.start()
            auto_web.start()
            singers.start()
            presenter.start()
            inbox.start()
        if announce_port is not None:
            if svc.settings["tv_discovery"]:
                await announcer.start(
                    announce_port, lan_addresses(), refresh=lambda: lan_addresses()
                )
            else:
                announcer.status = Announcement(ok=False, error="Turned off in Settings")
        try:
            yield
        finally:
            if start_pipeline:
                auto_web.stop()
                singers.stop()
                presenter.stop()
                inbox.stop.set()
                await run_in_threadpool(exporter.stop)
            await announcer.stop()

    app = FastAPI(title="Karaoke", docs_url="/api/docs", lifespan=lifespan)
    app.state.service = svc

    app.add_middleware(PagesHeader, version=pages_version())

    @app.exception_handler(ServiceError)
    async def _service_error(_req: Request, exc: ServiceError):
        if exc.status >= 500:
            log.error("service error", extra={"path": _req.url.path, "error": str(exc)})
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @app.exception_handler(SettingsValidationError)
    async def _settings_error(_req: Request, exc: SettingsValidationError):
        return JSONResponse({"error": "Some settings are invalid", "fields": exc.errors},
                            status_code=400)

    @app.exception_handler(Exception)
    async def _unhandled(req: Request, exc: Exception):
        log.error("unhandled error", extra={"path": req.url.path, "method": req.method},
                  exc_info=exc)
        return JSONResponse({"error": "Something went wrong on the server. "
                                      "Details are in the terminal running karaoke."},
                            status_code=500)

    async def body(req: Request) -> dict[str, Any]:
        try:
            data = await req.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ServiceError("Request body must be JSON") from exc
        if not isinstance(data, dict):
            raise ServiceError("Request body must be a JSON object")
        return data

    # settings ------------------------------------------------------------------------
    @app.get("/api/settings")
    def get_settings():
        return {"values": svc.settings.all(), "schema": Settings.schema(),
                "warnings": svc.settings.load_warnings}

    @app.put("/api/settings")
    async def put_settings(req: Request):
        values = svc.settings.update(await body(req))
        remote.publish({"action": "background"})  # it may have changed
        return {"values": values}

    # songs ---------------------------------------------------------------------------
    @app.get("/api/songs")
    def list_songs(req: Request, q: str = "", language: str = "", singer: str = ""):
        """q: also search, by title, singer or lyrics; found = [{id, line}], the best first.
        language (code) and singer (key): only their songs; filters: what can be chosen."""
        songs, filters = svc.filter_songs(svc.list_songs(), language, singer)
        svc.singer_pictures(songs, filters)
        # runtime: the AI components' state, so the Songs page and the TV can show the
        # one-time download (and its errors) next to the songs waiting for it.
        found = svc.search(q, songs) if q.strip() else None
        return often_asked(req, {"songs": songs, "found": found,
                "filters": filters,
                "runtime": pipeline.runtime.status,
                # Publishing to the web player failed: the Songs page says so (it may have
                # been publishing by itself, with nobody on the Settings page).
                "web_error": web.status.get("error") if web.status["state"] == "error"
                else None,
                "refresh_seconds": svc.settings["song_list_refresh_seconds"],
                "plays_since": svc.db.plays_since(),  # when plays began to be counted
                "tv_songs_per_row": svc.settings["tv_songs_per_row"]})

    @app.get("/api/moods")
    def moods():
        """The sound of each song ({id: visuals.mood}), to find one like another (DJ Mix)."""
        return {"moods": svc.moods()}

    @app.get("/api/radio")
    def radio_clips(req: Request):
        """What the radio's presenter says between the songs (radio.manifest): /radio/<clip>."""
        return often_asked(req, radio.manifest(svc))

    @app.get("/api/radio/presenter")
    def radio_presenter(req: Request):
        """How far speaking everything beforehand is: {state, done, total, error}."""
        news = bulletins.status(svc, include_review=can_review(req, phone=True))
        return private(presenter.status | {"news": news})

    review_cookie = "karaoke_voice_review"

    def can_review(req: Request, *, phone: bool = False, pairing: bool = False) -> bool:
        hosts = {"127.0.0.1", "::1", "localhost"}
        host, client = req.url.hostname, req.client.host if req.client else None
        local = client in hosts and host in hosts
        home = False
        if client and host and not local and (pairing or phone):
            try:
                addresses = (ipaddress.ip_address(client), ipaddress.ip_address(host))
            except ValueError:
                log.warning("Voice review requires a local network address")
                return False
            home = all(
                ip.is_private and not (ip.is_loopback or ip.is_unspecified or ip.is_reserved)
                for ip in addresses
            )
        allowed = local or (home and (pairing or (phone and review.allows(
            req.cookies.get(review_cookie)
        ))))
        return (
            allowed
            and req.headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")
            and (req.method == "GET" or req.headers.get("X-Radio-Studio") == "1")
        )

    def studio(req: Request, *, phone: bool = False, pairing: bool = False) -> None:
        if not can_review(req, phone=phone, pairing=pairing):
            log.warning("Remote voice inbox access refused")
            raise ServiceError("Open Voice inbox on the radio computer or pair this phone.", 403)

    def private(data: dict) -> JSONResponse:
        return JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    @app.get("/api/radio/quality/{name}")
    def news_preview(req: Request, name: str):
        studio(req, phone=True)
        if not re.fullmatch(r"[0-9a-f]{64}\.mp3", name):
            raise ServiceError("Invalid news preview.", 404)
        path = svc.radio_dir / "checks" / "news" / name
        if not path.is_file():
            raise ServiceError("This preview has expired.", 404)
        return FileResponse(path, media_type="audio/mpeg",
                            headers={"Cache-Control": "private, no-store"})

    @app.get("/api/radio/inbox/mobile")
    def phone_inbox(req: Request):
        studio(req, pairing=True)
        return private(review.summary(req.cookies.get(review_cookie)))

    @app.post("/api/radio/inbox/code")
    def pairing_code(req: Request):
        studio(req)
        minutes = svc.settings["radio_listener_pair_minutes"]
        return private({"code": review.issue(), "minutes": minutes})

    @app.post("/api/radio/inbox/pair")
    async def pair_mobile(req: Request):
        studio(req, pairing=True)
        key, seconds = review.pair(str((await body(req)).get("code", "")))
        response = private({"ok": True})
        response.set_cookie(review_cookie, key, max_age=seconds, path="/api/radio/inbox",
                            httponly=True, samesite="strict", secure=req.url.scheme == "https")
        return response

    @app.post("/api/radio/inbox/unpair")
    def unpair_mobile(req: Request):
        studio(req)
        review.revoke()
        return private({"ok": True})

    @app.get("/api/radio/inbox")
    def listener_inbox(req: Request):
        studio(req, phone=True)
        return private(inbox.info() | {"paired": bool(review.active())})

    @app.post("/api/radio/inbox/connect")
    async def connect_bot(req: Request):
        studio(req)
        return await run_in_threadpool(inbox.connect, str((await body(req)).get("token", "")))

    @app.get("/api/radio/inbox/{note}")
    def private_recording(note: int, req: Request):
        studio(req, phone=True)
        return FileResponse(listeners.preview(svc, note), media_type="audio/flac",
                            headers={"Cache-Control": "private, no-store"})

    @app.post("/api/radio/inbox/{note}/{action}")
    def review_note(note: int, action: str, req: Request):
        studio(req, phone=True)
        return listeners.decide(svc, note, action)

    @app.get("/api/radio/weather")
    def radio_weather():
        return radio.weather(svc)

    @app.get("/radio/{name}")
    def radio_clip(name: str):
        """A sentence; another one gets another name."""
        return FileResponse(svc.radio_clip_file(name), media_type="audio/mpeg",
                            headers={"Cache-Control": "max-age=31536000, immutable"})

    @app.get("/api/singers")
    def find_singers(q: str = "", language: str = ""):
        """The singers (of the songs in a language) whose name fits q, in either alphabet."""
        _, filters = svc.filter_songs(svc.list_songs(), language, "")
        svc.singer_pictures([], filters)
        return {"singers": search.singers(q, filters["singers"])}

    @app.get("/singers/{name}")
    def singer_picture(name: str):
        """A singer's picture (singers.py); a new one gets a new name."""
        return FileResponse(svc.singer_picture_file(name),
                            headers={"Cache-Control": "max-age=31536000, immutable"})

    @app.put("/api/singers/{key}/picture")
    def own_singer_picture(key: str, file: Annotated[UploadFile, File()], name: str = ""):
        """Your own picture of a singer (form field: file); key: the song's singer.key. All three
        answer what GET /api/songs/{id} has as singer."""
        svc.own_singer_picture(key, name, file.file)
        return svc.singer_info(key, name or key)

    @app.delete("/api/singers/{key}/picture")
    def refuse_singer_picture(key: str, name: str = ""):
        """"Not this singer": remove the picture found; it isn't looked up again."""
        svc.refuse_singer_picture(key, name)
        return svc.singer_info(key, name or key)

    @app.post("/api/singers/{key}/picture/find")
    def find_singer_picture(key: str, name: str = ""):
        """Look the singer's picture up again now (on Wikipedia, then Deezer)."""
        svc.forget_singer_picture(key)
        try:
            singers.look_up(key, name or key)
        except (OSError, ValueError) as exc:
            raise ServiceError("Wikipedia and Deezer could not be reached. Try again later.",
                               502) from exc
        return svc.singer_info(key, name or key)

    # web player (web.py) ---------------------------------------------------------------
    @app.get("/api/web")
    def web_status():
        """Publishing the songs to the web player: {state: idle | publishing | done | error,
        url, ...}; while publishing, done_bytes of total_bytes and the current file."""
        return web.info()

    @app.post("/api/web/publish")
    def web_publish():
        """Copy the songs that are ready to the web player (in the background)."""
        return web.start()

    @app.get("/api/web/requests")
    def web_requests():
        """The songs visitors of the web player asked for (web.Requests.list)."""
        return asked.list()

    @app.post("/api/web/requests/{video}/add")
    def web_request_add(video: str):
        """Add a requested song to the library, as a pasted link, and take the request off."""
        return asked.add(video)

    @app.delete("/api/web/requests/{video}")
    def web_request_dismiss(video: str):
        return asked.dismiss(video)

    # AI components (downloaded on demand; see runtime.py) ---------------------------
    @app.get("/api/runtime")
    def runtime_status():
        return pipeline.runtime.status

    @app.post("/api/runtime/install")
    def runtime_install():
        """Download / update the AI components now (Settings → Download, or Retry)."""
        from .runtime import RuntimeSetupError

        rt = pipeline.runtime

        def install() -> None:
            try:
                rt.ensure()
            except RuntimeSetupError as exc:  # the status shows it; ensure() logged details
                log.error("AI components download failed", extra={"error": str(exc)})

        threading.Thread(target=install, name="ai-install", daemon=True).start()
        return rt.status

    @app.post("/api/songs/scan")
    async def scan(req: Request):
        data = await body(req)
        folder = data.get("folder")
        return svc.scan_folder(Path(folder) if folder else None)

    @app.post("/api/songs/add")
    async def add_path(req: Request):
        data = await body(req)
        if not data.get("path"):
            raise ServiceError("'path' is required")
        return svc.add_file(Path(data["path"]))

    @app.post("/api/songs/url")
    async def add_url(req: Request):
        """Add a YouTube video or playlist link. Body: {"url": "..."}."""
        data = await body(req)
        if not str(data.get("url") or "").strip():
            raise ServiceError("'url' is required")
        # Reading the link's metadata is network-bound; keep the event loop free.
        return await run_in_threadpool(svc.add_url, str(data["url"]))

    @app.get("/share")
    def share(url: str = "", text: str = "", title: str = ""):
        """Android share-sheet target (see manifest.webmanifest): hand the link to the UI,
        which adds it and shows any error."""
        from urllib.parse import quote

        from .download import find_url

        link = find_url(url) or find_url(text) or find_url(title) or ""
        return RedirectResponse(f"/#/add?url={quote(link, safe='')}", status_code=303)

    @app.get("/add")
    def add_page():
        """The guests' page (the TV's "Add a new song" QR code): paste a link, see the queue."""
        return RedirectResponse("/#/guest", status_code=303)

    @app.post("/api/upload")
    def upload(files: Annotated[list[UploadFile], File()],
               lyrics: Annotated[UploadFile | None, File()] = None):
        if lyrics is not None and len(files) != 1:
            raise ServiceError("Attach a lyrics file only when uploading a single song")
        added = []
        for f in files:
            lyr = (lyrics.filename or "lyrics.txt", lyrics.file) if lyrics else None
            added.append(svc.save_upload(f.filename or "upload", f.file, lyr))
        return {"songs": added}

    @app.get("/api/songs/{song_id}")
    def get_song(song_id: str, play: bool = False):
        return svc.get_song(song_id, fresh_background=play)

    @app.get("/api/songs/{song_id}/share")
    def share_song(song_id: str):
        from urllib.parse import quote, urlsplit

        song = svc.db.song(song_id)
        if not song or song["status"] != "ready":
            raise ServiceError("Choose a song that is ready to play.", 404)
        site = svc.settings["web_url"].rstrip("/")
        if not site or urlsplit(site).scheme not in {"http", "https"}:
            raise ServiceError("Set the web player address in Settings first.", 503)
        url = f"{site}/#/play/{quote(song_id, safe='')}"
        return {"url": url, "qr": qr_svg(url)}

    @app.post("/api/songs/{song_id}/played")
    async def song_played(song_id: str, req: Request):
        """Body: {device: tv | phone | computer | browser}. The song was sung: one more play."""
        data = await body(req)
        return svc.record_play(song_id, str(data.get("device", "")))

    @app.delete("/api/songs/{song_id}")
    def delete_song(song_id: str):
        warning = svc.delete_song(song_id)
        return {"deleted": song_id, "warning": warning}

    @app.post("/api/songs/{song_id}/process")
    async def process(song_id: str, req: Request):
        data = await body(req)
        return svc.process(song_id, data.get("from_step", "extract"))

    @app.put("/api/songs/{song_id}/info")
    async def put_info(song_id: str, req: Request):
        """Body: {title, artist}. The song's title and singer, as listed and searched for."""
        data = await body(req)
        return svc.set_info(song_id, data.get("title"), data.get("artist"))

    @app.put("/api/songs/{song_id}/language")
    async def put_language(song_id: str, req: Request):
        """Body: {language: code or null (find out by listening), source?}. Writes the words
        down again."""
        data = await body(req)
        if "language" not in data:
            raise ServiceError("'language' is required")
        return svc.set_language(song_id, data["language"], data.get("source", "human"))

    @app.put("/api/songs/{song_id}/lyrics")
    async def put_lyrics(song_id: str, req: Request):
        """Save lyrics. Body: {text | lines, source, model?, expected_version?, realign?}.

        External agents should send source="agent", their model id, and the
        expected_version they read, so a concurrent human edit is never overwritten.
        """
        data = await body(req)
        payload = {k: data[k] for k in ("text", "lines") if k in data}
        if not payload:
            raise ServiceError("Send 'text' (one lyric line per line) or timed 'lines'")
        return svc.save_lyrics(song_id, payload, source=data.get("source", "human"),
                               model=data.get("model"),
                               expected_version=data.get("expected_version"),
                               note=data.get("note"), realign=data.get("realign"))

    @app.post("/api/songs/{song_id}/check-words")
    async def check_words(song_id: str, req: Request):
        """Fix misheard words with the song's real lyrics. Body: {text?, source?, model?}.

        Without text the lyrics are looked up online. Agents that found the lyrics send them
        as text with source="agent" and their model id; the app decides what was misheard.
        """
        data = await body(req)
        return svc.check_words(song_id, data.get("text"), data.get("source", "human"),
                               data.get("model"))

    @app.post("/api/songs/{song_id}/lyrics/restore")
    async def restore_lyrics(song_id: str, req: Request):
        data = await body(req)
        try:
            version = int(data.get("version"))
        except (TypeError, ValueError) as exc:
            raise ServiceError("version must be a number") from exc
        return svc.restore_lyrics(song_id, version, data.get("expected_version"))

    @app.put("/api/songs/{song_id}/offset")
    async def put_offset(song_id: str, req: Request):
        data = await body(req)
        try:
            ms = int(data.get("offset_ms"))
        except (TypeError, ValueError) as exc:
            raise ServiceError("offset_ms must be an integer") from exc
        return svc.set_offset(song_id, ms)

    @app.get("/api/songs/{song_id}/lyrics.lrc")
    def export_lrc(song_id: str):
        song = svc.get_song(song_id)
        if not song["lyrics"]:
            raise ServiceError("This song has no lyrics yet", 404)
        lyr = Lyrics.from_dict(song["lyrics"]["data"])
        out = [f"[ti:{song['title']}]"] + ([f"[ar:{song['artist']}]"] if song["artist"] else [])
        for ln in lyr.lines:
            t = (ln.start or 0) + song["offset_ms"] / 1000
            t = max(t, 0)
            out.append(f"[{int(t // 60):02d}:{t % 60:05.2f}]{ln.text}")
        return PlainTextResponse("\n".join(out) + "\n", media_type="text/plain; charset=utf-8")

    # videos to play without Karaoke ---------------------------------------------------
    @app.get("/api/songs/{song_id}/exports")
    def list_exports(song_id: str):
        return svc.list_exports(song_id)

    @app.post("/api/songs/{song_id}/exports")
    async def start_export(song_id: str, req: Request):
        """Make an MP4 with the lyrics in it. Body: {singer: 0..1, offset_ms?}."""
        data = await body(req)
        return svc.start_export(song_id, data.get("singer"), data.get("offset_ms"))

    @app.get("/api/exports/{export_id}/file")
    def export_file(export_id: str):
        path = svc.export_file(export_id)
        return FileResponse(path, media_type="video/mp4", filename=path.name)

    @app.delete("/api/exports/{export_id}")
    def delete_export(export_id: str):
        """Cancel a video being made, or delete a finished one."""
        svc.delete_export(export_id)
        return {"deleted": export_id}

    # playlists: the same on every device that uses this server -------------------
    @app.get("/api/playlists")
    def list_playlists():
        return svc.playlists()

    @app.put("/api/playlists/{playlist_id}")
    async def put_playlist(playlist_id: str, req: Request):
        """Make or change one. Body: {name, songs: [{id, title, artist}]} in playing order."""
        return svc.save_playlist(playlist_id, await body(req))

    @app.delete("/api/playlists/{playlist_id}")
    def delete_playlist(playlist_id: str):
        svc.delete_playlist(playlist_id)
        return {"deleted": playlist_id}

    # behind the lyrics ---------------------------------------------------------------
    @app.get("/api/backgrounds")
    def list_backgrounds(song_id: str | None = None):
        return svc.backgrounds(song_id)

    @app.post("/api/backgrounds")
    def add_background(file: Annotated[UploadFile, File()]):
        """Add a picture or video (form field: file). Returns it, with a notice if it was cut."""
        return svc.add_background(file.filename or "background", file.file)

    @app.delete("/api/backgrounds/{background_id}")
    async def delete_background(background_id: str):
        await run_in_threadpool(svc.delete_background, background_id)
        remote.publish({"action": "background"})
        return {"deleted": background_id}

    @app.put("/api/songs/{song_id}/background")
    async def put_background(song_id: str, req: Request):
        """Body: {background?: id from /api/backgrounds, for_all?, brightness?: 0..1}. A player
        that is open shows it at once."""
        data = await body(req)
        out = await run_in_threadpool(svc.set_background, song_id, data.get("background"),
                                      data.get("for_all"), data.get("brightness"))
        remote.publish({"action": "background"})
        return out

    @app.get("/backgrounds/{background_id}/{name}")
    def background_file(background_id: str, name: str):
        if name not in ("file", "thumb.jpg"):
            raise ServiceError("Unknown file", 404)
        return FileResponse(svc.background_file(background_id, thumb=name == "thumb.jpg"),
                            headers={"Cache-Control": "max-age=604800"})  # it never changes

    @app.get("/api/agent/playbook")
    def playbook():
        """Instructions for external agents; the transcription prompt comes from Settings."""
        return {
            "languages": {code: {"name": x.name, "transcription_prompt": svc.settings[x.prompt]}
                          for code, x in LANGUAGES.items()},
            "steps": ["POST /api/songs/url {url} to add a YouTube video or playlist",
                      "GET /api/songs to list songs, ?q= to find them by title, singer or lyrics",
                      "GET /api/songs/{id} for steps & lyrics",
                      "GET /media/{id}/vocals.mp3 for isolated vocals",
                      "PUT /api/songs/{id}/language {language: code, source: 'agent'} if the "
                      "song's language is wrong; it is written down again",
                      "POST /api/songs/{id}/check-words with the song's real lyrics as text, "
                      "source='agent' and model, to fix misheard words and keep the timing "
                      "(best when the 'correct' step found no lyrics online)",
                      "PUT /api/songs/{id}/lyrics with source='agent', model, "
                      "expected_version, and text or timed lines",
                      "GET /api/backgrounds for what can be behind the lyrics, "
                      "PUT /api/songs/{id}/background {background, for_all?, brightness?} to "
                      "choose it, POST /api/backgrounds (form field: file) to add a picture or "
                      "video",
                      "POST /api/songs/{id}/exports {singer: 0..1} to make an MP4 with the "
                      "lyrics in it; GET the same address for its progress, then "
                      "GET /api/exports/{export_id}/file",
                      "GET /api/playlists for the user's playlists; PUT /api/playlists/{id} "
                      "{name, songs: [{id}]} to make or change one, DELETE to remove it",
                      "GET /api/songs/{id} has the singer's picture as singer; PUT "
                      "/api/singers/{key}/picture (form field: file) to choose one, DELETE "
                      "when it is someone else"],
        }

    # media ---------------------------------------------------------------------------
    @app.get("/media/{song_id}/{name}")
    def media(song_id: str, name: str, request: Request):
        song = svc.get_song(song_id)
        if name == "thumb.jpg":  # made on first request (ffmpeg), then kept on disk
            # no-cache = the TV re-checks the ETag (a cheap 304), so a remade picture shows up.
            thumb = svc.thumbnail(song_id)
            resp = FileResponse(thumb, headers={"Cache-Control": "no-cache"},
                                stat_result=thumb.stat())  # stat now, so the ETag is set
            if request.headers.get("if-none-match") == resp.headers["etag"]:
                return Response(status_code=304, headers={"ETag": resp.headers["etag"],
                                                          "Cache-Control": "no-cache"})
            return resp
        if name == "source":
            path = Path(song["source_path"])
        elif name == "video":
            path = svc.video_path(song)
        elif name == "levels":
            return FileResponse(svc.levels(song_id), headers={"Cache-Control": "no-cache"})
        elif name in ("vocals.mp3", "instrumental.mp3"):
            path = svc.song_dir(song_id) / name
        else:
            raise ServiceError("Unknown media file", 404)
        if not path.exists():
            raise ServiceError("Media file not found; process the song first", 404)
        return FileResponse(path)

    # phone connection & remote -------------------------------------------------------
    @app.get("/api/connect")
    def connect(req: Request):
        """Addresses (with QR codes) for phones, and 'add': the page where guests add songs.
        A computer on two networks has two addresses, and a phone may reach only one of them.
        The address this request came in on goes first: it works for the TV that shows the
        code, so it works for phones on the TV's network."""
        port = req.url.port or 80
        ips = lan_addresses()
        used = (req.scope.get("server") or ("",))[0]
        ips.sort(key=lambda ip: ip != used)  # stable: the others keep their order
        urls = [f"http://{ip}:{port}/" for ip in ips]
        add = f"{urls[0]}add" if urls else None
        st = announcer.status
        return {"urls": urls, "qrs": [qr_svg(u) for u in urls],
                "add": {"url": add, "qr": qr_svg(add)} if add else None,
                "tv": {"announced": st.ok, "name": st.name, "error": st.error,
                       "mdns": st.mdns, "broadcast": st.broadcast}}

    @app.post("/api/remote")
    async def remote_cmd(req: Request):
        data = await body(req)
        if data.get("action") == "state":  # player reporting its state for remotes
            remote.last_state = data
        return {"delivered": remote.publish(data), "tv": "tv" in remote.subscribers.values()}

    @app.get("/api/remote/state")
    def remote_state():
        return remote.last_state

    @app.get("/api/remote/events")
    async def remote_events(req: Request, screen: str = "", name: str = "", display: str = "",
                            screen_id: str = Query("", alias="id")):
        q: asyncio.Queue = asyncio.Queue()
        remote.subscribers[q] = screen
        if screen:
            remote.meta[q] = {
                "id": screen_id[:40] or f"{screen}-{id(q)}",
                "name": name[:60] or ("Karaoke TV" if screen == "tv" else "Karaoke Screen"),
                "display": "1" if display == "1" else "",
            }

        async def stream():
            try:
                yield "retry: 2000\n\n"
                while not await req.is_disconnected():
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=15)
                        yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                    except TimeoutError:
                        yield ": ping\n\n"
            finally:
                remote.subscribers.pop(q, None)
                remote.meta.pop(q, None)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/remote/screens")
    def remote_screens():
        """The Karaoke displays open now (a TV app, the computer's song list): a phone shows
        its "On TV" buttons only while there is one to play on."""
        return {"screens": remote.screens()}

    app.mount("/", Pages(directory=STATIC, html=True), name="static")
    return app
