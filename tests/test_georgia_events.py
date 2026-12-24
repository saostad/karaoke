import json
from datetime import datetime, timedelta

import pytest

from karaoke import bulletins
from karaoke import georgia as g

AT = datetime(2026, 12, 28, 11, tzinfo=g.ATL)
END = AT + timedelta(minutes=30)
FOX_SHOW = "https://www.foxtheatre.org/events/detail/jo-koy"
FOX_CARD = f"""
<div class="eventItem entry comedy featured clearfix">
<a href="{FOX_SHOW}" title="More Info for Jo Koy: Live"></a>
<span class="m-date__singleDate"><span class="m-date__month">Dec </span>
<span class="m-date__day">28</span><span class="m-date__year">, 2026</span></span>
</div>"""


def stadium(name, tag="Sports", time="7:30 PM"):
    fields = dict(name=name, tags=tag, date="December 28, 2026", time=time)
    return (
        '<div class="events--item w-dyn-item"><a href="/events/game"></a>'
        + "".join(f'<span fs-cmsfilter-field="{k}">{v}</span>' for k, v in fields.items())
        + "</div>"
    )


def garden(**changes):
    data = {
        "@type": "Event",
        "name": "Atlanta Haiku Festival Day",
        "location": {"name": "Atlanta Botanical Garden", "address": {"addressLocality": "Atlanta"}},
        "url": "https://atlantabg.org/calendar/festival/",
        "startDate": "2026-12-30T00:30:00Z",
        "eventStatus": "https://schema.org/EventScheduled",
    }
    return data | changes


def calendar(*entries):
    return '<script type="application/ld+json">' + json.dumps(entries) + "</script>"


def test_georgia_festival_uses_local_date_and_confirmed_public_performances_only():
    raw = calendar(
        garden(),
        garden(eventStatus="https://schema.org/EventCancelled"),
        garden(eventAttendanceMode="https://schema.org/OnlineEventAttendanceMode"),
        garden(name="Atlanta Haiku Festival Day: Members Only"),
        garden(name="Atlanta Haiku Festival Day Election Rally"),
        garden(offers={"availability": "https://schema.org/SoldOut"}),
        garden(location={"name": "Another Garden"}),
        garden(startDate="2026-12-28T11:30:00-05:00"),
        garden(startDate="2026-12-29T00:00:00-05:00"),
        garden(startDate="2026-12-30T05:30:00Z"),
    )
    (event,) = g.events("Atlanta Botanical Garden", raw, END, 1)
    assert "هایکو" in event.text and "سه‌شنبه" in event.text and "هفت و نیم شب" in event.text
    assert not list(g.events("Atlanta Botanical Garden", raw, END, 0))


def test_stadium_soccer_and_concert_but_no_football_or_uncertain_show():
    game = "Atlanta United FC vs. Inter Miami CF"
    raw = "".join(
        [
            stadium("Georgia vs. BYU"),
            stadium("Super Bowl"),
            stadium(game),
            stadium(game + " - Postponed"),
            stadium("Harry Styles: Together", "Concert"),
            stadium("Harry Styles", "Concert", "TBD"),
            stadium("Unknown Show", "Concert"),
            stadium("Atlanta United watch party"),
            stadium("Atlanta United vs. Orlando City", "Parking"),
        ]
    )
    match, concert = g.events("Mercedes-Benz Stadium", raw, END, 1)
    assert match.activity == "فوتبال" and "اینتر میامی" in match.text
    assert concert.activity == "کنسرت" and "هری استایلز" in concert.text
    assert match.event_at == int(AT.replace(hour=19, minute=30).timestamp())


