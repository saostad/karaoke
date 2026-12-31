import json
from datetime import datetime, timedelta

import numpy as np

from karaoke import bulletins as b
from karaoke import georgia as g
from karaoke import news_quality, radio

AT = datetime(2026, 12, 31, 11, tzinfo=g.ATL)
END = AT + timedelta(minutes=30)


def test_arena_tabs_do_not_hide_hawks():
    event = {"@type": "Event", "name": "Hawks vs Bucks", "description": "tickets:\tbuy",
             "url": "https://www.statefarmarena.com/events/detail/game",
             "location": {"name": "State Farm Arena", "address": {"addressLocality": "Atlanta"}},
             "startDate": "2026-12-31T20:00:00Z"}
    raw = json.dumps([event, event | {"eventStatus": "https://schema.org/EventCancelled"}])
    html = '<script type="application/ld+json">' + raw.replace("\\t", "\t") + "</script>"
    match, = g.events("State Farm Arena", html, END, 1, edition=AT)
    assert match.activity == "بسکتبال" and "میلواکی باکس" in match.text
    assert "سهِ" not in match.text and "ساعت سه" in match.text
    assert int(AT.replace(hour=15).timestamp()) == match.event_at
    assert g.performance("Hawks vs Bucks - Postponed", "Atlanta", AT) is None
    assert g.performance("Chick-fil-A Peach Bowl: Georgia vs. BYU", "Atlanta", AT, "sports")
    assert g.performance("Atlanta Falcons vs. New Orleans Saints", "Atlanta", AT, "sports")


def test_athens_spelling_does_not_discard_a_correct_game(service):
    text = ("تیم بسکتبال زنان دانشگاه جورجیا، پنجشنبه، ساعتِ دو بَعد از ظهر "
            "در شهر اَتِنز بازی خانگی دارد.")
    def reason(heard):
        return news_quality.compare(text, heard, ["x"], ["x"], service.settings)["reason"]
    assert not reason(text.replace("اَتِنز", "اِتینز"))
    assert reason(text.replace("اَتِنز", "مِیکن")) == "name"
    assert reason(text.replace("دو", "سه")) == "time"


def test_score_order_and_values_must_survive_transcription(service):
    text = "در بسکتبال، آتلانتا هاکس با نتیجهٔ صد و دوازده بر صد و ده، بوستون سلتیکس را شکست داد."
    def reason(heard):
        return news_quality.compare(text, heard, ["x"], ["x"], service.settings)["reason"]
    assert not reason(text.replace("صد و دوازده بر صد و ده", "۱۱۲ بر ۱۱۰"))
    assert reason(text.replace("دوازده", "یازده")) == "number"
    assert reason(text.replace("صد و دوازده بر صد و ده", "صد و ده بر صد و دوازده")) == "number"
    assert reason(text.replace("آتلانتا هاکس", "آتلانتا فالکونز")) == "name"


def test_sports_reserved_before_outings_even_when_events_are_off(service, monkeypatch):
    s = service.settings
    s.update({"radio_news": True, "radio_news_events": 0, "radio_news_ceiling": 30,
              "radio_news_target": 30})
    sky = g.Story("forecast", "NWS", g.NWS, "هوا")
    bad = g.Story("a", "UGA", g.UGA, "نادرست", activity="بسکتبال")
    game = g.Story("b", "UGA", g.UGA, "بازی", activity="بسکتبال")
    show = g.Story("c", "UGA", g.UGA, "اجرای زنده", activity="کنسرت")
    lines = []
    def speak(p, text):
        return None if text == bad.text else (np.ones(40), 10)
    def save(p, chunks, rate, text, *, gaps):
        lines.append(text)
        return "test.mp3"
    monkeypatch.setattr(b, "speak", speak)
    monkeypatch.setattr(b, "save", save)
    start = int(AT.timestamp())
    def run(pool):
        b.produce(radio.Presenter(service), start, start, int(END.timestamp()), 0,
                  lambda *args: (pool, []), lambda: start)
        return lines[-1]
    words = run([sky, show, bad, game])
    assert "و حالا بشنوید از دنیای ورزش" in words and game.text in words
    assert bad.text not in words and show.text not in words
    assert "دنیای ورزش" not in run([sky, bad])
    s.update({"radio_news_sports": False})
    assert game.text not in run([sky, game])


def fixture(**changes):
    return {"DateUtc": "2026-12-31 20:00:00Z", "Location": "State Farm Arena",
            "HomeTeam": "Atlanta Hawks", "AwayTeam": "Milwaukee Bucks", "Winner": "",
            "HomeTeamScore": None, "AwayTeamScore": None} | changes


