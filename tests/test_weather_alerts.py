import json
from datetime import datetime

import numpy as np
import pytest

from karaoke import bulletins as b
from karaoke import georgia as g
from karaoke import news_quality, radio, web
from karaoke import weather_alerts as w

NOW = datetime(2026, 12, 24, 17, 1, 10, tzinfo=g.ATL)
COBB, FULTON, LOWNDES, FLOYD, CHATHAM = "013067", "013121", "013185", "013115", "013051"


def alert(event, *counties, onset="2026-12-24T16:00:00-05:00", ends="2026-12-24T17:15:00-05:00",
          number=1, action="NEW", **changes):
    return {"properties": {
        "@id": "x", "id": f"{event}{number}", "status": "Actual", "messageType": "Alert",
        "category": "Met", "severity": "Severe", "event": event, "onset": onset,
        "effective": onset, "ends": ends, "expires": ends or "2026-12-25T04:00:00-05:00",
        "geocode": {"SAME": [*counties]}, "description": "",
        "parameters": {"VTEC": [f"/O.{action}.KFFC.{event[:2]}.W.{number:04}.0-0/"]}} | changes}


def feed(*features):
    return json.dumps({"features": features})


def lines(*features, air=None):
    return [x.text for x in w.stories(feed(*features), NOW, air)]


def test_every_georgia_county_has_one_place():
    groups = [*w.REGIONS.values(), frozenset(w.ATLANTA)]
    assert sum(map(len, groups)) == len(frozenset().union(*groups)) == 159


def test_one_line_for_a_danger_names_the_side_of_the_state_the_time_and_what_to_do():
    assert lines(alert("Tornado Warning", FLOYD)) == [
        "به گزارشِ هواشناسی، هشدار گردباد برای بخش‌هایی از شمال جورجیا تا ساعت پنج و ربعِ "
        "بعدازظهر برقرار است. همین الان به پایین‌ترین طبقه و دور از پنجره پناه ببرید."]
    freeze = dict(onset="2026-12-25T01:00:00-05:00", ends="2026-12-25T08:00:00-05:00")
    south = ["013" + x for x in w.REGIONS["جنوب"]]
    # Neighbouring offices send their own message for the same night. Other states don't count.
    assert lines(alert("Freeze Warning", *south[:20], **freeze),
                 alert("Freeze Warning", *south[20:], "012121", number=2, **freeze)) == [
        "به گزارشِ هواشناسی، هشدار یخ‌بندان برای جنوب جورجیا از ساعت یکِ بامدادِ جمعه "
        "تا ساعت هشتِ صبح برقرار است. لباس گرم بپوشید و مراقب لوله‌های آب باشید."]
    assert "احتمال یخ‌بندان در" in lines(alert("Freeze Watch", LOWNDES))[0]
    assert "تا نیمه‌شب" in lines(
        alert("Freeze Watch", LOWNDES, ends="2026-12-25T00:00:00-05:00"))[0]
    # Different ends: no single time would be true.
    assert "ساعت" not in lines(
        alert("Flood Warning", LOWNDES), alert("Flood Warning", LOWNDES, ends=None))[0]


def test_places_near_atlanta_and_the_whole_state():
    assert w.place({"067", "121"}, detail=True) == "شهرستان‌های کاب و فولتون"
    assert w.place({"067", "121"}) == "بخش‌هایی از آتلانتا و اطرافش"
    assert w.place(set(w.ATLANTA), detail=True) == "آتلانتا و اطرافش"
    everywhere = set(w.ATLANTA).union(*w.REGIONS.values())
    assert w.place(everywhere) == "سراسر جورجیا"
    assert w.place({"067", "115", "185", "051", "215", "021"}) == "نقاط مختلف جورجیا"


def test_only_alerts_in_effect_when_they_air():
    assert not lines(
        alert("Tornado Warning", "012121"),
        alert("Tornado Warning", COBB, messageType="Cancel"),
        alert("Tornado Warning", COBB, action="CAN"),
        alert("Tornado Warning", COBB, status="Test"),
        alert("Tornado Warning", COBB, ends="2026-12-24T17:00:00-05:00"),
        alert("Tornado Warning", COBB, expires="2026-12-24T17:00:00-05:00"),
        alert("Child Abduction Emergency", COBB, category="Safety"),
    )
    assert not lines(alert("Tornado Warning", COBB), air=NOW.replace(minute=30))


