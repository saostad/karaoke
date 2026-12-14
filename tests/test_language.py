"""Finding out which language a song is sung in, and what follows from it. The speech models
are replaced by fakes; how often the real ones are right is in the README."""

import sqlite3

import numpy as np
import pytest
from fastapi.testclient import TestClient

from karaoke import align, language, server, transcribe
from karaoke.db import DB
from karaoke.language import Detected, of_text
from karaoke.lyrics import Line, Lyrics, Word, from_plain_text
from karaoke.pipeline import Pipeline, StepError
from karaoke.service import ServiceError
from karaoke.websites import sites_for

SR = 16000


def singing(*parts: tuple[float, bool]) -> np.ndarray:
    """(seconds, whether someone sings) after each other."""
    rng = np.random.default_rng(0)
    return np.concatenate([0.3 * sung * rng.standard_normal(int(s * SR)) for s, sung in parts]
                          ).astype(np.float32)


@pytest.fixture
def song(service, tone_mp3):
    added = service.add_file(tone_mp3, enqueue=False)
    return service.db.song(added["id"])


@pytest.fixture
def run(service, song, monkeypatch):
    """Run the transcription step; returns its details and the options of the speech model."""
    asked = []

    def write_down(_audio, opts):
        asked.append(opts)
        return Lyrics([Line([Word("hey", 0.0, 1.0)])]), "m", transcribe.AsrStats(chunks=1)

    monkeypatch.setattr(transcribe, "transcribe", write_down)

    def step(heard: Detected | None = None):
        monkeypatch.setattr(language, "detect", lambda *_a: heard or pytest.fail("listened"))
        ctx = {"song": service.db.song(song["id"]), "dir": service.song_dir(song["id"]),
               "vocals16k": np.zeros(SR, dtype=np.float32)}
        return Pipeline(service)._step_transcribe(ctx), asked[-1] if asked else None

    return step


def heard(code, sure, really=None, name="", really_sure=None) -> Detected:
    return Detected(code, sure, really or code, name, really_sure or sure, really is None,
                    "listener", {code: sure})


# ---------- listening -------------------------------------------------------------------

def test_the_language_is_the_average_of_the_passages_by_their_length(monkeypatch):
    def ask(_audio, chunks, _model, _device):
        assert len(chunks) == 2
        # a short passage sounds like Welsh; the long one is English
        return (["cy", "en", "fa"], {"cy": "Welsh", "en": "English", "fa": "Persian"},
                np.array([[0.9, 0.1, 0.0], [0.1, 0.8, 0.1]]))

    monkeypatch.setattr(language, "_ask", ask)
    found = language.detect(singing((2, True), (4, False), (12, True)), "m", "cpu", 0.1, 1.0, 28)
    assert (found.code, found.heard, found.heard_name) == ("en", "en", "English")
    assert found.confidence == pytest.approx(0.69, abs=0.03)


def test_a_language_karaoke_does_not_know_is_still_named(monkeypatch):
    monkeypatch.setattr(language, "_ask", lambda *_a: (
        ["it", "en", "fa"], {"it": "Italian", "en": "English", "fa": "Persian"},
        np.array([[0.9, 0.08, 0.02]])))
    found = language.detect(singing((5, True)), "m", "cpu", 0.1, 1.0, 28)
    assert (found.code, found.heard_name, found.heard_confidence) == ("en", "Italian", 0.9)


def test_spanish_and_portuguese_are_told_apart_by_listening(monkeypatch):
    monkeypatch.setattr(language, "_ask", lambda *_a: (
        ["es", "pt", "en", "fa"], {"es": "Spanish", "pt": "Portuguese", "en": "English",
                                   "fa": "Persian"}, np.array([[0.3, 0.65, 0.04, 0.01]])))
    found = language.detect(singing((5, True)), "m", "cpu", 0.1, 1.0, 28)
    assert (found.code, found.certain) == ("pt", True)


@pytest.mark.parametrize("ur, en, fa, certain", [
    (0.2, 0.05, 0.3, True),  # sure of no language, but Persian is the best guess by far
    (0.4, 0.05, 0.3, False),  # rather Urdu
    (0.1, 0.25, 0.3, False),  # or English
])
def test_how_certain_it_is(monkeypatch, ur, en, fa, certain):
    monkeypatch.setattr(language, "_ask", lambda *_a: (
        ["ur", "en", "fa"], {"ur": "Urdu", "en": "English", "fa": "Persian"},
        np.array([[ur, en, fa]])))
    found = language.detect(singing((5, True)), "m", "cpu", 0.1, 1.0, 28)
    assert (found.code, found.certain) == ("fa", certain)


def test_silence_has_no_language(monkeypatch):
    monkeypatch.setattr(language, "_ask", lambda *_a: pytest.fail("asked about silence"))
    assert language.detect(singing((3, False)), "m", "cpu", 0.1, 1.0, 28) is None


def test_the_letters_of_a_text():
    assert of_text("بیا بنویسیم (Live)") == "fa"
    assert of_text("Don't stop") == "en"
    assert of_text("123 ...") is None


