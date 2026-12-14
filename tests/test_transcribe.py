import numpy as np
import pytest

from karaoke import transcribe as tr
from karaoke.lyrics import Word
from karaoke.vocals import split_long, vocal_regions

SR = 16000


def _song() -> np.ndarray:
    """0–2 s silence, 2–8 s 'singing', 8–12 s silence, 12–15 s singing."""
    rng = np.random.default_rng(0)
    a = np.zeros(15 * SR, dtype=np.float32)
    for s, e in [(2, 8), (12, 15)]:
        a[s * SR:e * SR] = 0.3 * rng.standard_normal((e - s) * SR)
    return a


def test_vocal_regions_and_split():
    regions = vocal_regions(_song(), SR, threshold_ratio=0.1, min_gap_s=1.0)
    assert len(regions) == 2
    assert regions[0][0] == pytest.approx(1.75, abs=0.1)
    assert regions[1][1] == pytest.approx(15.0, abs=0.1)
    chunks = split_long(_song(), SR, regions, max_chunk_s=4)
    assert all(b - a <= 4 + 1e-6 for a, b in chunks)
    assert chunks[0][0] == regions[0][0] and chunks[-1][1] == regions[-1][1]


def _opts(**kw):
    base = dict(backend="faster-whisper", model_hf="h", model_mlx="m", model_faster="f",
                compute_type="int8",
                language="fa", beam_size=1, condition_on_previous=False, initial_prompt="",
                suppress_words="موسیقی", max_words_per_line=3, vad_threshold=0.1,
                vad_min_gap=1.0, chunk_seconds=28)
    return tr.AsrOptions(**(base | kw))


def test_music_only_chunk_is_retried_with_suppression(monkeypatch):
    calls = []

    def fake(audio, opts, banned):
        calls.append(list(banned))
        if not banned:  # Whisper's real failure mode on sung passages
            return [[Word("موسیقی", 0.0, 1.0)]]
        words = "بیا بنویسیم روی خاک".split()
        return [[Word(w, i * 0.5, i * 0.5 + 0.4) for i, w in enumerate(words)]]

    monkeypatch.setattr(tr, "_faster", fake)
    lyrics, model_id, stats = tr.transcribe(_song(), _opts())
    assert model_id == "faster-whisper:f"
    assert stats.chunks == 2 and stats.retried_chunks == 2
    assert calls == [[], ["موسیقی"], [], ["موسیقی"]]
    # 4 words per passage, max 3 per line → split evenly 2 + 2; times shifted to song time
    assert [ln.text for ln in lyrics.lines][:2] == ["بیا بنویسیم", "روی خاک"]
    assert lyrics.lines[0].start == pytest.approx(1.75, abs=0.1)


def test_passage_with_no_text_is_reported(monkeypatch):
    monkeypatch.setattr(tr, "_faster", lambda audio, opts, banned: [])
    lyrics, _, stats = tr.transcribe(_song(), _opts())
    assert not lyrics.lines
    assert len(stats.empty_chunks) == 2


def test_silence_is_never_sent_to_whisper(monkeypatch):
    monkeypatch.setattr(tr, "_faster", lambda *a: pytest.fail("called on silence"))
    lyrics, _, stats = tr.transcribe(np.zeros(5 * SR, dtype=np.float32), _opts())
    assert stats.chunks == 0 and not lyrics.lines


def test_partial_music_answer_also_retried(monkeypatch):
    def fake(audio, opts, banned):
        if not banned:
            return [[Word("موسیقی", 0.0, 1.0), Word("دیگر", 1.0, 1.5)]]
        return [[Word(w, i * 0.5, i * 0.5 + 0.4) for i, w in enumerate("بیا بنویسیم".split())]]

    monkeypatch.setattr(tr, "_faster", fake)
    lyrics, _, stats = tr.transcribe(_song(), _opts())
    assert stats.retried_chunks == 2
    assert lyrics.lines[0].text == "بیا بنویسیم"


def test_looping_passage_is_decoded_again_with_guards(monkeypatch):
    calls = []

    def fake(audio, opts, banned, anti_repeat=False):
        calls.append(anti_repeat)
        text = "گلیس " * 40 if not anti_repeat else "بیا بنویسیم روی خاک"
        return [[Word(w, i * 0.1, i * 0.1 + 0.1) for i, w in enumerate(text.split())]]

    monkeypatch.setattr(tr, "_faster", fake)
    lyrics, _, stats = tr.transcribe(_song(), _opts(suppress_words=""))
    assert stats.loop_retries == 2 and calls == [False, True, False, True]
    assert lyrics.lines[0].text == "بیا بنویسیم"


