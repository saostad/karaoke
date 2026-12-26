"""Public Georgia sources. Only recognized facts enter Persian copy, never a feed's prose."""

from __future__ import annotations

import gzip
import html
import io
import json
import logging
import re
import ssl
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import certifi

from .radio import fa_month, fa_number, fa_ordinal, fa_time

log = logging.getLogger(__name__)
ATL = ZoneInfo("America/New_York")
GRID = "https://api.weather.gov/gridpoints/FFC/51,87"  # hourly, with how it feels
NWS = GRID + "/forecast"
OBSERVED = "https://api.weather.gov/stations/KATL/observations"  # Atlanta's official readings
AAA = "https://gasprices.aaa.com/?state=GA"
PARKS = "https://explore.gastateparks.org/events"
UGA = "https://calendar.uga.edu/calendar.ics"
TODAY = "https://news.uga.edu/feed/"
DNR = "https://georgiawildlife.com/recent-press-release-dnr"
GPB = "https://www.gpb.org/news"
PCC = "https://atlantapcc.com/events/"
SCHOOL = "https://atlantapcc.com/school/"
PARS = "https://gatech.campuslabs.com/engage/organization/pars"
DAYS = "دوشنبه سه‌شنبه چهارشنبه پنجشنبه جمعه شنبه یکشنبه".split()
BLOCK = re.compile(
    r"traffic|(?:road|lane) closures?|work[ -]zones?|construction advisory|detours?|ترافیک|"
    r"politic|election|govern(or|ment)|legislat|senat|president|congress|campaign|democrat|"
    r"mayor|policy|debate|moslem|diwali|kwanzaa|ramadan|hanukkah|easter|buddhis|hindu|"
    r"مذهبی|سیاسی|حکومت|رئیس.جمهور|تظاهرات|مسیح|اسلام|دینی|یهود|مراسم دینی|لغوشده|"
    r"republican|protest|activis|rally|voting|ballot|candidate|partisan|parliament|minister|"
    r"religio|church|christ(?!mas)|nativity|mosque|islam|jewish|synagogue|worship|prayer|"
    r"faith|bible|religious|"
    r"cancel(?:l?ed|lation)?|postponed|sold out|fully booked|full capacity|registration closed|"
    r"سیاست|سیاسی|انتخابا|دولت|اعتراض|مذهب|مسجد|نماز|کلیسا|لغو",
    re.I,
)
TOPICS = {
    r"photography hike": "پیاده‌روی و عکاسی",
    r"pinecone craft": "کاردستی با میوهٔ کاج",
    r"nature collage": "کلاژ با مواد طبیعی",
    r"candle[ -]?making": "ساخت شمع",
    r"soap making": "ساخت صابون",
    r"campfire .*sing-along": "هم‌خوانی دور آتش",
    r"storytelling|campfire stories": "قصه‌گویی",
    r"pottery workshop": "کارگاه سفالگری",
    r"outdoor movie": "نمایش فیلم در فضای باز",
    r"morning mill tour": "بازدید از آسیاب",
    r"guided tours of the old fort": "بازدید از قلعهٔ قدیمی با راهنما",
    r"waterfall hike": "پیاده‌روی با راهنما تا آبشار",
    r"full moon (hike|walk)": "پیاده‌روی زیر نور ماه کامل",
    r"sunset (lantern )?(walk|hike)": "پیاده‌روی هنگام غروب",
    r"sunrise (walk|hike)": "پیاده‌روی هنگام طلوع آفتاب",
    r"evergreen tree hike": "پیاده‌روی برای آشنایی با درختان همیشه‌سبز",
    r"bird(ing| walk| watch)": "پرنده‌نگری",
    r"stargaz|night sky|astronomy": "رصد آسمان شب",
    r"junior ranger|jr\.? ranger": "اردوی طبیعت‌گردی کودکان",
    r"kayak": "کایاک‌سواری",
    r"archery": "تیراندازی با کمان",
    r"guided hike|first day hike|nature hike": "طبیعت‌گردی",
    r"owl prowl": "جست‌وجوی جغدها",
    r"yoga": "یوگا",
    r"christmas (?:crafting|ornaments)": "ساخت تزئینات کریسمس",
    r"holiday scavenger hunt": "گنج‌یابی ویژهٔ تعطیلات",
}
VENUES = {
    "Tallulah Gorge": "تَلولا گورج",
    "Amicalola Falls": "آمیکالولا فالز",
    "Sweetwater Creek": "سوئیت واتر کریک",
    "Red Top Mountain": "رِد تاپ ماونتِن",
    "Fort Yargo": "فورت یارگو",
    "Black Rock Mountain": "بِلَک راک ماونتِن",
    "Skidaway Island": "اِسکیداوِی آیلند",
    "Chattahoochee Bend": "چاتاهوچی بِند",
    "Cloudland Canyon": "کلاودلَند کَنیِن",
    "High Falls": "های فالز",
    "Hard Labor Creek": "هارد لِیبِر کریک",
    "Vogel": "ووگِل",
    "Unicoi": "یونیکوی",
    "Panola Mountain": "پَنولا ماونتِن",
    "Providence Canyon": "پراویدِنس کَنیِن",
    "Crooked River": "کروکِد ریور",
    "Fort Mountain": "فورت ماونتِن",
    "Reed Bingham": "رید بینگِم",
    "Watson Mill Bridge": "واتسون میل بریج",
}
CULTURE = {
    r"nowru[zs]|norooz|نوروز": "جشن نوروز",
    r"yalda|یلدا": "شب یلدا",
    r"poetry|شعرخوانی": "شعرخوانی",
    r"concert|کنسرت": "کنسرت موسیقی",
    r"calligraphy|خوشنویسی": "خوشنویسی",
    r"art exhibit|نمایشگاه هنری": "نمایشگاه هنری",
    r"theat(?:re|er) performance|اجرای تئاتر": "اجرای تئاتر",
    r"storytelling|قصه‌گویی": "قصه‌گویی",
    r"film screening|نمایش فیلم": "نمایش فیلم",
    r"persian dance": "رقص ایرانی",
    r"book club": "باشگاه کتاب‌خوانی",
}


