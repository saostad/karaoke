"""What the presenter says on special days, and when they are.

The players look up the listener's local date in `days`, so a new occasion needs no app update.
A key's messages are said in order: "christmas", then "christmas-2" a few songs later."""

from __future__ import annotations

from datetime import date, timedelta

# Give the narrator explicit clause boundaries here. A single long synthesis can
# merge the two commas even when they are present in the text.
YALDA = ("شب یلدا مبارک. امشب، بلندترین شب سال است،",
         "اما پایِ قصه‌هایِ مادربزرگ،", "همین شب هم زود می‌گذرد.")


def persian(station: str) -> dict[str, list[str]]:
    return {
        "christmas-eve": [
            "شب کریسمس مبارک. درخت‌ها چراغونی شدن، و ما هم با موسیقی، کنار شما هستیم.",
            f"امشب شب کریسمسه. اگه دور هم جمع شدین، خوش بگذره. اگه هم تنهایین، {station} "
            "امشب مهمون شماست.",
        ],
        "christmas": [
            "کریسمس مبارک. امیدوارم امروز، خونه‌تون پر از نور و خنده و آهنگ‌های خوب باشه.",
            "امروز کریسمسه. کادوها رو باز کردین؟ هدیهٔ ما به شما هم، همین موسیقیه.",
            "به همهٔ شما که امروز کریسمس رو جشن می‌گیرین، تبریک می‌گیم. "
            "به شما هم که امروز سر کارین، خسته نباشید.",
        ],
        "new-year-eve": [
            "امروز آخرین روز سال میلادیه. از هر خاطره‌ای که امسال داشتین، "
            "امیدوارم خوب‌هاش یادتون بمونه.",
            "برای سال جدید میلادی چه آرزویی دارین؟ پیشاپیش، سالِ نُو مبارک.",
        ],
        "new-year": [
            "سالِ نُو مبارک! امیدوارم سالِ جدیدِ میلادی، سالِ سلامتی و آرامش و خبرهای خوب باشه.",
            f"اولین روز سال میلادیه، و شما با {station} شروعش کردین. سالِ نُو مبارک!",
        ],
        "valentine": [
            "ولنتاین مبارک. اگه کسی رو دوست دارین، امروز بهش بگین. آهنگش با ما.",
        ],
        "mother": [
            "امروز روز مادره. اگه می‌تونین، یه زنگ به مادرتون بزنین. روز همهٔ مادرها مبارک.",
        ],
        "father": [
            "امروز روز پدره. به همهٔ پدرها، خسته نباشید. روزتون مبارک.",
        ],
        "july-4": [
            "چهارم جولای مبارک. امیدوارم امروز، کباب و موسیقی و آتیش‌بازی به راه باشه.",
        ],
        "halloween": [
            "هالووین مبارک. اگه امشب بچه‌ها در زدن، شکلات یادتون نره.",
        ],
        "thanksgiving": [
            "روز شکرگزاری مبارک. امروز از کسی که کنارتونه، تشکر کنین. ما هم از شما ممنونیم "
            "که با ما هستین.",
        ],
        "yalda": [
            " ".join(YALDA),
            "انار و هندونه آماده‌ست؟ یه فال حافظ هم بگیرین. شب یلداتون مبارک.",
        ],
        "suri": [
            "چهارشنبه‌سوری مبارک. قاشق‌زنی را یادتان هست؟ صدای قاشق و کاسه که از پشت در می‌آمد، "
            "همسایه‌ها با شیرینی به استقبال می‌رفتند.",
            "چهارشنبه‌سوری مبارک. زردی من از تو، سرخی تو از من. خوش بگذره. مواظب آتیش هم باشین.",
        ],
        "nowruz-near": [
            "نوروز نزدیکه. خونه‌تکونی تموم شد؟ سبزه یادتون نره.",
        ],
        # The year turns on this day in America, at a different hour each time.
        "nowruz-eve": [
            "سالِ نُو مبارک! چه منتظر سال تحویل باشین، چه سال رو تحویل کرده باشین، "
            "دلتون بهاری باشه.",
            "سیب و سیر و سرکه، سمنو و سنجد. هفت‌سین شما چی کم داره؟ آهنگش با ما.",
        ],
        "nowruz": [
            "نوروزتان پیروز. از عطر سنبل تا صدای زنگ خانه، هر کدام نشانی از بهار است. "
            "امیدوارم امسال بیشتر به دیدن هم برویم.",
            "عید شما مبارک. اولین عیدی که گرفتین، یادتونه؟ عیدی ما به شما، همین موسیقیه.",
            f"سالِ نُو مبارک! از همهٔ ما در {station}، برای شما سالی پر از سلامتی و شادی "
            "آرزو می‌کنیم.",
        ],
        "eid": [
            "عیدتون مبارک. اگه این روزها می‌رین عید دیدنی، جای ما رو هم خالی کنین.",
            "بهار اومده، و عید هنوز ادامه داره. امیدوارم سال خوبی رو شروع کرده باشین.",
        ],
        "sizdah": [
            "سیزده به در مبارک. امروز که سفره را روی سبزه‌ها پهن می‌کنیم، "
            "جای یک ترانه هم کنار چای و خوراکی‌ها خالی است. این ترانه برای شما.",
            "سبزه‌تون رو گره زدین؟ آرزو یادتون نره. سیزده به در خوش بگذره.",
        ],
    }


