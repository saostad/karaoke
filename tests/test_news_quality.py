import json
from datetime import datetime

import numpy as np
import pytest

from karaoke import bulletins, georgia, news_quality, radio

STORY = "چهارشنبه، ساعت دو بعدازظهر، پارک ایالتی سوئیت واتر کریک میزبان برنامهٔ ساخت شمع است."


@pytest.mark.parametrize("wrong", ["ساعت سه", "ساعت دو و نیم", "ساعت دو شب", "ساعت"])
def test_news_time_cannot_hide_in_a_good_match(service, wrong):
    heard = STORY.replace("ساعت دو بعدازظهر", wrong)
    assert news_quality.compare(STORY, heard, ["a"], ["a"], service.settings)["reason"] == "time"


def test_spelling_and_digits_do_not_hide_a_missing_place_or_repetition(service):
    def reason(heard):
        return news_quality.compare(STORY, heard, ["a"], ["a"], service.settings)["reason"]

    assert not reason(STORY.replace("دو بعدازظهر", "۲ بعد از ظهر"))
    assert reason(STORY.replace("چهارشنبه", "پنجشنبه")) == "time"
    assert reason(STORY.replace("سوئیت واتر کریک", "فورت یارگو")) == "name"
    assert reason(STORY.replace("میزبان", "میزبان میزبان")) == "repeated"
    assert news_quality.compare(
        "بزن بریم", "بزن بریم", ["bezan", "berim"], ["bezan", "barim"], service.settings
    )["reason"]


def test_good_dry_take_reused_across_editions_but_not_after_revision_or_corruption(
    service, monkeypatch
):
    s = service.settings
    s.update({"radio_news_review": True})
    attempts = []
    p = radio.Presenter(service)
    p.revision = lambda _: ("a" * 64, "test")

    def speak(_, text):
        attempts.append(text)
        return np.sin(np.arange(24000) / 12) * 0.1, 24000

    monkeypatch.setattr(bulletins, "speak", speak)
    monkeypatch.setattr(
        news_quality,
        "inspect_audio",
        lambda *args: {"reason": "", "score": 100, "heard": STORY, "phones": ["ok"]},
    )
    first = news_quality.Reviewer(p, {})
    sound, _ = first.take(STORY)
    second = news_quality.Reviewer(p, {})
    cached, _ = second.take(STORY)
    assert np.allclose(sound, cached, atol=1e-6) and len(attempts) == 1
    path = next((service.radio_dir / "checks" / "news").glob("*.flac"))
    path.write_bytes(b"bad")
    with pytest.raises(radio.VoiceError):
        news_quality.Reviewer(p, {}).take(STORY)
    p.revision = lambda _: ("b" * 64, "test")
    news_quality.Reviewer(p, {}).take(STORY)
    assert len(attempts) == 2


def test_suspect_stories_are_retried_then_replaced_without_waiting_for_approval(
    service, monkeypatch
):
    s = service.settings
    s.update({"radio_news": True, "radio_news_review": True, "radio_news_attempts": 2})
    svc = service
    p = radio.Presenter(svc)
    p.revision = lambda _: ("a" * 64, "test")
    start = int(datetime(2026, 12, 23, 10, tzinfo=georgia.ATL).timestamp())
    called = []

    def check(text, *args):
        called.append(text)
        return {"reason": "time" if "شمع" in text else "", "score": 90, "heard": text}

    monkeypatch.setattr(news_quality, "inspect_audio", check)
    monkeypatch.setattr(bulletins, "speak", lambda *a: (np.sin(np.arange(96000) / 12) * 0.1, 24000))
    monkeypatch.setattr(radio, "save", lambda sound, hz, path, **kw: path.write_bytes(b"mp3"))
    choices = [
        georgia.Story("1", "a", georgia.PARKS, STORY),
        georgia.Story("2", "b", georgia.UGA, "موزه باز است."),
    ]
    bulletins.tick(p, collect=lambda *_: (choices, []), clock=lambda: start)
    row = svc.db.conn().execute("SELECT * FROM bulletins WHERE start=?", (start,)).fetchone()
    detail = json.loads(row["detail"])
    assert row["state"] == "ready" and [r["key"] for r in detail["items"]] == ["2"]
    assert len(set(t for t in called if "شمع" in t)) == 2
    assert any(issue["reason"] == "time" for issue in detail["review"])
    assert len(bulletins.available(svc, start)) == 1
    assert svc.radio_mark  # Web publication can start while other clips are regenerating.
    assert all("شمع" not in x["text"] for x in detail["items"])


