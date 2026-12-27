"""Ravi's on-air text and pitch checks."""

import numpy as np
import pytest

from karaoke import news_quality as quality
from karaoke import radio, ravi


def test_linked_hours_and_weather_are_unambiguous():
    alert = "در شمال جورجیا هشدار سیل صادر شده. از جاده‌های آب‌گرفته عبور نکنید."
    assert ravi.reading(alert) == (
        "در شمال جورجیا هشدارِ سیل صادر شده، از جاده‌های آب‌گرفته عبور نکنید.")
    forecast = "امروز بیشینهٔ دمای آتلانتا، چهل و پنج درجهٔ فارنهایت است. نه درجه کمتر از دیروز."
    spoken = ravi.reading(forecast)
    assert spoken == ("امروز بیشینه‌ی دمای آتلانتا چهل و پنج درجه‌ی فارنهایت است، "
                      "نُهْ درجه کمتر از دیروز.")
    assert ravi.reading(spoken) == spoken
    assert quality.forecast_words(forecast) == quality.forecast_words(spoken)
    assert ravi.reading("کمینهٔ دما منفی نه درجه است.") == "کمینه‌ی دما منفی نُهْ درجه است."
    negative = "نه، نه تنها در شهر، بلکه در روستا."
    assert ravi.reading(negative) == negative


@pytest.mark.parametrize("text,reading", [
    ("ساعت دوِ بعدازظهر", "ساعتِ دو بَعد از ظهر"),
    ("ساعت دو بعد از ظهر", "ساعتِ دو بَعد از ظهر"),
    ("ساعت دو و نیمِ بعدازظهر", "ساعتِ دو و نیمِ بعد از ظهر"),
    ("ساعت نه و ربعِ شب", "ساعتِ نُه و ربعِ شب"),
    ("ساعت پنجِ صبحِ یکشنبه", "ساعتِ پنجِ صبحِ یکشنبه"),
    ("ساعت نهِ شب", "ساعتِ نُهِ شب"),
    ("ساعت یازدهِ صبح", "ساعتِ یازدهِ صبح"),
])
def test_edition_and_daypart(text, reading):
    assert ravi.reading(text) == reading
    assert ravi.reading(reading) == reading
    assert quality.time_words(text) == quality.time_words(reading)
    assert all("ساعتِ " in t and "ساعت،" not in t and "دوِ " not in t
               for t in quality.variants(text, ravi_voice=True))


def test_ravi_clock_clips_change_with_the_actual_words(service):
    s = service.settings
    original = radio.general("fa", s)
    s.update({"radio_voice_fa": "pokka-ravi"})
    station = radio.general("fa", s)
    assert "ساعتِ دو" in station["time"]["2:00"]
    assert "ساعتِ نُه" in station["time"]["9:00"]
    assert "نُهْ درجه" in station["temp"]["-9"]
    assert "پنجاه و نُهْ درجه" in station["fahrenheit"]["59"]
    assert original["time"]["2:00"] == "ساعت دو است."
    assert "نُه" not in original["temp"]["-9"]


def test_pitch_detects_late_switch_without_rejecting_brief_emphasis(service):
    s = service.settings
    hz = 24000
    x = np.arange(hz) / hz
    low, high = (np.sin(2 * np.pi * f * x) for f in (115, 220))
    assert ravi.sustained_pitch(np.r_[low, low, low, high], hz, s) > 200
    assert ravi.sustained_pitch(np.r_[low, high[:hz // 10], low], hz, s) < 130
    assert ravi.sustained_pitch(np.zeros_like(low), hz, s) == 0
    assert ravi.sustained_pitch(high[:20], hz, s) == 0


def test_pitched_up_take_is_withheld_even_with_perfect_transcript(service, monkeypatch):
    from karaoke import bulletins
    s = service.settings
    s.update({"radio_voice_fa": "pokka-ravi", "radio_news_review": True})
    presenter = radio.Presenter(service)
    presenter.revision = lambda _: ("a" * 64, "test")
    calls = []

    def speak(_, text):
        calls.append(text)
        hz = 24000
        x = np.arange(hz) / hz
        f = 220 if len(calls) == 1 else 115
        return np.sin(2 * np.pi * f * x) * .1, hz

    monkeypatch.setattr(bulletins, "speak", speak)
    monkeypatch.setattr(quality, "inspect_audio", lambda *a: {"score": 100, "reason": ""})
    monkeypatch.setattr(radio, "save", lambda *a: None)
    details = {}
    r = quality.Reviewer(presenter, details)
    text = "امروز، ساعت دو بعدازظهر."
    take, hz = r.take(text)
    assert details["review"][0]["reason"] == "pitch"
    assert len(calls) == 2 and calls[0] != calls[1]
    assert ravi.sustained_pitch(take, hz, s) < 130
    assert len(details["checks"]) == 1
    before = quality.policy(s)
    s.update({"radio_ravi_pitch_hz": 165})
    assert quality.policy(s) != before


def test_marked_nine_matches_numeric_transcript_but_not_a_wrong_number(service):
    s = service.settings
    phrase = "پنجاه و نُهْ درجه‌ی فارنهایت است."
    for digits in ("۵۹", "59"):
        heard = digits + " درجه فارِنهایت است."
        assert not quality.compare(phrase, heard, ["same"], ["same"], s)["reason"]
    assert quality.compare(phrase, "۵۸ درجه فارِنهایت است.", ["a"], ["a"], s)["reason"] == "number"
    assert quality.vowel_conflict("نُهْ درجه", "نَه درجه", ["noh", "a"], ["nah", "a"])
