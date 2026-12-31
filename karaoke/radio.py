"""The radio's presenter: what is said between two songs, spoken beforehand.

Radio can fade long songs in a vocal pause. Between songs the presenter
introduces the next track and shares stories, the time, weather and messages.
Every sentence is a short sound file, made once here by a
text-to-speech service on this computer (Smart Voices, https://github.com/saostad/smart-voices)
and named by what is said and by which voice (clip_name), so a changed station name, song title
or voice makes only what it changes. web.py publishes them with the songs, so the radio also
talks on the web player and in the phone app, with this computer off.

Only names that are sure to be said right are said: a singer's Persian spelling comes from
radio_names.json and Settings → Radio; a title is left out when it has a website or both
alphabets in it. A song with nothing sure to say gets none of its own sentences.
"""

from __future__ import annotations

import calendar
import hashlib
import io
import json
import logging
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np

from . import occasions, ravi
from .config import FIELDS_BY_KEY
from .lyrics import normalize_for_alignment
from .occasions import YALDA

if TYPE_CHECKING:
    from .service import Service

log = logging.getLogger(__name__)

NAMES_FILE = Path(__file__).with_name("radio_names.json")
CLIP = re.compile(r"[0-9a-f]{16}\.mp3")
MADE = 1  # changes how the clips sound: one more, and all are made again
LEGACY_KBPS = 64
LEVEL = 10 ** (-17 / 20)  # each clip's loudness (RMS): the presenter doesn't jump up and down
FOLLOW, PERSIAN, ENGLISH = "follow the song", "Persian", "English"
LANGUAGES = (FOLLOW, PERSIAN, ENGLISH)
TEMPERATURES = range(-30, 121)  # °C in the cold, °F in the heat
PARTS = ("morning", "noon", "afternoon", "evening", "night")
SKY = ("clear-day", "clear-night", "partly", "cloudy", "fog", "rain", "snow", "thunder")

_ARABIC = re.compile(r"[\u0600-\u06ff]")
_LATIN = re.compile(r"[A-Za-z]")


# ---------- numbers as words -----------------------------------------------------------------
_FA = ("صفر یک دو سه چهار پنج شش هفت هشت نه ده یازده دوازده سیزده چهارده پانزده شانزده هفده "
       "هجده نوزده").split()
_FA_TENS = "_ _ بیست سی چهل پنجاه شصت هفتاد هشتاد نود".split()
_EN = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
       "fifteen sixteen seventeen eighteen nineteen").split()