def test_a_statement_takes_its_subject_from_its_text_and_an_unknown_event_is_still_said():
    fog = alert("Special Weather Statement", COBB, description="Patchy dense fog this morning.")
    assert "مراقب مه غلیظ" in lines(fog)[0]
    assert "هشدار هوای خطرناک" in lines(alert("Frog Rain Warning", COBB))[0]


def test_dangerous_warnings_always_air_and_the_others_take_turns():
    active = w.stories(feed(
        alert("Flood Watch", COBB), alert("Freeze Watch", COBB), alert("Wind Advisory", COBB),
        alert("Tornado Warning", COBB), alert("Flash Flood Warning", COBB)), NOW)
    assert [x.urgent for x in active] == [True, True, False, False, False]
    first = w.pick(active, [], 3)
    assert first[:2] == active[:2] and len(first) == 3
    second = w.pick(active, [vars(x) for x in first], 3)
    assert second[:2] == active[:2] and second[2] != first[2]
    assert len(w.pick(active, [], 1)) == 2


@pytest.mark.parametrize("wrong, reason", [
    (("شمال", "جنوب"), "name"), (("شمال و شرق", "شمال"), "name"),
    (("گردباد", "گرما"), "name"), (("پنج و ربع", "شش و ربع"), "time"),
    (("بعدازظهر", "بامداد"), "time"),
])
def test_a_wrong_side_danger_or_hour_never_airs(service, wrong, reason):
    line = "به گزارشِ هواشناسی، هشدار گردباد برای شمال و شرق جورجیا تا ساعت پنج و ربعِ بعدازظهر."

    def check(heard):
        return news_quality.compare(line, heard, ["a"], ["a"], service.settings)["reason"]

    assert not check(line)
    assert check(line.replace(*wrong)) == reason
    # The same without its source, after another weather story.
    line = line.removeprefix(w.SAYS)
    assert not check(line)
    assert check(line.replace(*wrong)) == reason


def test_cobb_is_the_only_name_with_a_second_spelling(service):
    line = "به گزارشِ هواشناسی، هشدار گردباد برای شهرستان کاب."

    def check(heard):
        return news_quality.compare(line, heard, ["a"], ["a"], service.settings)["reason"]

    assert not check(line.replace("کاب", "کاپ"))
    assert check(line.replace("کاب", "کاخ")) == "name"


@pytest.fixture
def station(service, monkeypatch):
    """A presenter whose voice takes no time, and the feed it reads."""
    said, sky = [], {"raw": feed(), "reads": 0}
    service.radio_dir.mkdir(exist_ok=True)
    service.settings.update({"radio_news": True, "radio_news_alert_gap": 5})
    monkeypatch.setattr(b, "speak", lambda p, text: (said.append(text), (np.ones(8), 1))[1])

    def save(p, chunks, rate, text, *, gaps=None):
        name = f"{len(list(service.radio_dir.iterdir())):016x}.mp3"
        (service.radio_dir / name).write_bytes(b"clip")
        return name

    monkeypatch.setattr(b, "save", save)
    p = radio.Presenter(service, lambda line, settings: b"")

    def get(url):
        assert url == w.URL
        sky["reads"] += 1
        if isinstance(sky["raw"], Exception):
            raise sky["raw"]
        return sky["raw"]

    def tick(at, warn=False):
        said.clear()
        if warn:
            b.warn(p, get=get, clock=lambda: at)
        else:
            b.tick(p, clock=lambda: at, get=get,
                   collect=lambda *a: ([
                       g.Story("show", "Fox Theatre", g.FOX, "کنسرت", activity="کنسرت"),
                       g.Story("sky", "NWS", g.NWS, w.SAYS + "الان سرد است.")], []))
        return list(said)

    return tick, sky


AT = int(NOW.timestamp())