@dataclass(frozen=True)
class Story:
    key: str
    source: str
    url: str
    text: str
    community: bool = False
    activity: str = ""
    event_at: int | None = None
    # What to say when this line can't be read well.
    shorter: tuple[str, ...] = ()
    # Weather alerts (weather_alerts.py): the events' IDs, when the line stops being true and
    # whether it can't wait for the next hour.
    alerts: tuple[str, ...] = ()
    until: int | None = None
    urgent: bool = False
    brief: str = ""  # Forecast for a weather alert or fuel edition.


def fetch(url: str, settings: Any) -> str:
    req = urllib.request.Request(
        url, headers={"User-Agent": "DornaRadio/1.0 (+https://karaoke.dorna.dev)"}
    )
    limit = settings["radio_news_mb"] * 1024**2
    ctx = ssl.create_default_context(cafile=certifi.where())
    with urllib.request.urlopen(req, timeout=settings["radio_news_timeout"], context=ctx) as r:
        raw = r.read(limit + 1)
        if len(raw) <= limit and raw.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as zipped:
                raw = zipped.read(limit + 1)
        if not raw or len(raw) > limit:
            raise ValueError("Source response size")
        return raw.decode("utf-8-sig")


def plain(raw: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw)).split())


def topic(title: str, choices: dict[str, str]) -> str | None:
    return next((v for k, v in choices.items() if re.search(k, title, re.I)), None)


def time_of(at: datetime) -> str:
    part = "صبح" if at.hour < 12 else "بعدازظهر" if at.hour < 18 else "شب"
    if at.hour == 12:
        part = "ظهر"
    clock = fa_time(at.hour % 12 or 12, at.minute).removesuffix(" است.")
    return f"{DAYS[at.weekday()]}، {clock} {part}"


def day_of(at: datetime) -> str:
    return f"{fa_ordinal(at.day)} {fa_month(at.month)}"


def when(at: datetime, today: date | None) -> str:
    """Weekday and time. Give the date too when the weekday alone could mean another week."""
    said = time_of(at)
    if today is None or at.date() <= today + timedelta(days=1):
        return said
    day, clock = said.split("، ", 1)
    return f"{day}، {day_of(at)}، {clock}"


def local(date: str, clock: str, fmt: str = "%b %d, %Y") -> datetime:
    if ":" not in clock:
        clock = clock.replace(" ", ":00 ")
    return datetime.strptime(f"{date} {clock}", f"{fmt} %I:%M %p").replace(tzinfo=ATL)