_EN_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def fa_number(n: int) -> str:
    if n < 20:
        return _FA[n]
    if n < 100:
        return _FA_TENS[n // 10] + (f" و {_FA[n % 10]}" if n % 10 else "")
    return "صد" + (f" و {fa_number(n - 100)}" if n > 100 else "")


def en_number(n: int) -> str:
    if n < 20:
        return _EN[n]
    if n < 100:
        return _EN_TENS[n // 10] + (f"-{_EN[n % 10]}" if n % 10 else "")
    return "a hundred" + (f" and {en_number(n - 100)}" if n > 100 else "")


def fa_time(hour: int, minute: int) -> str:
    part = {0: "", 15: " و ربع", 30: " و نیم"}.get(minute, f" و {fa_number(minute)} دقیقه")
    return f"ساعت {fa_number(hour)}{part} است."


def en_time(hour: int, minute: int) -> str:
    if minute == 0:
        return f"It's {en_number(hour)} o'clock."
    said = {15: "quarter", 30: "half", 45: "quarter"}.get(minute) or \
        en_number(minute if minute < 30 else 60 - minute)
    if minute <= 30:
        return f"It's {said} past {en_number(hour)}."
    return f"It's {said} to {en_number(hour % 12 + 1)}."


def presenter_time(lang: str, hour: int, minute: int) -> str:
    """Speak relative to a familiar landmark. Events and editions keep exact times."""
    following = hour % 12 + 1
    if minute % 15 == 0:
        if lang == "fa" and minute == 45:
            return f"یک ربع مونده به ساعت {fa_number(following)}."
        return fa_time(hour, minute) if lang == "fa" else en_time(hour, minute)
    # Use the same words across adjacent minutes. The clip store deduplicates them.
    h, nxt = fa_number(hour), fa_number(following)
    en, after = en_number(hour), en_number(following)
    # Five-minute landmarks in normal speech, keeping the side of each quarter.
    landmark = round(minute / 5) * 5
    if landmark in (0, 5):
        fa, english = f"چند دقیقه از ساعت {h} گذشته.", f"It's a few minutes past {en}."
    elif landmark == 10:
        fa, english = f"ده دقیقه‌ای از ساعت {h} گذشته.", f"It's about ten past {en}."
    elif landmark == 15 and minute < 15:
        fa, english = f"چیزی نمونده به {h} و ربع.", f"It's almost quarter past {en}."
    elif landmark == 15:
        fa, english = f"کمی از {h} و ربع گذشته.", f"It's just after quarter past {en}."
    elif landmark == 20:
        fa, english = f"بیست دقیقه‌ای از ساعت {h} گذشته.", f"It's about twenty past {en}."
    elif minute < 30:
        fa, english = f"چند دقیقه مونده به {h} و نیم.", f"It's nearly half past {en}."
    elif landmark in (30, 35):
        fa, english = f"چند دقیقه از {h} و نیم گذشته.", f"It's a little after half past {en}."
    elif landmark == 40:
        fa, english = f"بیست دقیقه‌ای مونده به ساعت {nxt}.", f"It's about twenty to {after}."
    elif landmark == 45:
        fa, english = f"یه ربعی مونده به ساعت {nxt}.", f"It's about a quarter to {after}."
    elif landmark == 50:
        fa, english = f"ده دقیقه‌ای مونده به ساعت {nxt}.", f"It's about ten to {after}."
    else:
        fa, english = f"چند دقیقه مونده به ساعت {nxt}.", f"It's a few minutes to {after}."
    return fa if lang == "fa" else english


# ---------- what is said ---------------------------------------------------------------------
@dataclass(frozen=True)
class Line:
    lang: str  # fa | en
    text: str
    artist: str = ""
    speed: float | None = None
    opening: bool = False
    # Each turn is (co-host, text). One mixed clip keeps the bed continuous.
    turns: tuple[tuple[bool, str], ...] = ()
    voice: str = ""


# Short original exchanges, independent of the preceding song or time of day.
DIALOGUES = (
    ((True, "داریوش، شده برسی خونه، ولی از ماشین پیاده نشی؟"),
     (False, "آره، وقتی هنوز یه بند از آهنگ مونده."),
     (True, "مخصوصاً اگه بهترین جاش، همون بند آخر باشه.")),
    ((False, "پریسا، از کجا می‌شه فهمید یه آهنگ حسابی توی دلت نشسته؟"),
     (True, "وقتی آهنگ تموم می‌شه، ولی تو هنوز داری ادامه‌ش رو می‌خونی.")),
    ((True, "اگه بخوای یه آهنگ برای کسی بفرستی، کنارش چی می‌نویسی؟"),
     (False, "فقط می‌نویسم، دقیقهٔ دو رو خوب گوش کن."),
     (True, "پس حرف اصلی رو گذاشتی خواننده بگه.")),
    ((False, "پریسا، آهنگ بعدی رو برای کی می‌فرستی؟"),
     (True, "برای اون دوستی که همیشه می‌گه، رسیدی خونه خبر بده.")),
    ((True, "می‌دونی کدوم آهنگ رو هیچ‌وقت نمی‌شه آروم خوند؟"),
     (False, "کدوم رو؟"),
     (True, "همونی که توی ماشین، همه با هم بلدیم!")),
    ((False, "وقتی یه ترانهٔ قدیمی می‌شنوی، اول یاد چی می‌افتی؟"),
     (True, "گاهی حتی یادم نمیاد اسم آهنگ چی بود، ولی دقیق یادمه کجا شنیدمش.")),
    ((True, "توی سفر، کی باید آهنگ انتخاب کنه؟"),
     (False, "هر کسی که کنار راننده نشسته."),
     (True, "پس من صندلیِ جلو رو از الان رزرو می‌کنم!")),
    ((False, "بعضی آهنگ‌ها رو باید دو بار شنید."),
     (True, "چرا دو بار؟"),
     (False, "بار اول خودم باهاش می‌خونم. بار دوم، نوبتِ خواننده‌ست!")),
    ((True, "تا حالا شده سال‌ها یه قسمت از ترانه رو اشتباه بخونی؟"),
     (False, "آره، بدترش اینه که وقتی درستش رو می‌فهمم، دیگه به دلم نمی‌شینه.")),
    ((True, "داریوش، دلت می‌خواد الان کجا باشی؟"),
     (False, "کنارِ دریا، با یه فنجون چای و یه آهنگ خوب."),
     (True, "چای و دریا با خودت، آهنگ با من!")),
)


def station(lang: str, settings: Any) -> str:
    return (settings["radio_name_fa"] if lang == "fa" else settings["radio_name"]).strip()


def opening(lang: str, settings: Any) -> Line:
    st = station(lang, settings)
    text = (f"شما به {st} گوش می‌دهید. از خاطره‌های دیروز تا ریتم امروز، با شما هستیم."
            if lang == "fa" else
            f"You’re listening to {st}. Old favorites, fresh sounds. Let’s turn it up!")
    if lang == "fa" and settings["radio_voice_fa"] == "pokka-ravi":
        text = f"شما به {st} گوش می‌دهید و از خاطره‌های دیروز تا ریتم امروز با شما هستیم."
    return Line(lang, text, opening=True)


# Use the listener's Gregorian month at playback. The same files work offline
# through the next year. Older players use the undated dedication as "next".
_FA_MONTHS = "ژانویه فوریه مارس آوریل مِی ژوئن ژوئیه آگوست سِپتَمبر اکتبر نوامبر دسامبر".split()
_BIRTHDAY = re.compile(
    r"\b(?:تولد(?:ت|تون|تان|م)?|tavall?oo?d(?:et|am)?|happy[ -]*birthdays?|birthday)\b"
    r"(?!\s+(?:دوباره|dobare)\b)", re.I)
_WISH = re.compile(r"\b(?:تولد(?:ت|تون|تان)?\s+مبارک|happy\s+birthday)\b", re.I)


def fa_month(month: int) -> str:
    return _FA_MONTHS[month - 1]


def fa_ordinal(n: int) -> str:
    """A day of the month, e.g. بیست و سوم."""
    if n == 1:
        return "اول"
    word = fa_number(n)
    if word.endswith("سه"):
        return word.removesuffix("سه") + "سوم"
    return word + ("‌اُم" if word.endswith("سی") else "م")


def birthday_song(svc: Service, song: dict[str, Any]) -> bool:
    if _BIRTHDAY.search(normalize_for_alignment(song["title"]).replace("_", " ")):
        return True
    sid, version = song["id"], song.get("lyrics_version")
    if not version:
        return False
    saved = svc.birthday_lyrics.get(sid)
    if saved and saved[0] == version:
        return saved[1]
    lyrics = svc.db.lyrics(sid, version)
    if not lyrics:
        return False
    text = " ".join(word["text"] for line in lyrics["data"]["lines"] for word in line["words"])
    text = normalize_for_alignment(text)
    # A repeated wish distinguishes a refrain from a passing reference.
    found = _WISH.finditer(text)
    birthday = next(found, None) is not None and next(found, None) is not None
    svc.birthday_lyrics[sid] = (version, birthday)
    return birthday


def birthday_lines(lang: str) -> dict[str, str]:
    if lang == "fa":
        # Some month names sound clearer when followed by a pause and a short wish.
        wishes = {"any": "اگه امروز تولدتونه، تولدتون مبارک! این آهنگ تقدیم به شما."}
        for i, month in enumerate(_FA_MONTHS, 1):
            if month in {"مِی", "ژوئیه", "سِپتَمبر", "اکتبر"}:
                wishes[str(i)] = (f"مُتولّدهای ماهِ {month}، تولدتون مبارک! "
                                  "این آهنگ تقدیم به شما، با آرزوی یک سالِ پُر از شادی.")
            else:
                wishes[str(i)] = (f"این آهنگ تقدیم به شما که توی ماهِ {month} به دنیا اومدین. "
                                  "تولدتون مبارک! سالِ تازهٔ زندگیتون پُر از شادی باشه.")
        return wishes
    return {"any": "If today is your birthday, happy birthday! This one's for you."} | {
        str(i): f"To everyone celebrating a birthday in {month}, happy birthday! "
                "This song is for you."
        for i, month in enumerate(calendar.month_name) if i}


def general(lang: str, settings: Any) -> dict[str, Any]:
    """The sentences for any song: {what: [text] or {when: text}}."""
    st = station(lang, settings)
    times = [(h, m) for h in range(1, 13) for m in range(60)]
    if lang == "fa":
        # Keep each Ravi introduction in one breath. These scripts also key the
        # rehearsal, dry take and mixed recording, including a custom station name.
        if settings["radio_voice_fa"] == "pokka-ravi":
            ident = [f"شما دارید به {st} گوش می‌دهید.",
                     f"اینجا {st}، با موسیقی در تمام ساعت‌های شب و روز.",
                     f"{st}، همراه شما، بیست و چهار ساعته.", f"با {st} بمانید.",
                     f"با موسیقی در {st} همراه ما باشید."]
            hello = {
                "morning": f"سلام، {st} براتون صبح خوبی آرزو می‌کنه.",
                "noon": f"سلام، از {st} ظهر خوبی براتون آرزو می‌کنم.",
                "afternoon": f"عصر شما بخیر، با {st} همراهید.",
                "evening": f"سلام، امیدوارم امشب با {st} بهتون خوش بگذره.",
                "night": f"سلام، از {st} شب آرومی براتون آرزو می‌کنم.",
            }
        else:
            ident = [f"شما دارین به {st} گوش می‌دین.",
                     f"اینجا {st} است. موسیقی، در تمام ساعت‌های شب و روز.",
                     f"{st}، همراه شما، بیست و چهار ساعته.", f"با {st} بمانید.",
                     f"همراه ما باشید، با موسیقی، در {st}."]
            hello = {
                "morning": f"سلام، صبحتون بخیر. اینجا {st} است. امیدوارم روزِ خوبی داشته باشید.",
                "noon": f"سلام، ظهرِ شما به خیر. اینجا {st} است. امیدوارم روز خوبی داشته باشید.",
                "afternoon": f"سلام به شما، عصر شما بخیر. با {st} همراهید. خسته نباشید.",
                "evening": f"سلام، عصر شما بخیر. اینجا {st} است. "
                           "امیدوارم امشب پیشِ عزیزانتون، بهتون خوش بگذره.",
                "night": f"سلام، شب شما به خیر. اینجا {st} است. "
                         "امیدوارم فردا روز خوبی داشته باشید.",
            }

        def spoken(text: str, *, clock: bool = False) -> str:
            if settings["radio_voice_fa"] != "pokka-ravi":
                return text
            return ravi.clock(text) if clock else ravi.reading(text)

        return {
            "ident": ident,
            "hello": hello,
            "next": ["حالا با هم به آهنگ بعدی گوش می‌کنیم.",
                     "ببینیم این ترانه، شما را یاد چه خاطره‌ای می‌اندازد."],
            "occasions": occasions.messages(lang, st) if settings["radio_occasions"] else {},
            "time": {f"{h}:{m:02}": spoken(presenter_time(lang, h, m), clock=True)
                     for h, m in times},
            "sky": {"clear-day": "هوای بیرون آفتابی است.", "clear-night": "آسمان امشب صاف است.",
                    "partly": "هوا کمی ابری است.", "cloudy": "هوا ابری است.",
                    "fog": "هوا مه‌آلود است.", "rain": "هوا بارانی است.",
                    "snow": "هوا برفی است.", "thunder": "هوا توفانی است، با رعد و برق."},
            "fahrenheit": {
                str(n): spoken(f"دمای هوا حدود {('منفی ' if n < 0 else '')}{fa_number(abs(n))} "
                               "درجهٔ فارنهایت است.") for n in TEMPERATURES},
            "temp": {
                str(n): spoken(f"دما حدود {fa_number(abs(n))} درجه"
                               f"{' زیر صفر' if n < 0 else ''} است.")
                for n in TEMPERATURES},
        }
    return {
        "ident": [f"You're listening to {st}.", f"This is {st}. Music, twenty-four hours a day.",
                  f"You're with {st}, all day and all night.", f"Stay with us, here on {st}.",
                  f"{st}. The songs you love, one after another."],
        "hello": {
            "morning": f"Good morning! This is {st}. Here's to a bright, energetic day.",
            "noon": f"It's lunchtime on {st}. Hope the rest of your day goes well.",
            "afternoon": f"Good afternoon! Here's a little lift from {st} to see you through.",
            "evening": f"Good evening! This is {st}. Enjoy your time with the people you love.",
            "night": f"You're up late with {st}. Have a peaceful night and a bright tomorrow.",
        },
        "next": ["Let's go on with the next song.", "And now, another song."],
        "occasions": occasions.messages(lang, st) if settings["radio_occasions"] else {},
        "time": {f"{h}:{m:02}": presenter_time(lang, h, m) for h, m in times},
        "sky": {"clear-day": "It's sunny outside.", "clear-night": "The sky is clear tonight.",
                "partly": "It's partly cloudy outside.", "cloudy": "It's cloudy outside.",
                "fog": "It's foggy out there.", "rain": "It's raining outside.",
                "snow": "It's snowing outside.", "thunder": "There are thunderstorms around."},
        "fahrenheit": {str(n): f"It's about {('minus ' if n < 0 else '')}{en_number(abs(n))} "
                               f"degree{'s' if abs(n) != 1 else ''} Fahrenheit."
                       for n in TEMPERATURES},
        "temp": {str(n): f"It's about {en_number(abs(n))} degrees"
                         f"{' below zero' if n < 0 else ''}." for n in TEMPERATURES},
    }


@cache
def _known_names() -> dict[str, str]:
    from .service import singer_key
    return {singer_key(k): v for k, v in json.loads(NAMES_FILE.read_text("utf-8")).items()}


def persian_names(settings: Any) -> dict[str, str]:
    """{service.singer_key: how the name is written in Persian}: the known ones, and the owner's
    ("Ebi = ابی", one a line)."""
    from .service import singer_key
    own = (ln.split("=", 1) for ln in settings["radio_names"].splitlines() if "=" in ln)
    return _known_names() | {singer_key(k): v.strip() for k, v in own if v.strip()}


_TOGETHER = re.compile(r"\s*(?:&|\band\b|\bfeat\b\.?|\bft\b\.?|,)\s*", re.I)


def said_singer(artist: str | None, lang: str, sung_in: str | None, names: dict[str, str]) -> str:
    """The singer's name to say in lang, or "" when it isn't sure how."""
    from .service import singer_key, singer_name
    name = singer_name(artist)
    if not name:
        return ""
    if lang == "fa":
        if _ARABIC.search(name) and not _LATIN.search(name):
            return name
        whole = names.get(singer_key(name))
        each = [names.get(singer_key(p)) for p in _TOGETHER.split(name) if p.strip()]
        return whole or (" و ".join(each) if each and all(each) else "")
    known = all(singer_key(p) in names for p in _TOGETHER.split(name) if p.strip())
    latin = re.fullmatch(r"[^\W\d_]+(?:[ .'’&-]+[^\W\d_]+)*\.?", name) and not _ARABIC.search(name)
    return re.sub(r"\s*&\s*", " and ", name) if latin and (known or sung_in != "fa") else ""


def said_title(title: str, lang: str, sung_in: str | None, most: int) -> str:
    """The song's title to say in lang, or "": one alphabet, no website, and not too long."""
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title).split("|")[0]
    text = re.sub(r"\s+", " ", text).strip(" -–—~")
    if not text or len(text) > most:
        return ""
    if lang == "fa":
        return text if re.fullmatch(r"[\u0600-\u06ff\u200c\s،]+", text) else ""
    if sung_in == "fa":
        return ""  # Persian words in Latin letters: an English voice gets them wrong
    return text if re.fullmatch(r"[^\W\d_]+(?:[ ,'’!?-]+[^\W\d_]+)*[!?]?", text) and \
        _LATIN.search(text) and not _ARABIC.search(text) else ""


def language_for(sung_in: str | None, settings: Any) -> str:
    choice = settings["radio_language"]
    if choice == FOLLOW:
        return "fa" if sung_in == "fa" else "en"
    return "fa" if choice == PERSIAN else "en"


def song_lines(song: dict[str, Any], sung_in: str | None, settings: Any,
               names: dict[str, str]) -> dict[str, Line]:
    """{"out": said after the song, "next": said before it}; {} when there is nothing sure."""
    lang = language_for(sung_in, settings)
    who = said_singer(song["artist"], lang, sung_in, names)
    what = said_title(song["title"], lang, sung_in, settings["radio_title_letters"])
    if lang == "fa" and who and not what:
        # Some uploads have "Latin title | خواننده - عنوان". Only trust an exact artist.
        parts = re.split(r"[|｜]", song["title"])
        if len(parts) == 2:
            pair = re.split(r"\s+[-–—]\s+", parts[1].strip(), maxsplit=1)
            if len(pair) == 2 and pair[0] == who:
                what = said_title(pair[1], lang, sung_in, settings["radio_title_letters"])
    if who and what == who:
        what = ""
    if not who:
        return {}
    pick = int(hashlib.md5(song["id"].encode()).hexdigest(), 16)
    artist = who if lang == "fa" else ""
    if lang == "fa":
        is_ravi = settings["radio_voice_fa"] == "pokka-ravi"
        if is_ravi:
            # Only mark the credit, leaving titles and the original artist hint intact.
            marked = {"ابی": "اِبّی", "سیاوش قمیشی": "سیاوش قُمیشی", "مهستی": "مَهَسْتی",
                      "معین": "مُعِین", "بلک کتس": "گروهِ بْلَکْ کَتْسْ"}
            who = " و ".join(marked.get(name, name) for name in who.split(" و "))
        # Ravi can pause at the opening guillemet and lose the linking vowel.
        title = f"ترانه‌ی {what}" if is_ravi else f"ترانهٔ «{what}»"
        link = is_ravi and any(n in {"معین", "بلک کتس"} for n in artist.split(" و "))
        credit = f"با صدایِ {who}" if link else f"با صدای {who}"
        previous = [f"این «{what}» بود، {credit}.", f"«{what}» را شنیدید، از {who}."] \
            if what else [f"این آهنگ از {who} بود.", f"از {who} شنیدید."]
        if is_ravi and artist == "بلک کتس" and not what:
            # Short recaps can lose the final s or voice it before بود.
            previous = [f"این ترانه از {who} بود."]
        upcoming = [
            f"در ادامه، {credit}، {title} را می‌شنویم.",
            f"حالا، {title} را {credit} می‌شنویم.",
            f"از {who}، {title} را برایتان انتخاب کردیم.",
            f"این بار، به {title} {credit} گوش می‌کنیم.",
        ] if what else [
            f"آهنگ بعدی را {credit} می‌شنویم.",
            f"در ادامه، با هم به ترانه‌ای از {who} گوش می‌کنیم.",
            f"این بار، آهنگی از {who} برایتان انتخاب کردیم.",
        ]
        out, nxt = previous[pick % len(previous)], upcoming[pick % len(upcoming)]
    else:
        ways = [(f"That was {who}, with {what}.", f"Next up: {what}, by {who}."),
                (f"You just heard {what}, by {who}.", f"And now, {who}, with {what}.")] if what \
            else [(f"That was {who}.", f"Next up: {who}."),
                  (f"You just heard {who}.", f"And now, {who}.")]
        out, nxt = ways[pick % len(ways)]
    limits = FIELDS_BY_KEY["radio_speed"]
    pace = settings["radio_speed"] * settings["radio_intro_pace"] / 100
    speed = max(limits.min, min(pace, limits.max))
    return {"out": Line(lang, out, artist), "next": Line(lang, nxt, artist, speed)}


@cache
def _stories() -> dict[str, list[dict[str, Any]]]:
    """Short, sourced scripts. Match credits exactly, never by fuzzy search or title alone."""
    from .service import singer_key

    index: dict[str, list[dict[str, Any]]] = {}
    rows = json.loads(NAMES_FILE.with_name("radio_stories.json").read_text("utf-8"))
    for row in rows:
        key = singer_key(row["artist"])
        for alias in {key, singer_key(_known_names().get(key))} - {""}:
            index.setdefault(alias, []).append(row)
    return index


def stories(song: dict[str, Any], lang: str, names: dict[str, str]) -> list[tuple[Line, str]]:
    from .service import singer_key

    title = singer_key(re.sub(r"\([^)]*\)|\[[^]]*\]", " ", song["title"]))
    who = said_singer(song["artist"], lang, song.get("language"), names) if lang == "fa" else ""
    exact, general = [], []
    for item in _stories().get(singer_key(song["artist"]), []):
        titles = item.get("titles")
        if titles and title not in {singer_key(t) for t in titles}:
            continue
        for text in item.get(lang, []):
            (exact if titles else general).append((Line(lang, text, who), item["source"]))
    return exact or general


def in_lyrics(svc: Service, song: dict[str, Any], verse: str) -> bool:
    """Require a contiguous quote, allowing punctuation and Persian half-spaces to vary."""
    from .news_quality import compact, plain

    sid, version = song["id"], song["lyrics_version"]
    saved = svc.recital_lyrics.get(sid)
    if saved and saved[:2] == (version, verse):
        return saved[2]
    row = svc.db.lyrics(sid, version)
    if not row:
        return False
    words = plain(" ".join(w["text"] for line in row["data"]["lines"] for w in line["words"]))
    # A joined word in the verse can span several timed tokens, but never
    # start or end inside one.
    quote = compact(verse)
    offsets = {0}
    length = 0
    for word in words.split():
        length += len(word)
        offsets.add(length)
    joined = words.replace(" ", "")
    match = bool(quote) and any(i + len(quote) in offsets and joined.startswith(quote, i)
                                for i in offsets)
    svc.recital_lyrics[sid] = version, verse, match
    return match


def messages(settings: Any) -> list[Line]:
    """The owner's own, one a line, each in the language it is written in."""
    return [Line("fa" if _ARABIC.search(t) else "en", t)
            for t in (ln.strip() for ln in settings["radio_messages"].splitlines()) if t]


# ---------- the clips ------------------------------------------------------------------------
def voice_of(lang: str, settings: Any) -> dict[str, str]:
    if lang == "fa":
        return {"voice": settings["radio_voice_fa"]}
    return {"model": settings["radio_model_en"], "voice": settings["radio_voice_en"]}


def clip_name(line: Line, settings: Any, revision: str = "", *, bed: int | None = None) -> str:
    what = [MADE, line.lang, line.text, voice_of(line.lang, settings),
            line.speed or settings["radio_speed"]]
    if line.lang == "fa" and ravi.context_enabled(settings):
        what.append("ravi-context-v1")
    if line.turns:
        what.extend([line.turns, settings["radio_cohost_fa"], settings["radio_dialogue_pause"]])
    if line.lang == "fa" and line.text == " ".join(YALDA):
        what.append(settings["radio_yalda_pause"])
    if revision and line.lang == "fa":
        what.extend([revision, line.artist])
    if line.opening:
        what.extend([music_id("opening"), settings["radio_music_level"] if bed is None else bed])
    return hashlib.md5(json.dumps(what, sort_keys=True).encode()).hexdigest()[:16] + ".mp3"


CHIME = f"{hashlib.md5(f'chime {MADE}'.encode()).hexdigest()[:16]}.mp3"
MUSIC = Path(__file__).with_name("radio_music")


@cache
def music_id(track: str) -> str:
    return hashlib.sha256((MUSIC / f"{track}.mp3").read_bytes()).hexdigest()[:16] + ".mp3"


THEMES = ("neon", "silk", "sunrise")


@cache
def station_endings() -> dict[str, Path]:
    return {music_id(t + "-end"): MUSIC / f"{t}-end.mp3" for t in THEMES}


@cache
def station_music() -> dict[str, Path]:
    return {music_id(track): MUSIC / f"{track}.mp3" for track in THEMES}


@dataclass
class Plan:
    """Everything to say: clips, by name (the most needed first), and the manifest's shape with
    names in it."""

    clips: dict[str, Line | None]  # None for instrumental files
    langs: dict[str, dict[str, Any]]
    messages: list[str]
    songs: dict[str, dict[str, Any]]
    takes: dict[str, str] = field(default_factory=dict)  # broadcast file → original speech
    interludes: dict[str, tuple[str, float]] = field(default_factory=dict)
    recitals: dict[str, str] = field(default_factory=dict)  # reviewed clip → song ID
    unmatched: set[str] = field(default_factory=set)


class Mix(NamedTuple):
    gain: float
    peak: int
    bed: int
    noise: float = 0
    floor: int = 0
    presence: float = 0
    kbps: int = LEGACY_KBPS
    echo: int = 0
    match: int = 0


def presenter_mix(s: Any) -> Mix:
    return Mix(float(s["radio_presenter_db"]), s["radio_presenter_peak"], s["radio_music_level"],
               float(s["radio_noise_db"]), s["radio_noise_floor"] if s["radio_noise_db"] else 0,
               float(s["radio_presence_db"]), int(s["radio_voice_kbps"]),
               s["radio_dorna_echo"], s["radio_dorna_match"] if s["radio_dorna_echo"] else 0)


def active_mix(svc: Service) -> Mix:
    """Keep pre-gain and gain-only libraries playable until their new mix is complete."""
    path = svc.radio_dir / "presenter.json"
    if not path.exists():
        return Mix(0.0, svc.settings["radio_presenter_peak"], svc.settings["radio_music_level"])
    values = json.loads(path.read_text("utf-8"))
    if len(values) == 2:
        # The old mix saved no bed level. Its original opening is the only
        # record of that value if the owner also changed it during the upgrade.
        bed = svc.settings["radio_music_level"]
        if svc.settings["radio_opening"]:
            lang = "en" if svc.settings["radio_language"] == ENGLISH else "fa"
            line = opening(lang, svc.settings)
            revision = active_revision(svc)
            field = FIELDS_BY_KEY["radio_music_level"]
            for level in (bed, *range(int(field.min), int(field.max) + 1)):
                name = clip_name(line, svc.settings, revision, bed=level)
                if (svc.radio_dir / name).is_file():
                    bed = level
                    break
        return Mix(*values, bed)
    return Mix(*values)


def active_revision(svc: Service) -> str:
    path = svc.radio_dir / "pronunciation.txt"
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def plan(svc: Service, revision: str | None = None, *,
         mix: Mix | None = None) -> Plan:
    if revision is None:
        revision = active_revision(svc)
    s = svc.settings
    mix = mix or presenter_mix(s)
    out = Plan({CHIME: None}, {}, [], {})

    def add(line: Line, source: str | None = None) -> str:
        name = clip_name(line, s, revision, bed=mix.bed)
        take = source or name
        if source:
            name = hashlib.sha256(f"{name} {source}".encode()).hexdigest()[:16] + ".mp3"
        elif line.opening:
            take = clip_name(replace(line, opening=False), s, revision)
        elif mix.gain:
            key = f"{take} {mix.gain} {mix.peak}"
            name = hashlib.sha256(key.encode()).hexdigest()[:16] + ".mp3"
        # Never change the dry take's identity when adjusting the output.
        bitrate = LEGACY_KBPS if line.opening else mix.kbps
        if mix.noise or mix.presence or bitrate != LEGACY_KBPS:
            key = f"{name} studio1 {mix.noise} {mix.floor} {mix.presence} {bitrate}"
            name = hashlib.sha256(key.encode()).hexdigest()[:16] + ".mp3"
        if mix.echo and dorna_name(line):
            # The separate name for the effect needs its own source. All positive
            # echo levels share it, including the opening over the station theme.
            if not source and (text := presenter_text(line, s, mix.echo)) != line.text:
                take = clip_name(replace(line, text=text, opening=False), s, revision)
            key = f"{name} {echo_id()} {mix.echo} {mix.match}"
            name = hashlib.sha256(key.encode()).hexdigest()[:16] + ".mp3"
        out.takes[name] = take
        out.clips.setdefault(name, line)
        return name

    for lang in {FOLLOW: ("fa", "en"), PERSIAN: ("fa",), ENGLISH: ("en",)}[s["radio_language"]]:
        lines = general(lang, s)
        out.langs[lang] = {
            k: [add(Line(lang, t)) for t in v] if isinstance(v, list)
            else {at: add(Line(lang, t)) for at, t in v.items()}
            for k, v in lines.items()}
        if lang == "fa" and s["radio_dialogue_every"]:
            if recordings := s["radio_recorded_duets"].splitlines():
                # These are complete breaks, including the music and final sting.
                out.langs[lang]["duets"] = recordings
                out.clips.update(dict.fromkeys(recordings))
            else:
                out.langs[lang]["dialogues"] = [
                    add(Line(lang, " ".join(text for _, text in turns), turns=turns))
                    for turns in DIALOGUES]
        if s["radio_opening"]:
            out.langs[lang]["opening"] = [add(opening(lang, s))]
            # The station theme and the transition use the exact same reading.
            out.langs[lang]["openings"] = {
                part: add(Line(lang, text, opening=True), out.takes[out.langs[lang]["hello"][part]])
                for part, text in lines.get("hello", {}).items()}
    if s["radio_station_music"]:
        out.clips.update(dict.fromkeys(station_music()))
        out.clips.update(dict.fromkeys(station_endings()))
    out.messages = [add(m) for m in messages(s)]
    names = persian_names(s)
    verses = dict(row.split(" = ", 1) for row in s["radio_recitals"].splitlines())
    review_key = None
    if verses and s["radio_story_chance"] and "fa" in out.langs:
        from .news_quality import policy

        review_key = policy(s)
        out.unmatched = set(verses)
    for song in svc.db.songs():
        if song["status"] != "ready":
            continue
        sung_in = svc.language_of(song)
        lang = language_for(sung_in, s)
        spoken = song_lines(song, sung_in, s, names)
        info = out.songs[song["id"]] = {"lang": lang}
        if s["radio_birthdays"] and birthday_song(svc, song):
            if "birthdays" not in out.langs[lang]:
                out.langs[lang]["birthdays"] = {
                    key: add(Line(lang, text)) for key, text in birthday_lines(lang).items()}
            info["next"] = out.langs[lang]["birthdays"]["any"]
            spoken.pop("next", None)
        info.update({k: add(line) for k, line in spoken.items()})
        if s["radio_story_chance"] and (items := stories(song, lang, names)):
            info["stories"] = [{"clip": add(line), "source": url} for line, url in items]
        sid = song["id"]
        if (review_key and sid in out.unmatched and lang == sung_in == "fa" and "out" in spoken
                and in_lyrics(svc, song, verses[sid])):
            # The story slot excludes duets and the usual recap. Every player
            # already remembers which stories it has played.
            line = Line("fa", f"{verses[sid]} {spoken['out'].text}")
            key = ["recital", sid, clip_name(line, s, revision), review_key, mix]
            name = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16] + ".mp3"
            out.clips[name] = line
            out.recitals[name] = sid
            out.unmatched.remove(sid)
            info.setdefault("stories", []).append({"clip": name, "kind": "recital"})
    if s["radio_station_music"] and s["radio_interlude_every"]:
        for row in s["radio_interludes"].splitlines():
            sid, start = row.split()
            if sid not in out.songs:
                continue
            path = svc.song_dir(sid) / "instrumental.mp3"
            stamp = path.stat().st_mtime_ns if path.is_file() else None
            key = ["interlude", sid, stamp, start, s["radio_interlude_seconds"],
                   s["radio_interlude_fade"], mix.peak]
            name = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16] + ".mp3"
            out.interludes[name] = (sid, float(start))
            out.clips[name] = None
    return out


