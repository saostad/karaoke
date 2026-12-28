"""Persian presenter regression checks run before anything new goes on air."""

import io

import numpy as np
import pytest
import soundfile as sf

from karaoke import radio


def test_morning_wish_matches_the_spoken_persian(service):
    hello = radio.general("fa", service.settings)["hello"]
    for part in ("morning", "noon", "night"):
        assert hello[part].replace("ِ", "").endswith("روز خوبی داشته باشید.")


def tone(hz):
    data = io.BytesIO()
    sf.write(data, np.sin(2 * np.pi * hz * np.arange(12000) / 24000), 24000, format="WAV")
    return data.getvalue()


@pytest.fixture
def studio(service, monkeypatch):
    service.settings.update({"radio_language": "Persian", "radio_check_readings": True,
                             "radio_station_music": False, "radio_opening": True,
                             "radio_dialogue_every": 0})
    welcome = {"morning": "صبح بخیر."}
    monkeypatch.setattr(radio, "general", lambda *_: {"hello": welcome})
    presenter = radio.Presenter(service, lambda *_: tone(200))
    presenter.revision = lambda _: ("a" * 64, "first")
    return presenter, welcome


def test_missing_then_changed_audio_never_replaces_previous_broadcast(studio, monkeypatch, caplog):
    from karaoke import bulletins, listeners, radio_checks

    presenter, welcome = studio
    svc = presenter.svc
    ran = []
    monkeypatch.setattr(bulletins, "tick", lambda _: ran.append("news"))
    monkeypatch.setattr(listeners, "prepare", lambda _: ran.append("listeners"))
    assert presenter.tick() == 0
    assert presenter.status["state"] == "error"
    assert not ran and not radio.made(svc)

    review = radio_checks.rehearse(svc.settings, presenter.voice)
    radio_checks.approve(svc.radio_dir, review, review.digest)
    assert presenter.tick() > 0
    before = radio.manifest(svc)
    assert before["langs"]["fa"]["openings"]["morning"]
    assert ran == ["news", "listeners"]
    ran.clear()
    presenter.revision = lambda _: ("b" * 64, "next")
    presenter.voice = lambda line, _: tone(300 if line.text == welcome["morning"] else 200)
    assert presenter.tick() == 0
    assert not ran
    assert "morning" in presenter.status["error"]
    assert any(getattr(r, "fallback", False) for r in caplog.records)
    assert radio.active_revision(svc) == "a" * 64
    assert radio.manifest(svc) == before
    with pytest.raises(radio.VoiceError):
        radio_checks.approve(svc.radio_dir, radio_checks.rehearse(svc.settings, presenter.voice),
                             review.digest)
    assert presenter.tick() == 0
    presenter.voice = lambda *_: tone(200)
    assert presenter.tick() > 0
    assert radio.active_revision(svc) == "b" * 64
    assert presenter.status["state"] == "ready"


def test_script_change_with_same_audio_and_revision_still_needs_review(studio):
    from karaoke import radio_checks

    presenter, welcome = studio
    svc = presenter.svc
    review = radio_checks.rehearse(svc.settings, presenter.voice)
    radio_checks.approve(svc.radio_dir, review, review.digest)
    assert presenter.tick() > 0
    old = radio.manifest(svc)
    welcome["morning"] = "روزی خوب داشته باشید."
    assert presenter.tick() == 0
    assert "morning" in presenter.status["error"]
    assert radio.manifest(svc) == old
    assert radio.active_revision(svc) == "a" * 64


def test_the_verified_performance_itself_goes_on_air(studio):
    from karaoke import radio_checks

    presenter, welcome = studio
    svc = presenter.svc
    review = radio_checks.rehearse(svc.settings, presenter.voice)
    radio_checks.approve(svc.radio_dir, review, review.digest)
    calls = []

    def synth(line, _):
        if line.text == welcome["morning"]:
            calls.append(line.text)
            if len(calls) > 1:
                return tone(300)
        return tone(200)

    presenter.voice = synth
    assert presenter.tick() > 0
    assert presenter.tick() == 0
    assert calls == [welcome["morning"]]
    name = radio.manifest(svc)["langs"]["fa"]["hello"]["morning"]
    x, rate = sf.read(svc.radio_dir / name)
    assert np.argmax(abs(np.fft.rfft(x))) * rate / len(x) == pytest.approx(200, abs=2)