def test_transformers_engine_keeps_passage_whole_with_estimated_timing(monkeypatch):
    def fake(audio, opts, banned, anti_repeat=False):
        n = len(audio) / SR
        words = "بیا بنویسیم روی خاک رو درخت".split()
        return [[Word(w, i * n / 6, (i + 1) * n / 6) for i, w in enumerate(words)]]

    monkeypatch.setattr(tr, "_hf", fake)
    monkeypatch.setattr(tr, "hf_capabilities", lambda opts: {"timestamps": True,
                                                            "language": True})
    lyrics, model_id, stats = tr.transcribe(_song(), _opts(backend="auto", suppress_words=""))
    assert not stats.unsupported_options
    assert model_id == "transformers:h" and stats.estimated_timing
    assert len(lyrics.lines) == 2 and len(lyrics.lines[0].words) == 6  # not split yet
    assert lyrics.lines[0].start == pytest.approx(1.75, abs=0.1)


HALLUCINATION = ("به گزارش روابط عمومی دانشگاه آزاد اسلامی واحد تهران محمد رضا پور در گفت و گو "
                 "با خبرنگار مهر گفت در این دوره از دانشگاه آزاد اسلامی حدود دو هزار و ۵۰۰ نفر "
                 "در رشته های مختلف تحصیل کرده اند")


def test_text_too_long_to_have_been_sung_is_dropped_and_reported(monkeypatch):
    """Real case: BuzzASR returned a 41-word news sentence for a near-silent passage."""

    def fake(audio, opts, banned):
        if len(audio) / SR < 4:  # the short second passage: model makes up memorized text
            words = HALLUCINATION.split()
        else:
            words = "بیا بنویسیم روی خاک".split()
        return [[Word(w, i * 0.1, i * 0.1 + 0.1) for i, w in enumerate(words)]]

    monkeypatch.setattr(tr, "_faster", fake)
    lyrics, _, stats = tr.transcribe(_song(), _opts(max_words_per_second=6.0))
    assert " ".join(ln.text for ln in lyrics.lines) == "بیا بنویسیم روی خاک"
    assert len(stats.implausible_chunks) == 1
    assert stats.implausible_chunks[0][0] == pytest.approx(11.75, abs=0.3)
    assert not stats.empty_chunks


def test_model_without_timestamp_or_language_support_falls_back_visibly(monkeypatch):
    """BuzzASR/persian ships an old generation config; transformers refuses both options."""
    seen = []

    def fake_hf(audio, opts, banned, anti_repeat=False):
        if opts.hf_timestamps or opts.hf_force_language:  # what transformers does
            raise ValueError("The generation config is outdated")
        seen.append(True)
        return [[Word("بیا", 0.0, 0.5)]]

    monkeypatch.setattr(tr, "_hf", fake_hf)
    monkeypatch.setattr(tr, "hf_capabilities", lambda opts: {"timestamps": False,
                                                            "language": False})
    lyrics, _, stats = tr.transcribe(_song(), _opts(backend="transformers", hf_timestamps=True,
                                                    hf_force_language=True))
    assert stats.unsupported_options == ["timestamp mode", "setting the language"]
    assert seen and lyrics.lines


def test_punctuation_shows_where_lines_end():
    def lines(text):
        (words,), out = tr._spread(text, 10.0, True), [[]]
        for w in words:
            out[-1].append(w.text)
            if w.line_end:
                out.append([])
        return [" ".join(x) for x in out if x]

    assert lines("Wait for it, wait for me. Hey, light your heart, oh, I'm goin' home") == \
        ["Wait for it", "wait for me", "Hey light your heart oh",
         "I'm goin' home"]
    (words,) = tr._spread("یک، دو. سه", 3.0, False)
    assert [(w.text, w.line_end) for w in words] == [("یک", False), ("دو", False), ("سه", False)]
    assert lines("يا حبيبي يا نور عيني، انت عمري وكل حياتي؟ قلبي معك") == \
        ["يا حبيبي يا نور عيني", "انت عمري وكل حياتي", "قلبي معك"]


def test_a_chorus_is_not_taken_for_a_loop_in_english(monkeypatch):
    """The guards against loops change words that are sung again and again."""
    chorus = " ".join(["We don't give a damn what you did"] * 8)
    stuck = " ".join(["da"] * 400)
    said, retried = {"text": chorus}, []

    def fake(audio, opts, banned, anti_repeat=False):
        retried.append(anti_repeat)
        return tr._spread("da da da" if anti_repeat else said["text"], len(audio) / SR, True)

    monkeypatch.setattr(tr, "_hf", fake)
    monkeypatch.setattr(tr, "hf_capabilities", lambda opts: {"timestamps": True,
                                                            "language": True})
    opts = _opts(backend="transformers", suppress_words="", loop_compression_ratio=8.0,
                 max_words_per_second=30.0)
    assert tr.compression_ratio(chorus) > 3.0  # the level for Persian
    tr.transcribe(_song(), opts)
    assert not any(retried)
    said["text"] = stuck
    lyrics, _, stats = tr.transcribe(_song(), opts)
    assert stats.loop_retries == 2 and lyrics.lines[0].text == "da da da"