def test_a_new_tornado_warning_airs_at_once_and_only_while_it_lasts(service, station):
    tick, sky = station
    assert not tick(AT, warn=True) and not b.available(service, AT)
    sky["raw"] = feed(alert("Tornado Warning", COBB, FULTON), alert("Flood Watch", LOWNDES))
    assert not tick(AT + 30, warn=True)  # not read again yet
    said = tick(AT + 60, warn=True)
    assert len(said) == 2 and "کاب و فولتون" in said[1]
    clip, = b.available(service, AT + 60)
    assert clip["what"] == "news" and clip["start"] == AT + 60
    assert clip["end"] == int(NOW.replace(minute=15, second=0).timestamp())
    assert not b.available(service, clip["end"])
    assert not tick(AT + 120, warn=True)  # said already
    # A longer time for the same tornado is not news. Another tornado is, with no gap.
    sky["raw"] = feed(alert("Tornado Warning", COBB, FULTON, action="CON"),
                      alert("Tornado Warning", FLOYD, number=2))
    assert tick(AT + 180, warn=True)
    assert [x["start"] for x in b.available(service, AT + 180)] == [AT + 180]
    # Both were cancelled.
    sky["raw"] = feed()
    tick(AT + 240, warn=True)
    assert not b.available(service, AT + 240)


def test_other_severe_warnings_wait_for_the_gap(service, station):
    tick, sky = station
    sky["raw"] = feed(alert("Severe Thunderstorm Warning", COBB))
    assert tick(AT, warn=True)
    sky["raw"] = feed(alert("Severe Thunderstorm Warning", COBB),
                      alert("Severe Thunderstorm Warning", FLOYD, number=2))
    assert not tick(AT + 60, warn=True)
    assert tick(AT + 300, warn=True)


def test_hourly_news_opens_with_the_alerts_and_follows_their_changes(service, station):
    tick, sky = station
    hour = int(NOW.replace(hour=18, minute=0, second=0).timestamp())
    night = dict(ends="2026-12-25T08:00:00-05:00")
    sky["raw"] = feed(alert("Freeze Watch", LOWNDES, **night))
    said = tick(hour - 600)
    assert "احتمال یخ‌بندان" in said[2] and said[3:] == ["الان سرد است.", "کنسرت", b.CULTURE]
    assert not tick(hour - 540)
    # The watch became a warning before the bulletin aired.
    sky["raw"] = feed(alert("Freeze Warning", LOWNDES, **night))
    assert "هشدار یخ‌بندان" in tick(hour - 300)[2]
    clip, = b.available(service, hour)
    assert clip["start"] == hour
    # Over during the bulletin's half hour: off the air at once, then recorded without it.
    sky["raw"] = feed()
    said = tick(hour + 60)
    assert said[2:] == [w.SAYS + "الان سرد است.", "کنسرت", b.CULTURE]
    assert b.available(service, hour + 60)[0]["clip"] != clip["clip"]


def test_the_weather_service_is_named_once(service, station):
    tick, sky = station
    sky["raw"] = feed(alert("Tornado Warning", COBB), alert("Flash Flood Warning", COBB))
    said = tick(AT, warn=True)
    assert said[0] == "خبر فوریِ هواشناسی." and [x[:5] for x in said[1:]] == ["هشدار"] * 2
    night = dict(ends="2026-12-25T08:00:00-05:00")
    sky["raw"] = feed(alert("Freeze Warning", LOWNDES, **night),
                      alert("Flood Watch", COBB, **night))
    said = tick(int(NOW.replace(hour=18, minute=0, second=0).timestamp()) - 600)
    assert [x.startswith(w.SAYS) for x in said[2:]] == [True, False, False, False, False]
    assert "احتمال سیل در" in said[3]


def test_alerts_that_cannot_be_read_are_reported_not_taken_as_calm_weather(service, station):
    tick, sky = station
    hour = int(NOW.replace(hour=18, minute=0, second=0).timestamp())
    sky["raw"] = OSError("down")
    tick(hour - 600)
    row = service.db.conn().execute("SELECT detail FROM bulletins").fetchone()
    assert json.loads(row["detail"])["skipped"] == [w.SOURCE]
    assert "unavailable" in service.weather_alerts["issue"]