def test_fixture_uses_atlanta_days_and_only_verified_finals():
    from karaoke import sports

    def parse(*rows, source="NBA"):
        return list(sports.fixtures(source, "https://example.org", json.dumps(rows),
                                    AT, AT, END, AT.date() + timedelta(days=1)))

    past = fixture(DateUtc="2026-12-31 01:30:00Z", HomeTeamScore=110,
                   AwayTeamScore=112, Winner="Milwaukee Bucks")
    no_score = fixture(DateUtc="2026-12-31 01:30:00Z")
    final, today, tomorrow = parse(
        past, fixture(), fixture(DateUtc="2027-01-02 01:30:00Z"), no_score,
        past | {"Winner": ""}, past | {"Winner": "Atlanta Hawks"},
        past | {"Status": "InProgress"}, past | {"AwayTeamScore": None},
        past | {"DateUtc": "2026-12-30 03:00:00Z"}, past | {"DateUtc": "2026-12-31 20:00:00Z"},
        fixture(Status="Postponed"), fixture(DateUtc="2026-12-31 16:15:00Z"),
        fixture(AwayTeam="Unconfirmed or cancelled"), fixture(DateUtc="2027-01-02 11:00:00Z"))
    assert "دیشب" in final.text and "میلواکی باکس با نتیجهٔ صد و دوازده بر صد و ده" in final.text
    assert "امروز ساعت سه" in today.text and "فردا ساعت هشت و نیم" in tomorrow.text
    assert today.local_team and "آتلانتا هاکس" in today.text
    assert sports.sources(AT)["NBA"] == sports.sources(AT + timedelta(days=1))["NBA"]
    saints, = parse(fixture(HomeTeam="New Orleans Saints", AwayTeam="Atlanta Falcons"),
                    source="NFL")
    assert saints.local_team and "آتلانتا فالکونز" in saints.text
    united, = parse(fixture(HomeTeam="Atlanta United", AwayTeam="Inter Miami CF"), source="MLS")
    assert "اینتر میامی" in united.text
    draw, = parse(past | {"HomeTeam": "Real Madrid", "AwayTeam": "Barcelona",
                          "HomeTeamScore": 0, "AwayTeamScore": 0, "Winner": "Draw"},
                  source="CHAMPIONS-LEAGUE")
    assert "صفر بر صفر" in draw.text and "مساوی" in draw.text and not draw.local_team


def test_braves_on_the_road_postponed_and_in_progress():
    from karaoke import sports

    game = {"gameDate": "2026-12-31T01:00:00Z",
            "teams": {"home": {"team": {"name": "Boston Red Sox", "id": 111}, "score": 1},
                      "away": {"team": {"name": "Atlanta Braves", "id": 144}, "score": 4}}}
    games = [game | {"status": {"abstractGameState": state, "detailedState": status}}
             for state, status in [("Final", "Final"), ("Live", "In Progress"),
                                   ("Final", "Postponed"), ("Final", "Cancelled")]]
    raw = json.dumps({"dates": [{"games": games}]})
    item, = sports.braves("url", raw, AT, AT, END, AT.date())
    assert "آتلانتا بریوز با نتیجهٔ چهار بر یک" in item.text and "بوستون رد ساکس" in item.text


def test_georgia_athletics_recognizes_completed_and_upcoming_football():
    from karaoke import sports

    game = {"opponent": 1, "date": 3, "game_state_display": 4, "time": 5, "result": 6,
            "tbd": 10}
    rows = [game, {"title": 2}, "Chick-fil-A Peach Bowl - #8 BYU", "2027-01-01T16:00:00",
            "PREGAME", "4:00 p.m.", {"team_score": 7, "opponent_score": 8, "status": 9},
            "24", "10", "W", False]

    def parse():
        raw = '<script id="__NUXT_DATA__">' + json.dumps(rows) + "</script>"
        return list(sports.bulldogs("UGA football", "url", raw, AT, AT, END,
                                    AT.date() + timedelta(days=1)))
    assert "فردا ساعت چهار" in parse()[0].text and "بی وای یو" in parse()[0].text
    rows[10] = True
    assert not parse()
    rows[10] = False
    rows[3] = "2026-12-30T18:00:00"
    rows[4] = "LIVE"
    assert not parse()
    rows[4] = "GAMECOMPLETE"
    assert "بیست و چهار بر ده" in parse()[0].text
    rows[9] = "L"
    assert not parse()


def test_sports_operate_independently_of_calendars_and_rotate(service):
    from karaoke import sports

    s = service.settings
    s.update({"radio_news_highlights": False, "radio_news_events": 0})
    feeds = sports.sources(AT)

    def get(url):
        if url == feeds["NBA"]:
            return json.dumps([fixture()])
        if url == feeds["EPL"]:
            return json.dumps([fixture(HomeTeam="Chelsea", AwayTeam="Liverpool")])
        raise OSError("offline")

    pool, missing = g.collect(s, AT, AT, END, 1, get)
    assert "MLB" in missing and "NBA" not in missing
    first, second = b.ordered(pool, [], 0, 1)
    assert first.source == "NBA" and second.source == "EPL"
    assert next(b.ordered(pool, [vars(first)], 0, 1, repeats=True)) == second
    s.update({"radio_news_national": False})
    assert g.collect(s, AT, AT, END, 1, get)[0] == [first]
    s.update({"radio_news_sports": False})
    assert not g.collect(s, AT, AT, END, 1, get)[0]


