"""The Georgia fuel desk, the transition out of weather and the resulting audio."""

import json
from datetime import datetime, timedelta

import numpy as np
import pytest

from karaoke import bulletins as b
from karaoke import georgia as g
from karaoke import news_quality, radio
from karaoke.config import SettingsValidationError

AT = datetime(2026, 12, 26, 18, tzinfo=g.ATL)
REPORT = """
<p>Today's AAA National Average $3.3508</p><p>Price as of 12/26/26</p>
<p>Today's AAA <br>Georgia Avg.</p><p>$2.8308</p><span>Price as of<br>12/26/26</span>
<h2>Georgia average gas prices</h2>
<table><tr><th></th><th>Regular</th><th>Mid-Grade</th><th>Premium</th><th>Diesel</th></tr>
<tr><td>Current Avg.</td><td>$2.8308</td><td>$3.2899</td><td>$3.7207</td><td>$4.4663</td></tr>
<tr><td>Yesterday Avg.</td><td>$2.8374</td><td>$3.3160</td><td>$3.7529</td><td>$4.5083</td></tr>
</table><h2>Georgia metro average prices</h2>
<table><tr><td>Current Avg.</td><td>$3.0000</td></tr></table>
"""


def test_georgia_prices_use_unrounded_changes_and_real_units():
    gas, diesel = g.fuel(REPORT, AT).text.splitlines()
    assert "تریپل" in gas and "بنزین معمولی" in gas and "جورجیا" in gas
    assert "دو دلار و هشتاد و سه سنت" in gas and "کمتر از یک سنت ارزان‌تر" in gas
    assert "گازوئیل" in diesel and "چهار دلار و چهل و هفت سنت" in diesel
    assert "چهار سنت کاهش" in diesel
    raw = REPORT.replace("2.8374", "2.8308").replace("4.5083", "4.4113")
    gas, diesel = g.fuel(raw, AT).text.splitlines()
    assert "تغییری" in gas and "شش سنت افزایش" in diesel
    assert "یک سنت گران‌تر" in g.fuel(REPORT.replace("2.8374", "2.8208"), AT).text


@pytest.mark.parametrize("before, after", [
    ("<br>12/26/26", "<br>12/25/26"), ("Georgia average", "Atlanta average"),
    ("Regular", "Premium"), ("Yesterday Avg.", "Last Week Avg."),
    ("4.5083", "0.0000"), ("$4.4663", "ask"), ("2.8308</td>", "3.9000</td>"),
])
def test_never_substitute_a_metro_week_old_or_incomplete_report(before, after):
    with pytest.raises(ValueError):
        g.fuel(REPORT.replace(before, after), AT)


def test_prices_only_in_configured_editions_and_failed_source_visible(service, caplog):
    s = service.settings
    reads = []
    def get(url):
        reads.append(url)
        if url == g.AAA:
            return REPORT
        raise OSError("unused")

    def edition(at):
        reads.clear()
        return g.collect(s, at - timedelta(minutes=25), at, at + timedelta(minutes=30), 0, get)

    for hour in (8, 18):
        assert edition(AT.replace(hour=hour))[0] == [g.fuel(REPORT, AT)]
        assert reads.count(g.AAA) == 1
    assert not edition(AT.replace(hour=11))[0] and g.AAA not in reads
    pool, skipped = edition(AT + timedelta(days=1))
    assert not pool and "AAA" in skipped
    assert any(getattr(r, "source", "") == "AAA" and r.fallback for r in caplog.records)
    s.update({"radio_news_fuel_hours": "07, 17"})
    assert not edition(AT)[0] and edition(AT.replace(hour=7, minute=30))[0]
    s.update({"radio_news_fuel_hours": "off"})
    assert not edition(AT.replace(hour=7))[0] and g.AAA not in reads
    for value in ("8, 24", "08, 08", "-1", "foo"):
        with pytest.raises(SettingsValidationError):
            s.update({"radio_news_fuel_hours": value})