# Only announce performances we can name in Persian. A calendar category alone
# cannot distinguish a headliner from a tribute, watch party or parking pass.
STADIUM = "Mercedes-Benz Stadium"
FOX = "Fox Theatre"
HIGHLIGHTS = {
    STADIUM: "https://www.mercedesbenzstadium.com/events",
    FOX: "https://www.foxtheatre.org/events/all",
    "Atlanta Symphony Orchestra": "https://www.aso.org/events/all",
    "Atlanta Botanical Garden": "https://atlantabg.org/calendar/",
    "State Farm Arena": "https://www.statefarmarena.com/events/all",
    "Enmarket Arena": "https://enmarketarena.com/events/",
}
# Long holiday seasons. Each official page states the full range, with the year, so last
# year's page can't be announced again. Opening hours vary: say only the last date.
SEASONS = {
    "Stone Mountain Park": (
        "https://stonemountainpark.com/activity/events/stone-mountain-christmas/",
        "جشن کریسمس در پارک اِستون مانتِن"),
    "Georgia Aquarium": (
        "https://www.georgiaaquarium.org/wintertide/", "جشن زمستانی آکواریوم جورجیا"),
    "Lanier Islands": (
        "https://www.lanierislands.com/magical-nights-of-lights/",
        "نمایش نورهای کریسمس دریاچهٔ لَنیِر"),
}
ZOO = "Zoo Atlanta"
HIGHLIGHTS |= {source: url for source, (url, _) in SEASONS.items()}
HIGHLIGHTS[ZOO] = "https://zooatlanta.org/event/zoo-years-eve/"
# These pages describe one winter season. The rest of the year there is nothing to read.
SEASONAL = {*SEASONS, ZOO}
SEASON_MONTHS = (11, 12, 1)
SEASON = re.compile(
    r"\b([A-Z][a-z]{2,8}) (\d{1,2})(?:, (\d{4}))? ?(?:–|-|to|through) ?"
    r"([A-Za-z]{3,9}) (\d{1,2}), (\d{4})"
)
# The concert hall can differ from the presenter. Require a matching Georgia location.
PLACES = {
    ("Atlanta Symphony Hall", "Atlanta"): "تالار سمفونی آتلانتا",
    ("Atlanta Botanical Garden", "Atlanta"): "باغ گیاه‌شناسی آتلانتا",
    ("Atlanta Botanical Garden, Gainesville", "Gainesville"): "باغ گیاه‌شناسی گِینزویل",
    ("State Farm Arena", "Atlanta"): "سالن اِستِیت فارم آتلانتا",
    ("Enmarket Arena", "Savannah"): "شهر ساوانا",
}
EXCLUDE = re.compile(
    r"tribute|look[ -]?alike|watch party|parking|after[ -]?party|screening|members? only|"
    r"virtual|online|private|rescheduled|TBD|TBA|sold[ -]?out|waitlist|fundraiser|"
    r"registration|submissions|audition|workshop|inauguration|benefit for|the music of",
    re.I,
)
ARTISTS = {
    "Ebi": "اِبی", "Dariush": "داریوش", "Moein": "معین", "Googoosh": "گوگوش",
    "Siavash Ghomayshi": "سیاوش قمیشی", "Shadmehr Aghili": "شادمهر عقیلی",
    "Homayoun Shajarian": "همایون شجریان", "Andy Madadian": "اندی",
    "Harry Styles": "هری استایلز", "U2": "یو تو", "Stray Kids": "اِستِرِی کیدز",
    "Zach Bryan": "زَک برایان", "Kenny Chesney": "کِنی چِزنی",
    "Smokey Robinson": "اِسموکی رابینسون", "Keyshia Cole": "کیشا کول",
    "Toy Factory Project": "توی فَکتوری", "Lizzy McAlpine": "لیزی مک‌آلپاین",
    "Coldplay": "کُلدپلی", "Shakira": "شکیرا", "The Weeknd": "دِ ویکِند",
    "Taylor Swift": "تیلور سوئیفت", "Ed Sheeran": "اِد شیرن", "Beyoncé": "بیانسه",
}
COMICS = {
    "Max Amini": "مکس امینی", "Maz Jobrani": "ماز جبرانی", "Jo Koy": "جو کوی",
    "John Oliver": "جان اولیور", "Jeff Dunham": "جف دانهام", "Tom Segura": "تام سگورا",
    "Josh Johnson": "جاش جانسون", "Trevor Noah": "تِرِوِر نوآ", "Kevin Hart": "کوین هارت",
    "Jerry Seinfeld": "جری ساینفِلد", "Ali Wong": "اَلی وُنگ",
}
PUBLIC = {
    "Atlanta Haiku Festival Day": "جشنوارهٔ هایکو",
    "Spring Break Family Fun": "جشن خانوادگی تعطیلات بهاری",
    "Twilight in the Garden": "برنامهٔ عصرگاهی در باغ",
    "Earth Day": "جشن روز زمین",
    "Camellia Show & Plant Sale": "نمایشگاه گل کاملیا و فروش گیاهان",
    "Art in the Woodlands": "برنامهٔ هنر در جنگل",
    "Atlanta Dogwood Festival": "جشنوارهٔ داگ‌وود آتلانتا",
    "Atlanta Jazz Festival": "جشنوارهٔ موسیقی جَز آتلانتا",
    "Atlanta Science Festival": "جشنوارهٔ علوم آتلانتا",
    "Hot Wheels Monster Trucks Color Bash": "نمایش خانوادگی ماشین‌های غول‌پیکر",
    "Rodeo Savannah": "مسابقات رودئوی ساوانا",
}
# Celebrations in an ordinary venue calendar.
FESTIVE = {
    "Garden Lights, Holiday Nights": "نمایش نورهای زمستانی باغ گیاه‌شناسی آتلانتا",
    "Gainesville Glows: Lanterns and Lights":
        "نمایش فانوس‌ها و نورها در باغ گیاه‌شناسی گینزویل",
    "The Hip Hop Nutcracker": "نمایش فندق‌شکن هیپ‌هاپ در سالن فاکس آتلانتا",
    "Holiday Ride-on Train": "قطارسواری ویژهٔ تعطیلات در باغ گیاه‌شناسی آتلانتا",
}
SYMPHONY = {
    "The Four Seasons": "کنسرت چهار فصل",
    "Jazz Sessions: Joe Alterman and Friends": "کنسرت جَز",
    "Brahms Revealed: Fourth Symphony": "اجرای سمفونی چهارم برامس",
}
OPPONENTS = {
    "Inter Miami": "اینتر میامی",
    "Orlando City": "اورلاندو سیتی",
    "Nashville": "نَشویل",
    "Charlotte": "شارلوت",
    "New York City": "نیویورک سیتی",
    "New York Red Bulls": "نیویورک رِد بولز",
    "LA Galaxy": "اِل اِی گَلَکسی",
    "Columbus Crew": "کلمبوس کرو",
    "FC Cincinnati": "سینسیناتی",
    "Philadelphia Union": "فیلادلفیا یونیون",
    "Toronto": "تورنتو",
}


def season(name: str, start: date, end: date, today: date) -> str | None:
    return f"{name}، تا {day_of(end)} ادامه دارد." if start <= today < end else None


def celebration(name: str, at: datetime, today: date) -> str:
    if name.startswith("نمایش"):
        return f"{when(at, today)}، {name} اجرا می‌شود."
    return f"{name}، {when(at, today)} برگزار می‌شود."


def seasonal(source: str, raw: str, after: datetime, today: date, last: date) -> Iterator[Story]:
    """Holiday seasons under way, from the venue's own page."""
    text = plain(re.sub(r"<(script|style)\b.*?</\1>", " ", raw, flags=re.S))
    url = HIGHLIGHTS[source]
    if source == ZOO:
        found = re.search(
            r"Zoo Year.s Eve .*?Event Date\(s\): December 31 (\d{1,2}) ([ap])\.m\.", text)
        year = re.search(r"welcome (\d{4})", text)
        if not found or not year:
            raise ValueError("Missing zoo celebration")
        at = local(f"Dec 31, {int(year[1]) - 1}", f"{found[1]}:00 {found[2].upper()}M")
        if at > after and at.date() <= last:
            yield Story("zoo new year", source, url,
                        celebration("جشن سال نو در باغ‌وحش آتلانتا", at, today),
                        activity="جشن سال نو", event_at=int(at.timestamp()))
        return
    ranges = SEASON.findall(text)
    if not ranges:
        raise ValueError("Missing season dates")
    for month, day, year, end_month, end_day, end_year in ranges:
        end = datetime.strptime(f"{end_month[:3]} {end_day} {end_year}", "%b %d %Y")
        start = datetime.strptime(f"{month[:3]} {day} {year or end_year}", "%b %d %Y")
        if not year and start > end:
            start = start.replace(year=start.year - 1)
        if line := season(SEASONS[source][1], start.date(), end.date(), today):
            yield Story("season " + source, source, url, line, activity="جشن کریسمس",
                        event_at=int(end.replace(tzinfo=ATL).timestamp()))
            return