def test_a_hard_line_is_shortened_and_a_failed_warning_is_shown(service, station, monkeypatch):
    tick, sky = station
    sky["raw"] = feed(alert("Tornado Warning", COBB))
    story, = w.stories(sky["raw"], NOW)
    region, short = story.shorter
    assert "کاب" in story.text and "کاب" not in region and "پناه ببرید" in region
    assert "ساعت" in region and "ساعت" in short and "پناه ببرید" not in short
    kept, sound = b.say(lambda text: "sound" if text == short else None, story)
    assert kept.text == short and sound == "sound"
    assert b.say(lambda text: None, story) is None

    def broken(p, text):
        raise radio.VoiceError("no voice")

    monkeypatch.setattr(b, "speak", broken)
    monkeypatch.setattr(b.time, "time", lambda: AT)
    tick(AT, warn=True)
    assert not b.available(service, AT)
    assert "Smart Voices" in b.status(service)["alerts"]["issue"]
    assert len(b.status(service)["alerts"]["items"]) == 1


def test_alerts_can_be_turned_off(service, station):
    tick, sky = station
    sky["raw"] = feed(alert("Tornado Warning", COBB))
    assert tick(AT, warn=True) and b.available(service, AT)
    before = web.library_mark(service)
    service.settings.update({"radio_news_alerts": False})
    assert not b.available(service, AT) and web.library_mark(service) != before
    assert not tick(AT + 600, warn=True)
    assert sky["reads"] == 1


def forecast(*highs, first=24, unit="F"):
    days = [{"name": "Day", "isDaytime": True, "temperature": high, "temperatureUnit": unit,
             "startTime": f"2026-12-{first + n}T06:00:00-05:00",
             "endTime": f"2026-12-{first + n}T18:00:00-05:00",
             "probabilityOfPrecipitation": {"value": 40 if n else None}}
            for n, high in enumerate(highs)]
    night = dict(days[0], isDaytime=False, temperature=28, startTime="2026-12-24T00:00:00-05:00",
                 endTime="2026-12-25T06:00:00-05:00")
    return json.dumps({"properties": {
        "updateTime": "2026-12-24T05:00:00-05:00", "periods": [night, *days]}})


def readings(*celsius):
    return json.dumps({"features": [{"properties": {"temperature": {
        "value": x, "unitCode": "wmoUnit:degC", "qualityControl": "V"}}} for x in celsius]})


def hourly(temp, feels, uom="wmoUnit:degC", updated="2026-12-24T05:00:00-05:00"):
    """°C for the hours since midnight UTC. The next hours differ."""
    def series(value):
        return {"uom": uom, "values": [
            {"validTime": "2026-12-24T00:00:00+00:00/PT3H", "value": 30},
            {"validTime": "2026-12-24T14:00:00+00:00/PT12H", "value": value},
            {"validTime": "2026-12-25T02:00:00+00:00/PT1H", "value": -30}]}
    return json.dumps({"properties": {
        "updateTime": updated, "temperature": series(temp), "apparentTemperature": series(feels)}})


def sky(raw, hour, read, grid=None, **options):
    at = NOW.replace(hour=hour, minute=0)

    def get(url):
        return (grid or hourly(4, 1)) if url == g.GRID else read(url)

    return list(g.weather(raw, at, at, 18, read=read and get, **options))