@pytest.mark.parametrize("correct, wrong", [
    ("هشتاد و سه", "هشتاد و دو"), ("دو دلار", "سه دلار"),
    ("ارزان‌تر", "گران‌تر"), ("سنت", "دلار"), ("بنزین", "گازوئیل"),
    ("کمتر از", "بیشتر از"), ("چهار سنت", "پنج سنت"), ("کاهش", "افزایش"),
    ("چهار دلار", "سه دلار"), ("گازوئیل", "بنزین"), ("دیروز", "امروز"),
])
def test_readback_rejects_wrong_fuel_amounts_and_directions(service, correct, wrong):
    line = next(s for s in g.fuel(REPORT, AT).text.splitlines() if correct in s)
    def check(heard):
        return news_quality.compare(line, heard, ["a"], ["a"], service.settings)["reason"]
    assert not check(line.replace("هشتاد و سه", "۸۳"))
    assert check(line.replace(correct, wrong)) == "fuel"


def test_verified_sections_in_actual_mix_and_no_orphan_transitions(service, monkeypatch):
    s = service.settings
    s.update({"radio_news": True, "radio_news_pause": .2, "radio_news_section_pause": .8})
    presenter = radio.Presenter(service)
    service.radio_dir.mkdir(exist_ok=True)
    fuel = g.fuel(REPORT, AT)
    weather = g.Story("sky", "NWS", g.NWS, "هواشناسی طولانی", brief="پیش‌بینی کوتاه")
    show = g.Story("show", "Fox Theatre", g.FOX, "نمایش", activity="تئاتر")
    concert = g.Story("music", "UGA", g.UGA, "کنسرت", activity="موسیقی")
    audio = []
    def save(signal, hz, path, **kwargs):
        audio.append(signal)
        path.write_bytes(b"clip")
    monkeypatch.setattr(radio, "save", save)
    def make(omit):
        def speak(p, text):
            if omit and omit in text:
                return None
            return np.full(300, .1), 100
        monkeypatch.setattr(b, "speak", speak)
        start = int(AT.timestamp())
        b.produce(presenter, start, start, start + 1800, 3,
                  lambda *args: ([show, fuel, concert, weather], []), lambda: start)
        row = service.db.conn().execute("SELECT * FROM bulletins").fetchone()
        assert row["state"] == "ready"
        result = json.loads(row["detail"])
        assert result["seconds"] == pytest.approx(len(audio[-1]) / 100)
        return result

    result = make("")
    items = result["items"]
    assert [i["source"] for i in items] == ["NWS", "AAA", "Fox Theatre", "UGA"]
    assert items[0]["text"] == weather.brief
    assert items[2]["intro"] == "و حالا، از برنامه‌های فرهنگی جورجیا بشنویم."
    assert sum(bool(i.get("intro")) for i in items) == 1
    silent = np.flatnonzero(np.diff(np.r_[False, audio[-1] == 0, False]))
    assert list(silent[1::2] - silent[::2]) == [20, 80, 20, 80, 20, 20, 20]
    result = make("گازوئیل")
    assert "AAA" not in [i["source"] for i in result["items"]]
    assert result["notices"] and len(audio[-1]) < len(audio[0])
    result = make("نمایش")
    assert result["items"][-1]["key"] == "music" and result["items"][-1]["intro"]
    s.update({"radio_news_events": 0})
    result = make("")
    assert not any(i.get("intro") for i in result["items"])
    assert not b.available(service, int(AT.timestamp()) + 1800)
    s.update({"radio_news_fuel_hours": "off"})
    assert not b.available(service, int(AT.timestamp()))