def performance(
    title: str, venue: str, at: datetime, category: str = "", today: date | None = None
) -> tuple[str, str] | None:
    if BLOCK.search(title) or EXCLUDE.search(title):
        return None
    said = when(at, today)
    if category in ("sports", "soccer"):
        match = re.fullmatch(r"Atlanta United(?: FC)? vs\.? (.+?)(?: SC| FC| CF)?", title, re.I)
        if not match:
            return None
        opponent = OPPONENTS.get(match[1])
        action = f"به مصاف {opponent} می‌رود" if opponent else "بازی خانگی دارد"
        return "فوتبال", f"{said}، تیم فوتبال آتلانتا یونایتد در {venue} {action}."
    if title in FESTIVE and today:
        return "جشن تعطیلات", celebration(FESTIVE[title], at, today)
    if title in PUBLIC:
        return "جشنواره و برنامهٔ عمومی", f"{PUBLIC[title]}، {said}، در {venue} برگزار می‌شود."
    if title in SYMPHONY and venue == PLACES["Atlanta Symphony Hall", "Atlanta"]:
        return "کنسرت", f"{SYMPHONY[title]}، {said}، در {venue} برگزار می‌شود."
    for group, names, kind in (("comedy", COMICS, "استندآپ کمدی"), ("concert", ARTISTS, "کنسرت")):
        if category and category != group:
            continue
        for name, persian in names.items():
            pattern = re.escape(name) + r"(?:$|[:’']|\s+[-–—]| live\b| in concert\b)"
            if re.match(pattern, title, re.I):
                if group == "comedy":
                    return (
                        kind,
                        f"{persian}، {said} در {venue}، برنامهٔ کمدی اجرا می‌کند.",
                    )
                return kind, f"{said}، کنسرت {persian} در {venue} برگزار می‌شود."
    return None


def listings(
    source: str, raw: str, after: datetime, last: date, get: Callable[[str], str] | None
) -> Iterator[tuple[datetime, str, str, str, str]]:
    """Return actual showtimes, never doors, ticket sales or inferred repeat dates."""
    if source == STADIUM:
        cards = raw.split('class="events--item w-dyn-item"')
        if len(cards) == 1:
            raise ValueError("Missing stadium events")
        for card in cards[1:]:
            fields = dict(
                re.findall(r'fs-cmsfilter-field="(name|tags|date|time)"[^>]*>([^<]+)', card)
            )
            link = re.search(r'href="(/events/[\w-]+)"', card)
            category = fields.get("tags", "").strip().lower()
            clock = fields.get("time", "").strip()
            if (
                not link
                or category not in ("soccer", "sports", "concert", "comedy")
                or not re.fullmatch(r"\d+(?::\d+)? [AP]M", clock)
                or BLOCK.search(plain(card))
                or re.search(r"\bsold[ -]?out\b", plain(card), re.I)
            ):
                continue
            at = local(fields["date"].strip(), clock, "%B %d, %Y")
            yield (
                at,
                plain(fields["name"]),
                "ورزشگاه مرسدس بنز آتلانتا",
                "https://www.mercedesbenzstadium.com" + link[1],
                category,
            )
    elif source == FOX:
        cards = raw.split('class="eventItem entry')
        if len(cards) == 1 or not get:
            raise ValueError("Missing Fox Theatre calendar or detail reader")
        for card in cards[1:]:
            classes = card.split('"', 1)[0].split()
            category = (
                "comedy" if "comedy" in classes else "concert" if "concerts" in classes
                else "holiday" if "holiday" in classes else ""
            )
            link = re.search(
                r'href="(https://www\.foxtheatre\.org/events/detail/[\w-]+)"'
                r' title="More Info for ([^"]+)"',
                card,
            )
            day = re.search(r'm-date__singleDate">(.+?m-date__year">[^<]+)', card, re.S)
            if not category or not day or not link or BLOCK.search(plain(card)):
                continue
            title = plain(link[2])
            month, rest = plain(day[1]).replace(" ,", ",").split(" ", 1)
            shown = datetime.strptime(f"{month[:3]} {rest}", "%b %d, %Y").date()
            if (
                not after.astimezone(ATL).date() <= shown <= last
                or BLOCK.search(title)
                or EXCLUDE.search(title)
            ):
                continue
            detail = get(link[1])
            # A biography may mention sold-out tours. Look for a status label.
            if re.search(r">\s*(?:sold[ -]?out|cancell?ed|postponed)\s*<", detail, re.I):
                continue
            shows = re.findall(
                r'title="Buy Tickets for (\w+ \d+ \d{4}) at (\d+:\d+ [AP]M)"', detail
            )
            if not shows and category == "holiday":
                # Shows sold elsewhere state one start time without a dated ticket link.
                starts = re.search(r"\bEvent Starts (\d+:\d+ [AP]M)", plain(detail))
                shows = [(f"{shown:%B %d %Y}", starts[1])] if starts else []
            for date_text, clock in shows:
                at = local(date_text, clock, "%B %d %Y")
                if at.date() == shown:
                    yield at, title, "سالن فاکس آتلانتا", link[1], category
    else:
        found = False
        for script in re.findall(r"<script [^>]*ld\+json[^>]*>(.*?)</script>", raw, re.S):
            if '"startDate"' not in script:
                continue
            records = json.loads(script)
            for entry in records if isinstance(records, list) else [records]:
                if entry.get("@type") != "Event":
                    continue
                found = True
                place = entry.get("location") or {}
                city = place.get("address", {}).get("addressLocality")
                venue = PLACES.get((place.get("name"), city))
                link = entry.get("url", "")
                start = entry.get("startDate", "")
                status = entry.get("eventStatus", "EventScheduled").split("/")[-1]
                mode = entry.get("eventAttendanceMode", "OfflineEventAttendanceMode").split("/")[-1]
                if (
                    not venue
                    or urlsplit(link)[:2] != urlsplit(HIGHLIGHTS[source])[:2]
                    or "T" not in start
                    or status != "EventScheduled"
                    or mode != "OfflineEventAttendanceMode"
                    or re.search(r"soldout|outofstock|discontinued", str(entry.get("offers")), re.I)
                ):
                    continue
                at = datetime.fromisoformat(start)
                if at.tzinfo and at.astimezone(ATL).time() != time.min:
                    yield at.astimezone(ATL), plain(entry["name"]), venue, link, ""
        if not found:
            raise ValueError("Missing structured events")