def test_weather_compares_tomorrow_with_today_and_mornings_with_yesterday():
    asked = []

    def station(url):
        asked.append(url)
        return readings(10, 15, None, 20)  # 68°F

    story, = sky(forecast(48, 38), 15, station, same=2)
    change = ("فردا حدود ده درجه سردتر از امروز می‌شود. بیشینهٔ دما حدود سی و هشت درجهٔ فارنهایت "
              "است. احتمال بارش هم چهل درصد است.")
    assert story.text == ("به گزارشِ هواشناسی، الان دمای آتلانتا حدود سی و نه درجه است، ولی سی و "
                          "چهار درجه احساس می‌شود. " + change)
    # When the voice slurs the unit, how it feels is still said.
    assert story.shorter == (story.text.replace("درجهٔ فارنهایت", "درجه"),
                             "به گزارشِ هواشناسی، در آتلانتا، " + change)
    assert story.brief == ("به گزارشِ هواشناسی، فردا بیشینهٔ دمای آتلانتا، سی و هشت درجهٔ "
                           "فارنهایت است. ده درجه کمتر از امروز.")
    assert not asked
    # In the evening the forecast has dropped today: use what the station measured.
    story, = sky(forecast(80, first=25), 20, station, same=2)
    assert "فردا حدود دوازده درجه گرم‌تر از امروز" in story.text
    assert "start=2026-12-24T17:00:00Z&end=2026-12-24T23:00:00Z" in asked.pop()
    story, = sky(forecast(67, 38), 9, station, same=2)
    assert "هوای امروز تقریباً مثل دیروز است." in story.text and "شصت و هفت" in story.text
    assert "start=2026-12-23T17:00:00Z" in asked.pop()


def test_how_it_feels_is_said_only_when_it_differs():
    summer, = sky(forecast(90, 91), 15, lambda url: "", hourly(32, 38), feels=3)
    assert "حدود نود درجه است، ولی صد درجه احساس می‌شود." in summer.text
    calm, = sky(forecast(90, 91), 15, lambda url: "", hourly(20, 20.5), feels=3)
    assert "الان دمای آتلانتا حدود شصت و هشت درجه است. فردا" in calm.text


def test_missing_parts_of_the_weather_are_left_out_and_reported():
    for grid in ("not json", hourly(4, 1, uom="wmoUnit:K"),
                 hourly(4, 1, updated="2026-12-22T05:00:00-05:00")):
        skipped = []
        story, = sky(forecast(48, 38), 15, lambda url: "", grid, skipped=skipped)
        assert story.text.startswith("به گزارشِ هواشناسی، در آتلانتا، فردا حدود ده درجه سردتر")
        assert skipped == ["NWS current temperature"]
    for reply in (readings(10, 12), "not json"):
        skipped = []
        story, = sky(forecast(67, 38), 9, lambda url, reply=reply: reply, skipped=skipped)
        assert "بیشینهٔ دمای امروز" in story.text or "کمینهٔ دمای امشب" in story.text
        assert skipped == ["NWS temperature comparison"]
    assert not sky(forecast(20, 10, unit="C"), 15, None)


@pytest.mark.parametrize("unit", ["درجهٔ فارنهایت", "درجه"])
@pytest.mark.parametrize("wrong", [
    ("ده درجه", "دو درجه"), ("سی و هشت", "سی و شش"), ("سردتر", "گرم‌تر"),
    ("فردا", "امروز"), ("چهل درصد", "پنجاه درصد"),
])
def test_a_wrong_number_or_direction_in_the_forecast_never_airs(service, wrong, unit):
    line = ("به گزارشِ هواشناسی، فردا حدود ده درجه سردتر از امروز می‌شود. "
            f"بیشینهٔ دما حدود سی و هشت {unit} است. احتمال بارش هم چهل درصد است.")

    def check(heard):
        return news_quality.compare(line, heard, ["a"], ["a"], service.settings)["reason"]

    assert not check(line) and not check(line.replace("سی و هشت", "38"))
    assert check(line.replace(*wrong)) == "number"


def test_upcoming_snow_has_a_time_before_the_advice_and_follows_flood_warning():
    start = "2026-12-25T05:00:00-05:00"
    snow = alert("Winter Weather Advisory", FLOYD, onset=start, ends=None,
                 expires="2026-12-25T10:00:00-05:00")
    flood = alert("Flood Warning", LOWNDES, ends=None)
    active = w.stories(feed(snow, flood), NOW)
    old = [{"key": "alert Warning سیل"}]
    warning, advisory = w.pick(active, old, 2)
    assert "هشدار سیل صادر شده." in warning.text
    assert b.credited(advisory, [warning.text]).text == (
        "از ساعت پنجِ صبحِ جمعه، در بخش‌هایی از شمال جورجیا مراقب برف و یخ‌زدگی باشید.")
    assert w.pick(active, old, 1) == [advisory]
