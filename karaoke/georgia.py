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
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

import certifi

from .radio import fa_number, fa_time

log = logging.getLogger(__name__)
ATL = ZoneInfo("America/New_York")
NWS = "https://api.weather.gov/gridpoints/FFC/51,87/forecast"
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
    r"religio|church|christ|mosque|islam|jewish|synagogue|worship|prayer|faith|bible|religious|"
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


def local(date: str, clock: str, fmt: str = "%b %d, %Y") -> datetime:
    if ":" not in clock:
        clock = clock.replace(" ", ":00 ")
    return datetime.strptime(f"{date} {clock}", f"{fmt} %I:%M %p").replace(tzinfo=ATL)


def events(source: str, raw: str, after: datetime, days: int, *,
           edition: datetime | None = None) -> Iterator[Story]:
    last = (edition or after).astimezone(ATL).date() + timedelta(days=days)

    def upcoming(at: datetime) -> bool:
        return at.timestamp() > after.timestamp() and at.date() <= last

    if source == "Georgia State Parks":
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


def weather(raw: str, at: datetime, expires: datetime, hours: int) -> Iterator[Story]:
    data = json.loads(raw)["properties"]
    if not timedelta() <= at - datetime.fromisoformat(data["updateTime"]) <= timedelta(hours=hours):
        raise ValueError("Outdated forecast")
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
        number = ("منفی " if temp < 0 else "") + fa_number(abs(temp))
        label = "بیشینهٔ دمای امروز" if p["isDaytime"] else "کمینهٔ دمای امشب"
        if p.get("name") == "Overnight" and not p["isDaytime"]:
            label = "کمینهٔ دمای بامداد"
        line = f"طبق پیش‌بینی هواشناسی آمریکا، {label} در آتلانتا حدود {number} درجهٔ فارنهایت است."
        rain = p["probabilityOfPrecipitation"]["value"]
        if isinstance(rain, int) and 0 < rain <= 100:
            line += f" احتمال بارش هم {fa_number(rain)} درصد است."
        yield Story("nws " + str(at.date()) + label, "NWS", NWS, line)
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
    hourly = s["radio_news_times"] == "hourly"
    if hourly or slot in (1, 3):
        sources.extend([("Georgia DNR", DNR), ("UGA Today", TODAY), ("GPB", GPB)])
    if hourly or slot in (0, 2):
        sources.append(("NWS", NWS))
    if s["radio_news_community"]:
        sources.insert(0, ("Atlanta PCC", PCC))
        if slot == 3:
            sources[1:1] = [("PCC School", SCHOOL), ("Georgia Tech PARS", PARS)]
    pool, skipped = [], []
    for name, url in sources:
        try:
            if url == NWS:
                stories = weather(read(url), at, expires, s["radio_news_fresh"])
            elif url in (UGA, PARKS, PCC):
                if not s["radio_news_events"]:
                    continue
                stories = events(name, read(url), expires,
                                 int(s["radio_news_tomorrow"]), edition=at)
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