def garden_seasons(raw: str, today: date) -> Iterator[Story]:
    """All-day ranges in the garden's calendar. listings() keeps only timed performances."""
    for script in re.findall(r"<script [^>]*ld\+json[^>]*>(.*?)</script>", raw, re.S):
        if '"startDate"' not in script:
            continue
        records = json.loads(script)
        for e in records if isinstance(records, list) else [records]:
            title = plain(e.get("name", ""))
            place = e.get("location") or {}
            venue = (place.get("name"), place.get("address", {}).get("addressLocality"))
            if (
                e.get("@type") != "Event"
                or title not in FESTIVE
                or venue not in PLACES
                or not e.get("endDate")
                or e.get("eventStatus", "EventScheduled").split("/")[-1] != "EventScheduled"
            ):
                continue
            start, end = (datetime.fromisoformat(e[k]) for k in ("startDate", "endDate"))
            if line := season(FESTIVE[title], start.date(), end.date(), today):
                yield Story("season " + title, "Atlanta Botanical Garden", e["url"], line,
                            activity="نمایش نور", event_at=int(end.timestamp()))


def events(
    source: str,
    raw: str,
    after: datetime,
    days: int,
    *,
    edition: datetime | None = None,
    get: Callable[[str], str] | None = None,
) -> Iterator[Story]:
    last = (edition or after).astimezone(ATL).date() + timedelta(days=days)

    def upcoming(at: datetime) -> bool:
        return at.timestamp() > after.timestamp() and at.date() <= last

    today = (edition or after).astimezone(ATL).date()
    if source in SEASONAL:
        yield from seasonal(source, raw, after, today, last)
    elif source in HIGHLIGHTS:
        if source == "Atlanta Botanical Garden":
            yield from garden_seasons(raw, today)
        for at, title, venue, url, category in listings(source, raw, after, last, get):
            if upcoming(at) and (item := performance(title, venue, at, category, today)):
                kind, text = item
                yield Story(
                    f"{venue} {title}",
                    source,
                    url,
                    text,
                    activity=kind,
                    event_at=int(at.timestamp()),
                )
    elif source == "Georgia State Parks":
        blocks = raw.split("class='eventTitle'")
        if len(blocks) == 1:
            raise ValueError("Missing parks calendar")
        for block in blocks[1:]:
            match = re.search(
                r"href='(/info/[\d?c=]+)' aria-label='(.+?) State Park"
                r"(?: and Lodge)? - (.+?) - (.+?)'",
                block,
            )
            if not match or BLOCK.search(" ".join(match.groups()) + plain(block)):
                continue
            path, venue, title, when = match.groups()
            day = re.search(r"[A-Z][a-z]{2} \d+, \d{4}", when)
            clock = re.search(r"\d+(?::\d+)? [AP]M", when)
            kind = topic(title, TOPICS)
            if venue not in VENUES or not day or not clock or not kind:
                continue
            at = local(day[0], clock[0])
            if upcoming(at):
                yield Story(
                    f"park {venue} {kind}",
                    source,
                    "https://explore.gastateparks.org" + path,
                    f"{time_of(at)}، پارک ایالتی {VENUES[venue]} میزبان برنامهٔ {kind} است.",
                    activity="پیاده‌روی" if kind.startswith("پیاده‌روی") else kind,
                    event_at=int(at.timestamp()),
                )
    elif source == "UGA":
        if "BEGIN:VCALENDAR" not in raw:
            raise ValueError("Missing UGA calendar")
        for event in re.sub(r"\r?\n[ \t]", "", raw).split("BEGIN:VEVENT")[1:]:
            fields = {
                k.split(";")[0]: v
                for line in event.splitlines()
                for k, _, v in [line.partition(":")]
            }
            title, when = fields.get("SUMMARY", ""), fields.get("DTSTART", "")
            where = fields.get("LOCATION", "").replace("\\", "")
            if not re.fullmatch(r"\d{8}T\d{6}Z", when) or BLOCK.search(event):
                continue
            at = datetime.fromisoformat(when).astimezone(ATL)
            if not upcoming(at):
                continue
            if where == "Georgia Museum of Art" and re.search("Tour at Two|Museum Tour", title):
                kind = "بازدید از موزه"
                line = f"در شهر اَتِنز، موزهٔ هنر جورجیا {time_of(at)}، برنامهٔ بازدید با راهنما دارد."
            elif (
                where == "Jackson Street Building, Circle Gallery"
                and title == (
                    "Circle Gallery Presents: Contrapunto Latin American Artists Collective"
                )
            ):
                kind = "نمایشگاه هنری"
                line = (
                    f"در شهر اَتِنز، {time_of(at)}، در گالری سِرکِل می‌تونید "
                    "از نمایشگاه آثار هنرمندان آمریکای لاتین دیدن کنید."
                )
            elif (
                where.startswith("Athens, Ga.")
                and " vs " in title
                and (
                    sport := topic(
                        title,
                        {
                            "Basketball": "بسکتبال",
                            "Volleyball": "والیبال",
                            "Baseball": "بِیسبال",
                            "Tennis": "تنیس",
                            "Soccer": "فوتبال",
                        },
                    )
                )
            ):
                kind = sport
                team = "زنان" if "Women's" in title else "مردان" if "Men's" in title else ""
                opponent = topic(
                    title.split(" vs ")[1],
                    {
                        r"^Alabama State$": "آلاباما اِستِیت",
                        r"^Georgia Tech$": "جورجیا تِک",
                        r"^Florida$": "فلوریدا",
                        r"^Auburn$": "آبِرن",
                    },
                )
                line = f"تیم {sport} {team} دانشگاه جورجیا، {time_of(at)} در شهر اَتِنز "
                line += f"به مصاف {opponent} می‌رود." if opponent else "بازی خانگی دارد."
            else:
                continue
            link = fields.get("URL", "")
            yield Story(
                title,
                source,
                link if link.startswith("https://calendar.uga.edu/") else UGA,
                line,
                activity=kind,
                event_at=int(at.timestamp()),
            )
    elif source == "Atlanta PCC":
        if "wpem-event" not in raw:
            raise ValueError("Missing PCC calendar")
        for block in raw.split("wpem-event-action-url")[1:]:
            title = re.search(r'wpem-heading-text">([^<]+)', block)
            date = re.search(
                r"([A-Z][a-z]+ \d+)(?:st|nd|rd|th)?, (\d{4})\s+@\s+(\d+:\d+ [AP]M)", block
            )
            if not title or not date or BLOCK.search(plain(block)):
                continue
            kind = topic(title[1], CULTURE)
            at = local(f"{date[1]}, {date[2]}", date[3], "%B %d, %Y")
            if kind and upcoming(at):
                yield Story(
                    title[1],
                    source,
                    PCC,
                    f"مرکز فرهنگی ایرانیان آتلانتا، {time_of(at)}، برنامهٔ {kind} برگزار می‌کند.",
                    community=True,
                    activity=kind,
                    event_at=int(at.timestamp()),
                )