def test_alternate_readings_preserve_edition_and_event_time():
    text = "سلام. از رادیو دورنا، اخبار ساعت ده به وقت آتلانتا رو می‌شنوید."
    trials = news_quality.variants(text)
    assert len(trials) == 3 and "ساعتِ دَه به وقتِ آتلانتا" in trials[1]
    for original in (text, STORY.replace("دو", "نه و ربع"), STORY.replace("دو", "نه و نیم")):
        trials = news_quality.variants(original)
        assert len(trials) == 3
        for script in trials:
            assert news_quality.time_words(original) == news_quality.time_words(script)
    assert "پانزده دقیقه" in news_quality.variants(STORY.replace("دو", "نه و ربع"))[-1]


def test_wrong_minutes_rejected_even_with_close_transcript(service):
    wrong = STORY.replace("دو", "دو و ده")
    assert news_quality.compare(STORY, wrong, ["a"], ["a"], service.settings)["reason"] == "time"


def test_failed_intro_and_local_checker_error_never_publish(service, monkeypatch):
    service.settings.update({"radio_news": True, "radio_news_review": True})
    p = radio.Presenter(service)
    p.revision = lambda _: ("a" * 64, "test")
    now = int(datetime(2026, 12, 23, 10, tzinfo=georgia.ATL).timestamp())

    def collect(*args):
        return [georgia.Story("1", "a", georgia.PARKS, STORY)], []

    def refused(*args):
        raise radio.Refused("test")

    monkeypatch.setattr(bulletins, "speak", refused)
    bulletins.tick(p, collect=collect, clock=lambda: now)
    row = service.db.conn().execute("SELECT * FROM bulletins").fetchone()
    assert row["state"] == "unverified" and not bulletins.available(service, now)
    assert json.loads(row["detail"])["review"][0]["reason"] == "unreadable"

    def unavailable(*args):
        raise radio.VoiceError("internal")

    p.revision = unavailable
    now += service.settings["radio_news_retry"] * 60
    bulletins.tick(p, collect=collect, clock=lambda: now)
    row = service.db.conn().execute("SELECT * FROM bulletins").fetchone()
    assert row["state"] == "error" and not bulletins.available(service, now)
    issue = json.loads(row["detail"])["issue"]
    assert "Smart Voices" in issue and "internal" not in issue


def test_policy_or_revision_changed_during_recording(service):
    service.settings.update({"radio_news_review": True})
    p = radio.Presenter(service)
    p.revision = lambda _: ("a" * 64, "test")
    info = {}
    checker = news_quality.Reviewer(p, info)
    assert not news_quality.usable({"detail": "{}"}, service.settings)
    checker.finish()
    row = {"detail": json.dumps(info)}
    assert news_quality.usable(row, service.settings)
    p.revision = lambda _: ("b" * 64, "test")
    with pytest.raises(radio.VoiceError):
        checker.finish()
    service.settings.update({"radio_news_match": 99})
    assert not news_quality.usable(row, service.settings)


def test_rejected_file_and_transcript_are_private(service, monkeypatch):
    from fastapi.testclient import TestClient

    from karaoke import server

    service.settings.update({"radio_news": True, "radio_news_review": True})
    app = server.create_app(service, start_pipeline=False)
    guest = TestClient(app, base_url="http://localhost", client=("192.168.1.3", 98))
    owner = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 98))
    folder = service.radio_dir / "checks" / "news"
    folder.mkdir(parents=True)
    name = "a" * 64 + ".mp3"
    (folder / name).write_bytes(b"test-mp3")
    route = "/api/radio/quality/"
    assert guest.get(route + name).status_code == 403
    assert owner.get(route + name).content == b"test-mp3"
    assert owner.get(route + "unused.mp3").status_code == 404
    start, end, _ = next(bulletins.schedule(service.settings, int(bulletins.time.time())))
    data = {"review": [{"preview": name, "heard": "private", "reason": "name"}]}
    service.db.write(
        "INSERT INTO bulletins VALUES(?,?,?,?,?,?)",
        (start, end, "unverified", start, None, json.dumps(data)),
    )
    assert "private" not in guest.get("/api/radio/presenter").text
    assert owner.get("/api/radio/presenter").json()["news"]["review"][0]["heard"] == "private"