def test_languages_with_the_same_letters_by_their_common_words():
    assert of_text("Eu não quero te provocar\nVocê sabe") == "pt"
    assert of_text("¿Por qué no me quieres?\nEres mi corazón") == "es"
    assert of_text("Baila conmigo, baby, tú\nShow me what you got") == "en"  # only 1 is Spanish
    # Sung sounds count once: "la la la" is not Spanish.
    assert of_text("I told you\nLa la la la la la la la la la\nIn your ear") == "en"
    # Words they share don't tell: the language it seems to be in, if it can be that.
    assert of_text("Que nada") is None
    assert of_text("Que nada", "pt") == "pt"
    assert of_text("Você não sabe", "es") == "pt"
    assert of_text("Do panjereh", "fa") != "fa"  # Persian in Latin letters


def test_arabic_and_persian_are_told_apart_by_their_words_and_letters():
    assert of_text("يا حبيبي انت عمري") == "ar"
    assert of_text("والله ما نسيتك\nقلبي معك") == "ar"
    assert of_text("دلم برای تو تنگ شده") == "fa"
    assert of_text("دلم براي تو تنگ شده") == "fa"  # typed on an Arabic keyboard
    assert of_text("مدرسة") == "ar"  # letters only Arabic writes
    # Words both write: Persian, as songs were before Arabic, unless it seems to be Arabic.
    assert of_text("سلام") == "fa"
    assert of_text("سلام", "ar") == "ar"


def test_the_languages_in_a_sentence():
    assert language.names() == "Persian, English, Spanish, Portuguese and Arabic"


# ---------- what follows from it --------------------------------------------------------

def test_an_english_song_gets_the_english_models_and_settings(service, song, run):
    detail, opts = run(heard("en", 0.97))
    assert (detail["language"], detail["language_source"]) == ("en", "ai")
    assert detail["language_confidence"] == 0.97
    s = service.settings
    assert opts.language == "en" and opts.phrase_lines
    assert opts.model_hf == language.model("auto", opts.device)
    assert opts.loop_compression_ratio == s["asr_loop_compression_ratio_en"]
    assert opts.max_words_per_second == s["asr_max_words_per_second_en"]
    stored = service.get_song(song["id"])
    assert (stored["language"], stored["language_source"]) == ("en", "ai")
    assert stored["notices"] == []


@pytest.mark.parametrize("code", ["es", "pt", "ar"])
def test_spanish_and_portuguese_songs_get_their_own_settings(service, run, code):
    s = service.settings
    """Their own prompt; the rest is English's, which measured as well on their songs."""
    s.update({f"asr_initial_prompt_{code}": f"prompt {code}",
              "asr_loop_compression_ratio_en": 7.5, "asr_max_words_per_second_en": 8.5,
              "asr_suppress_words_en": "lalala"})
    _, opts = run(heard(code, 0.9))
    assert (opts.language, opts.phrase_lines) == (code, True)
    assert opts.model_hf == language.model("auto", opts.device)
    assert opts.initial_prompt == f"prompt {code}" and opts.suppress_words == "lalala"
    assert (opts.loop_compression_ratio, opts.max_words_per_second) == (7.5, 8.5)
    s.update({"asr_model_en": "openai/whisper-large-v3-turbo"})
    assert run(heard(code, 0.9))[1].model_hf == "openai/whisper-large-v3-turbo"


def test_a_persian_song_is_written_down_as_before(service, run):
    _, opts = run(heard("fa", 0.9))
    s = service.settings
    assert (opts.language, opts.model_hf, opts.phrase_lines) == ("fa", s["asr_model_hf"], False)
    assert opts.suppress_words == s["asr_suppress_words"] == "موسیقی"
    assert opts.loop_compression_ratio == s["asr_loop_compression_ratio"] == 3.0


def test_the_large_model_only_with_a_graphics_card():
    assert language.model("auto", "cpu") == language.SMALL
    assert language.model("auto", "mps") == language.model("auto", "cuda") == language.BEST
    assert language.model("own/model", "cpu") == "own/model"


def test_a_song_in_another_language_stops_and_says_which(service, song, run):
    with pytest.raises(StepError, match="seems to be in Italian.*Persian, English, Spanish, "
                                        "Portuguese and Arabic"):
        run(heard("en", 0.1, "it", "Italian", 0.85))
    assert service.db.song(song["id"])["language"] is None  # looks again next time


def test_an_unsure_guess_is_used_and_said(service, song, run):
    run(heard("fa", 0.3, "ar", "Arabic", 0.4))
    (notice,) = service.get_song(song["id"])["notices"]
    assert "hard to tell" in notice and "Persian" in notice


def test_a_choice_or_a_setting_saves_the_listening(service, song, run):
    service.settings.update({"language": "en"})
    assert run()[0]["language_source"] == "setting"
    service.db.update_song(song["id"], language="fa", language_source="human")
    detail, opts = run()
    assert (detail["language_source"], opts.language) == ("human", "fa")