def afternoon(raw: str) -> int:
    """The highest temperature a station measured, in whole °F."""
    seen = [
        x["value"] for f in json.loads(raw)["features"]
        if (x := f["properties"]["temperature"])["value"] is not None
        # The Weather Service marks readings that failed its checks.
        and x["unitCode"] == "wmoUnit:degC" and x["qualityControl"] not in ("X", "Q", "B")
    ]
    if len(seen) < 3:
        raise ValueError("Too few temperature readings")
    return round(max(seen) * 9 / 5 + 32)


def compared(
    periods: list[dict], at: datetime, same: int, read: Callable[[str], str]
) -> tuple[str, str]:
    """People feel a change more than a number: until noon today against yesterday, then
    tomorrow against today."""
    at = at.astimezone(ATL)
    highs = {datetime.fromisoformat(p["startTime"]).astimezone(ATL).date(): p
             for p in periods if p["isDaytime"]}
    early = at.hour < 12
    day = at.date() + timedelta(days=not early)
    before = day - timedelta(days=1)
    names = ("امروز", "دیروز") if early else ("فردا", "امروز")
    p = highs[day]
    if any(x["temperatureUnit"] != "F" or type(x["temperature"]) is not int
           for x in (p, highs.get(before, p))):
        raise ValueError("Unexpected temperature")
    if before in highs:
        past = highs[before]["temperature"]
    else:
        # The forecast drops a day once its afternoon is over. A cold front can make midnight
        # the warmest hour, so use the same afternoon hours that the forecast describes.
        noon = datetime.combine(before, datetime.min.time(), ATL).replace(hour=12)
        span = (x.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                for x in (noon, noon.replace(hour=18)))
        past = afternoon(read(OBSERVED + "?start={}&end={}&limit=500".format(*span)))
    temp = p["temperature"]
    change = temp - past
    brief = f"{names[0]} بیشینهٔ دمای آتلانتا، {degrees(temp)} درجهٔ فارنهایت است. "
    if abs(change) <= same:
        brief += f"تقریباً مثل {names[1]}."
        said = f"هوای {names[0]} تقریباً مثل {names[1]} است."
    else:
        side = "گرم‌تر" if change > 0 else "سردتر"
        direction = "بیشتر" if change > 0 else "کمتر"
        brief += f"{fa_number(abs(change))} درجه {direction} از {names[1]}."
        said = f"{names[0]} حدود {fa_number(abs(change))} درجه {side} از {names[1]} می‌شود."
    return said + f" بیشینهٔ دما حدود {degrees(temp)} درجهٔ فارنهایت است." + rain(p), brief


def felt(raw: str, at: datetime, hours: int, least: int) -> str:
    """This hour's temperature in Atlanta, and how it feels when wind or humidity changes it."""
    data = json.loads(raw)["properties"]
    if not timedelta() <= at - datetime.fromisoformat(data["updateTime"]) <= timedelta(hours=hours):
        raise ValueError("Outdated hourly forecast")

    def value(name: str) -> int:
        series = data[name]
        if series["uom"] != "wmoUnit:degC":
            raise ValueError("Unexpected temperature")
        # Each value holds from its time until the next one's.
        past = [x["value"] for x in series["values"]
                if datetime.fromisoformat(x["validTime"].split("/")[0]) <= at]
        return round(past[-1] * 9 / 5 + 32)

    temp, feels = value("temperature"), value("apparentTemperature")
    said = f"الان دمای آتلانتا حدود {degrees(temp)} درجه است"
    if abs(temp - feels) >= least:
        said += f"، ولی {degrees(feels)} درجه احساس می‌شود"
    return said + ". "


def degrees(temp: int) -> str:
    return ("منفی " if temp < 0 else "") + fa_number(abs(temp))


def rain(p: dict) -> str:
    chance = p["probabilityOfPrecipitation"]["value"]
    if isinstance(chance, int) and 0 < chance <= 100:
        return f" احتمال بارش هم {fa_number(chance)} درصد است."
    return ""


