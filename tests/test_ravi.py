"""Ravi's on-air text and pitch checks."""

import numpy as np
import pytest

from karaoke import news_quality as quality
from karaoke import radio, ravi


def test_linked_hours_and_weather_are_unambiguous():
    alert = "در شمال جورجیا هشدار سیل صادر شده. از جاده‌های آب‌گرفته عبور نکنید."
    assert ravi.reading(alert) == (
        "در شمال جورجیا هشدارِ سیل صادر شده. از جاده‌های آب‌گرفته عبور نکنید!")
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


@pytest.mark.parametrize("ending", ["صادر شده.", "برقرار است."])
def test_advice_always_follows_a_full_stop(ending):
    text = f"در جنوب جورجیا هشدار سیل {ending} از جاده‌های آب‌گرفته عبور نکنید."
    for script in quality.variants(text, ravi_voice=True):
        head, advice = ravi.warning_parts(script)
        assert head.endswith(ending)
        assert quality.plain(advice) == "از جادههای آبگرفته عبور نکنید"
        assert ravi.reading(script) == script
    assert not ravi.warning_parts(f"هشدار سیل {ending}")
    assert not ravi.warning_parts("هشدار سیل صادر شده، از جاده‌ها عبور نکنید.")
    assert not ravi.warning_parts("مجوز صادر شده. برنامه فردا برگزار می‌شود.")


def test_warning_render_uses_two_complete_takes_and_respects_cached_pause(service, monkeypatch):
    from karaoke import bulletins
    from karaoke.radio_checks import digest

    s = service.settings
    s.update({"radio_voice_fa": "pokka-ravi", "radio_news_review": True})
    text = "هشدار سیل صادر شده. از جاده‌های آب‌گرفته عبور نکنید."
    calls = []
    rate = 24000
    one = np.ones(rate // 5, np.float32) * .125

    def render(_, script):
        calls.append(script)
        return (one if script.endswith("شده.") else -one), rate

    monkeypatch.setattr(bulletins, "_speak_line", render)
    monkeypatch.setattr(quality, "inspect_audio", lambda *args: {"reason": "", "score": 100})
    presenter = radio.Presenter(service)
    presenter.revision = lambda _: ("a" * 64, "test")
    detail = {}
    reviewer = quality.Reviewer(presenter, detail)
    old_key = digest([text, reviewer.context, reviewer.revision])
    sound, hz = reviewer.take(text)
    assert hz == rate
    assert calls == ["هشدارِ سیل صادر شده.", "از جاده‌های آب‌گرفته عبور نکنید!"]
    assert detail["checks"][0]["key"] != old_key
    assert np.array_equal(sound[:len(one)], one) and np.array_equal(sound[-len(one):], -one)
    pause = sound[len(one):-len(one)]
    assert len(pause) == round(hz * s["radio_news_advice_pause"]) and not pause.any()
    assert np.allclose(reviewer.take(text)[0], sound, atol=1e-6) and len(calls) == 2
    old_calendar = bulletins.calendar_rules(s)
    s.update({"radio_news_advice_pause": .5})
    assert old_calendar != bulletins.calendar_rules(s)
    updated = quality.Reviewer(presenter, {}).take(text)
    assert len(updated[0]) == 2 * len(one) + hz // 2 and len(calls) == 4
    s.update({"radio_voice_fa": "mana-dariush"})
    bulletins.speak(presenter, text)
    assert calls[4:] == [text]


def test_reject_mixed_sample_rates_at_the_stop(service, monkeypatch):
    from karaoke import bulletins

    service.settings.update({"radio_voice_fa": "pokka-ravi"})
    rates = iter((24000, 16000))
    monkeypatch.setattr(bulletins, "_speak_line", lambda *_: (np.ones(8), next(rates)))
    with pytest.raises(radio.VoiceError):
        bulletins.speak(radio.Presenter(service), "هشدار سیل صادر شده. از رودخانه دور بمانید.")


def test_ravi_context_prepares_the_radio_prompt_and_invalidates_only_persian(service, monkeypatch):
    import io
    import json
    import subprocess

    s = service.settings
    s.update({"radio_voice_fa": "pokka-ravi"})
    fa = radio.Line("fa", "از خانه تا صبح", "معین")
    en = radio.Line("en", "Good morning")
    before = [radio.clip_name(line, s, "rev") for line in (fa, en)]
    policy = quality.policy(s)
    s.update({"radio_ravi_context": True})
    assert radio.clip_name(fa, s, "rev") != before[0]
    assert radio.clip_name(en, s, "rev") == before[1]
    assert quality.policy(s) != policy
    marker = "a" * 64
    sent = []

    def cli(cmd, **opts):
        assert cmd[1:] == ["persian-phones", "--ravi"]
        assert opts["input"] == fa.text + "\n" and opts["check"]
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(
            {"written": "از خانه تا صُبح", "revision": marker}))

    def request(req, timeout):
        if isinstance(req, str):
            assert req.endswith("/v1/persian/revision")
            return io.BytesIO(json.dumps({"revision": "a" * 64, "model": "test"}).encode())
        sent.append(json.loads(req.data))
        return io.BytesIO(b"audio")

    monkeypatch.setattr(subprocess, "run", cli)
    monkeypatch.setattr(radio.urllib.request, "urlopen", request)
    radio.speak(fa, s)
    radio.speak(en, s)
    assert sent[0]["text"] == "از خانه تا صُبح"
    assert sent[0]["persianArtist"] == fa.artist and sent[0]["persianProfile"] == "radio"
    assert sent[1]["text"] == en.text
    marker = "b" * 64
    with pytest.raises(radio.VoiceError, match="Smart Voices"):
        radio.speak(fa, s)
    assert len(sent) == 2