def music_spans(data: bytes, percent: int) -> list[list[int]]:
    """Whole seconds of sustained instrumental, measured separately from the singer.
    The reference level is relative to this recording (visuals.measure)."""
    from .visuals import HEADER, MAGIC

    if len(data) < HEADER.size:
        raise ValueError("Incomplete music levels")
    magic, fps, bands, frames = HEADER.unpack_from(data)
    if magic != MAGIC or not fps or not bands or len(data) < HEADER.size + 2 * frames * bands:
        raise ValueError("Invalid music levels")
    seconds = frames // fps
    if not seconds:
        return []
    music = np.frombuffer(data, np.uint8, seconds * fps * bands, HEADER.size)
    level = music.reshape(seconds, -1).mean(axis=1)
    above = level > np.median(level) * percent / 100
    return np.flatnonzero(np.diff(np.r_[False, above, False])).reshape(-1, 2).tolist()


def song_fade(data: bytes, target: float, length: float, window: int,
              quiet: int, music_percent: int) -> list[int] | None:
    """First clean fade after the target. All players use the same file times in ms."""
    from .visuals import HEADER, MAGIC

    if len(data) < HEADER.size:
        raise ValueError("Incomplete vocal levels")
    magic, fps, bands, frames = HEADER.unpack_from(data)
    if magic != MAGIC or not fps or not bands or len(data) < HEADER.size + 2 * frames * bands:
        raise ValueError("Invalid vocal levels")
    first = int(np.ceil(target * fps))
    size = int(np.ceil(length * fps))
    if first + size >= frames:
        return None
    # Check the strongest vocal band so a sustained note isn't lost in an average.
    # Require music throughout: dead air also looks like a long vocal pause.
    raw = np.frombuffer(data, np.uint8, 2 * frames * bands, HEADER.size)
    music, vocals = raw.reshape(2, frames, bands)
    level = vocals.max(axis=1)
    backing = music.mean(axis=1)
    stop = first + window * fps + size
    pause = ((level[first:stop] <= float(level.max()) * quiet / 100) &
             (backing[first:stop] > np.median(backing) * music_percent / 100))
    for begin, end in np.flatnonzero(np.diff(np.r_[False, pause, False])).reshape(-1, 2):
        if end - begin >= size and first + begin + size < frames:
            start = round((first + int(begin)) * 1000 / fps)
            return [start, start + round(length * 1000)]
    return None