def test_private_previews_wait_for_the_exact_approval_and_resume(studio):
    from karaoke import radio_checks

    presenter, _ = studio
    svc = presenter.svc
    initial = radio_checks.rehearse(svc.settings, presenter.voice)
    radio_checks.approve(svc.radio_dir, initial, initial.digest)
    assert presenter.tick() > 0
    live = radio.manifest(svc)
    svc.settings.update({"radio_check_phrases": "امیدواریم روز خوبی داشته باشید."})
    requested = []

    def voice(line, _):
        requested.append(line.text)
        return tone(200)

    presenter.voice = voice
    assert presenter.tick() == 0
    assert "extra-1" in presenter.status["error"]
    n = len(requested)
    assert presenter.tick() == 0 and len(requested) == n
    new = radio_checks.rehearse(svc.settings, presenter.voice)
    private = svc.radio_dir / "checks" / new.digest / "extra-1.mp3"
    assert sf.info(private).duration > 0
    assert private.name not in radio.made(svc)
    assert live == radio.manifest(svc)
    radio_checks.approve(svc.radio_dir, new, new.digest)
    assert presenter.tick() == 0
    assert presenter.status["state"] == "ready"
    assert presenter.status["checked_readings"] == len(new.readings)


def test_silent_reference_or_broken_file_blocks_speech(studio):
    from karaoke import radio_checks

    presenter, _ = studio
    svc = presenter.svc
    initial = radio_checks.rehearse(svc.settings, presenter.voice)
    radio_checks.approve(svc.radio_dir, initial, initial.digest)
    presenter.voice = lambda *_: tone(0)
    assert presenter.tick() == 0
    assert "morning" in presenter.status["error"]
    (svc.radio_dir / "checks" / "approved.json").write_text("{", encoding="utf-8")
    assert presenter.tick() == 0
    assert "Review" in presenter.status["error"]
    assert not radio.made(svc)


def test_ravi_uses_its_rehearsed_station_scripts_and_artist_readings(service):
    from karaoke import radio_checks

    s = service.settings
    s.update({"radio_language": "Persian", "radio_name_fa": "رادیو فردا",
              "radio_voice_fa": "mana-dariush"})
    original = radio_checks.cases(s)
    english = radio.general("en", s)
    s.update({"radio_voice_fa": "pokka-ravi"})
    revised = radio_checks.cases(s)
    assert revised["station-5"].text == "با موسیقی در رادیو فردا همراه ما باشید."
    assert revised["station-2"].text == "اینجا رادیو فردا، با موسیقی در تمام ساعت‌های شب و روز."
    assert "گوش می‌دهید و از خاطره" in revised["opening"].text
    assert "رادیو فردا" in revised["morning"].text
    assert "اِبّی" in revised["ebi"].text and revised["ebi"].artist == "ابی"
    assert "قُمیشی" in revised["siavash"].text and revised["siavash"].artist == "سیاوش قمیشی"
    assert revised["moein"].text == "حالا، ترانه‌ی رویا را با صدایِ مُعِین می‌شنویم."
    assert revised["moein"].artist == "معین" and "moein" not in original
    assert radio.general("en", s) == english
    assert revised["georgia"] == original["georgia"]
    song = {"artist": "ابی", "title": "ابی و من", "id": "5"}
    lines = radio.song_lines(song, "fa", s, {})
    assert all("ابی و من" in line.text and "اِبّی" in line.text for line in lines.values())
    s.update({"radio_voice_fa": "mana-dariush"})
    assert radio_checks.cases(s) == original
