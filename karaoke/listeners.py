"""Private listener inbox. Only the studio operator can move a note onto the radio."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import secrets
import ssl
import threading
import time
import urllib.request
from functools import cache
from pathlib import Path
from typing import Any

import certifi
import numpy as np
import soundfile as sf

from . import bulletins, radio, web
from .service import Service, ServiceError

log = logging.getLogger(__name__)
TOKEN = "radio-telegram.key"
RATE = 24000  # web voice format: mono PCM16 WAV
TELEGRAM = "https://api.telegram.org/"
BOT = re.compile(r"[0-9]+:[\w-]+", re.ASCII)
USERNAME = re.compile(r"[a-zA-Z0-9_]+[bB][oO][tT]")


def max_bytes(s: Any) -> int:
    return RATE * 2 * s["radio_listener_seconds"] + 44


@cache
def qr(url: str) -> str:
    import qrcode

    buffer = io.BytesIO()
    qrcode.make(url).save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def bot_id(svc: Service) -> str:
    path = svc.root / TOKEN
    if not path.is_file():
        return ""
    return path.read_text().strip().split(":")[0]


def contact(svc: Service) -> dict[str, Any] | None:
    s = svc.settings
    if not s["radio_listeners"] or not s["radio_on"]:
        return None
    row = (
        svc.db.conn()
        .execute("SELECT username FROM radio_inbox WHERE source=?", (bot_id(svc),))
        .fetchone()
    )
    root = s["web_url"].rstrip("/")
    url = (
        f"https://t.me/{row[0]}?start=radio"
        if row
        else (root + "/voice" if root.startswith("https://") else "")
    )
    if not url:
        return None
    return {
        "url": url,
        "qr": qr(url),
        "seconds": s["radio_listener_seconds"],
        "capacity": s["radio_listener_limit"],
        "every": s["radio_listener_every"],
    }


def available(svc: Service, now: int) -> list[dict[str, Any]]:
    if not svc.settings["radio_listeners"]:
        return []
    life = svc.settings["radio_listener_days"] * 86400
    rows = svc.db.conn().execute(
        "SELECT * FROM listener_notes WHERE status='approved' "
        "AND approved>? AND clip IS NOT NULL ORDER BY approved,id",
        (now - life,),
    )
    return [
        {
            "id": r["id"],
            "what": "listener",
            "clip": r["clip"],
            "start": r["approved"],
            "end": r["approved"] + life,
        }
        for r in rows
        if (svc.radio_dir / r["clip"]).is_file()
    ]


def directory(svc: Service) -> Path:
    return svc.root / "listener-inbox"


def preview(svc: Service, note: int) -> Path:
    row = (
        svc.db.conn()
        .execute(
            "SELECT origin FROM listener_notes WHERE id=? "
            "AND status IN ('pending','approved','producer')",
            (note,),
        )
        .fetchone()
    )
    if row and (path := directory(svc) / (row[0] + ".flac")).is_file():
        return path
    raise ServiceError("This recording is no longer available.", 404)


def decide(svc: Service, note: int, action: str) -> dict:
    if action == "approve":
        if svc.db.conn().execute(
            "SELECT 1 FROM listener_notes WHERE id=? AND status='producer'", (note,)
        ).fetchone():
            raise ServiceError("Producer-only messages cannot be broadcast.", 403)
        preview(svc, note)
        count = svc.db.write(
            "UPDATE listener_notes SET status='approved',approved=? "
            "WHERE id=? AND status='pending'",
            (int(time.time()), note),
        ).rowcount
    elif action == "reject":
        path = preview(svc, note)
        count = svc.db.write(
            "UPDATE listener_notes SET status='rejected',clip=NULL "
            "WHERE id=? AND status IN ('pending','approved','producer')",
            (note,),
        ).rowcount
        if count:
            path.unlink(missing_ok=True)
    else:
        raise ServiceError("Choose approve or reject.")
    if not count:
        raise ServiceError("This voice note has already been reviewed.", 409)
    return {"ok": True}


def ingest(svc: Service, origin: str, data: bytes) -> None:
    """Decode only our own WAV wire format or Telegram Ogg/Opus. Never keep sender details."""
    s = svc.settings
    # Preserve the audience before hashing the key. Only pending notes can be approved.
    status = "producer" if origin.startswith("voice/producer-") else "pending"
    key = hashlib.sha256(origin.encode()).hexdigest()
    if svc.db.conn().execute("SELECT 1 FROM listener_notes WHERE origin=?", (key,)).fetchone():
        return
    if not data or len(data) > max_bytes(s):
        raise ServiceError("Voice note exceeds the inbox limit.", 413)
    try:
        with sf.SoundFile(io.BytesIO(data)) as f:
            if (f.format, f.subtype) not in (("WAV", "PCM_16"), ("OGG", "OPUS")) or f.channels != 1:
                raise ServiceError("Unsupported voice recording.")
            if (
                f.samplerate not in (RATE, 48000)
                or not 0 < len(f) <= s["radio_listener_seconds"] * f.samplerate
            ):
                raise ServiceError("Check the recording length and sample rate.")
            raw = f.read(len(f), dtype="float32")
            if len(raw) != len(f):
                raise ServiceError("Incomplete voice note.")
            sound = radio.levelled(raw, f.samplerate)
            rate = f.samplerate
    except (sf.LibsndfileError, radio.Refused) as exc:
        log.error("Unreadable voice note", extra={"cause": type(exc).__name__})
        raise ServiceError("This voice note is silent or unreadable.") from exc
    folder = directory(svc)
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / (key + ".flac")
    temp = path.with_suffix(".part")
    sf.write(temp, sound, rate, format="FLAC")
    temp.replace(path)
    svc.db.write(
        "INSERT OR IGNORE INTO listener_notes(origin,received,status,duration) "
        "VALUES(?,?,?,?)",
        (key, int(time.time()), status, len(sound) / rate),
    )


def prepare(p: radio.Presenter) -> None:
    svc, s = p.svc, p.svc.settings
    if not s["radio_listeners"]:
        return
    cutoff = int(time.time()) - s["radio_listener_days"] * 86400
    rows = svc.db.conn().execute("SELECT * FROM listener_notes WHERE status='approved'").fetchall()
    for row in rows:
        if row["approved"] <= cutoff:
            decide(svc, row["id"], "reject")
            continue
        if row["clip"] and (svc.radio_dir / row["clip"]).is_file():
            continue
        intro = s["radio_listener_intro"]
        opening, rate = bulletins.speak(p, intro)
        sound, hz = sf.read(preview(svc, row["id"]), dtype="float32")
        if rate != hz:
            sound = np.interp(
                np.arange(round(len(sound) * rate / hz)) * hz / rate, np.arange(len(sound)), sound
            ).astype("float32")
        name = bulletins.save(p, [opening, sound], rate, intro)
        svc.db.write(
            "UPDATE listener_notes SET clip=?,model=?,intro=? WHERE id=? AND status='approved'",
            (name, p.model or s["radio_voice_fa"], intro, row["id"]),
        )


class Telegram:
    def __init__(self, token: str, timeout: int):
        if not BOT.fullmatch(token):
            raise ServiceError("Check the bot token from BotFather.")
        self.token, self.timeout = token, timeout

    def call(self, method: str, **fields: Any) -> Any:
        request = urllib.request.Request(
            f"{TELEGRAM}bot{self.token}/{method}",
            json.dumps(fields).encode(),
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(
            request,
            timeout=self.timeout,
            context=ssl.create_default_context(cafile=certifi.where()),
        ) as r:
            result = json.load(r)
        if not result.get("ok"):
            raise ServiceError("Telegram declined the request. Check your bot.", 502)
        return result["result"]

    def identity(self) -> str:
        me = self.call("getMe")
        if (
            not me["is_bot"]
            or str(me["id"]) != self.token.split(":")[0]
            or not USERNAME.fullmatch(me["username"])
        ):
            raise ServiceError("Check your Telegram bot identity.")
        if self.call("getWebhookInfo")["url"]:
            raise ServiceError("This bot already has a webhook. Use a dedicated radio bot.", 409)
        return me["username"]

    def download(self, voice: dict, limit: int) -> bytes:
        path = self.call("getFile", file_id=voice["file_id"])["file_path"]
        if not re.fullmatch(r"voice/[\w-]+\.(oga|ogg|opus)", path):
            raise ServiceError("Telegram did not provide a voice note.")
        with urllib.request.urlopen(
            f"{TELEGRAM}file/bot{self.token}/{path}",
            timeout=self.timeout,
            context=ssl.create_default_context(cafile=certifi.where()),
        ) as r:
            return r.read(limit + 1)


class ReviewAccess:
    """One home phone can review recordings. Pairing and revocation stay on the Mac."""

    def __init__(self, svc: Service):
        self.svc = svc
        self.lock = threading.Lock()
        self.pending: tuple[str, float] | None = None

    def issue(self) -> str:
        with self.lock:
            code = f"{secrets.randbelow(10**8):08}"
            expires = time.time() + self.svc.settings["radio_listener_pair_minutes"] * 60
            self.pending = (code, expires)
            return code

    def pair(self, code: str) -> tuple[str, int]:
        with self.lock:
            # One attempt consumes the code, including a wrong attempt.
            pending, self.pending = self.pending, None
            if (not pending or time.time() >= pending[1] or not code.isascii()
                    or not secrets.compare_digest(pending[0], code)):
                log.warning("Voice inbox pairing rejected")
                raise ServiceError("Request a new code in the computer’s Voice inbox.", 403)
            key = secrets.token_urlsafe(32)
            seconds = self.svc.settings["radio_listener_review_days"] * 86400
            self.svc.db.write(
                "INSERT OR REPLACE INTO listener_reviewer VALUES(1,?,?)",
                (hashlib.sha256(key.encode()).hexdigest(), int(time.time()) + seconds),
            )
            return key, seconds

    def revoke(self) -> None:
        with self.lock:
            self.pending = None
            self.svc.db.write("DELETE FROM listener_reviewer")

    def active(self) -> str | None:
        row = self.svc.db.conn().execute(
            "SELECT digest FROM listener_reviewer WHERE expires>?", (int(time.time()),)
        ).fetchone()
        return row[0] if row else None

    def allows(self, key: str | None) -> bool:
        if not key:
            return False
        digest = self.active()
        supplied = hashlib.sha256(key.encode()).hexdigest()
        return bool(digest and secrets.compare_digest(digest, supplied))

    def summary(self, key: str | None) -> dict:
        allowed = self.allows(key)
        result = {"paired": allowed, "enabled": self.svc.settings["radio_listeners"]}
        if allowed:
            result["pending"] = self.svc.db.conn().execute(
                "SELECT COUNT(*) FROM listener_notes WHERE status IN ('pending','producer')"
            ).fetchone()[0]
            result["poll"] = self.svc.settings["radio_listener_poll"]
        return result


class Inbox:
    def __init__(self, svc: Service):
        self.svc = svc
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.errors: dict[str, str] = {}

    def connect(self, token: str) -> dict:
        with self.lock:
            try:
                name = Telegram(token, self.svc.settings["web_publish_timeout"]).identity()
                path = self.svc.root / TOKEN
                tmp = path.with_suffix(".tmp")
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                    f.write(token)
                tmp.replace(path)
                self.identify(token.split(":")[0], name)
            except Exception as exc:
                log.error("Bot connection failed", extra={"cause": type(exc).__name__})
                if isinstance(exc, ServiceError):
                    raise
                raise ServiceError(
                    "Could not connect. Check the bot token and Telegram.", 502
                ) from None
        return {"username": name}

    def identify(self, source: str, name: str) -> None:
        self.svc.db.write(
            "INSERT INTO radio_inbox VALUES(?,0,?) ON CONFLICT(source) "
            "DO UPDATE SET username=excluded.username",
            (source, name),
        )

    def info(self) -> dict:
        rows = self.svc.db.conn().execute(
            "SELECT id,received,status,duration,clip IS NOT NULL AS ready,model "
            "FROM listener_notes "
            "WHERE status IN ('approved','pending','producer') ORDER BY received DESC,id DESC"
        )
        return {
            "notes": [dict(row) for row in rows],
            "errors": list(self.errors.values()),
            "contact": contact(self.svc),
        }

    def space(self) -> int:
        count = (
            self.svc.db.conn()
            .execute(
                "SELECT COUNT(*) FROM listener_notes "
                "WHERE status IN ('approved','pending','producer')"
            )
            .fetchone()[0]
        )
        return self.svc.settings["radio_listener_limit"] - count

    def telegram(self) -> None:
        with self.lock:
            if not (source := bot_id(self.svc)):
                return
            token = (self.svc.root / TOKEN).read_text().strip()
            bot = Telegram(token, self.svc.settings["web_publish_timeout"])
            row = (
                self.svc.db.conn()
                .execute("SELECT cursor FROM radio_inbox WHERE source=?", (source,))
                .fetchone()
            )
            if not row:
                self.identify(source, bot.identity())
            self.receive(bot, source, row[0] if row else 0)

    def receive(self, bot: Telegram, source: str, cursor: int) -> None:
        s = self.svc.settings
        updates = bot.call("getUpdates", offset=cursor, allowed_updates=["message"])
        for update in updates:
            msg = update.get("message", {})
            voice = msg.get("voice")
            if (
                voice
                and msg["chat"]["type"] == "private"
                and not msg["from"]["is_bot"]
                and "forward_origin" not in msg
            ):
                if self.space() <= 0:
                    raise ServiceError("Inbox full. Review or remove voice notes.", 409)
                try:
                    if voice["duration"] > s["radio_listener_seconds"] or voice.get(
                        "file_size", 0
                    ) > max_bytes(s):
                        raise ServiceError("Telegram recording exceeds the voice note limit.")
                    ingest(
                        self.svc,
                        f"telegram/{source}/{voice['file_unique_id']}",
                        bot.download(voice, max_bytes(s)),
                    )
                except ServiceError as exc:
                    if exc.status >= 500:
                        raise
                    self.invalid("Telegram", exc)
            self.svc.db.write(
                "UPDATE radio_inbox SET cursor=? WHERE source=?", (update["update_id"] + 1, source)
            )

    def invalid(self, channel: str, error: ServiceError) -> None:
        log.error(
            "Discarded invalid listener submission", extra={"fallback": True, "channel": channel}
        )
        self.errors["invalid"] = f"{channel} recording skipped. {error}"

    def website(self) -> None:
        s = self.svc.settings
        if not s["web_url"]:
            return
        site = web.Website(s["web_url"], web.publish_key(self.svc.root), s["web_publish_timeout"])
        keys = site._call("GET", "/voice")["keys"]
        for key in keys:
            if self.space() <= 0:
                raise ServiceError("Inbox full. Review or remove voice notes.", 409)
            if not re.fullmatch(r"voice/(?:producer-)?[a-f0-9-]+", key):
                raise ServiceError("Invalid web voice ID.", 502)
            audio = base64.b64decode(site._call("GET", "/" + key)["audio"], validate=True)
            try:
                ingest(self.svc, key, audio)
            except ServiceError as exc:
                self.invalid("Web", exc)
            site._call(
                "POST",
                "/voice/delete",
                json.dumps({"key": key}).encode(),
                {"Content-Type": "application/json"},
            )

    def start(self) -> None:
        self.stop.clear()
        threading.Thread(target=self.loop, name="listener-inbox", daemon=True).start()

    def loop(self) -> None:
        s = self.svc.settings
        while not self.stop.wait(s["radio_listener_poll"]):
            if not s["radio_listeners"]:
                continue
            for channel, poll in (("Telegram", self.telegram), ("Website", self.website)):
                try:
                    poll()
                    self.errors.pop(channel, None)
                except Exception as exc:
                    log.error(
                        "Listener inbox unavailable, retry scheduled",
                        extra={"channel": channel, "fallback": True, "cause": type(exc).__name__},
                    )
                    self.errors[channel] = (
                        str(exc)
                        if isinstance(exc, ServiceError)
                        else (
                            f"Check {channel} connectivity and credentials. Retrying automatically."
                        )
                    )