def test_fox_follows_only_dated_official_links_and_uses_showtime():
    visited = []

    def get(url):
        visited.append(url)
        return ('Past sold-out tours. Doors Open 6 PM '
                '<a title="Buy Tickets for December 28 2026 at 7:00 PM">')

    cards = (
        FOX_CARD
        + FOX_CARD.replace("28", "31")
        + FOX_CARD.replace("Jo Koy", "Sold Out")
        + FOX_CARD.replace(FOX_SHOW, "https://example.org/events/detail/show")
    )
    (show,) = g.events("Fox Theatre", cards, END, 1, get=get)
    assert visited == [FOX_SHOW]
    assert show.activity == "استندآپ کمدی"
    assert "کمدی" in show.text and "جو کوی" in show.text and "هفت شب" in show.text
    assert show.url == FOX_SHOW


def test_concert_priority_over_routine_outings_and_rotation(service):
    show = garden(
        name="<em>The Four Seasons</em>",
        startDate="2026-12-28T20:00:00-05:00",
        location={"name": "Atlanta Symphony Hall", "address": {"addressLocality": "Atlanta"}},
        url="https://www.aso.org/events/detail/the-four-seasons",
    )
    park = (
        "<a class='eventTitle' href='/info/77?c=2' aria-label='Fort Yargo State Park - "
        "Full Moon Hike - Dec 28, 2026 6 PM'></a>"
    )

    def get(url):
        if url == g.PARKS:
            return park
        if url == "https://www.aso.org/events/all":
            return calendar(show, garden())
        raise OSError("feed unavailable")

    pool, skipped = g.collect(service.settings, AT, AT, END, 0, get)
    assert "Fox Theatre" in skipped and "Atlanta Symphony Orchestra" not in skipped
    concert, hike = bulletins.ordered(pool, [], 20, 0)
    assert "چهار فصل" in concert.text and hike.source == "Georgia State Parks"
    history = [vars(concert)]
    assert next(bulletins.ordered(pool, history, 20, 0, repeats=True)) == hike
    row = {
        "state": "ready",
        "detail": json.dumps(
            {
                "calendar": bulletins.calendar_rules(service.settings),
                "items": [vars(concert)],
            }
        ),
    }
    assert bulletins.current(row, service.settings)
    service.settings.update({"radio_news_highlights": False})
    assert not bulletins.current(row, service.settings)
    assert g.collect(service.settings, AT, AT, END, 0, get)[0] == [hike]


@pytest.mark.parametrize(
    "name", ["Atlanta Botanical Garden", "Mercedes-Benz Stadium", "Fox Theatre"]
)
def test_broken_calendars_report_source_failure(name):
    with pytest.raises(ValueError):
        list(g.events(name, "<html>unexpected layout</html>", END, 1))


def test_missing_performer_cannot_pass_even_with_a_high_sentence_score(service):
    from karaoke import news_quality

    line = "جان اولیور، دوشنبه، ساعت هفت شب در سالن فاکس آتلانتا استندآپ کمدی اجرا می‌کند."
    heard = line.replace("جان اولیور", "جان عالیار")
    assert (
        news_quality.compare(line, heard, ["same"], ["same"], service.settings)["reason"] == "name"
    )


@pytest.mark.parametrize(
    "expected, mistaken",
    [
        ("باغِ گیاه‌شناسیِ", "با وگیو شناسی"),
        ("کمدی", "سخنرانی"),
    ],
)
def test_key_event_words_cannot_hide_in_otherwise_good_audio(service, expected, mistaken):
    from karaoke import news_quality

    line = f"شنبه، ساعت ده صبح، برنامهٔ {expected} آتلانتا برگزار می‌شود."
    report = news_quality.compare(
        line, line.replace(expected, mistaken), ["a"], ["a"], service.settings
    )
    assert report["reason"] == "name"


def test_fox_cancelled_or_unconfirmed_performance_is_not_announced():
    for status in ("Sold Out", "Postponed", "Cancelled"):

        def closed(url, label=status):
            return f'<b>{label}</b><a title="Buy Tickets for December 28 2026 at 7:00 PM">'

        assert not list(g.events(g.FOX, FOX_CARD, END, 1, get=closed))
    assert not list(g.events(g.FOX, FOX_CARD, END, 1, get=lambda url: "Doors Open 6 PM"))