def test_news_dictate_uses_word_times_and_rejects_the_wrong_recognizer(service, monkeypatch):
    import json
    import subprocess
    from pathlib import Path

    model = "avaznevis"

    def transcribe(cmd, **opts):
        assert cmd[1:] == ["transcribe", "--avaznevis", "--format", "json", "test.wav"]
        assert opts["check"] and opts["timeout"] == service.settings["radio_voice_timeout"]
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({
            "engine": model, "text": "صبحِ یکشنبه", "segments": [
                {"words": [{"start": 0, "end": 0.7}, {"start": 1.9, "end": 2.6}]}]}))

    monkeypatch.setattr(subprocess, "run", transcribe)
    listener = quality.Listener(service)
    got = listener.read(Path("test.wav"))
    assert got["text"] == "صبحِ یکشنبه" and got["gap_ms"] == 1200
    model = "unknown"
    with pytest.raises(radio.VoiceError, match="Dictate"):
        listener.read(Path("test.wav"))


def test_ravi_preserves_broadcast_phrasing_and_clear_short_cues():
    assert ravi.radio_prompt("عصر شما بخیر") == "عَصرِ شما بخیر"
    assert ravi.radio_prompt("روزبه‌ی نعمت‌اللهی") == "روزبهِ نعمت‌اللهی"
    assert ravi.radio_prompt("امیدوارم، امشب خوش بگذره.") == "امیدوارم امشب خوش بگذره."
    assert ravi.radio_prompt("چیزی نمونده به یک و ربع.") == "چیزی نمونده به ساعتِ یک و ربع."
    assert ravi.radio_prompt("هوا ابری است.") == "الان هوا ابری است."
    marked = "به گزارشِ هواشناسی، از ساعتِ پنجِ صبحِ یکشنبه."
    assert ravi.radio_prompt(marked) == marked


def test_station_recovers_sentence_limit_without_repeating_words(service, caplog):
    import io

    import soundfile as sf

    s = service.settings
    s.update({"radio_voice_fa": "pokka-ravi", "radio_ravi_context": True})
    spoken = []

    def voice(line, settings):
        spoken.append(line.text)
        if line.text in ("سلام. خوش آمدید.", "سلام."):
            raise radio.SynthesisFailed("sentence limit")
        audio = io.BytesIO()
        sf.write(audio, np.full(400, 0.2), 16000, format="WAV")
        return audio.getvalue()

    speaker = radio.Presenter(service, voice=voice)
    data = speaker._record(radio.Line("fa", "سلام. خوش آمدید."), "test.mp3")
    wave, hz = sf.read(io.BytesIO(data))
    assert spoken == ["سلام. خوش آمدید.", "سلام.", "سلام!", "خوش آمدید."]
    assert len(wave) == 800 + round(s["radio_news_pause"] * hz)
    assert np.all(wave[400:-400] == 0)
    assert "test.mp3" in speaker._retakes
    assert any(getattr(r, "fallback", False) for r in caplog.records)
    with pytest.raises(radio.SynthesisFailed):
        speaker._record(radio.Line("en", "سلام."), "other.mp3")