def test_local_inspection_handles_long_gaps_and_mismatched_revision(service, monkeypatch):
    import subprocess
    from pathlib import Path

    from karaoke import media

    monkeypatch.setattr(media, "ffmpeg_exe", lambda: "/test/ffmpeg")
    p = radio.Presenter(service)
    s = service.settings
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    calls = []

    listener = news_quality.Listener(service)

    def read(wav):
        assert wav.read_bytes().startswith(b"RIFF")
        return {"text": STORY, "gap_ms": s["radio_news_gap_ms"] + 1, "incomplete": False}

    monkeypatch.setattr(listener, "read", read)

    def fake(cmd, **kwargs):
        calls.append(cmd)
        assert kwargs["check"] and kwargs["timeout"] == s["radio_voice_timeout"]
        assert cmd[1] == "persian-phones"
        assert "--radio" in cmd and kwargs["input"] == f"{STORY}\n{STORY}\n"
        out = (json.dumps({"revision": "a", "phones": ["j"]}) + "\n") * 2
        return subprocess.CompletedProcess(cmd, 0, stdout=out)

    monkeypatch.setattr(subprocess, "run", fake)
    audio = np.ones(1600) * 0.1
    assert news_quality.inspect_audio(STORY, audio, 16000, p, "a", listener)["reason"] == "pause"
    with pytest.raises(radio.VoiceError, match="changed"):
        news_quality.inspect_audio(STORY, audio, 16000, p, "b", listener)
    assert len(calls) == 2


def test_weather_unit_cannot_hide_in_a_good_match(service):
    text = ("به گزارش هواشناسی، کمینهٔ دمای امشب در آتلانتا حدود "
            "چهل و یک درجهٔ فارنهایت است. احتمال بارش هم نود و چهار درصد است.")

    def reason(unit):
        heard = text.replace("چهل و یک", "41").replace("فارنهایت", unit)
        return news_quality.compare(text, heard, ["same"], ["same"], service.settings)["reason"]

    for unit in ("فار نهایت", "فارنهایَت", "فارِ نَهایت", "فارنهایی تس", "فارنَهایت"):
        assert reason(unit) == "vowel"
    for unit in ("فارنهایت", "فارِنهایت", "فارِنْهایْت", "فارنهايت"):
        assert not reason(unit)
    trials = news_quality.variants(text)
    assert len(trials) == 3
    for script in trials:
        assert "چهل و یک درجهٔ فارِنْهایْت" in script or script == text
        assert "احتمال بارش هم نود و چهار درصد است." in script
        heard = script.replace("فارِنْهایْت", "فارِنهایت")
        assert not news_quality.vowel_conflict(script, heard, [], [])


@pytest.mark.parametrize("when, expected", [
    ("05:00", "ساعت پنجِ صبحِ یکشنبه"),
    ("05:15", "ساعت پنج و ربعِ صبحِ یکشنبه"),
    ("05:30", "ساعت پنج و نیمِ صبحِ یکشنبه"),
    ("05:45", "ساعت پنج و چهل و پنج دقیقهٔ صبحِ یکشنبه"),
    ("15:00", "ساعت سهٔ بعدازظهرِ یکشنبه"),
    ("20:00", "ساعت هشتِ شبِ یکشنبه"),
    ("00:00", "نیمه‌شبِ شنبه"),
])
def test_time_and_weekday_stay_connected_on_every_reading(when, expected):
    from karaoke import weather_alerts
    at = datetime.fromisoformat(f"2026-12-27T{when}:00-05:00")
    clock = weather_alerts.clock(at, at.replace(day=25))
    assert clock == expected
    for sentence in news_quality.variants(f"از {clock}، در شمال جورجیا مراقب برف باشید."):
        assert news_quality.time_words(sentence) == news_quality.time_words(clock)
        phrase = sentence.split(" در شمال")[0].rstrip("،")
        assert "،" not in phrase and "ِ " in phrase


def test_news_variants_keep_the_ezafe_on_weather_and_culture():
    from karaoke import weather_alerts
    assert weather_alerts.SAYS == "به گزارشِ هواشناسی، "
    for text, phrase in [
        (weather_alerts.SAYS + "امروز هوا سرد است.", "به گزارشِ هواشناسی"),
        (bulletins.CULTURE, "برنامه‌های فرهنگیِ جورجیا"),
    ]:
        assert all(phrase in v for v in news_quality.variants(text))


def test_shadda_keeps_singer_credit_whole_and_preserves_vowel_checks():
    phrase = "از اِبّی"
    phones = ["az", "ebi"]
    assert not news_quality.vowel_conflict(phrase, "از ابی", phones, phones)
    assert not news_quality.vowel_conflict("از اِبی", phrase, phones, phones)
    assert news_quality.vowel_conflict(phrase, "از اَبی", phones, ["az", "abi"])
    assert news_quality.vowel_conflict(phrase, "از", phones, ["az"])


