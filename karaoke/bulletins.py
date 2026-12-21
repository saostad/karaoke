"""One Atlanta schedule and one finished audio file for all the radio players."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np
import soundfile as sf

from . import georgia, radio

if TYPE_CHECKING:
    from .service import Service

log = logging.getLogger(__name__)


def schedule(s: Any, now: int) -> Iterator[tuple[int, int, int]]:
    today = datetime.fromtimestamp(now, georgia.ATL).date()
    times = s["radio_news_times"].split(", ")
    for day in (today - timedelta(days=1), today, today + timedelta(days=1)):
        for slot, clock in enumerate(times):
            at = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=georgia.ATL)
            start = int(at.timestamp())
            end = start + s["radio_news_window"] * 60
            if end > now and datetime.fromtimestamp(start, georgia.ATL) == at:
                yield start, end, slot


def available(svc: Service, now: int) -> list[dict[str, Any]]:
    if not svc.settings["radio_news"]:
        return []
    windows = {start: end for start, end, _ in schedule(svc.settings, now)}
    rows = svc.db.conn().execute(
        "SELECT * FROM bulletins WHERE expires>? AND state='ready' ORDER BY start DESC", (now,)
    )
    return [
        {
            "start": r["start"],
            "end": min(windows[r["start"]], r["expires"]),
            "clip": r["clip"],
            "what": "news",
            "id": r["start"],
        }
        for r in rows
        if r["start"] in windows and (svc.radio_dir / r["clip"]).is_file()
    ]


def status(svc: Service) -> dict[str, Any] | None:
    if not svc.settings["radio_news"] or not svc.settings["radio_on"]:
        return None
    now = int(time.time())
    start, _, _ = next(schedule(svc.settings, now))
    row = svc.db.conn().execute("SELECT * FROM bulletins WHERE start=?", (start,)).fetchone()
    if row:
        return {"start": start, "state": row["state"], **json.loads(row["detail"])}
    return {"start": start, "state": "scheduled"}


def introduction(at: datetime, station: str) -> str:
    """Announce the Atlanta edition, even when recorded ahead of the slot."""
    clock = radio.fa_time(at.hour % 12 or 12, at.minute)
    if at.minute == 30:
        clock = clock.removesuffix(" است.") + "ه و"
    return f"سلام. {clock} از {station}، خبرهای جورجیا رو می‌شنوید."


def speak(p: radio.Presenter, text: str) -> tuple[np.ndarray, int]:
    raw = p.voice(radio.Line("fa", text), p.svc.settings)
    sound, rate = sf.read(io.BytesIO(raw), dtype="float32")
    mix = radio.presenter_mix(p.svc.settings)
    return radio.polish(radio.levelled(sound, rate), rate, mix), rate


def save(p: radio.Presenter, chunks: list[np.ndarray], rate: int, text: str) -> str:
    svc = p.svc
    s = svc.settings
    pause = np.zeros(round(rate * s["radio_news_pause"]), dtype="float32")
    sound = np.concatenate([a for c in chunks for a in (c, pause)][:-1])
    mix = radio.presenter_mix(s)
    key = f"{rate} {mix.gain} {mix.peak} {mix.kbps}".encode()
    name = hashlib.sha256(key + sound.tobytes()).hexdigest()[:16] + ".mp3"
    radio.save(
        radio.presenter_gain(sound, mix.gain, mix.peak),
        rate,
        svc.radio_dir / name,
        peak=mix.peak if mix.gain > 0 else None,
        kbps=mix.kbps,
        trim_db=s["radio_peak_trim_db"],
    )
    svc.db.add_radio_clip(name, "fa", text, s["radio_voice_fa"], p.model or s["radio_voice_fa"])
    return name


def ordered(pool: list[georgia.Story], history: list[dict], pct: int, slot: int):
    seen = {x["key"] for x in history}
    community = sum(x["community"] for x in history)
    # Prefer a mix of providers. Reserve the first suitable cultural story for the evening.
    selected = set()
    for first in (True, False):
        for story in sorted(
            pool, key=lambda x: (slot != 3 and x.community, slot == 3 and not x.community)
        ):
            if story.key in seen or (first and story.source in selected):
                continue
            if story.community:
                if (community + 1) * 100 > (len(history) + 1) * pct:
                    continue
                community += 1
            selected.add(story.source)
            seen.add(story.key)
            yield story


def produce(
    p: radio.Presenter,
    now: int,
    start: int,
    end: int,
    slot: int,
    collect: Callable,
    clock: Callable,
) -> None:
    svc, s = p.svc, p.svc.settings
    details: dict[str, Any] = {
        "model": p.model or s["radio_voice_fa"],
        "provider": "Smart Voices",
        "items": [],
        "skipped": [],
    }

    def update(state: str, clip: str | None = None) -> None:
        svc.db.write(
            "INSERT OR REPLACE INTO bulletins VALUES(?,?,?,?,?,?)",
            (start, end, state, now, clip, json.dumps(details, ensure_ascii=False)),
        )

    update("checking")
    try:
        ts, at, until = (datetime.fromtimestamp(x, georgia.ATL) for x in (now, start, end))
        pool, details["skipped"] = collect(s, ts, at, until, slot)
        previous = svc.db.conn().execute(
            "SELECT detail FROM bulletins WHERE state='ready' AND start>=? AND start<>?",
            (start - s["radio_news_history"] * 86400, start),
        )
        history = [item for row in previous for item in json.loads(row[0])["items"]]
        items = list(ordered(pool, history, s["radio_news_community"], slot))
        if not items:
            log.warning(
                "No recent eligible local stories, regular break",
                extra={"fallback": True, "slot": slot},
            )
            update("empty")
            return
        hello = introduction(at, radio.station("fa", s))
        bye = "این بود خبرهای این ساعتِ جورجیا. برمی‌گردیم به موسیقی."
        details.update(opening=hello, closing=bye)
        update("speaking")
        lead, rate = speak(p, hello)
        tail, tail_rate = speak(p, bye)
        if rate != tail_rate:
            raise ValueError("Voice changed")
        seconds = (len(lead) + len(tail)) / rate + s["radio_news_pause"]
        parts = [lead]
        community_used = False
        for story in items:
            if community_used and story.community:
                continue
            details["draft"] = asdict(story)
            update("speaking")
            chunk, hz = speak(p, story.text)
            if hz != rate:
                raise ValueError("Voice changed")
            total = seconds + len(chunk) / rate + s["radio_news_pause"]
            if total > s["radio_news_ceiling"]:
                break
            seconds = total
            parts.append(chunk)
            details["items"].append(asdict(story))
            community_used |= story.community
            if seconds >= s["radio_news_target"]:
                break
        details.pop("draft", None)
        if len(parts) == 1 or seconds < s["radio_news_minimum"] or int(clock()) >= end:
            log.warning(
                "Insufficient material for a full bulletin, regular break",
                extra={"fallback": True, "slot": slot},
            )
            update("short")
            return
        text = "\n".join([hello, *(x["text"] for x in details["items"]), bye])
        clip = save(p, [*parts, tail], rate, text)
        details["seconds"] = round(seconds, 1)
        update("ready", clip)
    except Exception as exc:
        log.error(
            "News preparation failed, retrying before expiry",
            extra={"cause": type(exc).__name__, "fallback": True, "slot": slot},
        )
        update("error")


def tick(
    p: radio.Presenter, *, collect: Callable = georgia.collect, clock: Callable = time.time
) -> None:
    svc, s = p.svc, p.svc.settings
    if not s["radio_news"] or not s["radio_on"]:
        return
    now = int(clock())
    for start, end, slot in schedule(s, now):
        lead = s["radio_news_early"] if slot in (1, 3) else s["radio_news_lead"]
        if start - now > lead * 60:
            continue
        row = svc.db.conn().execute("SELECT * FROM bulletins WHERE start=?", (start,)).fetchone()
        if row:
            if row["state"] == "ready" and (svc.radio_dir / row["clip"]).is_file():
                continue
            if now - row["checked"] < s["radio_news_retry"] * 60:
                continue
        produce(p, now, start, end, slot, collect, clock)