def test_short_forecast_and_one_credit_with_live_alerts(service):
    s = service.settings
    weather = g.Story("sky", "NWS", g.NWS, "به گزارش هواشناسی، متن کامل.",
                      brief="به گزارش هواشناسی، پیش‌بینی کوتاه.")
    alert = g.Story("alert", "NWS alerts", g.NWS, "به گزارش هواشناسی، هشدار سیل.",
                    alerts=("flood",))
    assert list(b.sections([], [weather], [], s)) == [("weather", weather)]
    warnings, forecast = b.sections([alert], [weather], [], s)
    assert warnings[1] == alert
    assert b.credited(forecast[1], [alert.text]).text == "پیش‌بینی کوتاه."
    s.update({"radio_news_brief": "never"})
    assert list(b.sections([alert], [weather], [], s))[-1][1].text == weather.text
    s.update({"radio_news_brief": "always"})
    assert list(b.sections([], [weather], [], s))[0][1].text == weather.brief
    short = "فردا بیشینهٔ دمای آتلانتا، چهل و پنج درجهٔ فارنهایت است. هشت درجه کمتر از امروز."
    wrong = short.replace("کمتر", "بیشتر")
    assert news_quality.compare(short, wrong, ["a"], ["a"], s)["reason"] == "number"


def test_fuel_and_transition_must_fit_as_complete_units(service, monkeypatch):
    s = service.settings
    s.update({"radio_news": True, "radio_news_target": 30, "radio_news_ceiling": 30})
    fuel = g.fuel(REPORT, AT)
    sky = g.Story("sky", "NWS", g.NWS, "پیش‌بینی هوا")
    football = g.Story("sport", "UGA", g.UGA, "مسابقه", activity="فوتبال")
    concert = g.Story("music", "UGA", g.UGA, "کنسرت", activity="موسیقی")
    service.radio_dir.mkdir(exist_ok=True)
    start = int(AT.timestamp())
    copies = []

    def save(p, chunks, rate, text, *, gaps):
        copies.append(text)
        return "test.mp3"

    def make(seconds, items):
        monkeypatch.setattr(b, "speak", lambda p, t: (np.ones(seconds * 10), 10))
        monkeypatch.setattr(b, "save", save)
        b.produce(radio.Presenter(service), start, start, start + 1800, 3,
                  lambda *args: (items, []), lambda: start)
        row = service.db.conn().execute("SELECT * FROM bulletins").fetchone()
        assert row["state"] == "ready"
        data = json.loads(row["detail"])
        assert data["seconds"] <= 30
        return data

    data = make(6, [sky, fuel, concert])
    assert data["notices"] and [x["key"] for x in data["items"]] == ["sky"]
    assert b.CULTURE not in copies[-1] and "گالنی" not in copies[-1]
    make(4, [sky, concert, football])
    assert b.CULTURE in copies[-1] and b.EVENTS not in copies[-1]
    make(4, [sky, football])
    assert b.EVENTS in copies[-1] and b.CULTURE not in copies[-1]


def test_fuel_does_not_expand_the_local_desk_into_the_events_budget(service, monkeypatch):
    s = service.settings
    s.update({"radio_news": True, "radio_news_target": 42, "radio_news_ceiling": 60})
    sky = g.Story("sky", "NWS", g.NWS, "هوا")
    fuel = g.fuel(REPORT, AT)
    school = g.Story("school", "PCC School", g.SCHOOL, "مدرسه")
    show = g.Story("show", "UGA", g.UGA, "نمایش", activity="تئاتر")
    start = int(AT.timestamp())
    service.radio_dir.mkdir(exist_ok=True)

    def speak(p, text):
        seconds = {"هوا": 19, "مدرسه": 9, "نمایش": 6, b.CULTURE: 3}.get(text, 4)
        if "گالنی" in text:
            seconds = 8
        return np.ones(seconds * 10), 10

    monkeypatch.setattr(b, "speak", speak)
    monkeypatch.setattr(radio, "save", lambda x, rate, path, **kw: path.write_bytes(b"test"))
    b.produce(radio.Presenter(service), start, start, start + 1800, 3,
              lambda *args: ([sky, school, show, fuel], []), lambda: start)
    row = service.db.conn().execute("SELECT * FROM bulletins").fetchone()
    result = json.loads(row["detail"])
    assert [x["key"] for x in result["items"]] == ["sky", fuel.key, "show"]
    assert result["items"][-1]["intro"] == b.CULTURE
    assert 42 < result["seconds"] <= 60