def _quiet_tail(data: bytes, duration: float, minimum: float, db: int,
                fade_ms: int) -> list[int] | None:
    """Use the validated KLV1 frames. Only the trailing run can end a song early."""
    from .visuals import FLOOR, HEADER

    _, fps, bands, frames = HEADER.unpack_from(data)
    # A stale or incomplete analysis cannot tell us what happens at the actual end.
    if not minimum or not duration or abs(frames / fps - duration) > max(1 / fps, fade_ms / 1000):
        return None
    stems = np.frombuffer(data, np.uint8, 2 * frames * bands, HEADER.size).reshape(2, frames, bands)
    # Each band already follows quiet decays. A single late note on either stem
    # overrides even a very long pause before it.
    threshold = round((1 - db / FLOOR) * np.iinfo(np.uint8).max)
    audible = np.flatnonzero(stems.max(axis=(0, 2)) > threshold)
    if not audible.size:
        return None
    after = int(audible[-1]) + 1
    start = (after * 1000 + fps - 1) // fps
    end = start + fade_ms
    if frames - after < minimum * fps or end >= min(duration, frames / fps) * 1000:
        return None
    return [start, end]


class Recording(NamedTuple):
    duration: float
    levels: np.ndarray


def recording(data: bytes) -> Recording:
    """Use the same validated levels as music_spans, retaining both stems separately."""
    from .visuals import HEADER

    _, fps, bands, frames = HEADER.unpack_from(data)
    raw = np.frombuffer(data, np.uint8, 2 * frames * bands, HEADER.size)
    seconds = frames // fps
    stems = raw.reshape(2, frames, bands)[:, :seconds * fps]
    energy = stems.reshape(2, seconds, fps, bands).mean(axis=2, dtype=np.float32)
    if seconds:
        energy -= energy.mean(axis=1, keepdims=True)
    return Recording(frames / fps, np.ascontiguousarray(energy.transpose(1, 0, 2)))