def weather(
    raw: str, at: datetime, expires: datetime, hours: int, *, same: int = 0, feels: int = 1,
    read: Callable[[str], str] | None = None, skipped: list[str] | None = None,
) -> Iterator[Story]:
    data = json.loads(raw)["properties"]
    if not timedelta() <= at - datetime.fromisoformat(data["updateTime"]) <= timedelta(hours=hours):
        raise ValueError("Outdated forecast")
    now = change = brief = ""

    def without(what: str, exc: Exception) -> None:
        log.warning("Part of the forecast is unavailable, leaving it out",
                    extra={"fallback": True, "part": what, "cause": type(exc).__name__})
        if skipped is not None:
            skipped.append(f"NWS {what}")

    if read:
        try:
            now = felt(read(GRID), at, hours, feels)
        except Exception as exc:
            without("current temperature", exc)
        try:
            change, brief = compared(data["periods"], at, same, read)
        except Exception as exc:
            without("temperature comparison", exc)
    if change:
        says = "به گزارش هواشناسی، "
        alone = says + "در آتلانتا، " + change
        full = says + now + change
        # The unit is what the voice slurs most in the long reading. Drop it before the facts.
        yield Story(f"nws {at.date()} change", "NWS", NWS, full if now else alone,
                    brief=says + brief,
                    shorter=(full.replace("درجهٔ فارنهایت", "درجه"), alone) if now else ())
        return
    for p in data["periods"]:
        if datetime.fromisoformat(p["endTime"]) < expires:
            continue
        if not datetime.fromisoformat(p["startTime"]) <= at:
            break
        temp = p["temperature"]
        # Atlanta forecasts already use Fahrenheit. Keep the NWS number, including
        # three-digit summer highs, and reject unexpected units.
        if p["temperatureUnit"] != "F" or type(temp) is not int or abs(temp) >= 200:
            break
        label = "بیشینهٔ دمای امروز" if p["isDaytime"] else "کمینهٔ دمای امشب"
        if p.get("name") == "Overnight" and not p["isDaytime"]:
            label = "کمینهٔ دمای بامداد"
        line = (f"به گزارش هواشناسی، {label} در آتلانتا حدود {degrees(temp)} "
                "درجهٔ فارنهایت است.")
        yield Story("nws " + str(at.date()) + label, "NWS", NWS, line + rain(p), brief=line)
        break


def features(source: str, raw: str, now: datetime, days: int) -> Iterator[Story]:
    """An editorial allowlist. Ignore unrecognized headlines, even from a trusted source."""
    if source == "UGA Today":
        for item in ET.fromstring(raw).findall("./channel/item"):
            date = parsedate_to_datetime(item.findtext("pubDate", ""))
            title, url = item.findtext("title", ""), item.findtext("link", "")
            if (
                not timedelta() <= now - date <= timedelta(days=days)
                or BLOCK.search(title + plain(item.findtext("description", "")))
                or not url.startswith("https://news.uga.edu/")
            ):
                continue
            if re.fullmatch(r"UGA (?:School of Medicine )?awarded .*", title):
                subject = topic(title, {
                    "to expand rural medical education$": "گسترش آموزش پزشکی در مناطق روستایی",
                    "traumatic brain injury research$": "پژوهش دربارهٔ آسیب‌های مغزی ناشی از ضربه",
                    "cancer research$": "پژوهش دربارهٔ سرطان",
                    "agricultural research$": "پژوهش‌های کشاورزی",
                    "water quality research$": "پژوهش دربارهٔ کیفیت آب",
                })
                if subject:
                    yield Story(url, source, url,
                                f"دانشگاه جورجیا برای {subject}، کمک‌هزینه دریافت کرد.")
            if re.fullmatch(r"UGA dedicates new medical education and research building", title):
                yield Story(url, source, url,
                            "دانشگاه جورجیا از ساختمان تازهٔ آموزش و پژوهش پزشکی‌اش رونمایی کرد.")
    elif source == "Georgia DNR":
        rows = raw.split('class="views-row"')
        if len(rows) == 1:
            raise ValueError("Missing DNR news")
        for row in rows[1:]:
            summary = plain(row)
            date = re.search(r"\w+ \d+, \d{4}, (?:0?[1-9]|1[0-2]):\d+ [ap]m", summary)
            link = re.search(r'href="(/[\w-]+)"', row)
            if not date or not link or BLOCK.search(summary):
                continue
            at = datetime.strptime(date[0], "%B %d, %Y, %I:%M %p").replace(tzinfo=ATL)
            if not timedelta() <= now - at <= timedelta(days=days):
                continue
            if "Conservation Teacher of Year Grant" in summary and "pollinator habitat" in summary:
                yield Story(
                    link[1],
                    source,
                    "https://georgiawildlife.com" + link[1],
                    "در جورجیا، طرح یک معلم برای ایجاد زیستگاه حشرات گرده‌افشان در مدرسه، "
                    "کمک‌هزینهٔ آموزش حفاظت از طبیعت گرفت.",
                )
            if "Youth Birding" in summary and "Art Contest Opens" in summary:
                yield Story(
                    link[1],
                    source,
                    "https://georgiawildlife.com" + link[1],
                    "ادارهٔ منابع طبیعی جورجیا از آغاز مسابقهٔ هنری پرنده‌نگری نوجوانان خبر داد.",
                    activity="مسابقهٔ هنری",
                )
    elif source == "GPB":
        links = re.findall(r'href="(/news/(\d{4}/\d\d/\d\d)/([a-z0-9-]+))"', raw)
        if not links:
            raise ValueError("Missing GPB headlines")
        for path, date, title in dict.fromkeys(links):
            published = datetime.strptime(date, "%Y/%m/%d").replace(tzinfo=ATL)
            if BLOCK.search(title) or not timedelta() <= now - published <= timedelta(days=days):
                continue
            if re.fullmatch(r"peach-trees-are-running-behind-on-chill-hours(-again)?", title):
                yield Story(
                    path,
                    source,
                    "https://www.gpb.org" + path,
                    "درخت هلو برای اینکه بهار خوب شکوفه بده، باید توی زمستون "
                    "به اندازهٔ کافی سرما ببینه. به گزارش رادیوی عمومی جورجیا، "
                    "درخت‌های هلو تا اینجای فصل، کمتر از حد معمول سرما دیدن.",
                )
    elif source == "PCC School":
        content = plain(raw)
        if "Persian/Farsi Classes" in content and "We welcome children and adults" in content:
            yield Story(
                "school",
                source,
                SCHOOL,
                "و یک معرفی برای فارسی‌زبان‌های آتلانتا. "
                "مدرسهٔ مرکز فرهنگی ایرانیان، برای کودکان و بزرگسالان کلاس زبان فارسی دارد.",
                True,
            )
    elif source == "Georgia Tech PARS":
        if "Persian-American Resource Society" in raw and "student organization" in raw:
            yield Story(
                "pars",
                source,
                PARS,
                "برای دانشجوهای ایرانی آتلانتا، "
                "انجمن دانشجویی پارس در دانشگاه جورجیا تِک، جایی برای آشنایی و ارتباط با همدیگه‌ست.",
                True,
            )