def test_real_athens_recognition_with_compound_daypart(service):
    text = ("تیم بسکتبال زنان دانشگاه جورجیا، پنجشنبه، ساعتِ دو بَعد از ظهر "
            "در شهر اَتِنز بازی خانگی دارد.")
    heard = ("تیمِ بَسکِتبالِ زَنانِ دانِشگاه جورجیا پَنج شَنبه ساعت دو بعدازظهر "
             "دَر شَهرِ اِتینز بازی خانِگی دارَد")
    assert not news_quality.compare(text, heard, ["x"], ["x"], service.settings)["reason"]


def test_number_cannot_match_a_suffix_and_the_winner_cannot_change(service):
    text = "دیروز آرسنال با نتیجهٔ دو بر یک، فولام را شکست داد."

    def reason(heard):
        return news_quality.compare(text, heard, ["x"], ["x"], service.settings)["reason"]

    assert not reason("دیروز آرسنال با نتیجه ی ۲ بر ۱ فولام را شکست داد")
    assert reason(text.replace("دو بر", "صد و دو بر")) == "number"
    assert reason(text.replace("دیروز", "امروز")) == "date"
    assert reason("دیروز فولام با نتیجهٔ دو بر یک، آرسنال را شکست داد.") == "name"


def test_urgent_alerts_win_even_if_the_whole_sports_block_cannot_fit(service, monkeypatch):
    s = service.settings
    s.update({"radio_news": True, "radio_news_target": 30, "radio_news_ceiling": 30})
    game = g.Story("game", "NBA", "url", "مسابقه", activity="بسکتبال", shorter=("کوتاه",))
    sky = g.Story("sky", "NWS", g.NWS, "پیش‌بینی")
    alert = g.Story("alert", "NWS alerts", g.NWS, "هشدار", alerts=("id",))
    monkeypatch.setattr(b, "active_alerts", lambda *a: [alert])
    monkeypatch.setattr(b.weather_alerts, "pick", lambda *a: [alert])
    mixes = []
    monkeypatch.setattr(b, "save", lambda p, parts, rate, text, **kw: mixes.append(text) or "x.mp3")
    durations = {alert.text: 8, game.text: 16, "کوتاه": 4, sky.text: 12}
    monkeypatch.setattr(b, "speak", lambda p, t: (np.ones(durations.get(t, 4) * 10), 10))
    start = int(AT.timestamp())

    def run():
        b.produce(radio.Presenter(service), start, start, int(END.timestamp()), 0,
                  lambda *args: ([game, sky], []), lambda: start)
        return mixes[-1]

    text = run()
    assert text.index(alert.text) < text.index(b.SPORTS) < text.index("کوتاه")
    assert sky.text not in text and game.text not in text
    durations[alert.text] = 22
    text = run()
    assert alert.text in text and b.SPORTS not in text and "کوتاه" not in text


def test_calendar_and_scoreboard_do_not_repeat_same_match(service):
    from karaoke import sports

    event = {"@type": "Event", "name": "Hawks vs Bucks",
             "url": "https://www.statefarmarena.com/events/detail/game",
             "location": {"name": "State Farm Arena", "address": {"addressLocality": "Atlanta"}},
             "startDate": "2026-12-31T20:00:00Z"}
    venue = '<script type="application/ld+json">' + json.dumps(event) + "</script>"
    feeds = {sports.sources(AT)["NBA"]: json.dumps([fixture()]),
             g.HIGHLIGHTS["State Farm Arena"]: venue}

    def get(url):
        if url in feeds:
            return feeds[url]
        raise OSError("offline")

    s = service.settings
    pool, _ = g.collect(s, AT, AT, END, 1, get)
    assert len(pool) == 1 and pool[0].source == "NBA"
    del feeds[sports.sources(AT)["NBA"]]
    pool, missing = g.collect(s, AT, AT, END, 1, get)
    assert len(pool) == 1 and pool[0].source == "State Farm Arena" and "NBA" in missing
    assert "سن آنتونیو" in g.performance("Hawks vs Spurs", g.PLACES["State Farm Arena", "Atlanta"],
                                        AT)[1]


def test_no_orphan_sports_intro_or_unchecked_second_choice(service):
    game = g.Story("g", "NBA", "url", "مسابقه", activity="بسکتبال")
    details = {}
    audio = (np.ones(10), 10)
    assert b.sports_block([game], lambda t: None if t == b.SPORTS else audio,
                          30, .1, 10, details, lambda: False) is None
    assert details["notices"]