def test_ravi_failed_render_retries_only_reviewed_variants(service, monkeypatch, caplog):
    service.settings.update({"radio_voice_fa": "pokka-ravi", "radio_news_attempts": 2})
    presenter = radio.Presenter(service)
    presenter.revision = lambda _: ("a" * 64, "test")
    attempts = []

    def render(_, text):
        attempts.append(text)
        if len(attempts) == 1:
            raise radio.SynthesisFailed("Failed to render")
        return np.ones(50) * 0.1, 24000

    monkeypatch.setattr(bulletins, "speak", render)
    checked = []

    def inspect(text, *args):
        checked.append(text)
        return {"reason": "", "score": 100, "heard": text, "phones": ["ok"]}

    monkeypatch.setattr(news_quality, "inspect_audio", inspect)
    detail = {}
    reviewer = news_quality.Reviewer(presenter, detail)
    assert reviewer.take(STORY) is not None
    assert attempts == news_quality.variants(STORY, ravi_voice=True)[:2]
    assert checked == attempts[1:]
    assert detail["review"][0]["reason"] == "unreadable"
    assert any(getattr(row, "fallback", False) for row in caplog.records)

    def unreachable(*args):
        raise radio.VoiceError("Service unreachable")

    monkeypatch.setattr(bulletins, "speak", unreachable)
    with pytest.raises(radio.VoiceError, match="Service unreachable"):
        reviewer.take("خبر دیگری از آتلانتا.")


def test_dictate_partial_game_does_not_cancel_a_verified_bulletin(service, monkeypatch, caplog):
    import subprocess

    service.settings.update({"radio_news": True, "radio_news_review": True,
                             "radio_news_attempts": 2, "radio_news_sports": True})
    presenter = radio.Presenter(service)
    presenter.revision = lambda _: ("a" * 64, "test")
    start = int(datetime(2026, 12, 31, 14, tzinfo=georgia.ATL).timestamp())
    game = georgia.Story("bad", "EPL", "url", "دیروز بورنموث، بازی داشت.",
                         activity="فوتبال")
    other = georgia.Story("ok", "NBA", "url", "بازی دوم", activity="بسکتبال")
    sky = georgia.Story("sky", "NWS", georgia.NWS, "آسمان صاف است.")
    attempts, mixes = [], []
    inspect = news_quality.inspect_audio

    def check(text, *args):
        if "بورنموث" in text:
            return inspect(text, *args)
        return {"reason": "", "score": 100, "heard": text}

    def partial(cmd, **opts):
        assert cmd[1:3] == ["transcribe", "--avaznevis"] and opts["check"]
        attempts.append(cmd)
        raise subprocess.CalledProcessError(
            1, cmd, stderr="loading model\nerror: AvazNevis missed part of the recording. "
                           "Try a shorter phrase.\n",
        )

    monkeypatch.setattr(subprocess, "run", partial)
    monkeypatch.setattr(news_quality, "inspect_audio", check)
    monkeypatch.setattr(radio, "save", lambda sound, hz, path, **kw: path.write_bytes(b"mp3"))
    monkeypatch.setattr(bulletins, "save",
                        lambda p, parts, hz, text, **kw: mixes.append(text) or "x.mp3")
    monkeypatch.setattr(bulletins, "speak", lambda *a: (np.ones(16000) * 0.1, 4000))
    bulletins.produce(presenter, start, start, start + 1800, 2,
                      lambda *_: ([game, other, sky], []), lambda: start)
    row = service.db.conn().execute("SELECT * FROM bulletins").fetchone()
    detail = json.loads(row["detail"])
    assert row["state"] == "ready" and news_quality.usable(row, service.settings)
    assert len(attempts) == 2 and len(detail["review"]) == 2
    assert len(detail["notices"]) == 1 and "Dictate" in detail["notices"][0]
    assert any(getattr(r, "fallback", False) for r in caplog.records)
    assert sky.text in mixes[0] and other.text in mixes[0] and "بورنموث" not in mixes[0]
    folder = service.radio_dir / "checks" / "news"
    receipts = [json.loads(f.read_text("utf-8")) for f in folder.glob("*.json")]
    assert receipts and all("بورنموث" not in r["script"] for r in receipts)


def test_dictate_empty_audio_is_withheld_but_cli_failures_still_stop_review(service, monkeypatch):
    import subprocess
    from pathlib import Path

    listener = news_quality.Listener(service)
    empty = {"engine": "avaznevis", "segments": [], "text": ""}
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0, stdout=json.dumps(empty)))
    assert listener.read(Path("empty.wav"))["incomplete"]

    def fail(cmd, **opts):
        raise subprocess.CalledProcessError(1, cmd, stderr="error: model unavailable")

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(radio.VoiceError, match="Dictate"):
        listener.read(Path("test.wav"))
