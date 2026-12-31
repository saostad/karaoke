"""One Atlanta schedule and one finished audio file for all the radio players."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np
import soundfile as sf

from . import georgia, news_quality, radio, ravi, sports, weather_alerts

if TYPE_CHECKING:
    from .service import Service

log = logging.getLogger(__name__)
RETIRED_SOURCES = {"GDOT", "MARTA", "AAA"}
CULTURE = "و حالا، از برنامه‌های فرهنگیِ جورجیا بشنوید."
EVENTS = "و حالا، از برنامه‌های پیش رو در جورجیا بشنویم."
SPORTS = "و حالا بشنوید از دنیای ورزش."
OUTDOORS = {"پیاده‌روی", "پرنده‌نگری", "رصد آسمان شب", "تیراندازی با کمان"}


def notice(details: dict, message: str) -> None:
    log.warning(message, extra={"fallback": True})
    details.setdefault("notices", []).append(message)


def calendar_rules(s: Any) -> dict:
    rules = {"tomorrow": s["radio_news_tomorrow"], "limit": s["radio_news_events"],
             "ahead": s["radio_news_ahead"], "alerts": s["radio_news_alerts"],
             "brief": s["radio_news_brief"],
             "pause": s["radio_news_pause"], "section": s["radio_news_section_pause"]}
    rules.update(sports=s["radio_news_sports"], national=s["radio_news_national"])
    if s["radio_voice_fa"] == "pokka-ravi":
        rules["advice_pause"] = s["radio_news_advice_pause"]
    return rules


def current(row: Any, s: Any) -> bool:
    detail = json.loads(row["detail"])
    if row["state"] == "ready" and detail.get("calendar") != calendar_rules(s):
        return False
    return not any(
        x["source"] in RETIRED_SOURCES or
        (not s["radio_news_highlights"] and x["source"] in georgia.HIGHLIGHTS
         and x.get("activity") not in sports.GAMES) or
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
    active = alert_ids(svc, now)
    rows = svc.db.conn().execute(
        "SELECT * FROM bulletins WHERE expires>? AND state='ready' ORDER BY start DESC", (now,)
    )
    out, on_air = [], False
    for r in rows:
        urgent = json.loads(r["detail"]).get("urgent")
        # Whatever is newer already says the warnings that are still in effect.
        if (urgent and on_air
                or active is not None and cancelled(r, active)
                or not urgent and r["start"] not in windows
                or not news_quality.usable(r, svc.settings)
                or not current(r, svc.settings)
                or not (svc.radio_dir / r["clip"]).is_file()):
            continue
        on_air |= r["start"] <= now
        out.append({
            "start": r["start"],
            "end": r["expires"] if urgent else min(windows[r["start"]], r["expires"]),
            "clip": r["clip"],
            "what": "news",
            "id": r["start"],
        })
    return out


def watch(svc: Service, now: int, get: Callable[[str], str] | None = None) -> None:
    """Read the active weather alerts again when it is time."""
    s, last = svc.settings, svc.weather_alerts
    if not s["radio_news_alerts"]:
        svc.weather_alerts = {"checked": 0, "raw": None, "issue": None}
        return
    if now - last["checked"] < s["radio_news_alert_seconds"]:
        return
    try:
        raw = get(weather_alerts.URL) if get else georgia.fetch(weather_alerts.URL, s)
        weather_alerts.stories(raw, datetime.fromtimestamp(now, georgia.ATL))
        svc.weather_alerts = {"checked": now, "raw": raw, "issue": None}
    except Exception as exc:
        log.error("Weather alerts unavailable, retrying",
                  extra={"fallback": True, "cause": type(exc).__name__})
        svc.weather_alerts = {
            "checked": now, "raw": None,
            "issue": "Weather alerts unavailable. Retrying automatically."}


def active_alerts(svc: Service, now: int, air: int | None = None) -> list[georgia.Story] | None:
    """None when the feed can't be read: unknown is not the same as no alerts."""
    raw = svc.weather_alerts["raw"]
    if raw is None:
        return None
    return weather_alerts.stories(raw, *(
        datetime.fromtimestamp(x, georgia.ATL) for x in (now, air or now)))


def alert_ids(svc: Service, now: int) -> set[str] | None:
    active = active_alerts(svc, now)
    return None if active is None else {i for x in active for i in x.alerts}