# The state page also lists many metros, each with its own "Current Avg." row.
# Require the Georgia date badge, state table heading, columns and both rows together.
_PRICE = r"\$([0-9]{1,2}\.[0-9]{3,4})"
_BADGE = re.compile(r"Today['’]s AAA Georgia Avg\. " + _PRICE + r" Price as of (\d\d?/\d\d?/\d\d)")
_ROW = " ".join([_PRICE] * 4)
_STATE = re.compile(
    r"Georgia average gas prices Regular Mid-Grade Premium Diesel Current Avg\. "
    + _ROW + r" Yesterday Avg\. " + _ROW + r"(?= |$)")


def money(value: Decimal) -> str:
    """Speak gallons and daily changes rounded only after subtracting the reported prices."""
    dollars, cents = divmod(int((value * 100).to_integral_value(rounding=ROUND_HALF_UP)), 100)
    return " و ".join(filter(None, (
        f"{fa_number(dollars)} دلار" if dollars else "",
        f"{fa_number(cents)} سنت" if cents else "",
    )))


def fuel(raw: str, at: datetime) -> Story:
    """One report with two independently checked readings. All dates are Atlanta dates."""
    text = plain(raw)
    badges = set(_BADGE.findall(text))
    tables = _STATE.findall(text)
    if len(badges) != 1 or len(tables) != 1:
        raise ValueError("Missing or ambiguous Georgia fuel data")
    price, stamp = badges.pop()
    day = at.astimezone(ATL).date()
    if datetime.strptime(stamp, "%m/%d/%y").date() != day or price != tables[0][0]:
        raise ValueError("Outdated or inconsistent Georgia fuel prices")
    gas, _, _, diesel, past_gas, _, _, past_diesel = map(Decimal, tables[0])
    if min(gas, diesel, past_gas, past_diesel) < Decimal("0.01"):
        raise ValueError("Missing price in cents")

    def difference(delta: Decimal) -> str:
        if abs(delta) < Decimal("0.01"):
            return "کمتر از یک سنت"
        return "حدود " + money(abs(delta))

    lead = ("به گزارش تریپل اِی، میانگین قیمت بنزین معمولی در جورجیا، "
            f"امروز گالنی {money(gas)} بود. ")
    if delta := gas - past_gas:
        direction = "گران‌تر" if delta > 0 else "ارزان‌تر"
        lead += f"{difference(delta)} {direction} از دیروز."
    else:
        lead += "نسبت به دیروز تغییری نداشت."
    if delta := diesel - past_diesel:
        direction = "افزایش" if delta > 0 else "کاهش"
        second = (f"قیمتِ گازوئیل هم، با {difference(delta)} {direction} نسبت به دیروز، "
                  f"به گالنی {money(diesel)} رسید.")
    else:
        second = f"قیمت گازوئیل هم نسبت به دیروز تغییری نکرد و گالنی {money(diesel)} بود."
    return Story(f"fuel {day}", "AAA", AAA, lead + "\n" + second)


def collect(
    s: Any,
    now: datetime,
    at: datetime,
    expires: datetime,
    slot: int,
    get: Callable[[str], str] | None = None,
) -> tuple[list[Story], list[str]]:
    read = get or (lambda url: fetch(url, s))
    sources = [("UGA", UGA), ("Georgia State Parks", PARKS)]
    if s["radio_news_highlights"]:
        sources.extend(HIGHLIGHTS.items())
    hourly = s["radio_news_times"] == "hourly"
    if hourly or slot in (1, 3):
        sources.extend([("Georgia DNR", DNR), ("UGA Today", TODAY), ("GPB", GPB)])
    if at.astimezone(ATL).strftime("%H") in s["radio_news_fuel_hours"].split(", "):
        sources.append(("AAA", AAA))
    if hourly or slot in (0, 2):
        sources.append(("NWS", NWS))
    if s["radio_news_community"]:
        sources.insert(0, ("Atlanta PCC", PCC))
        if slot == 3:
            sources[1:1] = [("PCC School", SCHOOL), ("Georgia Tech PARS", PARS)]
    pool, skipped = [], []
    for name, url in sources:
        try:
            if url == AAA:
                stories = [fuel(read(url), at)]
            elif url == NWS:
                stories = weather(read(url), at, expires, s["radio_news_fresh"], read=read,
                                  same=s["radio_news_same_degrees"],
                                  feels=s["radio_news_feels_degrees"], skipped=skipped)
            elif url in (UGA, PARKS, PCC) or name in HIGHLIGHTS:
                if not s["radio_news_events"]:
                    continue
                if name in SEASONAL and at.month not in SEASON_MONTHS:
                    continue
                days = int(s["radio_news_tomorrow"])
                if name in HIGHLIGHTS:
                    # Concerts and celebrations need notice. Routine outings stay
                    # limited to today and tomorrow.
                    days = max(days, s["radio_news_ahead"])
                stories = events(name, read(url), expires, days, edition=at, get=read)
            else:
                stories = features(name, read(url), now, s["radio_news_days"])
            pool.extend(list(stories))
        except Exception as exc:
            log.error(
                "Omitting unavailable news source",
                extra={"fallback": True, "source": name, "cause": type(exc).__name__},
            )
            skipped.append(name)
    pool.sort(key=lambda story: story.event_at or 0)
    return pool, skipped