def recording_copies(records: dict[str, Recording], rows: dict, settings: Any) -> dict[str, str]:
    """Compare close durations only. Group against one representative, never a chain."""
    tolerance = settings["radio_duplicate_seconds"]
    minimum = settings["radio_duplicate_match"] / 100
    def priority(sid):
        return not bool((rows.get(sid, {}).get("artist") or "").strip()), sid

    # Prefer credited recordings. Only previously selected originals enter the index.
    originals: dict[int, list[str]] = {}
    copies = {}
    for sid in sorted(records, key=priority):
        duration, levels = records[sid]
        if len(levels) < settings["radio_duplicate_min_seconds"]:
            continue
        for sec in range(int(duration - tolerance), int(duration + tolerance) + 1):
            for other in originals.get(sec, ()):
                length, match = records[other]
                if abs(duration - length) > tolerance or levels.shape[2] != match.shape[2]:
                    continue
                n = min(len(levels), len(match))
                a, b = levels[:n].ravel(), match[:n].ravel()
                scale = np.linalg.norm(a) * np.linalg.norm(b)
                if scale and (np.array_equal(a, b) or np.dot(a, b) >= minimum * scale):
                    copies[sid] = other
                    break
            if sid in copies:
                break
        if sid not in copies:
            originals.setdefault(int(duration), []).append(sid)
    return copies


@cache
def _spans(path: Path, stamp: tuple[int, int, int], percent: int, target: float,
           length: float, window: int, quiet: int, duration: float, minimum: float,
           db: int, fade_ms: int) -> tuple[list[list[int]], list[int] | None, Recording]:
    data = path.read_bytes()
    music = music_spans(data, percent)
    edit = song_fade(data, target, length, window, quiet, percent) if target else None
    return music, edit or _quiet_tail(data, duration, minimum, db, fade_ms), recording(data)


def schedule(settings: Any, moods: dict[str, dict[str, int]]) -> list[dict[str, Any]]:
    """Rank energy, beat strength and tempo separately so BPM can't dominate.
    Every player receives the same eligible songs. Its DJ still spaces out artists."""
    features = {key: sorted(m[key] for m in moods.values()) for key in ("e", "r", "t")}

    def rank(sid: str) -> int:
        # Midranks keep songs with identical measurements together.
        return sum(bisect_left(values, moods[sid][k]) + bisect_right(values, moods[sid][k])
                   for k, values in features.items())

    ranked = sorted(moods, key=lambda sid: (rank(sid), sid))
    count = min(len(ranked), max(2, round(len(ranked) * settings["radio_pool_percent"] / 100)))
    slots = []
    for part, pair in zip(PARTS, settings["radio_schedule"].split(","), strict=True):
        hour, energy = map(int, pair.split("="))
        center = (len(ranked) - 1) * energy / 100
        start = max(0, min(len(ranked) - count, round(center - (count - 1) / 2)))
        slots.append({"part": part, "hour": hour, "energy": energy,
                      "ids": ranked[start:start + count]})
    # The requested windows may overlap or leave gaps. Every measured song
    # belongs to at least its nearest period, even after a new upload shifts ranks.
    assigned = {sid for slot in slots for sid in slot["ids"]}
    for index, sid in enumerate(ranked):
        if sid not in assigned:
            target = index * 100 / (len(ranked) - 1)
            closest = min(slots, key=lambda slot: abs(slot["energy"] - target))
            closest["ids"].append(sid)
    return slots


def heard(svc: Service, ids: set[str], copies: dict[str, str]) -> list[str]:
    """The recordings played last on any device, newest first: they wait while the rest of the
    library is played. A song never played, e.g. a new one, is not among them."""
    played = sorted(svc.db.plays().items(), key=lambda x: -x[1][1])
    recordings = dict.fromkeys(copies.get(sid, sid) for sid, _ in played if sid in ids)
    limit = len(ids - copies.keys()) * svc.settings["radio_rotation_percent"] // 100
    return [*recordings][:limit]


def manifest(svc: Service, ids: set[str] | None = None, *,
             moods: dict[str, dict[str, int]] | None = None) -> dict[str, Any]:
    """What static/radio.js needs: the clips there are (a sentence not spoken yet is left out).
    ids: only these songs."""
    if not svc.settings["radio_on"]:
        return {"on": False, "langs": {}, "messages": [], "songs": {}}
    from . import listeners

    p, have = plan(svc, mix=active_mix(svc)), made(svc)
    if moods is None:
        moods = {k: v for k, v in svc.moods().items() if ids is None or k in ids}
    s = svc.settings
    fades: dict[str, list[int]] = {}
    starts = {}
    rows = {row["id"]: row for row in svc.db.songs() if row["id"] in p.songs}
    if s["radio_song_seconds"] and s["radio_skip_intro"]:
        starts = {row["id"]: max(0, svc.first_word(row) + row["offset_ms"] / 1000 -
                                 s["skip_intro_seconds"])
                  for row in rows.values()}

    def there(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: x for k, x in v.items() if x in have}
        return [x for x in v if x in have]

    records = {}

    def ready(sid: str, song: dict[str, Any]) -> dict[str, Any]:
        info = {k: v for k, v in song.items() if k == "lang" or k != "stories" and v in have}
        if items := [x for x in song.get("stories", []) if x["clip"] in have]:
            info["stories"] = items
        levels = svc.song_dir(sid) / "levels.bin"
        if levels.is_file():
            try:
                stat = levels.stat()
                stamp = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
                info["music"], fade, records[sid] = _spans(
                    levels, stamp, s["radio_music_threshold"], s["radio_song_seconds"] +
                    starts.get(sid, 0), s["radio_song_fade_seconds"],
                    s["radio_fade_search_seconds"], s["radio_vocal_quiet_percent"],
                    rows.get(sid, {}).get("duration"), s["radio_tail_silence_seconds"],
                    s["radio_tail_db"], s["radio_tail_fade_ms"])
                if fade:
                    fades[sid] = fade
            except (OSError, ValueError) as exc:
                log.error("Radio music levels unavailable, using song duration",
                          extra={"fallback": True, "song_id": sid, "cause": type(exc).__name__})
                info["musicError"] = True
        return info

    songs = {sid: ready(sid, x) for sid, x in p.songs.items() if ids is None or sid in ids}
    copies = recording_copies({k: v for k, v in records.items() if k in moods}, rows, s)
    slots = schedule(s, {k: v for k, v in moods.items() if k not in copies})
    waiting = heard(svc, set(songs), copies)
    for slot in slots:
        slot.update(copies=copies, repeatGap=s["radio_repeat_gap"], heard=waiting)
    # A script edit can change filenames without changing the engine revision.
    # Serve the last complete greetings until their replacements pass review.
    checked = svc.radio_dir / "checks" / "on-air.json"
    if s["radio_check_readings"] and "fa" in p.langs and checked.is_file():
        p.langs["fa"].update(json.loads(checked.read_text("utf-8")))
    return {
        "on": True, "chime": CHIME if CHIME in have else None,
        "schedule": slots,
        "fades": fades,
        "segments": segments(svc),
        "contact": listeners.contact(svc),
        "beds": there(station_music().keys()) if svc.settings["radio_station_music"] else [],
        "endings": {music_id(t): music_id(t + "-end") for t in THEMES
                    if music_id(t) in have and music_id(t + "-end") in have}
        if svc.settings["radio_station_music"] else {},
        "langs": {lang: {k: there(v) for k, v in said.items()} for lang, said in p.langs.items()},
        "days": occasions.days(datetime.now().year) if s["radio_occasions"] else {},
        "messages": there(p.messages),
        "interludeEvery": s["radio_interlude_every"],
        "interludes": [{"clip": name, "song": sid}
                       for name, (sid, _) in p.interludes.items() if name in have and sid in songs],
        "songs": songs,
    }


def segments(svc: Service) -> list[dict[str, Any]]:
    from . import bulletins, listeners

    now = int(time.time())
    return bulletins.available(svc, now) + listeners.available(svc, now)


def named(value: Any) -> Iterator[str]:
    """The clips a manifest names."""
    if isinstance(value, dict):
        value = value.values()
    if isinstance(value, str):
        if CLIP.fullmatch(value):
            yield value
    elif not isinstance(value, (bool, int, type(None))):
        for v in value:
            yield from named(v)


def made(svc: Service) -> set[str]:
    return {p.name for p in svc.radio_dir.glob("*.mp3") if CLIP.fullmatch(p.name)}


class VoiceError(Exception):
    """The presenter can't speak now; the message is for the user."""


class SynthesisFailed(VoiceError):
    """The engine could not produce audio. A different phrasing may succeed."""


class Refused(Exception):
    """This sentence can't be spoken; others can."""


def pronunciation(settings: Any) -> tuple[str, str]:
    """Use the same model and user dictionary as the speech request."""
    url = settings["radio_voice_url"].rstrip("/") + "/v1/persian/revision"
    try:
        with urllib.request.urlopen(url, timeout=settings["radio_voice_timeout"]) as resp:
            data = json.load(resp)
        if not isinstance(data["model"], str) or not re.fullmatch(
                r"[0-9a-f]{64}", data["revision"]):
            raise ValueError("invalid revision")
        return data["revision"], data["model"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.error("Persian revision unavailable", extra={"cause": type(exc).__name__})
        raise VoiceError("Check Smart Voices, update it and check the Persian dictionary. "
                         "The previous radio clips are still in use.") from exc


def presenter_text(line: Line, settings: Any, echo: int) -> str:
    """Voice-specific cues. Keep the singer's spelling in the script and artist hint."""
    if line.lang == "fa" and line.artist and settings["radio_voice_fa"] == "pokka-ravi":
        # Ravi can still say مُعَیَّن with vowel marks. The hamza separates mo and in.
        return line.text.replace("مُعِین", "مُئین")
    if echo and line.lang == "fa" and settings["radio_voice_fa"] == "pocket-v2":
        return re.sub(r"(?<!\w)رادیو\s+(?=دُ?و?رْ?نا(?!\w))", "رادیو، ", line.text)
    return line.text


def contextual_prompt(text: str, settings: Any) -> str:
    """Ask Smart Voices to mark the text. Its dry radio profile skips this reader pass."""
    engine = Path("/Applications/Smart Voices.app/Contents/MacOS/smart-voices")
    try:
        result = subprocess.run(
            [str(engine) if engine.is_file() else "smart-voices", "persian-phones", "--ravi"],
            input=" ".join(text.splitlines()) + "\n", text=True, capture_output=True, check=True,
            timeout=settings["radio_voice_timeout"])
        data = json.loads(result.stdout)
        written = data["written"]
        if (not isinstance(written, str) or not written.strip()
                or data["revision"] != pronunciation(settings)[0]):
            raise ValueError("invalid Ravi prompt or revision")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError) as exc:
        log.error("Ravi prompt unavailable", extra={"cause": type(exc).__name__})
        raise VoiceError("Check that Smart Voices and its local Ravi reader are up to date "
                         "and using the same Persian settings.") from exc
    return ravi.radio_prompt(written)


