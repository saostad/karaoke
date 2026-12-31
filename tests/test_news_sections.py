"""The transition out of weather and the resulting audio."""

import json
from datetime import datetime, timedelta

import numpy as np

from karaoke import bulletins as b
from karaoke import georgia as g
from karaoke import news_quality, radio
from karaoke.config import Settings

AT = datetime(2026, 12, 26, 18, tzinfo=g.ATL)


def test_upgrade_removes_fuel_even_from_prepared_editions(tmp_path):
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"radio_news_fuel_hours": "08, 18",
                                "radio_news_brief": "alerts or fuel"}))
    settings = Settings(path)
    assert settings["radio_news_brief"] == "alerts" and not settings.load_warnings
    assert "radio_news_fuel_hours" not in settings.all()
    old = g.Story("fuel", "AAA", "https://gasprices.aaa.com/", "قیمت بنزین")
    detail = {"calendar": b.calendar_rules(settings), "items": [vars(old)]}
    assert not b.current({"state": "ready", "detail": json.dumps(detail)}, settings)
    assert not list(b.ordered([old], [], 0, 1))
    reads = []

    def offline(url):
        reads.append(url)
        raise OSError("offline")

    for hour in (8, 18):
        at = AT.replace(hour=hour)
        reads.clear()
        g.collect(settings, at, at, at + timedelta(minutes=30), 1, offline)
        assert g.NWS in reads and not any("aaa.com" in url for url in reads)


def test_verified_sections_in_actual_mix_and_no_orphan_transitions(service, monkeypatch):
    s = service.settings
    s.update({"radio_news": True, "radio_news_pause": .2, "radio_news_section_pause": .8})
    presenter = radio.Presenter(service)
    service.radio_dir.mkdir(exist_ok=True)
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
            return np.full(400, .1), 100
        monkeypatch.setattr(b, "speak", speak)
        start = int(AT.timestamp())
        b.produce(presenter, start, start, start + 1800, 3,
                  lambda *args: ([show, concert, weather], []), lambda: start)
        row = service.db.conn().execute("SELECT * FROM bulletins").fetchone()
        assert row["state"] == "ready"
        result = json.loads(row["detail"])
        assert result["seconds"] == round(len(audio[-1]) / 100, 1)
        return result

    result = make("")
    items = result["items"]
    assert [i["source"] for i in items] == ["NWS", "Fox Theatre", "UGA"]
    assert items[0]["text"] == weather.text
    assert items[1]["intro"] == "و حالا، از برنامه‌های فرهنگیِ جورجیا بشنوید."
    assert sum(bool(i.get("intro")) for i in items) == 1
    silent = np.flatnonzero(np.diff(np.r_[False, audio[-1] == 0, False]))
    assert list(silent[1::2] - silent[::2]) == [20, 80, 20, 20, 20]
    result = make("فرهنگیِ")
    assert not any(i.get("intro") for i in result["items"])
    assert result["notices"] and len(audio[-1]) < len(audio[0])
    result = make("نمایش")
    assert result["items"][-1]["key"] == "music" and result["items"][-1]["intro"]
    s.update({"radio_news_events": 0})
    result = make("")
    assert not any(i.get("intro") for i in result["items"])
    assert not b.available(service, int(AT.timestamp()) + 1800)
    s.update({"radio_news_brief": "always"})
    assert not b.available(service, int(AT.timestamp()))


def test_short_forecast_and_one_credit_with_live_alerts(service):
    s = service.settings
    weather = g.Story("sky", "NWS", g.NWS, "به گزارشِ هواشناسی، متن کامل.",
                      brief="به گزارشِ هواشناسی، پیش‌بینی کوتاه.")
    alert = g.Story("alert", "NWS alerts", g.NWS, "به گزارشِ هواشناسی، هشدار سیل.",
                    alerts=("flood",))
    assert list(b.sections([], [weather], s)) == [("weather", weather)]
    warnings, forecast = b.sections([alert], [weather], s)
    assert warnings[1] == alert
    assert b.credited(forecast[1], [alert.text]).text == "پیش‌بینی کوتاه."
    s.update({"radio_news_brief": "never"})
    assert list(b.sections([alert], [weather], s))[-1][1].text == weather.text
    s.update({"radio_news_brief": "always"})
    assert list(b.sections([], [weather], s))[0][1].text == weather.brief
    short = "فردا بیشینهٔ دمای آتلانتا، چهل و پنج درجهٔ فارنهایت است. هشت درجه کمتر از امروز."
    wrong = short.replace("کمتر", "بیشتر")
    assert news_quality.compare(short, wrong, ["a"], ["a"], s)["reason"] == "number"


def test_transition_must_fit_as_complete_units(service, monkeypatch):
    s = service.settings
    s.update({"radio_news": True, "radio_news_target": 30, "radio_news_ceiling": 30})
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

    data = make(6, [sky, concert])
    assert [x["key"] for x in data["items"]] == ["sky"]
    assert b.CULTURE not in copies[-1]
    make(4, [sky, concert, football])
    assert b.SPORTS in copies[-1] and b.CULTURE not in copies[-1]  # only one block fits
    make(3, [sky, concert, football])
    assert copies[-1].index(b.SPORTS) < copies[-1].index(b.CULTURE)
    make(4, [sky, football])
    assert b.SPORTS in copies[-1] and b.EVENTS not in copies[-1]
