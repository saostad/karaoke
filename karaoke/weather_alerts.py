"""Active National Weather Service alerts for Georgia, as short Persian lines for the radio.

Fixed wording only: the danger, the part of the state, the time and one safety tip. The alerts
themselves are never translated by a model."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from functools import cache

from .georgia import ATL, DAYS, Story
from .radio import fa_time

log = logging.getLogger(__name__)
SOURCE = "NWS alerts"
URL = "https://api.weather.gov/alerts/active?area=GA&status=actual"

# County FIPS codes by the centers in the Census Bureau's 2025 gazetteer. The first group is
# the Atlanta Regional Commission's area.
ATLANTA = {
    "057": "چروکی", "063": "کلیتون", "067": "کاب", "089": "دیکالب", "097": "داگلاس",
    "113": "فایت", "117": "فورسایت", "121": "فولتون", "135": "گوئینت", "151": "هنری",
    "247": "راکدیل",
}
REGIONS = {
    "شمال": "011 013 015 047 055 059 083 085 105 111 115 119 123 129 137 139 143 147 157 181 187 "
            "195 213 219 221 223 227 233 241 257 281 291 295 297 311 313 317",
    "جنوب": "001 003 005 007 017 019 025 027 037 039 049 061 065 069 071 075 087 095 099 101 127 "
            "131 155 161 173 177 179 183 185 191 201 205 229 243 253 273 275 277 287 299 305 321",
    "شرق": "029 031 033 043 051 073 103 107 109 125 163 165 167 189 209 245 251 267 279 "
           "283 301",
    "غرب": "045 053 077 145 149 197 199 215 231 239 249 255 259 261 263 269 285 293 307",
    "مرکز": "009 021 023 035 079 081 091 093 133 141 153 159 169 171 175 193 207 211 217 225 235 "
            "237 265 271 289 303 309 315 319",
}
REGIONS = {name: frozenset(codes.split()) for name, codes in REGIONS.items()}

INDOORS = "داخل ساختمان بمانید و از پنجره‌ها دور باشید."
ROADS = "از جاده‌های آب‌گرفته عبور نکنید."
COLD = "لباس گرم بپوشید و مراقب لوله‌های آب باشید."
HEAT = "آب زیاد بنوشید و در سایه بمانید."
TRAVEL = "اگر لازم نیست، رانندگی نکنید."
# What an event is called, and the safety tip said with its warning.
DANGERS = {
    "Tornado": ("گردباد", "همین الان به پایین‌ترین طبقه و دور از پنجره پناه ببرید."),
    "Extreme Wind": ("باد بسیار شدید", INDOORS),
    "Severe Thunderstorm": ("توفان شدید", INDOORS),
    "Flash Flood": ("سیلاب ناگهانی", ROADS),
    "Snow Squall": ("بوران ناگهانی", TRAVEL),
    "Hurricane": ("توفان هاریکِن", INDOORS),
    "Hurricane Force Wind": ("باد بسیار شدید", INDOORS),
    "Tropical Storm": ("توفان گرمسیری", INDOORS),
    "Tropical Cyclone Local": ("توفان گرمسیری", INDOORS),
    "Storm Surge": ("بالا آمدن آب دریا", "از ساحل دور بمانید."),
    "Tsunami": ("سونامی", "همین الان از ساحل دور شوید."),
    "Ice Storm": ("توفان یخ", TRAVEL),
    "Blizzard": ("کولاک", TRAVEL),
    "Winter Storm": ("توفان زمستانی", TRAVEL),
    "Winter Weather": ("برف و یخ‌زدگی", TRAVEL),
    "Flood": ("سیل", ROADS),
    "Coastal Flood": ("سیل ساحلی", ROADS),
    "Lakeshore Flood": ("سیل ساحلی", ROADS),
    "Freeze": ("یخ‌بندان", COLD),
    "Frost": ("یخ‌زدگی گیاه‌ها", COLD),
    "Extreme Cold": ("سرمای شدید", COLD),
    "Cold Weather": ("سرمای شدید", COLD),
    "Extreme Heat": ("گرمای شدید", HEAT),
    "Heat": ("گرمای شدید", HEAT),
    "High Wind": ("باد شدید", INDOORS),
    "Wind": ("باد شدید", INDOORS),
    "Lake Wind": ("باد شدید روی دریاچه‌ها", INDOORS),
    "Dense Fog": ("مه غلیظ", TRAVEL),
    "Freezing Fog": ("مه یخ‌زده", TRAVEL),
    "Dense Smoke": ("دود غلیظ", INDOORS),
    "Air Quality": ("آلودگی هوا", INDOORS),
    "Air Stagnation": ("آلودگی هوا", INDOORS),
    "Dust Storm": ("توفان گرد و خاک", TRAVEL),
    "Blowing Dust": ("گرد و خاک", TRAVEL),
    "Dust": ("گرد و خاک", TRAVEL),
    "Red Flag": ("آتش‌سوزی", "بیرون از خانه آتش روشن نکنید."),
    "Fire Weather": ("آتش‌سوزی", "بیرون از خانه آتش روشن نکنید."),
    "Extreme Fire Danger": ("آتش‌سوزی", "بیرون از خانه آتش روشن نکنید."),
    "Rip Current": ("جریان خطرناک دریا", "از ساحل دور بمانید."),
    "High Surf": ("موج‌های بلند دریا", "از ساحل دور بمانید."),
    "Beach Hazards": ("خطر در ساحل", "از ساحل دور بمانید."),
}
# Warnings that can't wait for the next hourly bulletin.
URGENT = {"Tornado", "Extreme Wind", "Severe Thunderstorm", "Flash Flood", "Snow Squall",
          "Hurricane", "Storm Surge", "Tsunami", "Ice Storm", "Blizzard"}
# A special statement has no subject of its own. Its text names one.
TOPICS = {
    r"tornado|funnel": "گردباد",
    r"thunderstorm|lightning|hail": "رعد و برق و باد تند",
    r"black ice|icy|freezing (?:rain|drizzle)|snow|sleet": "یخ‌زدگی جاده‌ها",
    r"\bfog": "مه غلیظ",
    r"fire danger|wildfire|burning": "آتش‌سوزی",
    r"wind (?:gusts|speeds)|gusty|\bwinds\b": "باد شدید",
    r"flood|heavy rain": "باران شدید",
    r"cold|freez|frost|wind chill": "سرمای شدید",
    r"heat": "گرمای شدید",
    r"smoke|ash\b": "دود غلیظ",
}
OTHER = "هوای خطرناک"
# Even a few minutes between severe warnings are too long for these.
NOW = {f"alert Warning {DANGERS[x][0]}" for x in ("Tornado", "Extreme Wind", "Tsunami")}
SEVERITY = ("Extreme", "Severe", "Moderate", "Minor", "Unknown")
SAYS = "به گزارش هواشناسی، "
WORDS = (*{name for name, _ in DANGERS.values()}, *TOPICS.values(), OTHER, *ATLANTA.values(),
         "هشدار", "احتمال", "مراقب", "سراسر", "شهرستان", "شهرستان‌های")


def clock(at: datetime, near: datetime) -> str:
    """The day only when it isn't the same as near's."""
    if at.hour == at.minute == 0:
        at, said = at - timedelta(minutes=1), "نیمه‌شب"
    else:
        part = ("بامداد" if at.hour < 5 else "صبح" if at.hour < 12 else "ظهر" if at.hour == 12
                else "بعدازظهر" if at.hour < 18 else "شب")
        said = f"{fa_time(at.hour % 12 or 12, at.minute).removesuffix(' است.')} {part}"
    return said if at.date() == near.date() else f"{said} {DAYS[at.weekday()]}"


def listed(names: list[str]) -> str:
    return " و ".join(filter(None, ("، ".join(names[:-1]), names[-1])))


def place(counties: set[str], detail: bool = False) -> str:
    """The parts of Georgia, e.g. بخش‌هایی از شمال و غرب جورجیا."""
    metro = counties & ATLANTA.keys()
    parts = [name for name, codes in REGIONS.items() if counties & codes]
    whole = set().union(*(REGIONS[name] for name in parts), ATLANTA if metro else ())
    most = 2 * len(counties) >= len(whole)
    if metro and len(parts) == len(REGIONS):
        return "سراسر جورجیا" if most else "نقاط مختلف جورجیا"
    near = "آتلانتا و اطرافش" if metro else ""
    if detail and 0 < len(metro) <= 2:
        names = [ATLANTA[code] for code in sorted(metro)]
        near = ("شهرستان " if len(names) == 1 else "شهرستان‌های ") + listed(names)
        if not parts:
            return near
    said = " و ".join(filter(None, (near, parts and listed(parts) + " جورجیا")))
    return said if most else "بخش‌هایی از " + said


@cache
def note(message: str, event: str) -> None:
    """Once for each event: the same feed is read every minute."""
    log.warning(message, extra={"fallback": True, "event": event})


def subject(event: str, p: dict) -> tuple[str, str, str]:
    """What it is, how sure (warning, watch, other) and the safety tip."""
    base, _, kind = event.rpartition(" ")
    if event == "Special Weather Statement":
        text = " ".join((*p["parameters"].get("NWSheadline", ()), p.get("description") or ""))
        name = next((v for k, v in TOPICS.items() if re.search(k, text, re.I)), OTHER)
        return name, "Advisory", ""
    name, advice = DANGERS.get(event) or DANGERS.get(base) or (OTHER, "")
    if name == OTHER:
        note("Unnamed weather alert, using a general line", event)
    return name, kind if kind in ("Warning", "Watch") else "Advisory", advice


def identity(p: dict) -> set[str]:
    """An event keeps its VTEC number through updates. Empty: this message only ends events."""
    codes = [x.strip("/").split(".") for x in p["parameters"].get("VTEC", ())]
    if not codes:
        return {p["id"]}
    return {".".join(x[2:6]) for x in codes if x[1] not in ("CAN", "EXP", "UPG")}


def stories(raw: str, now: datetime, air: datetime | None = None) -> list[Story]:
    """One line for each kind of alert still in effect at air time, the most dangerous first."""
    air = max(now, air or now).astimezone(ATL)
    found: dict[tuple[str, str], dict] = {}
    for feature in json.loads(raw)["features"]:
        p = feature["properties"]
        counties = {x[3:] for x in p["geocode"].get("SAME", ()) if x.startswith("013")}
        end = p["ends"] and datetime.fromisoformat(p["ends"])
        if (p["status"] != "Actual" or p["messageType"] == "Cancel" or not counties
                or not (ids := identity(p)) or datetime.fromisoformat(p["expires"]) <= now
                or end and end <= air):
            continue
        if p["category"] != "Met":
            note("Omitting an alert that is not about the weather", p["event"])
            continue
        name, kind, advice = subject(p["event"], p)
        group = found.setdefault((name, kind), {
            "ids": set(), "counties": set(), "starts": [], "ends": [], "severity": [],
            "advice": advice, "urgent": False})
        group["ids"] |= ids
        group["counties"] |= counties
        group["starts"].append(datetime.fromisoformat(p["onset"] or p["effective"]))
        group["ends"].append(end)
        group["severity"].append(p["severity"] if p["severity"] in SEVERITY else "Unknown")
        group["urgent"] |= (kind == "Warning" and
                            p["event"].removesuffix(" Warning") in URGENT)
    out = []
    for (name, kind), x in found.items():
        start = min(x["starts"]).astimezone(ATL)
        ends = x["ends"]
        span = []
        if start > air:
            span.append("از " + clock(start, air))
        if ends[0] and len(set(ends)) == 1:
            span.append("تا " + clock(ends[0].astimezone(ATL), max(start, air)))
        when = " ".join(span)
        prefix = f"{when}، " if when else ""
        named, region = (
            SAYS + {
                "Warning": (f"هشدار {name} برای {area} {when} برقرار است." if when else
                            f"در {area} هشدار {name} صادر شده."),
                "Watch": f"{prefix}احتمال {name} در {area} وجود دارد.",
                "Advisory": f"{prefix}در {area} مراقب {name} باشید.",
            }[kind] for area in (place(x["counties"], x["urgent"]), place(x["counties"])))
        advice = " " + x["advice"] if kind == "Warning" and x["advice"] else ""
        known = [e for e in ends if e]
        # A short warning must leave the air as it ends. A long river flood lasts to its last day.
        until = min(known, default=None) if x["urgent"] else (
            max(known) if len(known) == len(ends) else None)
        out.append((
            (not x["urgent"], min(map(SEVERITY.index, x["severity"])),
             ("Warning", "Watch", "Advisory").index(kind)),
            Story(f"alert {kind} {name}", SOURCE, "https://www.weather.gov/alerts",
                  named + advice,
                  alerts=tuple(sorted(x["ids"])), urgent=x["urgent"],
                  until=until and int(until.timestamp()),
                  shorter=(region + advice, region))))
    return [story for _, story in sorted(out, key=lambda x: x[0])]


def pick(active: Iterable[Story], history: list[dict], limit: int) -> list[Story]:
    """Dangerous ones always. Then the least recently said, so every active alert gets a turn."""
    last = {item["key"]: i for i, item in enumerate(history)}
    active = list(active)
    urgent = [x for x in active if x.urgent]
    calm = sorted((x for x in active if not x.urgent), key=lambda x: last.get(x.key, -1))
    # Rotate eligibility, then put warnings before watches and advisories on air.
    chosen = calm[:max(0, limit - len(urgent))]
    return urgent + sorted(chosen, key=lambda x: (
        not x.key.startswith("alert Warning "), x.key.startswith("alert Advisory ")))