def speak(line: Line, settings: Any) -> bytes:
    """The sentence as a WAV file, from Smart Voices (its README: HTTP API)."""
    url = settings["radio_voice_url"].rstrip("/")
    text = presenter_text(line, settings, settings["radio_dorna_echo"])
    if line.lang == "fa" and ravi.context_enabled(settings) and line.voice in ("", "pokka-ravi"):
        text = contextual_prompt(text, settings)
    ask = {"text": text, "language": line.lang, "format": "wav", "input": "plain",
           "speed": line.speed or settings["radio_speed"], **voice_of(line.lang, settings)}
    if line.lang == "fa":
        ask.update(persianProfile="radio", persianArtist=line.artist)
        if line.voice:
            ask["voice"] = line.voice
    req = urllib.request.Request(f"{url}/v1/speak", json.dumps(ask).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=settings["radio_voice_timeout"]) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read())["error"]
            said = str(error["message"])
            if exc.code == 500 and error.get("kind") == "synthesis_failed":
                raise SynthesisFailed("Smart Voices could not produce this recording.") from exc
        except (ValueError, KeyError, TypeError, OSError):
            said = f"error {exc.code}"
        if exc.code == 422:
            raise Refused(said) from exc
        raise VoiceError(f"Smart Voices can't speak: {said}") from exc
    except (OSError, ValueError) as exc:
        raise VoiceError("Smart Voices doesn't answer. Open it on this computer and turn on its "
                         "HTTP server, or correct its address below.") from exc


def chime(rate: int = 44100) -> np.ndarray:
    """Three soft bells after speech when the song itself supplies the music."""
    out = np.zeros(int(rate * 2.0), dtype=np.float32)
    for k, hz in enumerate((784.0, 1046.5, 1318.5)):
        t = np.arange(len(out) - (at := int(rate * 0.17 * k))) / rate
        bell = sum(a * np.sin(2 * np.pi * hz * p * t) * np.exp(-t * d)
                   for a, p, d in ((1.0, 1.0, 3.2), (0.35, 2.0, 5.0), (0.12, 3.01, 8.0)))
        out[at:] += (bell * np.minimum(1, t / 0.006)).astype(np.float32)
    return out * np.linspace(1, 0, len(out), dtype=np.float32)


def levelled(sound: np.ndarray, rate: int) -> np.ndarray:
    """Without the silence around it, as loud as the other clips."""
    if sound.ndim > 1:
        sound = sound.mean(axis=1)
    loud = np.flatnonzero(np.abs(sound) > 0.01)
    if not len(loud):
        raise Refused("the voice said nothing")
    edge = int(rate * 0.04)
    sound = sound[max(0, loud[0] - edge):loud[-1] + edge * 3]
    gain = LEVEL / max(float(np.sqrt(np.mean(np.square(sound)))), 1e-6)
    return np.tanh(sound * gain * 0.9) / 0.9 if np.abs(sound).max() * gain > 0.95 else sound * gain


def presenter_gain(sound: np.ndarray, db: float, peak: int) -> np.ndarray:
    """Fixed boost, with a smooth knee only on peaks. No time-varying gain."""
    gain = 10 ** (db / 20)
    result = sound * gain
    if gain <= 1:
        return result
    limit = peak / 100
    knee = limit / gain
    above = np.abs(result) > knee
    high = np.abs(result[above]) - knee
    width = limit - knee
    result[above] = np.sign(result[above]) * (knee + width * np.tanh(high / width))
    return result


def polish(sound: np.ndarray, rate: int, mix: Mix) -> np.ndarray:
    """Process a levelled mono take before adding music. Keep the sample clock and RMS."""
    if not (mix.noise or mix.presence) or not np.any(sound):
        return sound
    # 32 ms speech frames. Square-root Hann analysis and synthesis with half
    # overlap sum to unity, including at the padded first and last samples.
    hop = max(1, round(rate * .016))
    window = np.sqrt(np.hanning(2 * hop + 1)[:-1])
    padded = np.pad(sound, (hop, hop + -len(sound) % hop))
    frames = np.lib.stride_tricks.sliding_window_view(padded, len(window))[::hop]
    spectrum = np.fft.rfft(frames * window)
    if mix.noise:
        # Estimate the steady background separately in each band. Weight quiet
        # frames most, excluding digital silences. Cap the total estimated
        # noise power even for a short take with no pauses.
        power = np.abs(spectrum) ** 2
        energy = np.mean((frames * window) ** 2, axis=1) * 2
        ceiling = 10 ** (mix.floor / 10)
        weights = (energy > 0) / (1 + energy / ceiling) ** 2
        weights /= weights.sum()
        background = np.sum(power * weights[:, None], axis=0)
        background *= min(1, ceiling / np.dot(energy, weights))
        # Smooth over adjacent frames and bins to avoid isolated tonal holes.
        # A strong consonant stays above its local floor even in a quiet word.
        mask = background / (background + power + np.finfo(float).eps)
        # Gently lower the whole noise bed between words. Protect quiet
        # fricatives by excluding their share of upper-band energy.
        speech = np.fft.rfftfreq(len(window), 1 / rate) < 2200
        low = power[:, speech].sum(axis=1) / (power.sum(axis=1) + np.finfo(float).eps)
        mask += (1 - mask) * (low * ceiling / (ceiling + energy))[:, None]
        for axis in (0, 1):
            sides = np.pad(mask, ((1-axis, 1-axis), (axis, axis)), mode="edge")
            mask += np.diff(sides, n=2, axis=axis) / 4
        spectrum *= 10 ** (-mix.noise * mask / 20)
    if mix.presence:
        # Broad speech bands in octaves. No treble shelf on sibilants.
        hz = np.fft.rfftfreq(len(window), 1 / rate)
        octave = np.log2(np.maximum(hz, 1))
        clarity = np.exp(-((octave - np.log2(3200)) / .8) ** 2)
        warmth = np.exp(-((octave - np.log2(300)) / 1.1) ** 2)
        spectrum *= 10 ** (mix.presence * (clarity - .6 * warmth) / 20)
    blocks = np.fft.irfft(spectrum) * window
    result = (blocks[:-1, hop:] + blocks[1:, :hop]).reshape(-1)[:len(sound)]
    result *= np.sqrt(np.mean(sound ** 2) / np.mean(result ** 2))
    return result.astype(sound.dtype)


ECHO = MUSIC / "dorna-echo.flac"


@cache
def echo_id() -> str:
    return hashlib.sha256(ECHO.read_bytes()).hexdigest()


def dorna_name(line: Line) -> str:
    """Position of the last spoken station name, ignoring written vowels and punctuation."""
    if line.lang != "fa":
        return ""
    words = re.findall(r"\w+", re.sub(r"[\u064b-\u0652]", "", line.text))
    for index, word in enumerate(reversed(words)):
        if word in {"دورنا", "درنا"}:
            return "middle" if index else "end"
    return ""


@cache
def echo_tracks() -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """Preset 06 at the Pocket sample rate. Channel one is the alignment reference,
    followed by stereo effect returns for continuous speech and for a final word.
    The returns contain no dry lead, music, station chime or neighbouring words.
    """
    import soundfile as sf

    tracks, rate = sf.read(ECHO, dtype="float32")
    return np.trim_zeros(tracks[:, 0], "b"), tracks[:, 1:3], tracks[:, 3:5], rate


def ping_pong(sound: np.ndarray, rate: int, mix: Mix, *, final: bool) -> np.ndarray | None:
    """Locate the approved recording by normalized waveform correlation.

    An estimated time from the number of characters would put the echo on other words.
    Leave the dry track and its timing intact, including the pause before the name.
    """
    ref, middle, end, hz = echo_tracks()
    n = len(ref)
    if rate != hz or len(sound) < n:
        return None
    size = 1 << (len(sound) + n - 2).bit_length()
    dot = np.fft.irfft(np.fft.rfft(sound, size) * np.fft.rfft(ref, size).conj(),
                       size)[:len(sound) - n + 1]
    energy = np.cumsum(np.r_[0, sound ** 2], dtype=np.float64)
    norm = np.dot(ref, ref)
    scale = np.sqrt((energy[n:] - energy[:-n]) * norm)
    similarity = np.divide(dot, scale, out=np.zeros_like(dot), where=scale > 0)
    positions = []
    while True:
        i = int(np.argmax(similarity))
        if similarity[i] <= 0 or similarity[i] < mix.match / 100:
            break
        positions.append(i)
        similarity[max(0, i - n + 1):i + n] = 0
    if not positions:
        return None
    result = np.repeat(sound[:, None], 2, axis=1)
    last = max(positions)
    for at in positions:
        extend = final and at == last
        fx = end if extend else middle
        if extend and at + len(fx) > len(result):
            result = np.pad(result, ((0, at + len(fx) - len(result)), (0, 0)))
        target = result[at:at + len(fx)]
        target += fx[:len(target)] * (dot[at] / norm * mix.echo / 100)
    return result