def test_lyrics_that_came_with_the_song_tell_the_language(service, song, run, tmp_path):
    path = tmp_path / "song.txt"
    path.write_text("Come on home\n", "utf-8")
    service.db.update_song(song["id"], lyrics_path=str(path))
    detail, _ = run()
    assert (detail["_status"], detail["language"], detail["language_source"]) == \
        ("skipped", "en", "lyrics")


def test_old_subtitles_in_another_language_are_not_used(service, song, run):
    """Before languages, one subtitles file was the song's lyrics."""
    path = service.downloads_dir / "abc.lrc"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[00:01.00]بیا بنویسیم\n", "utf-8")
    service.db.update_song(song["id"], lyrics_path=str(path), language="en",
                           language_source="human")
    detail, opts = run()
    assert "_status" not in detail and opts.language == "en"


def test_old_subtitles_that_can_be_in_the_language_are_used(service, song, run):
    path = service.downloads_dir / "abc.lrc"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[00:01.00]Que nada\n", "utf-8")  # Spanish or Portuguese
    service.db.update_song(song["id"], lyrics_path=str(path), language="pt",
                           language_source="human")
    detail, _ = run()
    assert detail["_status"] == "skipped"


def test_words_are_timed_by_the_model_for_their_letters(service, song, monkeypatch):
    """Someone may type English lyrics because the language was wrong."""
    asked = []

    def stop(_audio, model, *_rest):
        asked.append(model)
        raise RuntimeError("far enough")

    monkeypatch.setattr(align, "compute_emissions", stop)
    service.db.update_song(song["id"], language="fa", language_source="ai")
    ctx = {"song": service.db.song(song["id"]), "dir": service.song_dir(song["id"]),
           "vocals16k": np.zeros(SR, dtype=np.float32)}
    for text in ("Come on home", "بیا بنویسیم"):
        service.db.save_lyrics(song["id"], from_plain_text(text).to_dict(), "human", None, None,
                               None)
        with pytest.raises(RuntimeError, match="far enough"):
            Pipeline(service)._step_align(ctx)
    assert asked[0] == language.TIMING
    assert asked[1] == service.settings["align_model"]
    # Spanish lyrics on a song taken for Persian: the setting for English, Spanish, Portuguese.
    service.settings.update({"align_model_en": "CohereLabs/cohere-transcribe-2.0-nano"})
    service.db.save_lyrics(song["id"], from_plain_text("Eres mi corazón").to_dict(),
                           "human", None, None, None)
    with pytest.raises(RuntimeError, match="far enough"):
        Pipeline(service)._step_align(ctx)
    assert asked[2] == "CohereLabs/cohere-transcribe-2.0-nano"


def test_only_websites_with_songs_in_the_language():
    names = "iranian.fi, genius.com, navahang.com"
    assert sites_for(names, "en") == ("genius.com",)
    assert sites_for(names, "fa") == sites_for(names, None) == tuple(names.split(", "))
    assert sites_for("", "en") == ()


# ---------- choosing it -----------------------------------------------------------------

def test_choosing_the_language_writes_the_words_down_again(service, song):
    sid = song["id"]
    service.db.update_song(sid, status="ready")
    queue = service.pipeline
    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        url = f"/api/songs/{sid}/language"
        assert c.put(url, json={"language": "xx"}).status_code == 400
        assert c.put(url, json={}).status_code == 400
        assert c.put(url, json={"language": "en", "source": "ai"}).status_code == 400
        assert service.db.song(sid)["status"] == "ready"
        service.attach_pipeline(queue)
        assert c.put(url, json={"language": "en"}).status_code == 200
        got = c.get(f"/api/songs/{sid}").json()
    assert (got["language"], got["language_source"]) == ("en", "human")
    assert got["languages"] == {"fa": "Persian", "en": "English", "es": "Spanish",
                                "pt": "Portuguese", "ar": "Arabic"}
    assert queue.calls == [(sid, "extract")]  # no voice track yet
    service.db.update_song(sid, status="queued")
    with pytest.raises(ServiceError) as exc:  # it is in the queue now
        service.set_language(sid, "fa")
    assert exc.value.status == 409
    service.db.update_song(sid, status="ready")
    service.song_dir(sid).mkdir(parents=True, exist_ok=True)
    (service.song_dir(sid) / "vocals16k.wav").touch()
    service.set_language(sid, None)
    assert service.db.song(sid)["language_source"] is None
    assert queue.calls[-1] == (sid, "transcribe")


def test_songs_from_before_languages_are_persian(tmp_path):
    path = tmp_path / "karaoke.db"
    db = DB(path)
    for sid in ("sung", "new"):
        db.add_song(sid, sid, "", f"/{sid}.mp3", None, False, 1.0, "ready")
    db.save_lyrics("sung", from_plain_text("بیا").to_dict(), "human", None, None, None)
    with sqlite3.connect(path) as c:
        c.execute("ALTER TABLE songs DROP COLUMN language")
        c.execute("ALTER TABLE songs DROP COLUMN language_source")
    db = DB(path)
    assert (db.song("sung")["language"], db.song("sung")["language_source"]) == ("fa", "setting")
    assert db.song("new")["language"] is None
