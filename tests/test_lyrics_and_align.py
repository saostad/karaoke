import numpy as np
import pytest

from karaoke.align import Emissions, align, drop_unheard, heard_ratio, viterbi, word_tokens
from karaoke.lyrics import (
    Line,
    Lyrics,
    Word,
    from_lrc,
    from_plain_text,
    resplit_at_pauses,
    split_into_lines,
)


def test_plain_text_lines_and_words():
    lyr = from_plain_text("بیا بنویسیم\n\n  روی دیوار  \n")
    assert [ln.text for ln in lyr.lines] == ["بیا بنویسیم", "روی دیوار"]
    assert not lyr.timed


def test_lrc_spreads_words_inside_line():
    lyr = from_lrc("[ti:x]\n[00:10.00]یک دو\n[00:12.00]سه\n")
    assert lyr.timed
    first = lyr.lines[0].words
    assert (first[0].start, first[0].end, first[1].start, first[1].end) == (10.0, 11.0, 11.0, 12.0)
    assert lyr.lines[1].start == 12.0


def test_split_breaks_on_pause_and_length():
    words = [Word(str(i), i * 0.5, i * 0.5 + 0.4) for i in range(5)] + [Word("x", 10, 10.5)]
    lines = split_into_lines(words, max_words=3)
    assert [len(ln.words) for ln in lines] == [3, 2, 1]


def test_from_dict_rejects_bad_timing():
    with pytest.raises(ValueError, match="end is before start"):
        Lyrics.from_dict({"lines": [{"words": [{"text": "a", "start": 2, "end": 1}]}]})
    with pytest.raises(ValueError, match="'text' is required"):
        Lyrics.from_dict({"lines": [{"words": [{"text": " "}]}]})


def test_word_tokens_normalizes_arabic_variants():
    vocab = {"ی": 1, "ک": 2}
    # Arabic yeh/kaf and a diacritic map onto the Persian letters the model knows.
    assert word_tokens("كيَ", vocab) == [2, 1]


def _emissions(path: list[int], vocab_size: int, frame_sec=0.02) -> np.ndarray:
    """Log-probs where frame t strongly prefers token path[t]."""
    em = np.full((len(path), vocab_size), -10.0, dtype=np.float32)
    em[np.arange(len(path)), path] = -0.01
    return em


def test_viterbi_finds_token_frames():
    blank = 0
    # frames: blank blank A A blank B blank
    em = _emissions([0, 0, 1, 1, 0, 2, 0], 3)
    spans = viterbi(em, [1, 2], blank)
    assert spans == [(2, 3), (5, 5)]


def test_viterbi_returns_none_when_text_cannot_fit():
    em = _emissions([0, 1], 3)
    assert viterbi(em, [1, 2, 1], 0) is None


def test_global_alignment_times_words():
    vocab = {"<pad>": 0, "|": 1, "ا": 2, "ب": 3}
    # 1 s of silence (50 frames), "ا" for 10 frames, gap, "ب" for 10 frames, silence
    path = [0] * 50 + [2] * 10 + [0, 1, 0] + [3] * 10 + [0] * 20
    em = Emissions(_emissions(path, 4), 0.02, vocab, blank_id=0, delim_id=1, model_id="test")
    out, stats = align(em, from_plain_text("ا ب"), min_score=-5)
    w1, w2 = out.lines[0].words
    assert w1.start == pytest.approx(1.0, abs=0.03)
    assert w2.start == pytest.approx(1.26, abs=0.03)
    assert w2.end == pytest.approx(1.46, abs=0.03)
    assert stats.mean_score > -1


def test_windowed_alignment_keeps_low_confidence_lines():
    vocab = {"<pad>": 0, "|": 1, "ا": 2, "ب": 3}
    path = [0] * 50 + [2] * 10 + [0] * 40
    em = Emissions(_emissions(path, 4), 0.02, vocab, blank_id=0, delim_id=1, model_id="test")
    rough = Lyrics.from_dict({"lines": [
        {"words": [{"text": "ا", "start": 0.9, "end": 1.3}]},
        {"words": [{"text": "ب", "start": 1.5, "end": 1.9}]},  # never sung → low score
    ]})
    out, stats = align(em, rough, min_score=-2)
    assert out.lines[0].words[0].start == pytest.approx(1.0, abs=0.03)
    assert stats.kept_lines == [1]
    assert out.lines[1].words[0].start == 1.5  # rough timing kept, not invented


def test_kept_line_does_not_overlap_previous_aligned_line():
    vocab = {"<pad>": 0, "|": 1, "ا": 2, "ب": 3}
    path = [0] * 50 + [2] * 30 + [0] * 40  # "ا" sung 1.0–1.6 s
    em = Emissions(_emissions(path, 4), 0.02, vocab, blank_id=0, delim_id=1, model_id="test")
    rough = Lyrics.from_dict({"lines": [
        {"words": [{"text": "ا", "start": 0.9, "end": 1.1}]},
        {"words": [{"text": "ب", "start": 1.2, "end": 1.9}]},  # not sung → kept, but clamped
    ]})
    out, stats = align(em, rough, min_score=-2)
    assert stats.kept_lines == [1]
    assert out.lines[1].start >= out.lines[0].end


def test_resplit_breaks_at_longest_pause():
    t = [0, 0.5, 1.0, 1.5, 3.5, 4.0, 4.5]  # long pause before the 5th word
    words = [Word(str(i), s, s + 0.4) for i, s in enumerate(t)]
    lines = resplit_at_pauses([Line(words)], max_words=5)
    assert [len(ln.words) for ln in lines] == [4, 3]
    short = [Line(words[:3])]
    assert resplit_at_pauses(short, max_words=5) == short


def _heard_setup():
    """2 s of vocals where the CTC model hears 'ابپ' at 0–1 s and only music after."""
    vocab = {"<pad>": 0, "|": 1, "ا": 2, "ب": 3, "پ": 4, "ت": 5}
    path = [0, 2, 2, 0, 3, 3, 0, 4, 4, 0] * 5 + [0] * 50
    return Emissions(_emissions(path, 6), 0.02, vocab, blank_id=0, delim_id=1, model_id="t")


def _line(text, start, end):
    return Line([Word(w, start, end) for w in text.split()])


def test_heard_ratio_is_high_for_sung_text_and_low_for_made_up_text():
    em = _heard_setup()
    assert heard_ratio(em, _line("اب پ", 0.0, 0.2)) == pytest.approx(1.0)
    assert heard_ratio(em, _line("تتتت تتت", 1.0, 2.0)) == 0.0  # nothing sung there


def test_drop_unheard_removes_only_lines_below_the_threshold():
    em = _heard_setup()
    lyrics = Lyrics([_line("اب پ", 0.0, 0.2), _line("تتتت تتت", 1.0, 2.0)])
    kept, dropped = drop_unheard(em, lyrics, min_heard=0.25)
    assert [ln.text for ln in kept.lines] == ["اب پ"]
    assert dropped == [(1.0, "تتتت تتت", 0.0)]