def english(station: str) -> dict[str, list[str]]:
    return {
        "christmas-eve": [
            "Merry Christmas Eve! The lights are on, and the music is with you tonight.",
            f"It's Christmas Eve. If you're with family, have a wonderful time. If you're on your "
            f"own, {station} is keeping you company.",
        ],
        "christmas": [
            "Merry Christmas! May your home be full of light, laughter and good songs today.",
            "It's Christmas Day. Have you opened your presents? This music is our gift to you.",
            "To everyone celebrating today, Merry Christmas. "
            "And if you're working today, thank you.",
        ],
        "new-year-eve": [
            "It's the last day of the year. May the good memories be the ones that stay with you.",
            "What are you wishing for in the new year? Happy New Year, a little early.",
        ],
        "new-year": [
            "Happy New Year! May it bring you good health, peace and good news.",
            f"It's the first day of the year, and you're starting it with {station}. "
            "Happy New Year!",
        ],
        "valentine": [
            "Happy Valentine's Day! If you love someone, tell them today. "
            "We'll take care of the music.",
        ],
        "mother": ["It's Mother's Day. If you can, give your mom a call. "
                   "Happy Mother's Day to every mother listening."],
        "father": ["It's Father's Day. To every dad listening, thank you, and enjoy your day."],
        "july-4": ["Happy Fourth of July! Here's to good food, good music and fireworks."],
        "halloween": ["Happy Halloween! If the kids knock tonight, don't forget the chocolate."],
        "thanksgiving": ["Happy Thanksgiving! Say thank you to someone close to you today. "
                         "And thank you for listening."],
        "yalda": [
            "Happy Yalda! It's the longest night of the year, "
            "but when Grandma starts telling stories, even tonight flies by.",
            "Are the pomegranates and watermelon ready? Read a poem by Hafez too. Happy Yalda!",
        ],
        "suri": [
            "Happy Chaharshanbe Suri! Neighbors once tapped spoons on bowls to ask for sweets.",
            "It's Chaharshanbe Suri, the night of jumping over the fire. Have fun, and be careful.",
        ],
        "nowruz-near": ["Nowruz is almost here. Is the spring cleaning done? "
                        "Don't forget the green sprouts."],
        "nowruz-eve": [
            "Happy Persian New Year! Whether you're still waiting for the moment or it has "
            "already come, may your heart feel like spring.",
            "Apples, garlic, vinegar. What's missing from your Nowruz table? "
            "We'll bring the music.",
        ],
        "nowruz": [
            "Happy Nowruz! The scent of hyacinths and a familiar knock at the door "
            "mean spring is here. May we see more of each other this year.",
            "Happy Nowruz! Do you remember your first New Year's gift? This music is ours to you.",
            f"Happy New Year from all of us at {station}. "
            "We wish you a year of good health and joy.",
        ],
        "eid": [
            "Happy Nowruz! If you're visiting family these days, say hello from us.",
            "Spring is here, and the Nowruz holidays go on. We hope your year is off to "
            "a good start.",
        ],
        "sizdah": [
            "Happy Sizdah Bedar! On the thirteenth day of the new year, "
            "families take their picnics outdoors. Here's a song for your picnic.",
            "Have you tied a knot in the grass? Don't forget to make a wish. "
            "Enjoy Sizdah Bedar.",
        ],
    }


def messages(lang: str, station: str) -> dict[str, str]:
    said = persian(station) if lang == "fa" else english(station)
    return {key if not i else f"{key}-{i + 1}": text
            for key, texts in said.items() for i, text in enumerate(texts)}


def nowruz(year: int) -> date:
    """1 Farvardin in this Gregorian year. The 33-year leap cycle matches the official
    calendar well beyond this century's first half."""
    day = date(2025, 3, 21)  # 1404
    for y in range(2025, year):
        day += timedelta(days=366 if (25 * (y - 621) + 11) % 33 < 8 else 365)
    for y in range(year, 2025):
        day -= timedelta(days=366 if (25 * (y - 621) + 11) % 33 < 8 else 365)
    return day


def nth(year: int, month: int, weekday: int, n: int) -> date:
    """Like the fourth Thursday in November. Monday is 0."""
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def dates(year: int) -> dict[date, list[str]]:
    """The occasions of each special day in this Gregorian year."""
    new = nowruz(year)
    last = new - timedelta(days=1)
    # The eve of the last Wednesday of Esfand, even when Nowruz itself is a Wednesday.
    suri = last - timedelta(days=(last.weekday() - 2) % 7 + 1)
    found: dict[date, list[str]] = {}
    for day, key in [
        (date(year, 1, 1), "new-year"),
        (date(year, 2, 14), "valentine"),
        (suri, "suri"),
        *((new - timedelta(days=n), "nowruz-near") for n in (4, 3, 2)),
        (last, "nowruz-eve"),
        (new, "nowruz"),
        *((new + timedelta(days=n), "eid") for n in range(1, 12)),
        (new + timedelta(days=12), "sizdah"),
        (nth(year, 5, 6, 2), "mother"),
        (nth(year, 6, 6, 3), "father"),
        (date(year, 7, 4), "july-4"),
        (date(year, 10, 31), "halloween"),
        (nth(year, 11, 3, 4), "thanksgiving"),
        (new + timedelta(days=275), "yalda"),
        (date(year, 12, 24), "christmas-eve"),
        (date(year, 12, 25), "christmas"),
        (date(year, 12, 31), "new-year-eve"),
    ]:
        found.setdefault(day, []).append(key)
    return found


def days(year: int) -> dict[str, list[str]]:
    """{"2026-12-25": the messages of that day}, for this year and the next, so a player
    that has been offline since autumn still knows Nowruz."""
    keys = list(messages("en", ""))
    return {day.isoformat(): [k for o in on for k in keys
                              if k == o or k.removeprefix(o + "-").isdecimal()]
            for y in (year, year + 1) for day, on in sorted(dates(y).items())}