def cancelled(row: Any, active: set[str]) -> bool:
    """It says an alert that is over."""
    return any(x.get("alerts") and active.isdisjoint(x["alerts"])
               for x in json.loads(row["detail"])["items"])


def outdated(svc: Service, row: Any, now: int) -> bool:
    """The alerts changed since this bulletin was recorded. One on the air changes only when
    it is no longer true: new warnings have their own, and the rest wait for the next hour."""
    if row["expires"] <= now:
        return True
    active = active_alerts(svc, now, row["start"])
    if active is None:
        return False
    return cancelled(row, {i for x in active for i in x.alerts}) or (
        now < row["start"] and
        json.loads(row["detail"]).get("active", []) != [x.text for x in active])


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
    if svc.settings["radio_news_alerts"]:
        urgent = svc.db.conn().execute(
            "SELECT state, detail FROM bulletins WHERE start<=? AND expires>? "
            "AND json_extract(detail, '$.urgent') ORDER BY start DESC LIMIT 1", (now, now)
        ).fetchone()
        failed = urgent and {
            "error": json.loads(urgent["detail"]).get("issue"),
            "unverified": "Severe warning withheld. Its reading failed review. Retrying.",
        }.get(urgent["state"])
        result["alerts"] = {"issue": svc.weather_alerts["issue"] or failed,
                            "items": [x.text for x in active_alerts(svc, now) or []]}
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


def introduction(at: datetime, station: str, *, voice: str = "") -> str:
    """Announce the Atlanta edition, even when recorded ahead of the slot."""
    edition = radio.fa_time(at.hour % 12 or 12, at.minute).removesuffix(" است.")
    if voice == "pokka-ravi":
        return news_quality.paused_introduction(station, edition.removeprefix("ساعت "))
    return f"سلام. از {station}، اخبار {edition} به وقت آتلانتا رو می‌شنوید."


def speak(p: radio.Presenter, text: str) -> tuple[np.ndarray, int]:
    s = p.svc.settings
    if s["radio_voice_fa"] == "pokka-ravi":
        text = ravi.reading(text)
        if parts := ravi.warning_parts(text):
            # Give the lead a real sentence ending before adding the pause.
            lead, rate = _speak_line(p, parts[0])
            advice, hz = _speak_line(p, parts[1])
            if rate != hz or lead.shape[1:] != advice.shape[1:]:
                raise radio.VoiceError("Check the warning audio formats in Smart Voices.")
            gap = round(rate * s["radio_news_advice_pause"])
            silence = np.zeros((gap, *lead.shape[1:]), dtype=lead.dtype)
            return np.concatenate((lead, silence, advice)), rate
    return _speak_line(p, text)


def _speak_line(p: radio.Presenter, text: str) -> tuple[np.ndarray, int]:
    line = radio.Line("fa", text)
    raw = p.voice(line, p.svc.settings)
    sound, rate = sf.read(io.BytesIO(raw), dtype="float32")
    mix = radio.presenter_mix(p.svc.settings)
    return p.finish(line, radio.levelled(sound, rate), rate, mix), rate


