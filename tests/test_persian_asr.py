import json
from dataclasses import replace

import numpy as np
import pytest

from karaoke import news_quality, persian_asr, transcribe
from karaoke import persian_vowels as vowels
from karaoke.lyrics import Line, Lyrics, Word


def phones(s, confidence=1.0):
    return [vowels.Phone(c, i / 10, confidence) for i, c in enumerate(s)]


@pytest.mark.parametrize(
    ("word", "spoken", "out"),
    [
        ("بریم", "berim", "بِریم"),
        ("بریم", "barim", "بَریم"),
        ("بزن!", "bezan", "بِزَن!"),
        ("گل", "gol", "گُل"),
        ("گل", "gel", "گِل"),
        ("من", "man", "مَن"),
        ("ابر", "abr", "اَبر"),
        ("ابری", "ebri", "اِبری"),
        ("امید", "omid", "اُمید"),
        ("مادر", "mAdar", "مادَر"),
        ("دُرنا", "darnA", "دُرنا"),
        ("می‌زنم", "mizanam", "می‌زَنَم"),
        ("شهر", "Sahr", "شَهر"),
        ("گل", "dev", "گل"),
        ("۹", "noh", "۹"),
        ("test", "test", "test"),
    ],
)
def test_vowels_from_the_audio_only(word, spoken, out):
    assert vowels.project(word, phones(spoken), 0.7) == out


def test_weak_vowel_and_word_order():
    assert vowels.project("گل", phones("gel", 0.2), 0.7) == "گل"
    words = [Word("بزن", 0.0, 0.46), Word("بریم", 0.55, 1.2, True)]
    lyric = Lyrics([Line(words)])
    result = vowels.apply(lyric, phones("bezan barim"), 0.7)
    assert result.plain_text() == "بِزَن بَریم"
    assert lyric.plain_text() == "بزن بریم"
    assert result.lines[0].words[1] == replace(words[1], text="بَریم")


def test_shared_model_and_acoustic_word_times(service, monkeypatch):
    s = service.settings
    s.update({"asr_model_hf": "saostad/persian-karaoke-asr", "asr_persian_vowels": True})
    seen = []

    def run(wave, opts):
        seen.append(opts)
        return (
            Lyrics([Line([Word("بزن", 0, 1), Word("بریم", 1, 2)])]),
            opts.model_hf,
            transcribe.AsrStats(emissions=object()),
        )

    def timed(em, heard, *args):
        return Lyrics([Line([Word("بزن", 0, 0.46), Word("بریم", 1.6, 2)])]), object()

    from karaoke import align, persian_singing

    monkeypatch.setattr(persian_singing, "recognize", run)
    monkeypatch.setattr(align, "align", timed)
    monkeypatch.setattr(
        vowels,
        "listen",
        lambda *a: phones("bezan ") + [replace(p, time=p.time + 1.6) for p in phones("barim")],
    )
    result = persian_asr.recognize(np.ones(32000, np.float32), s, "cpu")
    assert result["model"] == s["asr_model_hf"]
    assert result["text"] == "بِزَن بَریم" and result["gap_ms"] == 1140
    assert result["profile"] == persian_asr.profile(s)
    assert seen[0].backend == "transformers" and not seen[0].initial_prompt
    assert seen[0].language == "fa"
    assert result["vowel_model"] == vowels.MODEL
    assert json.loads(json.dumps(result))["words"][0]["text"] == "بِزَن"


@pytest.mark.parametrize(
    "setting",
    [
        {"asr_backend": "mlx"},
        {"asr_backend": "faster-whisper"},
        {"asr_model_hf": "openai/whisper-large-v3"},
    ],
)
def test_never_switch_to_plain_whisper(service, setting):
    service.settings.update(setting)
    with pytest.raises(ValueError, match="AvazNevis"):
        persian_asr.recognize(np.ones(16000, np.float32), service.settings, "cpu")


def test_recheck_recordings_when_the_shared_listener_changes(service):
    s = service.settings
    initial = news_quality.policy(s)
    s.update({"asr_beam_size": 2})
    assert news_quality.policy(s) != initial
    heard = news_quality.compare("بزن بریم!", "بِزَن بَریم", ["bezan", "berim"], ["bezan", "barim"], s)
    assert heard["reason"] == "vowel"


def test_pcm_stream_preserves_boundaries_and_rejects_bad_frames():
    import io

    frame = (2).to_bytes(4, "little") + np.array([0.25, -0.25], "<f4").tobytes()
    reply = list(persian_asr.pcm_frames(io.BytesIO(frame * 2)))
    assert [wave.tolist() for wave in reply] == [[0.25, -0.25], [0.25, -0.25]]
    for corrupt in (frame[:2], frame[:-1], bytes(4)):
        with pytest.raises(ValueError):
            list(persian_asr.pcm_frames(io.BytesIO(corrupt)))


def test_wrong_word_or_vowel_in_otherwise_correct_line(service):
    compare = news_quality.compare
    s = service.settings
    assert (
        compare(
            "گُل روی میز است",
            "گن رویِ میز اَست",
            ["gol", "ruye", "miz", "ast"],
            ["gon", "ruye", "miz", "ast"],
            s,
        )["reason"]
        == "vowel"
    )
    assert (
        compare(
            "بزن بریم خانه",
            "بِزَن بَریم خونه",
            ["bezan", "berim", "xAne"],
            ["bezan", "barim", "xune"],
            s,
        )["reason"]
        == "vowel"
    )


def test_spoken_gh_and_joined_words():
    assert vowels.project("وقت", phones("vaqt"), 0.55) == "وَقت"
    assert vowels.project("اتاق", phones("otAq"), 0.55) == "اُتاق"
    lyric = Lyrics([Line([Word("بزن", 0.0, 0.47), Word("بریم", 0.47, 1.0)])])
    assert vowels.apply(lyric, phones("bezanberim"), 0.55).plain_text() == "بِزَن بِریم"