def opening_mix(voice: np.ndarray, rate: int, bed: int) -> tuple[np.ndarray, int]:
    """Mix the spoken station name into the original stereo theme once, for all players."""
    import soundfile as sf

    music, hz = sf.read(MUSIC / "opening.mp3", dtype="float32")
    times = np.arange(0, len(voice), rate / hz)
    line = np.column_stack([np.interp(times, np.arange(len(voice)), channel)
                            for channel in voice.reshape(len(voice), -1).T])
    # The score is five bars at 120 bpm. Repeat the two middle bars for longer
    # station names or slower speech, preserving both the hook and its resolution.
    bar = 2 * hz
    while len(line) > len(music) - 2 * bar:
        music = np.concatenate((music[:3 * bar], music[bar:]))
    at = (len(music) - len(line)) // 2
    end = at + len(line)
    under = bed / 100
    gain = np.interp(np.arange(len(music)), [at - bar // 4, at, end, end + bar // 4],
                     [1, under, under, 1])
    mix = music * gain[:, None]
    mix[at:end] += line
    return np.tanh(mix), hz


def save(sound: np.ndarray, rate: int, out: Path, *, peak: int | None = None,
         kbps: int = LEGACY_KBPS,
         trim_db: float = FIELDS_BY_KEY["radio_peak_trim_db"].default) -> None:
    import soundfile as sf

    from . import media

    out.parent.mkdir(parents=True, exist_ok=True)
    wav = out.with_suffix(".wav")
    encoded = out.with_suffix(".mix.mp3")
    try:
        sf.write(wav, sound, rate, subtype="PCM_16")
        channels = 1 if sound.ndim == 1 else sound.shape[1]
        # Maximum MPEG-2 Layer III bitrate for the 24 kHz voice.
        full_rate = 160
        bitrate = kbps if channels == 1 else full_rate
        media.transcode(wav, encoded, bitrate, channels)

        def decoded_peak() -> float:
            return float(np.max(np.abs(sf.read(encoded, dtype="float32")[0])))

        if peak is not None and decoded_peak() > peak / 100:
            # MP3 can recreate peaks above the input ceiling. Spend more bits on
            # those clips first, then trim the whole take only if still necessary.
            if bitrate != full_rate:
                media.transcode(wav, encoded, full_rate, channels)
            remaining = trim_db
            while (level := decoded_peak()) > peak / 100:
                # Leave half a step of the integer percent control for rounding
                # and MP3 reconstruction, which can overshoot again on re-encode.
                scale = (peak - .5) / 100 / level
                remaining += 20 * np.log10(scale)
                if remaining < 0:
                    raise VoiceError("Can't limit the radio voice. Check the peak setting.")
                sound = sound * scale
                sf.write(wav, sound, rate, subtype="PCM_16")
                media.transcode(wav, encoded, full_rate, channels)
        encoded.replace(out)
    finally:
        wav.unlink(missing_ok=True)
        encoded.unlink(missing_ok=True)


class Presenter:
    """Speaks what is missing, every radio_check_seconds, and drops what is no longer said.
    status: for Settings → Radio."""

    def __init__(self, svc: Service, voice: Callable[[Line, Any], bytes] = speak) -> None:
        from .radio_checks import Guard

        self.guard = Guard()
        self.svc, self.voice = svc, voice
        self.revision = pronunciation if voice is speak else None
        self.model = ""
        self.status: dict[str, Any] = {"state": "idle", "done": 0, "total": 0, "error": None}
        self._refused: set[str] = set()
        self._withheld: set[str] = set()
        self.echo_warning = False
        self._retakes: set[str] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _record(self, line: Line, take: str) -> bytes:
        """Long radio breaks can exceed Ravi's sentence budget. Keep the same words."""
        try:
            return self.voice(line, self.svc.settings)
        except SynthesisFailed:
            if line.lang != "fa" or not ravi.context_enabled(self.svc.settings):
                raise
            log.warning("Retrying Ravi recording in sentences",
                        extra={"fallback": True, "take": take})
            self._retakes.add(take)

        import soundfile as sf

        def alternate(sentence: str) -> bytes:
            text = sentence.rstrip(".!") + ("." if sentence.endswith("!") else "!")
            return self.voice(replace(line, text=text), self.svc.settings)

        sentences = re.split(r"(?<=[.!؟?])\s+", line.text.strip())
        if len(sentences) == 1:
            return alternate(sentences[0])
        parts = []
        rate = None
        for sentence in sentences:
            try:
                raw = self.voice(replace(line, text=sentence), self.svc.settings)
            except SynthesisFailed:
                log.warning("Retrying Ravi sentence with alternate punctuation",
                            extra={"fallback": True, "take": take})
                raw = alternate(sentence)
            sound, hz = sf.read(io.BytesIO(raw), dtype="float32")
            if rate is not None:
                if hz != rate:
                    raise VoiceError("Ravi sample rate changed. Check Smart Voices.")
                pause = self.svc.settings["radio_news_pause"]
                parts.append(np.zeros(round(rate * pause), dtype="float32"))
            parts.append(sound)
            rate = hz
        result = io.BytesIO()
        sf.write(result, np.concatenate(parts), rate, format="WAV", subtype="FLOAT")
        return result.getvalue()

    def _take(self, line: Line, take: str) -> tuple[np.ndarray, int]:
        """Use one lossless source for every adjustment, including a return to 0 dB."""
        import soundfile as sf

        folder = self.svc.radio_dir
        master = folder / "takes" / (Path(take).stem + ".flac")
        verified = self.guard.audio.get(replace(line, opening=False))
        if verified is not None:
            # Use the actual performance we just compared, never a second draw.
            sound, rate = verified
            sound = sound.copy()
        elif master.is_file():
            return sf.read(master, dtype="float32")
        elif (folder / take).is_file():
            # Upgrade an existing recording without asking the model to perform it again.
            sound, rate = sf.read(folder / take, dtype="float32")
        else:
            greeting = line.lang == "fa" and line.text == " ".join(YALDA)
            turns = line.turns or tuple((False, t) for t in (YALDA if greeting else (line.text,)))
            pause = "radio_dialogue_pause" if line.turns else "radio_yalda_pause"
            parts = []
            rate = None
            for cohost, text in turns:
                voice = self.svc.settings["radio_cohost_fa"].strip() if cohost else ""
                part = replace(line, text=text, turns=(), voice=voice)
                audio = self._record(part, take)
                raw, hz = sf.read(io.BytesIO(audio), dtype="float32")
                if rate is not None and hz != rate:
                    raise VoiceError("Different sample rates. Check both voices in Smart Voices.")
                rate = hz
                if parts:
                    gap = round(rate * self.svc.settings[pause])
                    parts.append(np.zeros(gap, dtype="float32"))
                parts.append(levelled(raw, rate))
            sound = np.concatenate(parts) if len(parts) > 1 else parts[0]
        master.parent.mkdir(parents=True, exist_ok=True)
        tmp = master.with_suffix(".tmp")
        sf.write(tmp, sound, rate, format="FLAC", subtype="PCM_24")
        tmp.replace(master)
        return sound, rate

    def finish(self, line: Line, sound: np.ndarray, rate: int, mix: Mix) -> np.ndarray:
        sound = polish(sound, rate, mix)
        if mix.echo and (position := dorna_name(line)):
            stereo = ping_pong(sound, rate, mix, final=position == "end")
            if stereo is not None:
                return stereo
            self.echo_warning = True
            log.warning("Dorna recording unmatched. Keeping dry presenter.",
                        extra={"fallback": True, "rate": rate})
        return sound

    def interlude(self, name: str, sid: str, start: float, mix: Mix) -> None:
        """Cut the stereo backing stem once, with silence at both splice points."""
        import soundfile as sf

        s = self.svc.settings
        with sf.SoundFile(self.svc.song_dir(sid) / "instrumental.mp3") as track:
            rate = track.samplerate
            count = round(s["radio_interlude_seconds"] * rate)
            if start > (len(track) - count) / rate:
                raise VoiceError("Excerpt extends past the end of the song.")
            track.seek(round(start * rate))
            audio = track.read(count, dtype="float32", always_2d=True)
        peak = np.max(np.abs(audio)) if len(audio) == count else 0
        if not peak or not np.isfinite(peak):
            raise VoiceError("The excerpt is silent or incomplete.")
        audio *= min(LEVEL / np.sqrt(np.mean(audio ** 2)), mix.peak / (100 * peak))
        fade = min(count // 2, round(rate * s["radio_interlude_fade"]))
        ramp = np.sin(np.linspace(0, np.pi / 2, fade))[:, None] ** 2
        audio[:fade] *= ramp
        audio[-fade:] *= ramp[::-1]
        save(audio, rate, self.svc.radio_dir / name, peak=mix.peak,
             trim_db=s["radio_peak_trim_db"])

    def make(self, name: str, line: Line | None, take: str | None,
             mix: Mix, *, reviewed: tuple[np.ndarray, int] | None = None) -> None:
        import soundfile as sf

        s, out = self.svc.settings, self.svc.radio_dir / name
        if line is None and name != CHIME:
            tmp = out.with_suffix(".part")
            if name in s["radio_recorded_duets"].splitlines():
                master = self.svc.radio_dir / "duets" / name
                if not master.is_file() or master.is_symlink():
                    raise VoiceError(f"Restore the approved duet in radio/duets/{name}.")
                data = master.read_bytes()
                if hashlib.sha256(data).hexdigest()[:16] != out.stem:
                    raise VoiceError(f"Recording changed. Check radio/duets/{name}.")
                try:
                    info = sf.info(io.BytesIO(data))
                except sf.LibsndfileError as exc:
                    raise VoiceError(f"Could not read radio/duets/{name}.") from exc
                if info.format != "MP3" or not info.frames:
                    raise VoiceError(f"Provide a playable MP3 in radio/duets/{name}.")
                tmp.write_bytes(data)
            else:
                source = (station_music() | station_endings()).get(name)
                if source is None:
                    raise VoiceError("Radio recordings changed. Refresh the presenter.")
                shutil.copyfile(source, tmp)
            tmp.replace(out)
            return
        if line is None:
            save(levelled(chime(), 44100) * 0.5, 44100, out)
            return
        try:
            if reviewed is None:
                assert take is not None
                sound, rate = self._take(line, take)
                sound = self.finish(line, sound, rate, mix)
            else:
                # Reviewer.take already polished and transcribed this exact audio.
                sound, rate = reviewed
            if line.opening:
                sound, rate = opening_mix(sound, rate, mix.bed)
            else:
                sound = presenter_gain(sound, mix.gain, mix.peak)
            save(sound, rate, out, peak=mix.peak if not line.opening and mix.gain > 0 else None,
                 kbps=mix.kbps, trim_db=s["radio_peak_trim_db"])
        except sf.LibsndfileError as exc:
            log.error("Could not process radio audio", extra={"clip": name}, exc_info=True)
            raise VoiceError("Check the saved radio recordings and Smart Voices.") from exc
        of = voice_of(line.lang, s)
        model = of.get("model") or of["voice"]
        if line.lang == "fa" and self.model:
            model += "+" + self.model
        speaker = of["voice"]
        if line.turns:
            cohost = s["radio_cohost_fa"].strip()
            speaker = f"{speaker} + {cohost}"
            model += "+" + cohost
        self.svc.db.add_radio_clip(name, line.lang, line.text, speaker, model)

    def prepare_recitals(self, batch: Plan, have: set[str], mix: Mix, revision: str) -> None:
        from . import news_quality

        pending = batch.recitals.keys() - have - self._withheld
        if not pending:
            return
        reviewer = news_quality.Reviewer(self, {})
        try:
            for name in sorted(pending):
                if self._stop.is_set():
                    return
                line = batch.clips[name]
                assert line is not None
                if reviewer.revision != revision:
                    raise VoiceError("The Persian voice changed. Retrying recitals.")
                audio = reviewer.take(line.text)
                if audio is None:
                    self._withheld.add(name)
                    continue
                reviewer.finish()
                self.make(name, line, None, mix, reviewed=audio)
        finally:
            reviewer.listener.close()

    def tick(self) -> int:
        """Speak what is missing; how many sentences it spoke."""
        from . import bulletins, listeners, radio_checks
        from .media import MediaError

        s = self.svc.settings
        if not s["radio_on"]:
            self.status = {"state": "off", "done": 0, "total": 0, "error": None}
            return 0
        active = active_revision(self.svc)
        revision = active
        persian = (s["radio_news"] or s["radio_listeners"] or s["radio_language"] != ENGLISH
                   or any(m.lang == "fa" for m in messages(s)))
        check = self.revision if persian else None
        if check:
            try:
                revision, self.model = check(s)
            except VoiceError as exc:
                log.warning("Radio keeps the last completed clips after revision failure",
                            extra={"fallback": True})
                self.status = self.status | {"state": "error", "error": str(exc)}
                return 0
        try:
            self.guard.check(self.svc.radio_dir, s, revision, self.voice, persian=persian)
        except VoiceError as exc:
            log.error("Persian speech check failed. Retaining the last radio recordings.",
                      extra={"fallback": True, "cause": type(exc).__name__})
            self.status = self.status | {"state": "error", "error": f"{exc} "
                                         "New recordings paused. Existing clips remain on air."}
            return 0
        if revision != active or presenter_mix(s) != active_mix(self.svc):
            self.echo_warning = False
        bulletins.tick(self)
        note_error = None
        try:
            listeners.prepare(self)
        except Exception as exc:
            log.error("Listener note could not be prepared, retrying",
                      extra={"fallback": True, "cause": type(exc).__name__})
            note_error = "Check the listener recording and Smart Voices. Retrying automatically."
        mix = presenter_mix(s)
        batch = plan(self.svc, revision, mix=mix)
        clips = batch.clips
        adjusting = active_mix(self.svc) != mix
        have, total, spoken, error = made(self.svc), len(clips), 0, None
        self._withheld.intersection_update(batch.recitals)
        self._retakes.intersection_update(batch.takes.values())
        if batch.recitals or batch.unmatched:
            try:
                self.prepare_recitals(batch, have, mix, revision)
                missing = batch.unmatched | {batch.recitals[k] for k in self._withheld}
                if missing:
                    log.warning("Recitals withheld; using regular breaks",
                                extra={"fallback": True, "song_ids": sorted(missing)})
                    notice = "Recitals withheld. Check the lyrics or reading for " + ", ".join(
                        sorted(missing))
                    note_error = " ".join(filter(None, (note_error, notice)))
            except Exception as exc:
                log.error("Recital review unavailable; using regular breaks",
                          extra={"fallback": True, "cause": type(exc).__name__})
                notice = "Recitals paused. Check Smart Voices and Dictate on the radio Mac."
                note_error = " ".join(filter(None, (note_error, notice)))
            spoken += sum((self.svc.radio_dir / k).is_file() for k in batch.recitals.keys() - have)
        for name, line in clips.items():
            if name in batch.recitals:
                continue
            if self._stop.is_set():
                break
            if name in have or name in self._refused:
                continue
            bulletins.warn(self)  # a long batch must not hold back a tornado warning
            self.status = {"state": "speaking", "done": len(have & clips.keys()) + spoken,
                           "total": total, "error": None, "model": self.model,
                           "updating": revision != active, "adjusting": adjusting}
            if name in batch.interludes:
                sid, offset = batch.interludes[name]
                try:
                    self.interlude(name, sid, offset, mix)
                    spoken += 1
                except (OSError, RuntimeError, VoiceError, MediaError) as exc:
                    log.error("Radio excerpt unavailable", extra={
                        "song_id": sid, "cause": type(exc).__name__, "fallback": True})
                    note_error = f"Excerpt skipped. Check the file and start time for {sid}."
                continue
            try:
                self.make(name, line, batch.takes.get(name), mix)
                spoken += 1
            except Refused as exc:
                self._refused.add(name)
                log.warning("the radio presenter leaves a sentence out",
                            extra={"fallback": True, "language": line.lang, "error": str(exc)})
            except (VoiceError, MediaError, OSError) as exc:
                error = str(exc) if isinstance(exc, VoiceError) else \
                    "The presenter's sound files can't be saved. The log has the details."
                if error != self.status.get("last"):
                    log.warning("the radio presenter can't speak now; trying again later",
                                extra={"fallback": True, "error": str(exc)})
                break
        else:
            if mix != presenter_mix(s):
                log.warning("Radio mix changed while processing. Retaining previous mix.",
                            extra={"fallback": True})
                self.status = self.status | {"state": "error", "adjusting": True,
                                             "error": "Settings changed. Preparing the new mix."}
                return spoken
            if adjusting and have and self._refused.intersection(clips):
                log.warning("Incomplete radio mix. Retaining previous recordings.",
                            extra={"fallback": True})
                self.status = self.status | {"state": "error", "adjusting": True,
                                             "error": "Incomplete mix. Check Smart Voices."}
                self._refused.clear()
                return spoken
            if revision != active:
                # Only switch manifests once a complete new set exists. Changing the
                # dictionary while a batch renders must never publish mixed readings.
                changed = check and check(s)[0] != revision
                if changed or self._refused.intersection(clips):
                    if changed:
                        # If the owner switches back to this revision later, its
                        # partial results must not be mistaken for a clean batch.
                        for name, line in clips.items():
                            if line and line.lang == "fa":
                                (self.svc.radio_dir / name).unlink(missing_ok=True)
                                self.svc.db.drop_radio_clip(name)
                                if name in batch.takes:
                                    take = Path(batch.takes[name]).with_suffix(".flac")
                                    (self.svc.radio_dir / "takes" / take).unlink(missing_ok=True)
                    log.warning("Incomplete Persian batch, retaining previous radio clips",
                                extra={"fallback": True})
                    self.status = self.status | {
                        "state": "error", "error": "Persian readings changed or a line failed. "
                        "Still using the previous clips. Check Smart Voices."}
                    self._refused.clear()
                    return spoken
                path = self.svc.radio_dir / "pronunciation.txt"
                tmp = path.with_suffix(".tmp")
                tmp.write_text(revision, encoding="utf-8")
                tmp.replace(path)
            if adjusting:
                path = self.svc.radio_dir / "presenter.json"
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(mix), encoding="utf-8")
                tmp.replace(path)
            if self.guard.key and "fa" in batch.langs:
                checked = self.svc.radio_dir / "checks" / "on-air.json"
                greetings = {k: v for k, v in batch.langs["fa"].items()
                             if k in ("hello", "openings", "opening", "ident")}
                if not checked.exists() or json.loads(checked.read_text("utf-8")) != greetings:
                    radio_checks.write_json(checked, greetings)
            # A slow publish must neither lose the files in its catalog nor
            # delay the presenter. The next tick reclaims retired recordings.
            if self.svc.radio_publication.acquire(blocking=False):
                try:
                    for old in have - clips.keys() - {item["clip"] for item in segments(self.svc)}:
                        (self.svc.radio_dir / old).unlink(missing_ok=True)
                        self.svc.db.drop_radio_clip(old)
                finally:
                    self.svc.radio_publication.release()
            keep = set(batch.takes.values())
            for master in (self.svc.radio_dir / "takes").glob("*.flac"):
                if master.with_suffix(".mp3").name not in keep:
                    master.unlink(missing_ok=True)
        error = error or note_error
        ready = len(made(self.svc) & clips.keys())
        self.status = {"state": "error" if error else "ready", "done": ready, "total": total,
                       "error": error, "last": error, "model": self.model,
                       "checked_readings": len(self.guard.audio), "retakes": len(self._retakes),
                       "echo_warning": self.echo_warning and bool(mix.echo),
                       "skipped": len(self._refused.intersection(clips))}
        self.svc.radio_mark = mark(self.svc)
        if spoken:
            log.info("the radio presenter spoke", extra={"sentences": spoken, "ready": ready,
                                                         "total": total})
        return spoken

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="radio-presenter", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.svc.settings["radio_check_seconds"]):
            try:
                self.tick()
            except Exception as exc:  # e.g. the library can't be read
                log.exception("the radio presenter failed", extra={"error": str(exc)})
                self.status = self.status | {
                    "state": "error", "error": "The radio presenter stopped unexpectedly. "
                                               "The log has the details."}


def mark(svc: Service) -> str:
    """Changes when there is another set of clips. Kept in svc.radio_mark, set when the presenter
    pauses: the website gets a batch once, not every sentence."""
    from . import listeners

    contact = listeners.contact(svc)
    value = [sorted(made(svc)), segments(svc), contact and contact["url"],
             datetime.now().year]  # the special days of another year
    return hashlib.md5(json.dumps(value).encode()).hexdigest()


def weather(svc: Service) -> dict[str, Any]:
    """The weather where this computer is, from the web player's website (cloudflare/worker.js
    GET /weather): it sees about where who asks is, so no place has to be set."""
    from .service import ServiceError

    url = svc.settings["web_url"].rstrip("/")
    if not url:
        raise ServiceError("The radio gets the weather from the web player, which isn't set up.",
                           503)
    req = urllib.request.Request(f"{url}/weather", headers={"User-Agent": "Karaoke"})
    try:
        with urllib.request.urlopen(req, timeout=svc.settings["radio_weather_timeout"]) as resp:
            return json.loads(resp.read())
    except (OSError, ValueError) as exc:
        raise ServiceError("The weather could not be loaded.", 502) from exc