def save(
    p: radio.Presenter, chunks: list[np.ndarray], rate: int, text: str, *,
    gaps: list[float] | None = None,
) -> str:
    svc = p.svc
    s = svc.settings
    if any(chunk.ndim == 2 for chunk in chunks):
        chunks = [np.repeat(c[:, None], 2, axis=1) if c.ndim == 1 else c for c in chunks]
    if gaps is None:
        gaps = [s["radio_news_pause"]] * (len(chunks) - 1)
    pieces = [chunks[0]]
    for delay, chunk in zip(gaps, chunks[1:], strict=True):
        pieces.append(np.zeros((round(rate * delay), *chunk.shape[1:]), dtype="float32"))
        pieces.append(chunk)
    sound = np.concatenate(pieces)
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
        scripts = {story.text, *story.shorter}
        if past is None or (past[1] is not None and past[1] not in scripts):
            fresh.append(story)
        elif repeats and (airings is None or story.source == "NWS"
                          or sum(aired[story.key, text] for text in scripts) < airings):
            previous.append(story)
    # Give new headline events a turn before routine outings, then rotate as usual.
    fresh.sort(key=lambda x: x.source not in georgia.HIGHLIGHTS and x.activity not in sports.GAMES)
    previous.sort(key=lambda x: last[x.key][0])
    # Retain alternates in the same sport in case a name or score fails review.
    # Fresh Georgia games lead; rotate to fresh national scores before repeats.
    for group in (fresh, previous):
        games = [x for x in group if x.activity in sports.GAMES]
        yield from sorted(games, key=lambda x: not x.local_team)
    # Within each desk, favor updates and rotate sources before taking a second
    # item from one calendar. Several parks can advertise the same activity.
    seen.clear()
    activities: set[str] = set()
    for events_first in (True, False):
        choices = [
            x for x in fresh + previous if x.activity not in sports.GAMES
            and bool(x.activity or x.community) == events_first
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


def sections(
    alerts: list[georgia.Story], items: list[georgia.Story], s: Any,
) -> Iterator[tuple[str, georgia.Story]]:
    """Group related headlines, preserving their rotation within each group."""
    mode = s["radio_news_brief"]
    brief = mode == "always" or (mode == "alerts" and bool(alerts))
    for story in alerts:
        yield "weather", story
    for story in items:
        if story.source == "NWS":
            if brief and story.brief:
                story = replace(story, text=story.brief, shorter=())
            yield "weather", story
    if s["radio_news_sports"]:
        for story in items:
            if story.activity in sports.GAMES:
                yield "sports", story
    for story in items:
        if not story.activity and story.source != "NWS":
            yield "local", story
    for story in items:
        if story.activity and story.activity not in sports.GAMES:
            yield "events", story


def sports_block(games: list[georgia.Story], take: Callable, budget: float, pause: float,
                 rate: int, details: dict, expired: Callable[[], bool]):
    """Reserve one complete, checked sports item before optional stories consume the time."""
    if not games or expired():
        return None
    if budget <= 0:
        notice(details, "Weather alerts used the time available for sports.")
        return None
    intro = take(SPORTS)
    if not intro:
        notice(details, "Sports introduction failed review. Sports withheld.")
        return None
    if intro[1] != rate:
        raise ValueError("Voice changed")
    lead = len(intro[0]) / rate + pause
    if lead < budget:
        for story in games:
            for text in dict.fromkeys((story.text, *story.shorter)):
                if expired():
                    return None
                sound = take(text)
                if not sound:
                    continue
                if sound[1] != rate:
                    raise ValueError("Voice changed")
                duration = lead + len(sound[0]) / rate
                if duration <= budget:
                    return replace(story, text=text), [intro, sound], duration
    notice(details, "No verified sports report fit this edition.")
    return None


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
        aired = [item | {"start": row["start"]}
                 for row in previous for item in json.loads(row["detail"])["items"]]
        history = [x for x in aired if not x.get("alerts")]
        active = active_alerts(svc, now, start) or []
        details["active"] = [x.text for x in active]
        if svc.weather_alerts["issue"]:
            details["skipped"].append(weather_alerts.SOURCE)
        alerts = weather_alerts.pick(
            active, [x for x in aired if x.get("alerts")], s["radio_news_alert_items"])
        items = list(ordered(pool, history, s["radio_news_community"], slot,
                             repeats=s["radio_news_repeats"],
                             airings=s["radio_news_airings"], since=start - 86400))
        if not items and not alerts:
            log.warning(
                "No recent eligible local stories, regular break",
                extra={"fallback": True, "slot": slot},
            )
            update("empty")
            return
        hello = introduction(at, radio.station("fa", s), voice=s["radio_voice_fa"])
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
        pause = s["radio_news_pause"]
        section_pause = max(pause, s["radio_news_section_pause"])
        parts, gaps = [lead], []
        seconds = (len(lead) + len(tail)) / rate + pause
        last_section = ""
        community_used = False
        lineup = list(sections(alerts, items, s))
        games = [x for section, x in lineup if section == "sports"]
        reserved = None
        events_used = 0
        heading = ""
        for section, story in lineup:
            if int(clock()) >= end:
                break
            # Warnings are always first, even if they exceed the normal ceiling.
            if games and not story.alerts:
                room = s["radio_news_ceiling"] - seconds
                room -= section_pause if last_section else pause
                reserved = sports_block(games, take, room, pause, rate, details,
                                        lambda: int(clock()) >= end)
                games = []
            if section == "sports" and (not reserved or story.key != reserved[0].key):
                continue
            if story.community and community_used:
                continue
            if section == "events":
                if events_used >= details["calendar"]["limit"]:
                    break
                # Once a cultural block has begun, keep it about culture.
                if heading == CULTURE and story.activity in OUTDOORS:
                    continue
                if events_used and seconds >= s["radio_news_target"]:
                    break
            elif section == "local" and seconds >= s["radio_news_target"]:
                continue

            story = credited(story, [x["text"] for x in details["items"]])
            details["draft"] = asdict(story)
            update("speaking")
            if section == "sports":
                story, readings, _ = reserved
                reserved = None
                item = asdict(story) | {"intro": SPORTS}
            else:
                result = say(take, story)
                if result is None:
                    continue
                story, reading = result
                readings = [reading]
                item = asdict(story)
            if section == "events" and not events_used:
                intro = EVENTS if story.activity in OUTDOORS else CULTURE
                if announcement := take(intro):
                    item["intro"] = intro
                    readings.insert(0, announcement)
                else:
                    notice(details, "Events introduction failed review. Using a pause.")
            if any(hz != rate for _, hz in readings):
                raise ValueError("Voice changed")
            boundary = bool(last_section and last_section != section)
            pauses = [section_pause if boundary else pause] + [pause] * (len(readings) - 1)
            duration = sum(len(x) / rate for x, _ in readings) + sum(pauses)
            reserve = reserved[2] + section_pause if reserved else 0
            if not story.alerts and seconds + duration + reserve > s["radio_news_ceiling"]:
                if section == "weather" and reserve:
                    notice(details, "Forecast did not fit after reserving the sports report.")
                if section == "events" and events_used:
                    break
                continue
            if section == "events":
                events_used += 1
                if "intro" in item:
                    heading = item["intro"]
            parts.extend(chunk for chunk, _ in readings)
            gaps.extend(pauses)
            seconds += duration
            last_section = section
            details["items"].append(item)
            community_used |= story.community
        details.pop("draft", None)
        said = [x for x in details["items"] if x["alerts"]]
        if (len(parts) == 1 or seconds < s["radio_news_minimum"] and not said
                or int(clock()) >= end):
            log.warning(
                "Insufficient material for a full bulletin, regular break",
                extra={"fallback": True, "slot": slot},
            )
            update("short")
            return
        lines = [line for x in details["items"] for line in (x.get("intro"), x["text"]) if line]
        text = "\n".join([hello, *lines, bye])
        if reviewer:
            reviewer.finish()
        clip = save(p, [*parts, tail], rate, text, gaps=[*gaps, pause])
        details["seconds"] = round(seconds, 1)
        end = min([end, *(x["until"] for x in said if x["until"])])
        update("ready", clip)
    except Exception as exc:
        log.error(
            "News preparation failed, retrying before expiry",
            extra={"cause": type(exc).__name__, "fallback": True, "slot": slot},
        )
        details["issue"] = ("Check Dictate, AvazNevis and Smart Voices on the radio computer."
                            if s["radio_news_review"] else "Check Smart Voices and the news feeds.")
        update("error")
    finally:
        if reviewer:
            reviewer.listener.close()


def credited(story: georgia.Story, before: list[str]) -> georgia.Story:
    """Only the first weather story names the weather service. The others go straight on."""
    if not any("هواشناسی" in text for text in before):
        return story
    return replace(story, text=story.text.removeprefix(weather_alerts.SAYS),
                   shorter=tuple(x.removeprefix(weather_alerts.SAYS) for x in story.shorter))


def say(take: Callable, story: georgia.Story) -> tuple[georgia.Story, tuple] | None:
    """What can't be read well is still said, with fewer details."""
    for text in dict.fromkeys((story.text, *story.shorter)):
        if sound := take(text):
            if text != story.text:
                log.warning("Story shortened after its reading failed review",
                            extra={"fallback": True, "story": story.key})
            return replace(story, text=text), sound
    log.error("Story withheld, its reading failed review",
              extra={"fallback": True, "story": story.key})
    return None


def warn(
    p: radio.Presenter, *, get: Callable[[str], str] | None = None,
    clock: Callable[[], float] = time.time,
) -> None:
    """Air a new severe warning after the song now playing, without waiting for the hour."""
    svc, s = p.svc, p.svc.settings
    if not s["radio_news"] or not s["radio_on"]:
        return
    now = int(clock())
    watch(svc, now, get)
    urgent = [x for x in active_alerts(svc, now) or [] if x.urgent]
    if not urgent:
        return
    rows = svc.db.conn().execute(
        "SELECT start, state, detail FROM bulletins WHERE start>? AND start<=? ORDER BY start DESC",
        (now - 86400, now)).fetchall()
    aired = {i for r in rows if r["state"] == "ready"
             for x in json.loads(r["detail"])["items"] for i in x.get("alerts", ())}
    new = [x for x in urgent if not aired.issuperset(x.alerts)]
    last = next((r for r in rows if json.loads(r["detail"]).get("urgent")), None)
    if not new:
        return
    if last and now - last["start"] < s["radio_news_alert_gap"] * 60 and not (
            last["state"] == "ready" and any(x.key in weather_alerts.NOW for x in new)):
        return
    start = now  # its ID. A whole minute could be a scheduled bulletin's.
    while start % 60 == 0 or svc.db.conn().execute(
            "SELECT 1 FROM bulletins WHERE start=?", (start,)).fetchone():
        start -= 1
    details: dict[str, Any] = {
        "model": p.model or s["radio_voice_fa"], "provider": "Smart Voices", "urgent": True,
        "calendar": calendar_rules(s), "items": [], "skipped": []}

    def update(state: str, expires: int, clip: str | None = None) -> None:
        svc.db.write("INSERT OR REPLACE INTO bulletins VALUES(?,?,?,?,?,?)",
                     (start, expires, state, now, clip, json.dumps(details, ensure_ascii=False)))

    end = now + s["radio_news_window"] * 60
    update("speaking", end)
    reviewer = None
    try:
        reviewer = news_quality.Reviewer(p, details) if s["radio_news_review"] else None

        def take(text: str) -> tuple[np.ndarray, int] | None:
            return reviewer.take(text) if reviewer else speak(p, text)

        opening = take(title := "خبر فوریِ هواشناسی.")
        parts, rates = ([opening[0]], {opening[1]}) if opening else ([], set())
        for story in urgent:
            before = [title] if opening else [x["text"] for x in details["items"]]
            if spoken := say(take, credited(story, before)):
                item, (chunk, rate) = spoken
                parts.append(chunk)
                rates.add(rate)
                details["items"].append(asdict(item))
        if not details["items"]:
            update("unverified", end)
            return
        if len(rates) != 1:
            raise ValueError("Voice changed")
        if reviewer:
            reviewer.finish()
        rate = rates.pop()
        clip = save(p, parts, rate, "\n".join(x["text"] for x in details["items"]))
        details["seconds"] = round(sum(map(len, parts)) / rate, 1)
        update("ready", min([end, *(x["until"] for x in details["items"] if x["until"])]), clip)
        log.info("Severe weather warning recorded", extra={"alerts": len(details["items"])})
    except Exception as exc:
        log.error("Severe weather warning could not be recorded, retrying",
                  extra={"cause": type(exc).__name__, "fallback": True})
        details["issue"] = "Check Dictate, AvazNevis and Smart Voices on the radio computer."
        update("error", end)
    finally:
        if reviewer:
            reviewer.listener.close()
    svc.radio_mark = radio.mark(svc)


def tick(
    p: radio.Presenter, *, collect: Callable = georgia.collect, clock: Callable = time.time,
    get: Callable[[str], str] | None = None,
) -> None:
    svc, s = p.svc, p.svc.settings
    if not s["radio_news"] or not s["radio_on"]:
        return
    warn(p, get=get, clock=clock)
    now = int(clock())
    for start, end, slot in schedule(s, now):
        early = s["radio_news_times"] != "hourly" and slot in (1, 3)
        lead = s["radio_news_early"] if early else s["radio_news_lead"]
        if start - now > lead * 60:
            continue
        row = svc.db.conn().execute("SELECT * FROM bulletins WHERE start=?", (start,)).fetchone()
        if row and current(row, s):
            if (row["state"] == "ready" and news_quality.usable(row, s)
                    and (svc.radio_dir / row["clip"]).is_file()
                    and not outdated(svc, row, now)):
                continue
            if now - row["checked"] < s["radio_news_retry"] * 60:
                continue
        produce(p, now, start, end, slot, collect, clock)
        # An engine update can take minutes to record the remaining station clips.
        # Expose verified news or withdraw a failed edition before that work begins.
        if s["radio_news_review"]:
            svc.radio_mark = radio.mark(svc)
