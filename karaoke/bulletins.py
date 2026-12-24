"""One Atlanta schedule and one finished audio file for all the radio players."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np
import soundfile as sf

from . import georgia, news_quality, radio

if TYPE_CHECKING:
    from .service import Service

log = logging.getLogger(__name__)
RETIRED_SOURCES = {"GDOT", "MARTA"}


def calendar_rules(s: Any) -> dict:
    return {"tomorrow": s["radio_news_tomorrow"], "limit": s["radio_news_events"],
            "ahead": s["radio_news_ahead"]}


def current(row: Any, s: Any) -> bool:
    detail = json.loads(row["detail"])
    if row["state"] == "ready" and detail.get("calendar") != calendar_rules(s):
        return False
    return not any(
        x["source"] in RETIRED_SOURCES or
        (not s["radio_news_highlights"] and x["source"] in georgia.HIGHLIGHTS) or
        (x["source"] == "NWS" and "سانتی" in x.get("text", ""))
        for x in detail.get("items", [])
    )


def schedule(s: Any, now: int) -> Iterator[tuple[int, int, int]]:
    local = datetime.fromtimestamp(now, georgia.ATL)
    if s["radio_news_times"] == "hourly":
        # Walk instants, not wall hours. Atlanta skips 02:00 in spring and
        # has two distinct 01:00 editions in fall, each with its own ID.
        first = int(local.replace(minute=0, second=0, microsecond=0).timestamp())
        parts = [int(pair.split("=")[0]) for pair in s["radio_schedule"].split(",")]
        for start in range(first, first + 86400, 3600):
            end = start + s["radio_news_window"] * 60
            if end <= now:
                continue
            hour = datetime.fromtimestamp(start, georgia.ATL).hour
            part = next((i for i in reversed(range(len(parts))) if hour >= parts[i]), -1)
            # Evening and overnight share the culture desk.
            yield start, end, {"morning": 0, "noon": 1, "afternoon": 2}.get(radio.PARTS[part], 3)
        return
    today = local.date()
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
        if r["start"] in windows
        and news_quality.usable(r, svc.settings)
        and current(r, svc.settings)
        and (svc.radio_dir / r["clip"]).is_file()
    ]


def status(svc: Service, *, include_review: bool = False) -> dict[str, Any] | None:
    if not svc.settings["radio_news"] or not svc.settings["radio_on"]:
        return None
    now = int(time.time())
    start, _, _ = next(schedule(svc.settings, now))
    row = svc.db.conn().execute("SELECT * FROM bulletins WHERE start=?", (start,)).fetchone()
    result = {"start": start, "state": "scheduled"}
    if row and current(row, svc.settings):
        if row["state"] != "ready" or news_quality.usable(row, svc.settings):
            result.update(json.loads(row["detail"]), state=row["state"])
    result["withheld"] = len(result.get("review", []))
    if not include_review:
        result.pop("review", None)
        result.pop("draft", None)
    elif svc.settings["radio_news_review"] and not result.get("review"):
        prior = svc.db.conn().execute(
            "SELECT start, detail FROM bulletins WHERE start<? AND start>=? "
            "AND json_array_length(detail, '$.review')>0 ORDER BY start DESC LIMIT 1",
            (start, now - svc.settings["radio_news_history"] * 86400),
        ).fetchone()
        if prior:
            result.update(review=json.loads(prior["detail"])["review"], review_start=prior["start"])
    return result


def introduction(at: datetime, station: str) -> str:
    """Announce the Atlanta edition, even when recorded ahead of the slot."""
    edition = radio.fa_time(at.hour % 12 or 12, at.minute).removesuffix(" است.")
    return f"سلام. از {station}، اخبار {edition} به وقت آتلانتا رو می‌شنوید."


def speak(p: radio.Presenter, text: str) -> tuple[np.ndarray, int]:
    line = radio.Line("fa", text)
    raw = p.voice(line, p.svc.settings)
    sound, rate = sf.read(io.BytesIO(raw), dtype="float32")
    mix = radio.presenter_mix(p.svc.settings)
    return p.finish(line, radio.levelled(sound, rate), rate, mix), rate


def save(p: radio.Presenter, chunks: list[np.ndarray], rate: int, text: str) -> str:
    svc = p.svc
    s = svc.settings
    pause = np.zeros(round(rate * s["radio_news_pause"]), dtype="float32")
    if any(chunk.ndim == 2 for chunk in chunks):
        pause = np.repeat(pause[:, None], 2, axis=1)
        chunks = [np.repeat(c[:, None], 2, axis=1) if c.ndim == 1 else c for c in chunks]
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


def ordered(
    pool: list[georgia.Story], history: list[dict], pct: int, slot: int, *,
    repeats: bool = False, airings: int | None = None, since: int = 0,
):
    # History only ranks this hour's verified feed. Never replay archived text,
    # including expired forecasts and cancelled events.
    history = [item for item in history if item.get("source") not in RETIRED_SOURCES]
    last = {item["key"]: (i, item.get("text")) for i, item in enumerate(history)}
    community = sum(x["community"] for x in history)
    # A confirmed story may return, but not every hour. Forecasts are always current.
    aired = Counter((x["key"], x.get("text")) for x in history if x.get("start", 0) >= since)
    seen: set[str] = set()
    fresh, previous = [], []
    for story in pool:
        if story.source in RETIRED_SOURCES or story.key in seen:
            continue
        # A recurring event can appear on several dates. Keep its next occurrence.
        seen.add(story.key)
        past = last.get(story.key)
        if past is None or (past[1] is not None and past[1] != story.text):
            fresh.append(story)
        elif repeats and (airings is None or story.source == "NWS"
                          or aired[story.key, story.text] < airings):
            previous.append(story)
    # Give new headline events a turn before routine outings, then rotate as usual.
    fresh.sort(key=lambda x: x.source not in georgia.HIGHLIGHTS)
    previous.sort(key=lambda x: last[x.key][0])
    # Within each desk, favor updates and rotate sources before taking a second
    # item from one calendar. Several parks can advertise the same activity.
    seen.clear()
    activities: set[str] = set()
    for events_first in (True, False):
        choices = [
            x for x in fresh + previous if bool(x.activity or x.community) == events_first
        ]
        choices.sort(key=lambda x: x.community != (slot == 3))
        selected = set()
        for first in (True, False):
            for story in choices:
                if story.key in seen or story.activity in activities:
                    continue
                if first and story.source in selected:
                    continue
                if story.community:
                    if (community + 1) * 100 > (len(history) + 1) * pct:
                        continue
                    community += 1
                selected.add(story.source)
                if story.activity:
                    activities.add(story.activity)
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
        "calendar": calendar_rules(s),
        "items": [],
        "skipped": [],
    }

    def update(state: str, clip: str | None = None) -> None:
        svc.db.write(
            "INSERT OR REPLACE INTO bulletins VALUES(?,?,?,?,?,?)",
            (start, end, state, now, clip, json.dumps(details, ensure_ascii=False)),
        )

    update("checking")
    reviewer = None
    try:
        ts, at, until = (datetime.fromtimestamp(x, georgia.ATL) for x in (now, start, end))
        pool, details["skipped"] = collect(s, ts, at, until, slot)
        previous = svc.db.conn().execute(
            "SELECT start, detail FROM bulletins WHERE state='ready' "
            "AND start>=? AND start<? ORDER BY start",
            (start - s["radio_news_history"] * 86400, start),
        )
        history = [item | {"start": row["start"]}
                   for row in previous for item in json.loads(row["detail"])["items"]]
        items = list(ordered(pool, history, s["radio_news_community"], slot,
                             repeats=s["radio_news_repeats"],
                             airings=s["radio_news_airings"], since=start - 86400))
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
        reviewer = news_quality.Reviewer(p, details) if s["radio_news_review"] else None

        def take(text):
            return reviewer.take(text) if reviewer else speak(p, text)

        greeting = take(hello)
        closing = take(bye)
        if greeting is None or closing is None:
            log.warning("News framing failed review, regular break", extra={"fallback": True})
            update("unverified")
            return
        lead, rate = greeting
        tail, tail_rate = closing
        if rate != tail_rate:
            raise ValueError("Voice changed")
        seconds = (len(lead) + len(tail)) / rate + s["radio_news_pause"]
        parts = [lead]
        community_used = False
        # Give the first outing its usual position. Offer a second only after
        # the other headlines, and count only audio that actually made the cut.
        outings = [x for x in items if x.activity]
        other = [x for x in items if not x.activity]
        events_used = 0
        for story in outings[:1] + other + outings[1:]:
            if community_used and story.community:
                continue
            if story.activity and (events_used >= details["calendar"]["limit"] or
                                   (details["items"] and details["items"][-1]["activity"])):
                continue
            details["draft"] = asdict(story)
            update("speaking")
            if int(clock()) >= end:
                break
            item = take(story.text)
            if item is None:
                continue
            chunk, hz = item
            if hz != rate:
                raise ValueError("Voice changed")
            total = seconds + len(chunk) / rate + s["radio_news_pause"]
            if total > s["radio_news_ceiling"]:
                if seconds >= s["radio_news_minimum"] and len(parts) > 1:
                    break
                continue
            seconds = total
            parts.append(chunk)
            details["items"].append(asdict(story))
            events_used += bool(story.activity)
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
        if reviewer:
            reviewer.finish()
        clip = save(p, [*parts, tail], rate, text)
        details["seconds"] = round(seconds, 1)
        update("ready", clip)
    except Exception as exc:
        log.error(
            "News preparation failed, retrying before expiry",
            extra={"cause": type(exc).__name__, "fallback": True, "slot": slot},
        )
        details["issue"] = ("Check AvazNevis, AvaSanj and Smart Voices on the radio computer."
                            if s["radio_news_review"] else "Check Smart Voices and the news feeds.")
        update("error")
    finally:
        if reviewer:
            reviewer.listener.close()


def tick(
    p: radio.Presenter, *, collect: Callable = georgia.collect, clock: Callable = time.time
) -> None:
    svc, s = p.svc, p.svc.settings
    if not s["radio_news"] or not s["radio_on"]:
        return
    now = int(clock())
    for start, end, slot in schedule(s, now):
        early = s["radio_news_times"] != "hourly" and slot in (1, 3)
        lead = s["radio_news_early"] if early else s["radio_news_lead"]
        if start - now > lead * 60:
            continue
        row = svc.db.conn().execute("SELECT * FROM bulletins WHERE start=?", (start,)).fetchone()
        if row and current(row, s):
            if (row["state"] == "ready" and news_quality.usable(row, s)
                    and (svc.radio_dir / row["clip"]).is_file()):
                continue
            if now - row["checked"] < s["radio_news_retry"] * 60:
                continue
        produce(p, now, start, end, slot, collect, clock)
        # An engine update can take minutes to record the remaining station clips.
        # Expose verified news or withdraw a failed edition before that work begins.
        if s["radio_news_review"]:
            svc.radio_mark = radio.mark(svc)
